"""Upgrade a paired, LAN-only host and recover it without another LAN packet."""

import base64
import hashlib
import json
import time
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from agentx import identity, relay, remote

ACCESS = "A" * 43


@pytest.fixture
def credentials(monkeypatch):
    store = {remote.SITE_CREDENTIAL: ACCESS.encode()}
    monkeypatch.setattr(remote.vault, "read", store.get)
    monkeypatch.setattr(remote.vault, "write", store.__setitem__)
    monkeypatch.setattr(remote.vault, "delete", lambda key: store.pop(key, None))

    async def valid(access):
        assert access == ACCESS

    async def wait(worker):
        worker.status = "online"
        await worker._stop.wait()

    monkeypatch.setattr(relay, "check_access", valid)
    monkeypatch.setattr(relay.Relay, "run", wait)
    return store


def paired(tmp_path):
    events = []
    pc = identity.Identity(tmp_path, events.append)
    pc.display(["https://192.168.1.42:47261"])
    token = pc.pair(json.loads(events[-1])["code"])
    assert token
    return pc, token


def decode(code, token, pin):
    marker, spec, device, text = code.split(":")
    assert marker == "agentx-roam" and spec == "1" and len(text) == 107
    box = base64.urlsafe_b64decode(text + "=")
    key = HKDF(hashes.SHA256(), 32, device.encode(), b"AgentX/relay/v2/setup").derive(
        hashlib.sha256(token.encode()).digest())
    aad = (code[:-len(text)] + pin).encode()
    return AESGCM(key).decrypt(box[:12], box[12:], aad)


def test_swift_vector(monkeypatch):
    pc = object.__new__(identity.Identity)
    pc.device_id = "b969b1d8-4c59-4773-808b-e55e422ea7a7"
    pc.fingerprint = "ba" * 32
    pc._digest = hashlib.sha256(b"T" * 43).digest()
    monkeypatch.setattr(remote.time, "time", lambda: 1_800_000_000)
    monkeypatch.setattr(remote.secrets, "token_bytes", lambda n: bytes(range(n)))
    assert remote.roaming_code(pc, ACCESS, 2) == (
        "agentx-roam:1:b969b1d8-4c59-4773-808b-e55e422ea7a7:"
        "AAECAwQFBgcICQoLkCzxgGjiizhAQvuQ_A9_10yIU0iPI8IikqVs7i3z826Ip9iyj4G1F2z-UmYJaZSsiIai0_e_u4AViN_Z1iNth2VmZSw")
    received = relay.seed("T" * 43, roaming_access=ACCESS)
    assert received == pc.relay_key(ACCESS.encode(), b"roaming")
    assert relay._Codec(pc.device_id, received).route == (
        "6afc024a98bf9b9014ed7c815e4bfc410959021d6fa73737f44821140eea54c3")


async def test_upgrade_and_scan_while_already_on_mobile_data(tmp_path, credentials):
    pc, token = paired(tmp_path)
    old = remote.Remote(tmp_path, identity.Identity(tmp_path, lambda _: None))
    old.restore()
    try:
        current = old.worker
        assert current and old.state()["transportVersion"] == 2
        old.restore()
        assert old.worker is current
        code = old.recovery()
        assert code != old.recovery()
        for private in [token, ACCESS, pc.fingerprint]:
            assert private not in code and private not in str(old.state())
        plain = decode(code, token, pc.fingerprint)
        assert plain[0] == 2 and plain[9:] == ACCESS.encode()
        assert abs(int.from_bytes(plain[1:9]) - time.time() - 600) < 2
        with pytest.raises(InvalidTag):
            decode(code, "U" * 43, pc.fingerprint)
        with pytest.raises(InvalidTag):
            decode(code, token, "00" * 32)
        received = relay.seed(token, roaming_access=plain[9:].decode())
        codec = relay._Codec(pc.device_id, received)
        assert current._codec.route == codec.route
        ident = str(uuid4())
        payload = dict(token=token, method="GET", path="/v1/state", body="", expires=int(time.time()) + 45)

        def encrypted():
            return dict(id=ident, box=codec.seal("request", ident, json.dumps(payload).encode()))

        assert current._request(encrypted())[2:] == (token, "GET", "/v1/state", b"")
        payload["token"] = "U" * 43
        with pytest.raises(ValueError):
            current._request(encrypted())
        payload.update(token=token, method="PUT", path="/v1/remote")
        with pytest.raises(ValueError):
            current._request(encrypted())
        assert old.target not in credentials  # no duplicate copy of a provisioned key
    finally:
        await old.shutdown(None)


async def test_manual_disable_persists_and_new_pair_gets_a_different_route(tmp_path, credentials):
    pc, token = paired(tmp_path)
    auth = "Bearer " + token
    first = remote.Remote(tmp_path, pc)
    first.restore()
    route = first.worker._codec.route
    await first.configure(auth, "")
    first.restore()
    assert not first.worker and not first.recovery() and first.state()["autoDisabled"]
    await first.shutdown(None)
    second = remote.Remote(tmp_path, pc)
    second.restore()
    assert second.state()["autoDisabled"] and not second.worker
    try:
        await second.configure(auth, "automatic")
        assert not second.state()["autoDisabled"]
        assert second.worker._codec.route == relay._Codec(pc.device_id, relay.seed(token)).route
        assert decode(second.recovery(), token, pc.fingerprint)[0] == 1
        await second.configure(auth, "")
    finally:
        await second.shutdown(None)
    new_pc, new_token = paired(tmp_path)
    assert new_token != token and new_pc.device_id == pc.device_id
    third = remote.Remote(tmp_path, new_pc)
    third.restore()
    assert third.worker and third.worker._codec.route != route
    with pytest.raises(InvalidTag):
        decode(third.recovery(), token, new_pc.fingerprint)
    new_pc.revoke()
    third.reset()
    third.restore()
    assert not third.worker and not third.recovery()
    await third.shutdown(None)


async def test_vault_recovery_and_no_preprovisioned_site(tmp_path, credentials, monkeypatch):
    pc, _ = paired(tmp_path)
    host = remote.Remote(tmp_path, pc)
    credentials.clear()
    host.restore()
    assert not host.worker and not host.state()["provisioned"]
    with monkeypatch.context() as context:
        def failed(_):
            raise OSError("secret")

        context.setattr(remote.vault, "read", failed)
        host.restore()
        assert not host.worker
        assert host.state()["lastError"] and "secret" not in str(host.state())
    credentials[remote.SITE_CREDENTIAL] = ACCESS.encode()
    host.restore()
    assert host.worker and host.state()["lastError"] is None
    await host.shutdown(None)


async def test_local_handoff_survives_a_transient_wan_outage(tmp_path, credentials, monkeypatch):
    pc, token = paired(tmp_path)
    host = remote.Remote(tmp_path, pc)
    host.restore()
    auth = "Bearer " + token

    async def offline(_):
        raise ValueError("网络中断")

    monkeypatch.setattr(relay, "check_access", offline)
    try:
        assert await host.configure(auth, "automatic") == {"enabled": True, "access": ACCESS}
        old = host.worker
        with pytest.raises(ValueError, match="网络中断"):
            await host.configure(auth, "X" * 43)
        assert host.worker is old
        credentials[remote.SITE_CREDENTIAL] = b"Y" * 43
        with pytest.raises(ValueError, match="网络中断"):
            await host.configure(auth, "automatic")
        assert host.worker is old
    finally:
        await host.shutdown(None)


@pytest.fixture
def secondary(monkeypatch):
    async def wait(worker):
        await worker._stop.wait()

    monkeypatch.setattr(remote.stream.Stream, "run", wait)


async def test_stream_consent_not_inherited_by_replacement_pairing(tmp_path, credentials, secondary):
    pc, token = paired(tmp_path)
    host = remote.Remote(tmp_path, pc)
    auth = "Bearer " + token
    host.restore()
    assert host.worker and host.stream is None
    assert not host.state()["streamEnabled"] and host.state()["streamStatus"] == "disabled"
    with pytest.raises(ValueError):
        await host.configure_stream("Bearer " + "B" * 43, True)
    assert host.stream_target not in credentials
    with pytest.raises(ValueError):
        await host.configure_stream(auth, "false")
    await host.configure_stream(auth, True)
    original = host.stream
    assert original and host.state()["streamStatus"] == "waiting"
    assert credentials[host.stream_target] == pc.pairing_id.encode()
    assert original._codec.route != host.worker._codec.route
    assert host.stream._seed == remote.stream.seed(token, pc.device_id)
    assert token not in str(host.state()) and ACCESS not in str(host.state())
    host.restore()
    assert host.stream is original
    await host.configure(auth, "automatic")
    assert host.stream is original
    await host.shutdown(None)
    assert original._stop.is_set()
    after = remote.Remote(tmp_path, identity.Identity(tmp_path, lambda _: None))
    after.restore()
    assert after.stream is not None and after.stream._seed == original._seed
    await after.shutdown(None)
    replaced, newer = paired(tmp_path)
    assert replaced.device_id == pc.device_id and newer != token
    different = remote.Remote(tmp_path, replaced)
    different.restore()
    try:
        assert different.stream is None
        assert not different.state()["streamEnabled"]
    finally:
        await different.shutdown(None)


async def test_independent_stream_works_without_primary_and_opt_out_sticks(tmp_path, credentials, secondary):
    pc, token = paired(tmp_path)
    host = remote.Remote(tmp_path, pc)
    auth = "Bearer " + token
    credentials.clear()
    try:
        host.restore()
        assert not host.stream and not host.worker
        await host.configure_stream(auth, True)
        assert host.stream and not host.worker
        assert host.state()["streamEnabled"] and not host.state()["enabled"]
        assert not host.recovery()
        old = host.stream
        await host.configure_stream(auth, False)
        host.restore()
        assert old._stop.is_set() and host.stream is None
        assert host.stream_target not in credentials
        await host.configure_stream(auth, True)
        previous = host.stream
        await host.configure(auth, "")
        host.restore()
        assert previous._stop.is_set() and not host.worker and not host.stream
        assert host.stream_target not in credentials
        with pytest.raises(ValueError):
            await host.configure_stream(auth, True)
        credentials[remote.SITE_CREDENTIAL] = ACCESS.encode()
        await host.configure(auth, "automatic")
        host.restore()
        assert host.worker and host.stream is None
        await host.configure_stream(auth, True)
        revoked = host.stream
        pc.revoke()
        host.reset()
        assert revoked._stop.is_set() and host.stream_target not in credentials
        assert host.stream is None and not host.worker
    finally:
        await host.shutdown(None)


async def test_site_restore_failure_does_not_interrupt_stream(tmp_path, credentials, secondary):
    pc, token = paired(tmp_path)
    host = remote.Remote(tmp_path, pc)
    credentials[host.stream_target] = pc.pairing_id.encode()
    credentials[host.target] = pc.pairing_id.encode() + b"wrong-length"
    try:
        host.restore()
        assert host.stream and not host.worker
        assert host.state()["lastError"]
        prior = host.stream
        credentials.pop(host.target)
        host.restore()
        assert host.stream is prior and host.worker and not host.state()["lastError"]
    finally:
        await host.shutdown(None)
