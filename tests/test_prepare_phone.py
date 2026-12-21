"""Offline tests. No Credential Manager, installed service or network."""
import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
import pytest

from agentx.identity import Identity
from scripts import package_release, prepare_phone as prep


def owner(tmp_path):
    codes = []
    pc = Identity(tmp_path / "pc", codes.append)
    pc.display([])
    token = pc.pair(json.loads(codes[-1])["code"])
    return pc, token


def consent(pc):
    return {"AgentX/Stream/v1/" + pc.device_id: pc.pairing_id.encode()}


def test_proof_matches_swift_fixture(monkeypatch):
    digest = hashlib.sha256(b"M" * 43).digest()

    def derive(salt, purpose):
        return HKDF(hashes.SHA256(), 32, salt, b"AgentX/relay/v2/" + purpose).derive(digest)

    fixture = SimpleNamespace(paired=True, pairing_id="x" * 64, device_id="d364c9d1-e3e9-4920-9e10-f448bd14f341",
                              fingerprint="ab" * 32, relay_key=derive)
    monkeypatch.setattr(prep.secrets, "token_bytes", lambda n: bytes(range(n)))
    monkeypatch.setattr(prep.time, "time", lambda: 1_800_000_000)
    value = prep.issue(fixture, SimpleNamespace(read=consent(fixture).get))
    assert base64.b64encode(value).decode() == (
        "AQAAAABrSdIAAAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh+ft3g+7AwpnqC0LxctaZoqrrWrZFz3gcslmyf/7WOkRA=="
    )


@pytest.mark.parametrize("denial", ["absent", "another-pairing", "revoked", "opted-out"])
def test_issue_requires_current_windows_permission(tmp_path, denial):
    pc, _ = owner(tmp_path)
    memory = consent(pc)
    if denial == "absent":
        memory.clear()
    elif denial == "another-pairing":
        memory["AgentX/Stream/v1/" + pc.device_id] = b"wrong binding"
    elif denial == "opted-out":
        memory["AgentX/RelayOptOut/v1/" + pc.device_id] = pc.pairing_id.encode()
    else:
        pc.revoke()
    with pytest.raises(ValueError):
        prep.issue(pc, SimpleNamespace(read=memory.get))


def test_randomized_receipt_does_not_copy_local_credentials(tmp_path):
    pc, token = owner(tmp_path)
    store = SimpleNamespace(read=consent(pc).get)
    first, second = prep.issue(pc, store), prep.issue(pc, store)
    assert first[0] == 1 and len(first) == len(second) == 73
    assert first[9:41] != second[9:41] and first[41:] != second[41:]
    for value in (token, pc.device_id, pc.fingerprint, pc.pairing_id):
        assert value.encode() not in first
    assert hashlib.sha256(token.encode()).digest() not in first


def test_local_copy_preserves_executable_and_is_never_a_release_asset(tmp_path):
    src, out = tmp_path / "public.ipa", tmp_path / "local.ipa"
    proof = b"\x01" + bytes(72)
    with zipfile.ZipFile(src, "w") as z:
        entry = zipfile.ZipInfo("Payload/AgentX.app/AgentX")
        entry.external_attr = 0o100755 << 16
        z.writestr(entry, b"unmodified")
    before = src.read_bytes()
    prep._local_copy(src, out, proof, tmp_path / "unused", tmp_path / "unused", widgets=False)
    with zipfile.ZipFile(out) as z:
        assert z.read(entry.filename) == b"unmodified"
        assert z.read("Payload/AgentX.app/AgentXStreamConsent.bin") == proof
        assert z.getinfo(entry.filename).external_attr >> 16 == 0o100755
    assert src.read_bytes() == before
    with pytest.raises(ValueError, match="Local pairing"):
        package_release.verify_ipa(out, widgets=False)
    with pytest.raises(ValueError, match="Unexpected"):
        prep._local_copy(out, tmp_path / "again.ipa", proof, Path(), Path(), widgets=False)


@pytest.mark.parametrize("member", ["../out", "Payload/../file", "Payload/AgentX.app/../../escape",
                                    "/Payload/AgentX.app/app", "Payload/AgentX.app/f:stream",
                                    "Payload/AgentX.app/AgentXStreamConsent.bin", "Payload/AgentX.app/link"])
def test_will_not_extract_an_unsafe_or_preconfigured_archive(tmp_path, member):
    path = tmp_path / "test.ipa"
    with zipfile.ZipFile(path, "w") as z:
        file = zipfile.ZipInfo(member)
        if member.endswith("/link"):
            file.external_attr = 0o120777 << 16
        z.writestr(file, b"fixture")
    with zipfile.ZipFile(path) as z, pytest.raises(ValueError):
        prep._check_source(z)
