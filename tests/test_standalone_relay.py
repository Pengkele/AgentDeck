"""Private relay integration, with an ephemeral TLS identity and only loopback traffic."""
import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
import secrets
import shutil
import socket
import ssl
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import aiohttp
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from agentx import relay, remote
from agentx.identity import Identity
from scripts.check_relay import run_check
from relay.standalone.export_clients import export, scope_for, validate
from relay.standalone.provision import provision


_NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not _NODE, reason="Optional standalone relay needs Node.js 24")
_BOOT = """
import { readFileSync } from 'node:fs'
import { makeServer } from './relay/standalone/server.mjs'
const pem = readFileSync(process.argv[1])
const server = makeServer({cert:pem, key:pem, accessHash:readFileSync(process.argv[2],'ascii')})
server.listen(0, '127.0.0.1', () => console.log(server.address().port))
process.stdin.on('end', () => server.close())
process.stdin.resume()
"""


@pytest.fixture
async def site(tmp_path):
    owner = Identity(tmp_path / 'relay', lambda _: None)
    pem = tmp_path / 'relay/identity.pem'
    token = secrets.token_urlsafe(32)
    digest = tmp_path / 'relay/digest'
    digest.write_text(hashlib.sha256(token.encode()).hexdigest(), encoding='ascii')
    name = owner.device_id + '.local'
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    cert = x509.load_pem_x509_certificate(pem.read_bytes())
    context.load_verify_locations(cadata=cert.public_bytes(serialization.Encoding.PEM).decode())
    proc = await asyncio.create_subprocess_exec(
        _NODE, '--no-warnings', '--input-type=module', '-e', _BOOT, str(pem), str(digest),
        cwd=Path(__file__).resolve().parents[1], stdout=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        line = await asyncio.wait_for(proc.stdout.readline(), 10)
        assert line, (await proc.stderr.read()).decode()
        port_number = int(line)
        assert 0 < port_number < 65536

        class Local(aiohttp.abc.AbstractResolver):
            async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
                assert host == name and port == 443
                return [dict(hostname=host, host='127.0.0.1', port=port_number, family=socket.AF_INET,
                             proto=socket.IPPROTO_TCP, flags=socket.AI_NUMERICHOST)]

            async def close(self):
                pass

        connector = aiohttp.TCPConnector(resolver=Local(), ssl=context)
        async with aiohttp.ClientSession(connector=connector, trust_env=False,
                                        timeout=aiohttp.ClientTimeout(total=6)) as client:
            yield client, 'https://' + name, token, port_number
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise
        assert proc.returncode == 0
        assert not (await proc.stdout.read() or await proc.stderr.read())


async def test_private_tls_authentication_and_input_limits(site):
    client, base, token, port = site
    auth = {'Authorization': 'Bearer ' + token}
    for headers in [{}, {'Authorization': 'Bearer ' + secrets.token_urlsafe(32)},
                    {'OAI-Sites-Authorization': 'Bearer ' + token}, {**auth, 'Cookie': 'value=1'},
                    [*auth.items(), *auth.items()]]:
        async with client.get(base + '/health', headers=headers) as r:
            assert r.status == 401
            assert r.headers['Cache-Control'] == 'no-store'
            assert await r.json() == {"error": 401}
    async with client.get(base + '/health', headers=auth) as r:
        assert r.status == 200 and await r.json() == {"service": "AgentX", "version": 1}
    with pytest.raises(aiohttp.ClientConnectorCertificateError):
        await client.get(f'https://127.0.0.1:{port}/health', headers=auth)
    for path, body, extra, expected in [
        ('/v1/poll?x=1', '{}', {}, 404), ('/unrelated', '{}', {}, 404),
        ('/v1/poll', '{}', {'Content-Encoding': 'gzip'}, 415),
        ('/v1/poll', '{}', {'Content-Type': 'text/plain'}, 415),
        ('/v1/poll', '{}', {}, 400), ('/v1/poll', 'x' * 1025, {}, 413),
        ('/v1/poll', json.dumps({'route': '0' * 64, 'host': 'f' * 64}), {}, 403)
    ]:
        async with client.post(base + path, data=body,
                               headers={**auth, 'Content-Type': 'application/json', **extra}) as r:
            assert r.status == expected and await r.json() == {"error": expected}


async def test_private_one_shot_ciphertext_queue(site):
    client, base, token, *_ = site

    async def post(path, data, expected):
        async with client.post(base + '/v1/' + path, json=data,
                               headers={'Authorization': 'Bearer ' + token}) as r:
            assert r.status == expected and r.headers['Cache-Control'] == 'no-store'
            return await r.json()

    codec = relay._Codec(str(uuid4()), secrets.token_bytes(32))
    proof = {'route': codec.route, 'host': codec.host}
    key = {'route': codec.route, 'id': str(uuid4())}
    request = {**key, 'box': codec.seal("request", key['id'], b'x' * (1024 * 1024))}
    assert await post('send', request, 200) == {'ok': True}
    await post('send', request, 409)
    assert await post('poll', proof, 200) == {'id': key['id'], 'box': request['box']}
    assert await post('poll', proof, 200) == {}
    assert await post('result', key, 200) == {}
    answer = codec.seal("response", key['id'], b'answer')
    assert await post('reply', {**key, **proof, 'box': answer}, 200) == {'ok': True}
    reply = await post('result', key, 200)
    assert codec.open("response", key['id'], reply['box']) == b'answer'
    await post('result', key, 410)


async def test_private_mobile_approval_and_handoff(site, tmp_path):
    client, base, token, *_ = site
    memory = {remote.SITE_CREDENTIAL: token.encode()}
    vault = SimpleNamespace(read=memory.get, write=memory.__setitem__, delete=lambda k: memory.pop(k, None))
    paths = set()
    out = tmp_path / "private-client"
    export("bridge.example.net", hashlib.sha256(token.encode()).hexdigest(), "65535.0.0", out)
    spec = importlib.util.spec_from_file_location("sample_private", out / "agentx/relay.py")
    profile = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(profile)
    assert profile._SITE_HOST == "bridge.example.net"
    # No HTTP client is supplied. A wrong secret must fail before any I/O.
    with pytest.raises(profile._SiteError):
        await profile._post(None, secrets.token_urlsafe(32), "poll", {})
    profile._SITE_HOST = base.removeprefix("https://")
    profile._proxy = lambda: None

    async def post(_client, access, endpoint, payload):
        assert access == token and endpoint in {'send', 'result', 'poll', 'reply'}
        assert 'token' not in payload and 'goal' not in payload
        paths.add(endpoint)
        return await profile._post(client, access, endpoint, payload)

    with patch.object(remote, 'vault', vault), patch.object(relay, '_post', post):
        await asyncio.wait_for(run_check(tmp_path, handoff=True), 100)
    assert paths == {'send', 'result', 'poll', 'reply'}


def test_private_exports_are_scoped_and_have_no_secret(tmp_path):
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    out = tmp_path / "export"
    export("bridge.example.net", digest, "65535.0.0", out)
    assert not any(token.encode() in p.read_bytes() for p in out.rglob("*") if p.is_file())
    swift = out / "ios/AgentX/Core"
    sender = (swift / "RemoteRelay.swift").read_text("utf8")
    assert digest in sender and "guard matchesRelay(access)" in sender
    assert "Authorization" in sender and "OAI-Sites-" not in sender
    assert "RemoteRelay.matchesRelay(value)" in (swift / "AgentStore.swift").read_text("utf8")
    scope = hashlib.sha256(("bridge.example.net/" + digest).encode()).hexdigest()[:24]
    for filename in (swift / "DeviceStorage.swift", swift / "AgentStore.swift",
                     out / "agentx/remote.py", out / "agentx/service.py"):
        assert scope in filename.read_text("utf8")
    assert "agentx-priv:1:" in (swift / "RoamingSetup.swift").read_text("utf8")
    assert "agentx-priv:1:" in (out / "agentx/remote.py").read_text("utf8")
    assert "await _fetch(client, URL(f" not in (out / "agentx/updates.py").read_text("utf8").split(
        "async def _latest(client)")[1].split("async def check")[0]
    with pytest.raises(FileExistsError):
        export("bridge.example.net", digest, "65535.0.0", out)
    with pytest.raises(ValueError):
        export("bridge.example.net", digest, "1.0.0", tmp_path / "old")


def test_private_rejects_ambiguous_origin_token_or_version():
    for host in ("127.0.0.1", "not a domain", ".com", "company.example/path", "user@company.example",
                 "x.net:80", "host.local", "ppng.io", "sub.chatgpt.site", "abc\n.org", "https://a.co"):
        with pytest.raises(ValueError):
            validate(host, "a" * 64, "3.0.1")
    with pytest.raises(ValueError):
        validate("bridge.example.net", secrets.token_urlsafe(32), "3.0.1")
    with pytest.raises(ValueError):
        validate("bridge.example.net", "a" * 64, "2.3.4;1")


def test_provision_only_writes_a_dedicated_secret_to_the_mock_vault(tmp_path):
    host = "bridge.example.net"
    memory = {"Existing/credential": b"untouched"}
    target = tmp_path / "access.sha256"
    vault = SimpleNamespace(read=memory.get, write=memory.__setitem__)
    provision(vault, host, target)
    exported = target.read_text("ascii").strip()
    key = memory['AgentX/Private/' + scope_for(host, exported)]
    assert len(key) == 43 and hashlib.sha256(key).hexdigest() == exported
    assert key not in target.read_bytes() and memory['Existing/credential'] == b"untouched"
    with pytest.raises(FileExistsError):
        provision(vault, host, target)
    assert len(memory) == 2
    with pytest.raises(ValueError):
        provision(vault, "https://untrusted", tmp_path / "blocked")
    assert not (tmp_path / "blocked").exists()
