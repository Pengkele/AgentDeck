"""Only synthetic phone messages, a simulated piping service and temporary loopback TLS."""

import asyncio
import base64
from contextlib import asynccontextmanager
import json
import socket
import time
from types import SimpleNamespace
from uuid import uuid4

import aiohttp
from aiohttp import web
import pytest

from agentx import relay, stream
from agentx.identity import Identity


TOKEN = "a" * 43
DEVICE = "550e8400-e29b-41d4-a716-446655440000"
IDENT = "12345678-abcd-4321-8765-123456789abc"
PROXY = "http://proxy.invalid"
BINARY = "application/octet-stream"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    def proxy(host):
        assert host == "ppng.io"
        return PROXY

    def no_network(*args, **kwargs):
        pytest.fail("Unexpected external request")

    monkeypatch.setattr(relay, "_proxy", proxy)
    monkeypatch.setattr(aiohttp.ClientSession, "get", no_network)
    monkeypatch.setattr(aiohttp.ClientSession, "post", no_network)
    # Stable single-slot scheduling regardless of the time the test starts.
    monkeypatch.setattr(stream, "time", SimpleNamespace(time=lambda: 1700000000, monotonic=time.monotonic))


def host(directory):
    return stream.Stream(directory, DEVICE, stream.seed(TOKEN, DEVICE), 12345, "00" * 32)


def envelope(worker, ident=IDENT, **changes):
    payload = {"method": "GET", "path": "/v1/state", "token": TOKEN, "body": "",
               "expires": int(time.time()) + 45, **changes}
    return {"id": ident, "box": worker._codec.seal("request", ident, json.dumps(payload).encode())}


def answer(worker, ident, box):
    result = json.loads(worker._codec.open("response", ident, box))
    return result["status"], json.loads(base64.b64decode(result["body"], validate=True))


class Response:
    def __init__(self, body, *, content_type=BINARY, status=200, headers=None):
        self.content_type, self.status, self.headers = content_type, status, headers or {}
        self.content, self.body = self, body

    async def iter_chunked(self, size):
        for offset in range(0, len(self.body), size):
            yield self.body[offset:offset + size]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass


def test_swift_vectors(monkeypatch):
    digest = stream.seed(TOKEN, DEVICE.upper())
    assert digest.hex() == "4e5dffb40702c11ae5dc1201bf9e876e81784056a83af1d7cf97801330e97955"
    assert stream._address(digest, "inbox/2833333") == (
        "https://ppng.io/d2026a7789235d88b55349bf44f322bbc65b1e30f235594834a647fc9f9d82f8")
    assert stream._address(digest, f"reply/{IDENT}") == (
        "https://ppng.io/d1649839b03a5864a373e0c74a87322e215882bf7ba538d7dd9ca0f5cf18cca4")
    codec = relay._Codec(DEVICE, digest)
    assert codec.route == "6a25ef36cb4d7fda4defb64280f7ad749c1945eceb319ad38c2f97e6abefbb4d"
    monkeypatch.setattr(relay.secrets, "token_bytes", lambda size: bytes(range(size)))
    assert codec.seal("request", IDENT, b"hello") == "AAECAwQFBgcICQoLjdcLCUe1awdahboouUBp9CAa/vry"
    assert codec.seal("response", IDENT, b"hello") == "AAECAwQFBgcICQoLAoe1PPkZas1I6tKtsCp/rlncMPt5"


def test_pairing_derived_key(tmp_path):
    codes = []
    owner = Identity(tmp_path, codes.append)
    owner.display([])
    token = owner.pair(json.loads(codes[0])["code"])
    key = owner.relay_key(owner.device_id.lower().encode("ascii"), b"stream/v1")
    assert key == stream.seed(token, owner.device_id)
    assert key != relay.seed(token) and key != stream.seed(token, DEVICE)


def test_inbox_rollover():
    assert stream._slots(1139.99) == (1,)
    assert stream._slots(1140) == (1, 2)
    assert stream._slots(1199.99) == (1, 2)
    assert stream._slots(1200) == (2, 1)
    assert stream._slots(1259.99) == (2, 1)
    assert stream._slots(1260) == (2,)


async def test_invalid_messages_never_reach_loopback_or_post(tmp_path, monkeypatch):
    worker = host(tmp_path)

    async def never(*args):
        pytest.fail("Unauthenticated request was acted on")

    monkeypatch.setattr(worker, "_forward", never)
    monkeypatch.setattr(stream, "_reply", never)
    item = envelope(worker)
    for bad in [
        {"id": IDENT, "box": "broken"}, {**item, "id": str(uuid4())}, {**item, "extra": True},
        envelope(worker, token="z" * 43), envelope(worker, path="/v1/remote"),
        envelope(worker, path="/v1/remote/stream", method="PUT"),
        envelope(worker, method="POST", path="/v1/pair"),
        envelope(worker, expires=int(time.time()) + 200), envelope(worker, body="!"),
        envelope(worker, path="https://outside.invalid"), envelope(worker, path="/v1/state?extra"),
    ]:
        await worker._deliver(None, bad, asyncio.Semaphore(0))
    assert not worker._db.exists()


async def test_expiry_encrypted_once_and_same_replay_ledger_as_sites(tmp_path, monkeypatch):
    worker = host(tmp_path)
    site = relay.Relay(tmp_path, DEVICE, relay.seed(TOKEN), "b" * 43, 12345, "00" * 32)
    replies, calls = [], []

    async def forward(*args):
        calls.append(args)
        raise OSError(TOKEN)

    async def reply(client, key, ident, box):
        assert key == worker._seed and TOKEN not in box and "expired" not in box
        replies.append(answer(worker, ident, box))

    monkeypatch.setattr(relay._Endpoint, "_forward", forward)
    monkeypatch.setattr(stream, "_reply", reply)
    expired = envelope(worker, expires=int(time.time()) - 1)
    for receiver in (worker, host(tmp_path)):
        await receiver._deliver(None, expired, asyncio.Semaphore(0))
    assert not calls and len(replies) == 1
    assert replies[0][0] == 408 and replies[0][1]["code"] == "request_expired"
    ident = str(uuid4())
    write = dict(method="POST", path="/v1/refresh")
    await worker._deliver(None, envelope(worker, ident, **write), asyncio.Semaphore(0))
    assert replies[1][0] == 502 and TOKEN not in str(replies[1])
    assert await site._process(envelope(site, ident, **write)) is None
    assert len(calls) == 1


@pytest.mark.parametrize("response", [
    Response(b"{}", status=302), Response(b"{}", content_type="text/html"),
    Response(b'{"id":"a","box":"b"}', headers={"Content-Encoding": "gzip"}),
    Response(b"\xff"), Response(b"{}"), Response(b'{"id":"a","box":"b","extra":0}'),
    Response(b" " * 1200 + b'{"id":"a","box":"b"}'),
])
async def test_reject_untrusted_transfer(tmp_path, monkeypatch, response):
    monkeypatch.setattr(relay, "_MAX_REQUEST", 128)
    monkeypatch.setattr(aiohttp.ClientSession, "get", lambda *args, **kwargs: response)
    async with relay._client() as client:
        with pytest.raises(ValueError):
            await stream._receive(client, host(tmp_path)._seed, 1)


@pytest.mark.parametrize("response", [
    Response(b"", content_type="text/plain"), Response(b"\xff"),
    Response(b"a" * 16385), Response(b"ok", status=302),
    Response(b"ok", headers={"Content-Encoding": "gzip"}),
])
async def test_bad_receipt_does_not_mark_online_or_retry(tmp_path, monkeypatch, response):
    worker = host(tmp_path)
    item = envelope(worker, method="POST", path="/v1/refresh")
    calls = []

    async def forward(*args):
        calls.append(args)
        return 200, b"{}"

    monkeypatch.setattr(worker, "_forward", forward)
    monkeypatch.setattr(aiohttp.ClientSession, "post", lambda *args, **kwargs: response)
    async with relay._client() as client:
        for _ in range(2):
            await worker._deliver(client, item, asyncio.Semaphore(0))
    assert len(calls) == 1 and worker.status == "offline" and worker.last_error


async def test_online_requires_authenticated_exchange(tmp_path, monkeypatch):
    worker = host(tmp_path)

    async def forward(*args):
        return 200, b"{}"

    monkeypatch.setattr(worker, "_forward", forward)
    monkeypatch.setattr(aiohttp.ClientSession, "post",
                        lambda *args, **kwargs: Response(b"done", content_type="text/plain"))
    async with relay._client() as client:
        await worker._deliver(client, envelope(worker, expires=0), asyncio.Semaphore(0))
        assert worker.status == "waiting"
        await worker._deliver(client, envelope(worker, str(uuid4())), asyncio.Semaphore(0))
        assert worker.status == "online" and not worker.last_error


@pytest.mark.parametrize(("old_failure", "new_failure"), [
    (True, False), (False, True), (True, True), (False, False),
])
async def test_older_receipt_never_replaces_newer_observation(
        tmp_path, monkeypatch, old_failure, new_failure):
    worker = host(tmp_path)
    pending, release = asyncio.Event(), asyncio.Event()
    now = [10]
    newer = str(uuid4())
    completed = []

    async def forward(*args):
        return 200, b"{}"

    async def reply(client, key, ident, box):
        assert answer(worker, ident, box) == (200, {})
        if ident == IDENT:
            pending.set()
            await release.wait()
        completed.append(ident)
        if ident == IDENT and old_failure:
            raise TimeoutError(TOKEN)
        if ident == newer and new_failure:
            raise relay._SiteError(429)

    monkeypatch.setattr(stream.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(worker, "_forward", forward)
    monkeypatch.setattr(stream, "_reply", reply)
    capacity = asyncio.Semaphore(0)
    old = asyncio.create_task(worker._deliver(None, envelope(worker), capacity))
    try:
        await asyncio.wait_for(pending.wait(), 2)
        await asyncio.wait_for(worker._deliver(None, envelope(worker, newer), capacity), 2)
        expected = ("offline", "中继暂时限流", 0) if new_failure else ("online", "", 10)
        assert (worker.status, worker.last_error, worker._verified) == expected
        now[0] += 15
    finally:
        release.set()
        await asyncio.wait_for(old, 2)
    assert completed == [newer, IDENT]
    assert (worker.status, worker.last_error, worker._verified) == expected


@pytest.mark.parametrize("clock", ["expired", "future", "forged"])
async def test_clock_diagnostic_and_untrusted_input_during_post(tmp_path, monkeypatch, clock):
    worker = host(tmp_path)
    pending, release = asyncio.Event(), asyncio.Event()

    async def forward(*args):
        return 200, b"{}"

    async def reply(client, key, ident, box):
        if ident == IDENT:
            pending.set()
            await release.wait()
        else:
            assert clock == "expired" and answer(worker, ident, box)[0] == 408

    monkeypatch.setattr(worker, "_forward", forward)
    monkeypatch.setattr(stream, "_reply", reply)
    old = asyncio.create_task(worker._deliver(None, envelope(worker), asyncio.Semaphore(0)))
    try:
        await asyncio.wait_for(pending.wait(), 2)
        item = envelope(worker, str(uuid4()), expires=0 if clock == "expired" else int(time.time()) + 300)
        if clock == "forged":
            item["box"] = "bad"
        await worker._deliver(None, item, asyncio.Semaphore(0))
    finally:
        release.set()
        await asyncio.wait_for(old, 2)
    if clock == "forged":
        assert worker.status == "online" and not worker.last_error
    else:
        assert worker.status == "waiting" and "时间" in worker.last_error


async def test_listener_failure_supersedes_local_dispatch_then_recovers(tmp_path, monkeypatch):
    worker = host(tmp_path)
    local_started, failed = asyncio.Event(), asyncio.Event()
    old_done, new_done = asyncio.Event(), asyncio.Event()
    newer = str(uuid4())
    attempts = []
    sleep = asyncio.sleep

    async def pause(delay):
        if delay < 1:
            return await sleep(0)
        assert delay == 1
        failed.set()
        await old_done.wait()

    async def receive(*args):
        attempts.append(worker.status)
        if len(attempts) == 1:
            return envelope(worker)
        if len(attempts) == 2:
            await local_started.wait()
            raise relay._SiteError(429)
        if len(attempts) == 3:
            assert worker.status == "offline" and "限流" in worker.last_error
            return envelope(worker, newer)
        await new_done.wait()
        assert worker.status == "online" and not worker.last_error
        worker.stop()
        return {}

    async def forward(*args):
        if not local_started.is_set():
            local_started.set()
            await failed.wait()
            # _Endpoint writes its own local error here, after the GET failed.
            raise OSError(TOKEN)
        assert worker.status == "offline" and "限流" in worker.last_error
        return 200, b"{}"

    async def reply(client, key, ident, box):
        assert worker.status == "offline" and "限流" in worker.last_error
        if ident == IDENT:
            assert answer(worker, ident, box)[0] == 502
            old_done.set()
        else:
            assert ident == newer and answer(worker, ident, box)[0] == 200
            new_done.set()

    monkeypatch.setattr(stream.asyncio, "sleep", pause)
    monkeypatch.setattr(stream, "_receive", receive)
    monkeypatch.setattr(worker, "_forward", forward)
    monkeypatch.setattr(stream, "_reply", reply)
    await asyncio.wait_for(worker.run(), 3)
    assert len(attempts) == 4 and worker.status == "offline" and not worker.last_error


async def test_older_slot_failure_cannot_hide_newer_authenticated_reply(tmp_path, monkeypatch):
    worker = host(tmp_path)
    listening, completed = asyncio.Event(), asyncio.Event()
    delivered = False
    sleep = asyncio.sleep

    async def pause(delay):
        if delay < 1:
            return await sleep(0)
        assert delay == 1 and completed.is_set()
        assert worker.status == "online" and not worker.last_error
        worker.stop()

    async def receive(client, key, slot):
        nonlocal delivered
        if slot == 1:
            listening.set()
            await completed.wait()
            raise TimeoutError(TOKEN)
        assert slot == 2
        await listening.wait()
        if not delivered:
            delivered = True
            return envelope(worker)
        await asyncio.Future()

    async def forward(*args):
        return 200, b"{}"

    async def reply(*args):
        completed.set()

    monkeypatch.setattr(stream.time, "time", lambda: 1200)
    monkeypatch.setattr(stream.asyncio, "sleep", pause)
    monkeypatch.setattr(stream, "_receive", receive)
    monkeypatch.setattr(worker, "_forward", forward)
    monkeypatch.setattr(stream, "_reply", reply)
    await asyncio.wait_for(worker.run(), 3)
    assert completed.is_set() and not worker.last_error


async def test_pinned_loopback_overlapping_receipts_and_revocation(tmp_path, monkeypatch):
    identity = Identity(tmp_path, lambda _: None)
    queue, release = asyncio.Queue(), asyncio.Event()
    calls, replies = [], {}
    revoke_id = str(uuid4())

    async def local(request):
        assert request.headers["Authorization"] == "Bearer " + TOKEN
        assert "OAI-Sites-Authorization" not in request.headers
        calls.append((request.method, request.path, await request.read()))
        if request.method == "DELETE":
            worker.stop()
        return web.json_response({"ok": True})

    def check(client, kwargs):
        assert not client.trust_env and not client.auto_decompress
        assert isinstance(client.cookie_jar, aiohttp.DummyCookieJar)
        assert dict(client.headers) == {"Accept-Encoding": "identity"}
        assert kwargs["proxy"] == PROXY and not kwargs["allow_redirects"]
        assert TOKEN not in str(kwargs) and "Authorization" not in str(kwargs)

    @asynccontextmanager
    async def get(client, url, **kwargs):
        check(client, kwargs)
        assert url == stream._address(worker._seed, "inbox/2833333")
        assert kwargs["headers"] == {"Accept": BINARY, "Cache-Control": "no-store"}
        assert 60 <= kwargs["timeout"].total <= 120
        yield Response(json.dumps(await queue.get()).encode())

    @asynccontextmanager
    async def post(client, url, **kwargs):
        check(client, kwargs)
        assert kwargs["headers"] == {"Content-Type": BINARY, "Cache-Control": "no-store"}
        data = json.loads(kwargs["data"])
        assert set(data) == {"box"} and b'"ok"' not in kwargs["data"]
        ident = next(i for i in (IDENT, revoke_id) if url == stream._address(worker._seed, f"reply/{i}"))
        replies[ident] = answer(worker, ident, data["box"])
        if ident == IDENT:
            assert worker.status == "waiting"
            queue.put_nowait(envelope(worker, revoke_id, method="DELETE", path="/v1/pair"))
            await release.wait()  # No receiver yet. The next message must still arrive.
        else:
            release.set()
        yield Response(b"transfer complete", content_type="text/plain")

    monkeypatch.setattr(aiohttp.ClientSession, "get", get)
    monkeypatch.setattr(aiohttp.ClientSession, "post", post)
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", local)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0, ssl_context=identity.tls).start()
        port = runner.addresses[0][1]
        worker = stream.Stream(tmp_path, DEVICE, stream.seed(TOKEN, DEVICE), port, identity.fingerprint)
        queue.put_nowait(envelope(worker, method="POST", path="/v1/refresh", body="e30="))
        await asyncio.wait_for(worker.run(), 5)
        assert worker.status == "offline"
        assert await worker._process(envelope(worker, str(uuid4()))) is None
        assert calls == [("POST", "/v1/refresh", b"{}"), ("DELETE", "/v1/pair", b"")]
        assert replies == {IDENT: (200, {"ok": True}), revoke_id: (200, {"ok": True})}
    finally:
        await runner.cleanup()


async def test_bounded_replies_and_stop_drain(tmp_path, monkeypatch):
    worker = host(tmp_path)
    received, replies = [], []
    full, release = asyncio.Event(), asyncio.Event()

    async def receive(*args):
        received.append(True)
        return envelope(worker, str(uuid4()))

    async def forward(*args):
        return 200, b"{}"

    async def reply(*args):
        replies.append(True)
        if len(replies) == stream._CAPACITY:
            full.set()
        await release.wait()

    monkeypatch.setattr(worker, "_forward", forward)
    monkeypatch.setattr(stream, "_receive", receive)
    monkeypatch.setattr(stream, "_reply", reply)
    task = asyncio.create_task(worker.run())
    await asyncio.wait_for(full.wait(), 3)
    assert len(received) == len(replies) == stream._CAPACITY
    assert worker.status == "waiting"
    worker.stop()
    release.set()
    await asyncio.wait_for(task, 1)
    assert len(received) == stream._CAPACITY and worker.status == "offline"


async def test_both_slots_listen_once_and_stop_interrupts_get(tmp_path, monkeypatch):
    worker = host(tmp_path)
    listening, started = set(), asyncio.Event()
    monkeypatch.setattr(stream.time, "time", lambda: 1200)

    async def receive(client, key, slot):
        assert slot not in listening
        listening.add(slot)
        if len(listening) == 2:
            started.set()
        try:
            await asyncio.sleep(90)
        finally:
            listening.remove(slot)

    monkeypatch.setattr(stream, "_receive", receive)
    task = asyncio.create_task(worker.run())
    await asyncio.wait_for(started.wait(), 1)
    assert listening == {1, 2} and worker.status == "waiting"
    worker.stop()
    await asyncio.wait_for(task, 1)
    assert not listening


async def test_backoff_idle_timeout_and_diagnostics(tmp_path, monkeypatch):
    worker = host(tmp_path)
    delays = []
    now = [0]
    monkeypatch.setattr(stream.time, "monotonic", lambda: now[0])

    async def receive(*args):
        if len(delays) < 6:
            raise OSError(TOKEN)
        if not now[0]:
            now[0] += stream._WAIT
            raise TimeoutError
        assert worker.status == "waiting" and not worker.last_error
        worker.stop()
        return {}

    async def sleep(delay):
        assert worker.status == ("offline" if delays else "waiting")
        assert TOKEN not in worker.last_error
        delays.append(delay)

    monkeypatch.setattr(stream, "_receive", receive)
    monkeypatch.setattr(stream.asyncio, "sleep", sleep)
    await worker.run()
    assert delays == [1, 2, 4, 4, 4, 4]


def test_long_poll_enables_tcp_keepalive():
    with stream._socket((socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ())) as sock:
        assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)


def test_single_disconnect_reconnects_but_persistent_loss_is_reported(tmp_path, monkeypatch):
    worker = host(tmp_path)
    now = [20]
    monkeypatch.setattr(stream.time, "monotonic", lambda: now[0])
    worker._report(1, "online")
    worker._failure(3, aiohttp.ServerDisconnectedError())
    worker._failure(2, TimeoutError(TOKEN))  # stale receipt
    assert worker.status == "online" and not worker.last_error
    worker._report(4, "online")
    worker._failure(5, relay._SiteError(503))
    assert worker.status == "online" and not worker.last_error
    now[0] += 16
    worker._age()
    assert worker.status == "waiting"  # one failure and no subsequent evidence
    worker._failure(6, OSError(TOKEN))
    assert worker.status == "offline" and TOKEN not in worker.last_error
    worker._report(7, "online")
    worker._failure(8, relay._SiteError(403))
    assert worker.status == "offline" and "授权" in worker.last_error


async def test_failure_on_secondary_slot_does_not_take_primary_offline(tmp_path, monkeypatch):
    worker = host(tmp_path)
    worker._report(-1, "online")
    monkeypatch.setattr(stream.time, "time", lambda: 1200)

    async def receive(client, key, slot):
        if slot == 1:
            raise relay._SiteError(429)
        await asyncio.Future()

    async def pause(delay):
        assert delay == 1 and worker.status == "online" and not worker.last_error
        worker.stop()

    monkeypatch.setattr(stream, "_receive", receive)
    monkeypatch.setattr(stream.asyncio, "sleep", pause)
    await asyncio.wait_for(worker.run(), 2)


async def test_stalled_inbox_body_is_not_a_normal_idle_poll(tmp_path, monkeypatch):
    class Partial(Response):
        async def iter_chunked(self, size):
            yield b'{"id":'
            raise TimeoutError

    monkeypatch.setattr(aiohttp.ClientSession, "get", lambda *args, **kwargs: Partial(b""))
    async with relay._client() as client:
        with pytest.raises(aiohttp.ClientPayloadError):
            await stream._receive(client, host(tmp_path)._seed, 1)


async def test_reply_can_reconnect_without_reissuing_command(tmp_path, monkeypatch):
    worker = host(tmp_path)
    sends, commands = [], []

    async def forward(token, method, path, body):
        commands.append((method, path))
        return 200, b'{"ok":true}'

    def post(client, url, **kwargs):
        sends.append((url, kwargs["data"]))
        assert kwargs["proxy"] == PROXY and not kwargs["allow_redirects"]
        assert kwargs["timeout"].connect == 5
        if len(sends) == 1:
            raise aiohttp.ServerDisconnectedError()
        return Response(b"transfer complete", content_type="text/plain")

    monkeypatch.setattr(worker, "_forward", forward)
    monkeypatch.setattr(aiohttp.ClientSession, "post", post)
    item = envelope(worker, method="POST", path="/v1/refresh")
    async with relay._client() as client:
        for _ in range(2):
            await worker._deliver(client, item, asyncio.Semaphore(0))
    assert commands == [("POST", "/v1/refresh")]
    assert len(sends) == 2 and sends[0] == sends[1]
    assert worker.status == "online" and not worker.last_error


async def test_heartbeat_bypasses_slow_refresh_but_never_overtakes_revoke(tmp_path, monkeypatch):
    worker = host(tmp_path)
    active, release = asyncio.Event(), asyncio.Event()
    calls, receipts = [], []

    async def forward(token, method, path, body):
        calls.append((method, path))
        if path == "/v1/refresh":
            active.set()
            await release.wait()
            raise OSError(TOKEN)
        return 200, b"{}"

    async def reply(client, key, ident, box):
        receipts.append(answer(worker, ident, box)[0])

    async def request(method, path):
        item = envelope(worker, str(uuid4()), method=method, path=path)
        await worker._deliver(None, item, asyncio.Semaphore(0))

    monkeypatch.setattr(worker, "_forward", forward)
    monkeypatch.setattr(stream, "_reply", reply)
    refresh = asyncio.create_task(request("POST", "/v1/refresh"))
    try:
        await asyncio.wait_for(active.wait(), 2)
        await asyncio.wait_for(request("GET", "/v1/state"), 2)
        await asyncio.wait_for(request("GET", f"/v1/tasks/{IDENT}/team"), 2)
        assert receipts == [200, 200] and worker.status == "online"
        revoke = asyncio.create_task(request("DELETE", "/v1/pair"))
        await asyncio.sleep(0)
        late = asyncio.create_task(request("GET", "/v1/state"))
        await asyncio.sleep(0)
        assert not late.done() and not revoke.done()
    finally:
        release.set()
        await asyncio.wait_for(refresh, 2)
    await asyncio.wait_for(asyncio.gather(revoke, late), 2)
    assert calls == [("POST", "/v1/refresh"), ("GET", "/v1/state"),
                     ("GET", f"/v1/tasks/{IDENT}/team"), ("DELETE", "/v1/pair")]
    assert receipts == [200, 200, 502, 200] and not worker.last_error
