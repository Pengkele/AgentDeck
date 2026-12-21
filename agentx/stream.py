"""Opt-in secondary mailbox. Only opaque request and response boxes cross it."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from itertools import count
import json
from pathlib import Path
import sqlite3
import time
from uuid import UUID

import aiohttp
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import relay


_HOST = "ppng.io"
_BINARY = "application/octet-stream"
_WAIT = 90
_CAPACITY = 4
_ERRORS = (aiohttp.ClientError, OSError, ValueError, RecursionError, sqlite3.Error)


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
        timeout=aiohttp.ClientTimeout(total=_WAIT, sock_connect=7),
    ) as response:
        _check(response)
        if response.content_type != _BINARY:
            raise ValueError
        message = json.loads((await relay._read(response, relay._MAX_REQUEST + 1024)).decode("utf-8"))
        if not isinstance(message, dict) or message.keys() != {"id", "box"}:
            raise ValueError
        return message


async def _reply(client, key, ident, box):
    async with client.post(
        _address(key, f"reply/{ident}"), proxy=await asyncio.to_thread(relay._proxy, _HOST),
        allow_redirects=False, headers={"Content-Type": _BINARY, "Cache-Control": "no-store"},
        data=json.dumps({"box": box}, separators=(",", ":")).encode("ascii"),
    ) as response:
        _check(response)
        # The relay returns a short text transfer log. Never display or log it.
        if not (await relay._read(response, 16384)).decode("utf-8"):
            raise ValueError


class Stream(relay._Endpoint):
    def __init__(self, directory: Path, device_id: str, digest: bytes, port: int, fingerprint: str):
        self._dispatch = asyncio.Lock()
        super().__init__(directory, device_id, digest, port, fingerprint)
        self._device = device_id
        self._events = count()
        self._reported = -1
        self._verified = 0.0
        self.status = "waiting"

    @property
    def last_error(self) -> str:
        return self._error

    @last_error.setter
    def last_error(self, message: str):
        # _Endpoint._process clears or sets last_error during local dispatch.
        # Keep that diagnostic with its receipt until the exchange finishes.
        if self._dispatch.locked():
            self._dispatch_error = message
        else:
            self._error = message

    def _derive(self, token: str) -> bytes:
        return seed(token, self._device)

    def _report(self, event, status, error=""):
        # An older POST (or an overlapping slot's GET) can finish much later.
        # Only order the observations, never cancel an outstanding receipt.
        if event < self._reported:
            return
        self._reported = event
        self._error = error
        if status is not None:
            self.status = status
        if status == "online":
            self._verified = time.monotonic()

    async def _deliver(self, client, item, capacity, event=None):
        if event is None:
            event = next(self._events)
        try:
            # Keep the local requests ordered, including pairing revocation.
            # A slow phone retrieving a receipt must not hold this lock.
            async with self._dispatch:
                self._dispatch_error = None
                result = await self._process(item)
                diagnostic = self._dispatch_error
            if result is None:
                if diagnostic:
                    self._report(event, None, diagnostic)
                return
            ident, answer, status = result
            await _reply(client, self._seed, ident, answer)
            self._report(event, "online" if 200 <= status < 300 else None, diagnostic or "")
        except _ERRORS as exc:
            self._report(event, "offline", relay._diagnosis(exc))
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
                if isinstance(exc, TimeoutError) and time.monotonic() - started >= _WAIT:
                    # No sender during the long GET. This proves no phone reachability.
                    if self.status == "offline":
                        self._report(poll, "waiting")
                    backoff = 1
                    continue
                self._report(poll, "offline", relay._diagnosis(exc))
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 8)
            finally:
                if not handed_off:
                    capacity.release()

    async def run(self):
        listeners = {}
        capacity = asyncio.BoundedSemaphore(_CAPACITY)
        try:
            async with relay._client() as client, asyncio.TaskGroup() as group:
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
                        if self.status == "online" and time.monotonic() - self._verified > 120:
                            self.status = "waiting"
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
