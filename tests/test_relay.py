"""Use a simulated mailbox and an isolated real TLS loopback listener."""

import asyncio
import base64
import hashlib
import json
import sqlite3
import time
from uuid import uuid4

from aiohttp import web
from cryptography.exceptions import InvalidTag
import pytest

from agentx import relay
from agentx.identity import Identity

TOKEN = "a" * 43
ACCESS = "b" * 43
DEVICE = "550e8400-e29b-41d4-a716-446655440000"
IDENT = "12345678-abcd-4321-8765-123456789abc"


def make_host(path, *, token=TOKEN, device=DEVICE, port=12345, pin="00" * 32):
    return relay.Relay(path, device, relay.seed(token), ACCESS, port, pin)


def envelope(host, ident=IDENT, **changes):
    payload = {"method": "GET", "path": "/v1/state", "token": TOKEN, "body": "",
               "expires": int(time.time()) + 45, **changes}
    sealed = host._codec.seal("request", ident, json.dumps(payload).encode())
    return {"id": ident, "box": sealed}


def answer(host, payload):
    obj = json.loads(host._codec.open("response", payload["id"], payload["box"]))
    return obj["status"], base64.b64decode(obj["body"], validate=True)


def test_cryptokit_interoperability(monkeypatch):
    digest = relay.seed(TOKEN)
    assert digest.hex() == "a55eec79f337e95e1e2a19e295a82620126260afadb6d6baa7403727c175979e"
    codec = relay._Codec(DEVICE, digest)
    assert codec.host == "c1879da258753a013b091f50ee3d24ad5cf1f8ffd35a3ea986713cbbb0154cc9"
    assert codec.route == "7255a4201c3058f09bd91e45b080365eebeb7c308b922f3e6f43f64cd4823654"
    monkeypatch.setattr(relay.secrets, "token_bytes", lambda n: bytes(range(n)))
    for direction, reference in [
        ("request", "AAECAwQFBgcICQoLjcwfgYh81E+17MWOTp6wjMvjrq6o"),
        ("response", "AAECAwQFBgcICQoL/TB7b0BnQWhqDvvYk9ub9GHaskgC"),
    ]:
        assert codec.seal(direction, IDENT, b"hello") == reference
        assert codec.open(direction, IDENT, reference) == b"hello"
        with pytest.raises(InvalidTag):
            codec.open(direction, str(uuid4()), reference)
    with pytest.raises(InvalidTag):
        codec.open("request", IDENT, reference)


def test_site_access_must_differ_from_owner_token(tmp_path):
    with pytest.raises(ValueError):
        make_host(tmp_path, token=ACCESS)


@pytest.mark.parametrize(("env", "system", "bypass_system", "selected"), [
    ({"https": "https://env.invalid", "all": "http://all.invalid"},
     "http://system.invalid", False, "https://env.invalid"),
    ({"all": "http://all.invalid"}, "http://system.invalid", False, "http://all.invalid"),
    ({"no": "internal.invalid"}, "http://system.invalid", False, "http://system.invalid"),
    ({"no": "internal.invalid"}, "http://system.invalid", True, None),
    ({"http": "http://http-only.invalid"}, None, False, None),
    ({"https": "http://env.invalid", "no": ".chatgpt.site"}, "http://system.invalid", False, None),
    ({"no": relay._SITE_HOST + ":443"}, "http://system.invalid", False, None),
    ({"all": "https://all.invalid", "no": "*"}, "http://system.invalid", False, None),
])
def test_proxy_obeys_explicit_config_and_registry_exclusions(monkeypatch, env, system,
                                                            bypass_system, selected):
    monkeypatch.setattr(relay, "getproxies", lambda: env)
    monkeypatch.setattr(relay, "proxy_bypass",
                        lambda host: relay.urllib.request.proxy_bypass_environment(host, env))
    monkeypatch.setattr(relay.urllib.request, "getproxies_registry",
                        lambda: {"https": system}, raising=False)
    monkeypatch.setattr(relay.urllib.request, "proxy_bypass_registry",
                        lambda _: bypass_system, raising=False)
    assert relay._proxy() == selected


@pytest.mark.parametrize("proxy", [
    "socks5://unsupported.invalid:1080", "broken", "http://proxy.invalid:90000",
    "http://proxy.invalid:invalid", "file:///settings",
])
def test_bad_proxy_stops_before_network_without_direct_fallback(monkeypatch, proxy):
    monkeypatch.setattr(relay, "proxy_bypass", lambda _: False)
    monkeypatch.setattr(relay, "getproxies", lambda: {"https": proxy})
    with pytest.raises(relay._ProxyError):
        relay._proxy()


async def test_access_random_probe_and_fixed_private_site(monkeypatch):
    sent = []

    class Stream:
        async def iter_chunked(self, _):
            yield b"{}"

    class Response:
        status, content_type, content = 200, "application/json", Stream()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

    def post(self, url, **kwargs):
        assert url == f"https://{relay._SITE_HOST}/v1/poll"
        assert not self.trust_env and not kwargs["allow_redirects"]
        assert kwargs["headers"] == {"OAI-Sites-Authorization": "Bearer " + ACCESS}
        assert kwargs["proxy"] == "http://proxy.invalid"
        sent.append(kwargs["json"])
        return Response()

    monkeypatch.setattr(relay, "getproxies", lambda: {"https": "http://proxy.invalid"})
    monkeypatch.setattr(relay, "proxy_bypass", lambda _: False)
    monkeypatch.setattr(relay.aiohttp.ClientSession, "post", post)
    with pytest.raises(ValueError):
        await relay.check_access(ACCESS + "\n")
    assert not sent
    await relay.check_access(ACCESS)
    await relay.check_access(ACCESS)
    assert sent[0] != sent[1]
    for msg in sent:
        assert hashlib.sha256(bytes.fromhex(msg["host"])).hexdigest() == msg["route"]
        assert set(msg) == {"host", "route"}
    for status, expected in [(302, "拒绝"), (403, "授权"), (407, "代理"), (429, "限流"), (503, "不可用")]:
        Response.status = status
        with pytest.raises(ValueError, match=expected) as failure:
            await relay.check_access(ACCESS)
        assert ACCESS not in str(failure.value)


async def test_expired_tampered_wrong_token_or_non_api_requests_do_not_dispatch(tmp_path, monkeypatch):
    host = make_host(tmp_path)

    async def fail(*_):
        pytest.fail("Invalid request reached transport")

    monkeypatch.setattr(host, "_forward", fail)
    monkeypatch.setattr(relay, "_post", fail)
    now = int(time.time())
    for changes in [
        {"expires": now - 1, "token": "d" * 43}, {"expires": now - 1, "path": "/v1/remote"},
        {"expires": now + 200}, {"expires": float(now + 10)},
        {"token": "d" * 43}, {"token": None}, {"body": "%%%"},
        {"method": "POST", "path": "/v1/pair"}, {"method": "POST", "path": "/v1/remote"},
        {"path": "/v1/remote"}, {"path": "https://example.invalid"},
        {"path": "/v1/state?redirect=1"}, {"path": "/v1/state\n"}, {"path": "//evil"},
        {"method": "DELETE", "path": "/v1/update"},
        {"method": "PUT", "path": "/v1/projects/../config"},
    ]:
        await host._handle(None, envelope(host, **changes))
    original = envelope(host)
    for item in [None, {"id": []}, {**original, "id": str(uuid4())},
                 {**original, "box": "bad"}, {**original, "box": original["box"][:-4] + "AAAA"}]:
        await host._handle(None, item)
    assert not (tmp_path / "relay.sqlite3").exists()


@pytest.mark.parametrize("age", [1, 172800])
async def test_authenticated_expiry_gets_only_one_encrypted_diagnostic(tmp_path, monkeypatch, age):
    host = make_host(tmp_path)
    replies = []
    item = envelope(host, method="DELETE", path="/v1/pair", expires=int(time.time()) - age)

    async def never(*_):
        pytest.fail("Expired message was executed")

    async def post(client, access, endpoint, payload):
        assert endpoint == "reply" and set(payload) == {"host", "route", "id", "box"}
        assert "request_expired" not in str(payload) and TOKEN not in str(payload)
        replies.append(answer(host, payload))

    monkeypatch.setattr(relay.Relay, "_forward", never)
    monkeypatch.setattr(relay, "_post", post)
    await host._handle(None, item)
    await make_host(tmp_path)._handle(None, item)
    assert len(replies) == 1 and replies[0][0] == 408
    assert json.loads(replies[0][1]) == {"code": "request_expired", "error": host.last_error}
    assert "时间" in host.last_error and not host._stop.is_set()


async def test_deadline_checked_again_after_replay_reservation(tmp_path, monkeypatch):
    host = make_host(tmp_path)
    clock = [200]
    replies = []

    def reserve(*_):
        clock[0] = 250
        return True

    async def post(client, access, endpoint, payload):
        replies.append(answer(host, payload))

    async def never(*_):
        pytest.fail("Late dispatch")

    monkeypatch.setattr(relay, "_post", post)
    monkeypatch.setattr(host, "_forward", never)
    monkeypatch.setattr(relay, "_reserve", reserve)
    monkeypatch.setattr(relay.time, "time", lambda: clock[0])
    await host._handle(None, envelope(host, expires=245))
    assert replies[0][0] == 408


@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/v1/state"), ("GET", "/v1/update"), ("POST", "/v1/update"),
    ("POST", "/v1/refresh"), ("DELETE", "/v1/pair"),
    ("POST", "/v1/projects/" + "2" * 24 + "/tasks"),
    ("POST", f"/v1/tasks/{IDENT}/decision"),
    ("GET", f"/v1/tasks/{IDENT}/team"),
    ("PUT", "/v1/projects/" + "a" * 24 + "/config"),
])
def test_allowed_endpoints(tmp_path, method, path):
    host = make_host(tmp_path)
    request = envelope(host, method=method, path=path)
    assert host._request(request)[3:5] == (method, path)


async def test_replay_reservation_commits_before_dispatch_even_after_restart(tmp_path, monkeypatch):
    host = make_host(tmp_path)
    item = envelope(host, method="POST", path="/v1/refresh")
    calls = []

    async def dispatch(*_):
        db = sqlite3.connect(tmp_path / "relay.sqlite3")
        try:
            assert db.execute("SELECT id FROM consumed").fetchall() == [(IDENT,)]
        finally:
            db.close()
        calls.append("once")
        raise OSError("simulated lost response")

    async def reply(client, access, endpoint, payload):
        assert endpoint == "reply" and answer(host, payload)[0] == 502
        assert TOKEN not in json.dumps(payload) and ACCESS not in json.dumps(payload)

    monkeypatch.setattr(relay.Relay, "_forward", dispatch)
    monkeypatch.setattr(relay, "_post", reply)
    await asyncio.gather(host._handle(None, item), host._handle(None, item))
    await make_host(tmp_path)._handle(None, item)
    assert calls == ["once"]
    data = (tmp_path / "relay.sqlite3").read_bytes()
    assert TOKEN.encode() not in data and ACCESS.encode() not in data


async def test_pinned_loopback_ignores_proxy_and_delivers_revocation_reply(tmp_path, monkeypatch):
    identity = Identity(tmp_path, lambda _: None)
    calls, replies, queue = [], [], []
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")

    async def local(request):
        assert request.headers["Authorization"] == "Bearer " + TOKEN
        assert "OAI-Sites-Authorization" not in request.headers
        calls.append((request.method, request.path, await request.read()))
        if request.method == "DELETE":
            host.stop()  # Revocation calls stop() from inside the active request.
        return web.json_response({"ok": True})

    async def mailbox(client, access, endpoint, payload):
        assert access == ACCESS
        if endpoint == "poll":
            assert set(payload) == {"route", "host"}
            return queue.pop(0)
        assert endpoint == "reply" and set(payload) == {"route", "host", "id", "box"}
        replies.append(answer(host, payload))
        return {"ok": True}

    monkeypatch.setattr(relay, "_post", mailbox)
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", local)
    server = web.AppRunner(app, access_log=None)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0, ssl_context=identity.tls).start()
        port = server.addresses[0][1]
        wrong = make_host(tmp_path, port=port)
        with pytest.raises(relay.aiohttp.ServerFingerprintMismatch):
            await wrong._forward(TOKEN, "GET", "/v1/state", b"")
        assert not calls
        host = make_host(tmp_path, port=port, pin=identity.fingerprint)
        queue.extend([
            {"id": IDENT, "box": "invalid"},
            envelope(host, method="POST", path="/v1/refresh", body="e30="),
            envelope(host, ident=str(uuid4()), method="DELETE", path="/v1/pair"),
        ])
        await asyncio.wait_for(host.run(), timeout=5)
        assert calls == [("POST", "/v1/refresh", b"{}"), ("DELETE", "/v1/pair", b"")]
        assert len(replies) == 2 and all(s == 200 and json.loads(b)["ok"] for s, b in replies)
        assert host.status == "offline" and not queue
    finally:
        await server.cleanup()


async def test_lost_put_response_never_retries(tmp_path):
    identity = Identity(tmp_path, lambda _: None)
    attempts = []

    async def local(request):
        attempts.append(await request.read())
        request.transport.abort()
        return web.json_response({"ok": True})

    app = web.Application()
    path = "/v1/projects/" + "a" * 24 + "/config"
    app.router.add_put(path, local)
    server = web.AppRunner(app, access_log=None)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0, ssl_context=identity.tls).start()
        host = make_host(tmp_path, port=server.addresses[0][1], pin=identity.fingerprint)
        with pytest.raises((relay.aiohttp.ClientError, ValueError, OSError)):
            await host._forward(TOKEN, "PUT", path, b"{}")
        assert attempts == [b"{}"]
    finally:
        await server.cleanup()


async def test_reconnect_and_stop_interrupts_idle_poll(tmp_path, monkeypatch):
    entered = asyncio.Event()
    host = make_host(tmp_path)
    attempts = []

    async def poll(*args):
        attempts.append(host.status)
        if len(attempts) == 1:
            raise OSError
        if len(attempts) == 2:
            return {"id": IDENT, "box": "invalid"}
        entered.set()
        await asyncio.sleep(120)

    monkeypatch.setattr(relay, "_post", poll)
    task = asyncio.create_task(host.run())
    await asyncio.wait_for(entered.wait(), timeout=4)
    assert attempts == ["connecting", "offline", "online"]
    assert host.last_error == ""
    host.stop()
    await asyncio.wait_for(task, timeout=1)
    assert host.status == "offline"


async def test_backoff_and_diagnostics_redact_exception_data(tmp_path, monkeypatch):
    host = make_host(tmp_path)
    delays, messages = [], []
    errors = [TimeoutError(ACCESS), relay.ssl.SSLError(TOKEN), sqlite3.Error(ACCESS),
              relay._SiteError(401), relay._ProxyError(TOKEN), OSError(ACCESS)]

    async def poll(*_):
        if errors:
            raise errors.pop(0)
        return {}

    async def wait(coro, timeout):
        coro.close()
        delays.append(timeout)
        messages.append(host.last_error)
        if len(delays) == 7:
            host.stop()
        raise TimeoutError

    monkeypatch.setattr(relay, "_post", poll)
    monkeypatch.setattr(relay.asyncio, "wait_for", wait)
    await host.run()
    assert delays == [1, 2, 4, 8, 8, 8, 3]
    assert all(ACCESS not in text and TOKEN not in text for text in messages)
    assert all(tag in text for tag, text in zip(["超时", "证书", "记录", "授权", "代理", "连接"], messages))
    assert messages[-1] == ""
