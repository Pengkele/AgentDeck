"""Outbound-only AgentX mailbox. Only sealed, one-use requests reach loopback."""

from __future__ import annotations

import asyncio
import base64
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.request import getproxies, proxy_bypass
from uuid import UUID

import aiohttp
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


_SITE_HOST = "agentx-bridge-7f9cb3.nutmeg-poppy-5938.chatgpt.site"
_PREFIX = b"AgentX/relay/v1/"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_UUID4 = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
_ALLOWED = {
    "GET": re.compile(r"/v1/(?:state|update)"),
    "POST": re.compile(
        rf"/v1/(?:refresh|update|projects/[0-9a-f]{{24}}/tasks|tasks/{_UUID4}/decision)"
    ),
    "PUT": re.compile(r"/v1/projects/[0-9a-f]{24}/config"),
    "DELETE": re.compile(r"/v1/pair"),
}
_MAX_REQUEST = 5 * 1024**2
_MAX_REPLY = 12 * 1024**2


def seed(token: str) -> bytes:
    return hashlib.sha256(_PREFIX + b"seed/" + token.encode("utf-8")).digest()


def _encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class _Codec:
    def __init__(self, device_id: str, digest: bytes):
        if len(digest) != 32:
            raise ValueError("无效的配对信息")
        salt = str(UUID(device_id)).encode("ascii")

        def derive(label):
            return HKDF(hashes.SHA256(), 32, salt, _PREFIX + label).derive(digest)

        host = derive(b"host")
        self.host = host.hex()
        self.route = hashlib.sha256(host).hexdigest()
        self._keys = {name: AESGCM(derive(name.encode())) for name in ("request", "response")}

    def _aad(self, label, ident):
        return _PREFIX + f"{label}/{self.route}/{ident}".encode("ascii")

    def seal(self, label, ident, data: bytes) -> str:
        nonce = secrets.token_bytes(12)
        return _encode(nonce + self._keys[label].encrypt(nonce, data, self._aad(label, ident)))

    def open(self, label, ident, box: str) -> bytes:
        data = base64.b64decode(box, validate=True)
        if len(data) < 28:
            raise ValueError("无效的消息")
        return self._keys[label].decrypt(data[:12], data[12:], self._aad(label, ident))


def _proxy():
    # urllib consults the Windows user's Internet Settings too. Do not enable
    # aiohttp trust_env, which would also allow implicit .netrc credentials.
    proxy = getproxies().get("https")
    return proxy if proxy and not proxy_bypass(_SITE_HOST) else None


async def _read(response, limit):
    data = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        if len(data) + len(chunk) > limit:
            raise ValueError("消息过大")
        data.extend(chunk)
    return bytes(data)


def _client():
    return aiohttp.ClientSession(
        cookie_jar=aiohttp.DummyCookieJar(), trust_env=False, auto_decompress=False,
        headers={"Accept-Encoding": "identity"}, timeout=aiohttp.ClientTimeout(total=15),
    )


async def _post(client, access, endpoint, payload):
    async with client.post(
        f"https://{_SITE_HOST}/v1/{endpoint}", json=payload,
        headers={"OAI-Sites-Authorization": f"Bearer {access}"},
        proxy=await asyncio.to_thread(_proxy), allow_redirects=False,
    ) as response:
        if response.status != 200 or response.content_type != "application/json":
            raise ValueError("中继连接失败")
        body = json.loads(await _read(response, _MAX_REQUEST + 1024))
        if (not isinstance(body, dict)
                or (endpoint == "poll" and body and body.keys() != {"id", "box"})
                or (endpoint == "reply" and body.get("ok") is not True)):
            raise ValueError("中继返回无效消息")
        return body


async def check_access(access: str) -> None:
    if not isinstance(access, str) or not _TOKEN.fullmatch(access):
        raise ValueError("接入码格式有误")
    host = secrets.token_bytes(32)
    proof = {"host": host.hex(), "route": hashlib.sha256(host).hexdigest()}
    try:
        async with _client() as client:
            if await _post(client, access, "poll", proof) == {}:
                return
    except (aiohttp.ClientError, OSError, ValueError, RecursionError):
        pass
    raise ValueError("无法连接中继，请检查网络和接入码")


def _reserve(path: Path, ident: str, expires: int) -> bool:
    # Commit before dispatch, even when the next operation is a read. Retain
    # consumed IDs for an extra day beyond their maximum acceptance window.
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS consumed(id TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS ttl ON consumed(expires)")
        db.execute("DELETE FROM consumed WHERE expires < ?", (int(time.time()) - 86400,))
        return db.execute("INSERT OR IGNORE INTO consumed VALUES (?,?)", (ident, expires)).rowcount == 1


class Relay:
    def __init__(self, directory: Path, device_id: str, digest: bytes, access: str, port: int,
                 fingerprint: str):
        if (not _TOKEN.fullmatch(access) or secrets.compare_digest(seed(access), digest)
                or type(port) is not int or not 1 <= port <= 65535
                or not re.fullmatch("[0-9a-f]{64}", fingerprint)):
            raise ValueError("无效的中继配置")
        self._codec = _Codec(device_id, digest)
        self._proof = {"host": self._codec.host, "route": self._codec.route}
        self._db = directory / "relay.sqlite3"
        self._access = access
        self._seed = digest
        self._url = f"https://127.0.0.1:{port}"
        self._pin = aiohttp.Fingerprint(bytes.fromhex(fingerprint))
        self._stop = asyncio.Event()
        self._poll = None
        self.status = "connecting"

    def stop(self):
        self._stop.set()
        if self._poll is not None:
            self._poll.cancel()

    def _request(self, item):
        ident, box = item["id"], item["box"]
        if (not re.fullmatch(_UUID4, ident) or not isinstance(box, str)
                or len(box) > _MAX_REQUEST):
            raise ValueError
        payload = json.loads(self._codec.open("request", ident, box).decode("utf-8"))
        token, expires = payload["token"], payload["expires"]
        method, path = payload["method"], payload["path"]
        now = int(time.time())
        if (type(expires) is not int or not now <= expires <= now + 90
                or not _TOKEN.fullmatch(token) or not secrets.compare_digest(seed(token), self._seed)
                or method not in _ALLOWED or not _ALLOWED[method].fullmatch(path)):
            raise ValueError
        return ident, expires, token, method, path, base64.b64decode(payload["body"], validate=True)

    async def _forward(self, token, method, path, body):
        sent = False

        async def once(request, handler):
            # aiohttp may retry PUT and DELETE after a lost response.
            nonlocal sent
            if sent:
                raise ValueError("已发送请求")
            sent = True
            return await handler(request)

        # A different session prevents the site's proxy, cookies or credentials
        # from reaching loopback. The service also verifies its current owner.
        async with _client() as client, client.request(
            method, self._url + path, data=body, ssl=self._pin, allow_redirects=False,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            timeout=aiohttp.ClientTimeout(total=215, sock_connect=3), middlewares=(once,),
        ) as response:
            # Two nested Base64 encodings plus JSON, nonce and tag.
            result = await _read(response, _MAX_REPLY * 9 // 16 - 128)
            return response.status, result

    async def _handle(self, client, item):
        try:
            ident, expires, token, method, path, body = self._request(item)
        except (InvalidTag, ValueError, TypeError, KeyError, RecursionError):
            return
        if not await asyncio.to_thread(_reserve, self._db, ident, expires):
            return
        if self._stop.is_set() or int(time.time()) > expires:
            return
        try:
            status, data = await self._forward(token, method, path, body)
        except (aiohttp.ClientError, ValueError, OSError):
            status, data = 502, '{"error":"电脑未能确认操作结果，请刷新后核对"}'.encode()
        if method == "DELETE" and 200 <= status < 300:
            self.stop()
        result = json.dumps({"status": status, "body": _encode(data)}, separators=(",", ":"))
        answer = self._codec.seal("response", ident, result.encode())
        await _post(client, self._access, "reply", {**self._proof, "id": ident, "box": answer})

    async def run(self):
        backoff = 1
        try:
            async with _client() as client:
                while not self._stop.is_set():
                    try:
                        self._poll = asyncio.create_task(
                            _post(client, self._access, "poll", self._proof))
                        try:
                            item = await self._poll
                        except asyncio.CancelledError:
                            if self._stop.is_set():
                                return
                            raise
                        finally:
                            self._poll = None
                        self.status = "online"
                        if item:
                            await self._handle(client, item)
                        backoff = 1
                        if item:
                            continue
                        delay = 3
                    except (aiohttp.ClientError, OSError, ValueError, RecursionError, sqlite3.Error):
                        self.status = "offline"
                        delay, backoff = backoff, min(60, backoff * 2)
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=delay)
                    except TimeoutError:
                        pass
        finally:
            self.status = "offline"
