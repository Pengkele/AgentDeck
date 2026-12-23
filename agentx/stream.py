"""Opt-in secondary mailbox. Only opaque request and response boxes cross it."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import hashlib
import hmac
from itertools import count
import json
from pathlib import Path
import socket
import sqlite3
import ssl
import time
from uuid import UUID

import aiohttp
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import relay


_HOST = "ppng.io"
_BINARY = "application/octet-stream"
_WAIT = 60
_CAPACITY = 4
_ERRORS = (aiohttp.ClientError, OSError, ValueError, RecursionError, sqlite3.Error)


def _socket(address):
    # Detect a dead outbound socket even while the inbox is waiting for
    # headers. Older Windows builds may support only SO_KEEPALIVE.
    sock = socket.socket(*address[:3])
    with suppress(OSError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for name, value in (("TCP_KEEPIDLE", 10), ("TCP_KEEPINTVL", 3), ("TCP_KEEPCNT", 3)):
        if hasattr(socket, name):
            with suppress(OSError):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
    return sock


def _transient(exc):
    if isinstance(exc, (aiohttp.ClientSSLError, ssl.SSLError, aiohttp.ClientHttpProxyError,
                        aiohttp.ClientProxyConnectionError, aiohttp.ServerFingerprintMismatch)):
        return False
    if isinstance(exc, relay._SiteError):
        return exc.status in (408, 500, 502, 503, 504)
    return isinstance(exc, (OSError, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError))


def seed(token: str, device_id: str) -> bytes:
    salt = str(UUID(device_id)).encode("ascii")
    return HKDF(hashes.SHA256(), 32, salt, b"AgentX/relay/v2/stream/v1").derive(
        hashlib.sha256(token.encode()).digest())


def _address(key: bytes, label: str) -> str:
    name = hmac.digest(key, ("AgentX/stream/v1/" + label).encode("ascii"), "sha256")
    return f"https://{_HOST}/{name.hex()}"


def _slots(now: float) -> tuple[int, ...]:
    slot, offset = divmod(int(now), 600)
    if offset < 60:
        return slot, slot - 1
    if offset >= 540:
        return slot, slot + 1
    return (slot,)


def _check(response):
    if response.status != 200:
        raise relay._SiteError(response.status)
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise ValueError


async def _receive(client, key, slot):
    async with client.get(
        _address(key, f"inbox/{slot}"), proxy=await asyncio.to_thread(relay._proxy, _HOST),
        allow_redirects=False, headers={"Accept": _BINARY, "Cache-Control": "no-store"},
        timeout=aiohttp.ClientTimeout(total=_WAIT + 8, connect=7, sock_connect=7, sock_read=_WAIT),
    ) as response:
        _check(response)
        if response.content_type != _BINARY:
            raise ValueError
        # A partially uploaded envelope must not tie up the only receiver
        # on this path for another full long-poll interval.
        try:
            async with asyncio.timeout(10):
                data = await relay._read(response, relay._MAX_REQUEST + 1024)
        except TimeoutError:
            raise aiohttp.ClientPayloadError("Incomplete transfer") from None
        message = json.loads(data.decode("utf-8"))
        if not isinstance(message, dict) or message.keys() != {"id", "box"}:
            raise ValueError
        return message


async def _reply(client, key, ident, box):
    # Only retry the already sealed, per-request receipt. Never call the
    # local API again. Fit both attempts in the phone's 16-second GET.
    data = json.dumps({"box": box}, separators=(",", ":")).encode("ascii")
    async with asyncio.timeout(15):
        try:
            await _send(client, key, ident, data)
        except _ERRORS as exc:
            if not _transient(exc):
                raise
            await asyncio.sleep(0.25)
            await _send(client, key, ident, data)


async def _send(client, key, ident, data):
    async with client.post(
        _address(key, f"reply/{ident}"), proxy=await asyncio.to_thread(relay._proxy, _HOST),
        allow_redirects=False, headers={"Content-Type": _BINARY, "Cache-Control": "no-store"},
        data=data, timeout=aiohttp.ClientTimeout(total=15, connect=5, sock_connect=5),
    ) as response:
        _check(response)
        # The relay returns a short text transfer log. Never display or log it.
        if not (await relay._read(response, 16384)).decode("utf-8"):
            raise ValueError


class Stream(relay._Endpoint):
    def __init__(self, directory: Path, device_id: str, digest: bytes, port: int, fingerprint: str):
        super().__init__(directory, device_id, digest, port, fingerprint)
        self._commands = asyncio.Lock()
        self._snapshots = asyncio.Lock()
        self._revocations = 0
        self._device = device_id
        self._events = count()
        self._reported = -1
        self._verified = 0.0
        self._missed_at = None
        self.status = "waiting"

    def _derive(self, token: str) -> bytes:
        return seed(token, self._device)

    async def _dispatch(self, method, path, *args):
        # A slow rescan or update must not starve the phone's status reads.
        # All other operations stay FIFO. A revocation fences both lanes,
        # including reads arriving while it is still waiting for a command.
        if method == "DELETE":
            self._revocations += 1
            try:
                async with self._commands, self._snapshots:
                    return await super()._dispatch(method, path, *args)
            finally:
                self._revocations -= 1
        snapshot = method == "GET" and (path == "/v1/state" or path.endswith("/team"))
        async with self._snapshots if snapshot and not self._revocations else self._commands:
            return await super()._dispatch(method, path, *args)

    def _report(self, event, status, error=""):
        # An older POST (or an overlapping slot's GET) can finish much later.
        # Only order the observations, never cancel an outstanding receipt.
        if event < self._reported:
            return
        self._reported = event
        self.last_error = error
        if status is not None:
            self._missed_at = None
            self.status = status
        if status == "online":
            self._verified = time.monotonic()

    def _failure(self, event, exc):
        if event < self._reported:
            return
        # A single broken poll is common when a proxy retires an idle
        # connection. Reconnect first. A second failure or a trust error
        # is immediately actionable, even if the last exchange was recent.
        if _transient(exc) and self._missed_at is None and self.status != "offline":
            self._reported = event
            self._missed_at = time.monotonic()
            return
        self._report(event, "offline", relay._diagnosis(exc))

    def _age(self):
        now = time.monotonic()
        if self.status == "online" and (now - self._verified > 120 or
                (self._missed_at is not None and now - self._missed_at >= 15)):
            self.status = "waiting"

    async def _deliver(self, client, item, capacity, event=None):
        if event is None:
            event = next(self._events)
        try:
            result, diagnostic = await self._exchange(item)
            if result is None:
                if diagnostic:
                    self._report(event, None, diagnostic)
                return
            ident, answer, status = result
            await _reply(client, self._seed, ident, answer)
            self._report(event, "online" if 200 <= status < 300 else None, diagnostic or "")
        except _ERRORS as exc:
            self._failure(event, exc)
        finally:
            capacity.release()

    async def _listen(self, client, slot, capacity, group):
        backoff = 1
        while not self._stop.is_set():
            # Reserve before reading. Rotating inboxes, queued calls and POSTs
            # share this bound, so a stalled reader cannot grow a message queue.
            await capacity.acquire()
            handed_off = False
            started = time.monotonic()
            poll = next(self._events)
            try:
                if self._stop.is_set() or slot not in _slots(time.time()):
                    return
                item = await _receive(client, self._seed, slot)
                if self._stop.is_set() or slot not in _slots(time.time()):
                    return
                # Stamp at receipt, before the next GET can fail or rotate.
                group.create_task(self._deliver(client, item, capacity, next(self._events)))
                handed_off = True
                backoff = 1
                # Even a peer returning the same unreadable envelope instantly
                # must not trigger a tight loop of reconnects.
                if time.monotonic() - started < 0.05:
                    await asyncio.sleep(0.05)
            except _ERRORS as exc:
                # Only the current inbox speaks for the route, not a
                # speculative overlap listener from a neighbouring slot.
                primary = slot == _slots(time.time())[0]
                if isinstance(exc, TimeoutError) and time.monotonic() - started >= _WAIT:
                    # No sender during the long GET. This proves no phone reachability.
                    if primary and (self.status == "offline" or self._missed_at is not None):
                        self._report(poll, "waiting")
                    backoff = 1
                    continue
                if primary:
                    self._failure(poll, exc)
                await asyncio.sleep(backoff)
                # Leave room for a 7-second connection attempt during a
                # 12-second phone upload. Keep normal throttling for a 429.
                backoff = min(backoff * 2, 4 if _transient(exc) else 8)
            finally:
                if not handed_off:
                    capacity.release()

    async def run(self):
        listeners = {}
        capacity = asyncio.BoundedSemaphore(_CAPACITY)
        try:
            connector = aiohttp.TCPConnector(socket_factory=_socket)
            async with relay._client(connector=connector) as client, asyncio.TaskGroup() as group:
                try:
                    while not self._stop.is_set():
                        now = time.time()
                        wanted = _slots(now)
                        for old in listeners.keys() - set(wanted):
                            listeners.pop(old).cancel()
                        for slot in wanted:
                            if slot not in listeners or listeners[slot].done():
                                listeners[slot] = group.create_task(
                                    self._listen(client, slot, capacity, group))
                        self._age()
                        # Re-evaluate after sleep/wake and at each overlap boundary.
                        offset = now % 600
                        boundary = next(t for t in (60, 540, 600) if t > offset)
                        try:
                            await asyncio.wait_for(self._stop.wait(), min(10, boundary - offset))
                        except TimeoutError:
                            pass
                finally:
                    # Cancel receives immediately, let in-flight receipts drain.
                    for listener in listeners.values():
                        listener.cancel()
        finally:
            self.status = "offline"
