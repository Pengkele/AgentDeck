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
import ssl
import time
import urllib.request
from urllib.parse import urlsplit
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
    "GET": re.compile(rf"/v1/(?:state|update|tasks/{_UUID4}/team)"),
    "POST": re.compile(
        rf"/v1/(?:refresh|update|projects/[0-9a-f]{{24}}/tasks|tasks/{_UUID4}/decision)"
    ),
    "PUT": re.compile(r"/v1/projects/[0-9a-f]{24}/config"),
    "DELETE": re.compile(r"/v1/pair"),
}
_MAX_REQUEST = 5 * 1024**2
_MAX_REPLY = 12 * 1024**2
_EXPIRED = "请求已过期，请同步手机和电脑时间"


class _SiteError(ValueError):
    def __init__(self, status: int):
        self.status = status
        super().__init__("中继请求失败")


class _ProxyError(ValueError):
    pass


class _Oversized(ValueError):
    pass


def _diagnosis(exc: Exception) -> str:
    # OS and HTTP exception text may contain a proxy URI, local path or token.
    if isinstance(exc, _SiteError):
        if exc.status in (401, 403):
            return "中继授权失效"
        if exc.status == 407:
            return "系统代理需要认证"
        if exc.status == 410:
            return "中继请求已失效"
        if exc.status == 413:
            return "中继消息过大"
        if exc.status == 429:
            return "中继暂时限流"
        return "中继服务暂不可用" if exc.status >= 500 else "中继拒绝连接"
    if isinstance(exc, _ProxyError):
        return "系统代理配置不受支持"
    if isinstance(exc, (aiohttp.ClientProxyConnectionError, aiohttp.ClientHttpProxyError)):
        return "系统代理连接失败"
    if isinstance(exc, (aiohttp.ClientSSLError, ssl.SSLError)):
        return "中继证书验证失败"
    if isinstance(exc, aiohttp.ClientConnectorDNSError):
        return "无法解析中继地址"
    if isinstance(exc, TimeoutError):
        return "中继连接超时"
    if isinstance(exc, sqlite3.Error):
        return "无法核验中继请求记录"
    if isinstance(exc, (ValueError, RecursionError)):
        return "中继回复异常"
    return "电脑无法连接中继"


def seed(token: str, *, roaming_access: str | None = None) -> bytes:
    if roaming_access is not None:
        if not _TOKEN.fullmatch(roaming_access):
            raise ValueError("无效的中继凭据")
        return HKDF(hashes.SHA256(), 32, roaming_access.encode("ascii"),
                    b"AgentX/relay/v2/roaming").derive(hashlib.sha256(token.encode()).digest())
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


def _proxy(host=_SITE_HOST):
    # An environment containing only NO_PROXY masks Windows settings in
    # urllib.getproxies(). Still honour explicit bypass and registry exclusions.
    if proxy_bypass(host) or proxy_bypass(f"{host}:443"):
        return None
    configured = getproxies()
    proxy = configured.get("https") or configured.get("all")
    if not proxy and hasattr(urllib.request, "getproxies_registry"):
        proxy = urllib.request.getproxies_registry().get("https")
        if proxy and urllib.request.proxy_bypass_registry(host):
            return None
    if not proxy:
        return None
    # Never substitute a guessed host/port or fall back to a direct connection
    # after an explicit proxy failed. Keep trust_env off to avoid implicit netrc.
    try:
        url = urlsplit(proxy)
        if (url.scheme in {"http", "https"} and url.hostname and url.port != 0
                and url.path in {"", "/"} and not url.query and not url.fragment):
            return proxy
    except ValueError:
        pass
    raise _ProxyError("代理格式不受支持")


async def _read(response, limit):
    data = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        if len(data) + len(chunk) > limit:
            raise _Oversized("消息过大")
        data.extend(chunk)
    return bytes(data)


def _client(*, connector=None):
    return aiohttp.ClientSession(
        cookie_jar=aiohttp.DummyCookieJar(), trust_env=False, auto_decompress=False,
        headers={"Accept-Encoding": "identity"}, timeout=aiohttp.ClientTimeout(total=15),
        connector=connector,
    )


async def _post(client, access, endpoint, payload):
    async with client.post(
        f"https://{_SITE_HOST}/v1/{endpoint}", json=payload,
        headers={"OAI-Sites-Authorization": f"Bearer {access}"},
        proxy=await asyncio.to_thread(_proxy), allow_redirects=False,
    ) as response:
        if response.status != 200:
            raise _SiteError(response.status)
        if response.content_type != "application/json":
            raise ValueError("中继回复格式异常")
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
    except (aiohttp.ClientError, OSError, ValueError, RecursionError) as exc:
        raise ValueError(_diagnosis(exc)) from None
    raise ValueError("无法连接中继，请检查网络和接入码")


def _reserve(path: Path, ident: str, expires: int) -> bool:
    # Commit before dispatch, even when the next operation is a read. Retain
    # consumed IDs for an extra day beyond their maximum acceptance window.
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS consumed(id TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS ttl ON consumed(expires)")
        db.execute("DELETE FROM consumed WHERE expires < ?", (int(time.time()) - 86400,))
        return db.execute("INSERT OR IGNORE INTO consumed VALUES (?,?)", (ident, expires)).rowcount == 1


class _Endpoint:
    """One pairing, one loopback API and one replay ledger for every transport."""

    def __init__(self, directory: Path, device_id: str, digest: bytes, port: int, fingerprint: str):
        if (type(port) is not int or not 1 <= port <= 65535
                or not re.fullmatch("[0-9a-f]{64}", fingerprint)):
            raise ValueError("无效的中继配置")
        self._codec = _Codec(device_id, digest)
        self._db = directory / "relay.sqlite3"
        self._seed = digest
        self._url = f"https://127.0.0.1:{port}"
        self._pin = aiohttp.Fingerprint(bytes.fromhex(fingerprint))
        self._stop = asyncio.Event()
        self.status = "connecting"
        self.last_error = ""

    def stop(self):
        self._stop.set()

    def _derive(self, token: str) -> bytes:
        raise NotImplementedError

    def _request(self, item):
        if not isinstance(item, dict) or item.keys() != {"id", "box"}:
            raise ValueError
        ident, box = item["id"], item["box"]
        if (not re.fullmatch(_UUID4, ident) or not isinstance(box, str)
                or len(box) > _MAX_REQUEST):
            raise ValueError
        payload = json.loads(self._codec.open("request", ident, box).decode("utf-8"))
        token, expires = payload["token"], payload["expires"]
        method, path = payload["method"], payload["path"]
        if (type(expires) is not int or expires < 0
                or not _TOKEN.fullmatch(token)
                or not secrets.compare_digest(self._derive(token), self._seed)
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

    async def _process(self, item) -> tuple[str, str, int] | None:
        result, diagnostic = await self._exchange(item)
        if diagnostic is not None:
            self.last_error = diagnostic
        return result

    async def _exchange(self, item) -> tuple[tuple[str, str, int] | None, str | None]:
        # Keep errors scoped to this exchange. Concurrent readers may finish
        # while another request is awaiting its local response or receipt.
        if self._stop.is_set():
            return None, None
        received = int(time.time())
        try:
            ident, expires, token, method, path, body = self._request(item)
        except (InvalidTag, ValueError, TypeError, KeyError, RecursionError):
            return None, None
        # Even a stale request gets at most one encrypted error. Never put an
        # already ancient deadline in the replay cache where it could be purged.
        if expires > received + 90:
            return None, "请同步手机和电脑时间"
        return await self._dispatch(method, path, token, body, ident, received, expires)

    async def _dispatch(self, method, path, token, body, ident, received, expires):
        if self._stop.is_set():
            return None, None
        if not await asyncio.to_thread(_reserve, self._db, ident, max(received, expires)):
            return None, None
        now = int(time.time())
        if self._stop.is_set() or expires > now + 90:
            return None, None
        if expires < max(received, now):
            diagnostic = _EXPIRED
            status, data = 408, json.dumps({"code": "request_expired", "error": _EXPIRED}).encode()
        else:
            diagnostic = ""
            try:
                status, data = await self._forward(token, method, path, body)
            except _Oversized:
                diagnostic = "本机回复过大"
                status, data = 413, '{"error":"数据过大，请改用直连同步"}'.encode()
            except (aiohttp.ClientError, ValueError, OSError) as exc:
                diagnostic = ("本机证书校验失败" if isinstance(exc, aiohttp.ServerFingerprintMismatch)
                              else "本机服务未响应")
                status, data = 502, '{"error":"电脑未能确认操作结果，请刷新后核对"}'.encode()
        if method == "DELETE" and 200 <= status < 300:
            self.stop()
        result = json.dumps({"status": status, "body": _encode(data)}, separators=(",", ":"))
        answer = self._codec.seal("response", ident, result.encode())
        return (ident, answer, status), diagnostic


class Relay(_Endpoint):
    def __init__(self, directory: Path, device_id: str, digest: bytes, access: str, port: int,
                 fingerprint: str, *, roaming=False):
        self._roaming_access = access if roaming else None
        if not _TOKEN.fullmatch(access) or secrets.compare_digest(self._derive(access), digest):
            raise ValueError("无效的中继配置")
        super().__init__(directory, device_id, digest, port, fingerprint)
        self._proof = {"host": self._codec.host, "route": self._codec.route}
        self._access = access
        self._poll = None

    def _derive(self, token: str) -> bytes:
        return seed(token, roaming_access=self._roaming_access)

    def stop(self):
        super().stop()
        if self._poll is not None:
            self._poll.cancel()

    async def _handle(self, client, item):
        result = await self._process(item)
        if result is None:
            return
        ident, answer, _ = result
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
                        if self.status != "online":
                            self.last_error = ""
                        self.status = "online"
                        if item:
                            await self._handle(client, item)
                        backoff = 1
                        if item:
                            continue
                        delay = 3
                    except (aiohttp.ClientError, OSError, ValueError, RecursionError, sqlite3.Error) as exc:
                        self.status = "offline"
                        self.last_error = _diagnosis(exc)
                        delay, backoff = backoff, min(8, backoff * 2)
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=delay)
                    except TimeoutError:
                        pass
        finally:
            self.status = "offline"
