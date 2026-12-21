"""Opt-in Windows release verification. Nothing is installed or run here."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import aiohttp
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from yarl import URL

from agentx import PROTOCOL, __version__
from agentx.windows import _version


PUBLIC_KEY = "b281c8541482bcecfb6841a64265c7780739f0fc2026c2598e6d67b6fe7962eb"
MANIFEST = "agentx-windows.json"
RELEASES = "https://github.com/Pengkele/AgentDeck/releases"
MAX_FILE = 256 * 1024 * 1024
_ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
_FIELDS = {"schema", "platform", "protocol", "version", "file", "sha256", "size"}


def file_name(version: str) -> str:
    """Windows file versions are bounded, canonical triples of ASCII integers."""
    if not isinstance(version, str) or not version.isascii():
        raise ValueError
    _version(version)
    return f"AgentX-Windows-{version}.exe"


def signed_bytes(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")


def _unique(pairs):
    data = dict(pairs)
    if len(pairs) != len(data):
        raise ValueError
    return data


def verify_manifest(raw: bytes) -> dict:
    """Verify the detached signature and require exactly the supported schema."""
    try:
        envelope = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(envelope, dict) or envelope.keys() != {"payload", "signature"}:
            raise ValueError
        data, signature = envelope["payload"], envelope["signature"]
        if not isinstance(data, dict) or data.keys() != _FIELDS:
            raise ValueError
        if not re.fullmatch("[a-f0-9]{128}", signature):
            raise ValueError
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC_KEY))
        key.verify(bytes.fromhex(signature), signed_bytes(data))
        if (type(data["size"]) is not int or not 0 < data["size"] <= MAX_FILE
                or not re.fullmatch("[a-f0-9]{64}", data["sha256"])
                or data["file"] != file_name(data["version"])):
            raise ValueError
    except InvalidSignature:
        raise RuntimeError("更新签名验证失败。") from None
    except (TypeError, ValueError, RecursionError):
        raise RuntimeError("更新清单无效。") from None
    if (type(data["schema"]) is not int or data["schema"] != 1
            or type(data["protocol"]) is not int or data["protocol"] != PROTOCOL
            or data["platform"] != "windows-x64"):
        raise RuntimeError("此版本与当前服务不兼容，请查看发行说明。")
    return data


def _allowed(url: URL) -> bool:
    if (url.scheme != "https" or url.port != 443 or url.raw_user is not None
            or url.raw_password is not None or url.fragment):
        return False
    return ((url.raw_host == "github.com"
             and url.raw_path.startswith("/Pengkele/AgentDeck/releases/"))
            or url.raw_host in _ASSET_HOSTS)


@asynccontextmanager
async def _session(seconds: int):
    try:
        async with asyncio.timeout(seconds), aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(sock_connect=8, sock_read=20),
            cookie_jar=aiohttp.DummyCookieJar(),
            headers={"Accept-Encoding": "identity"},
            auto_decompress=False,
        ) as client:
            yield client
    except TimeoutError:
        raise RuntimeError("访问发布服务器超时。") from None
    except (aiohttp.ClientError, ValueError):
        raise RuntimeError("无法读取官方发布文件。") from None
    except OSError:
        raise RuntimeError("无法保存更新文件，请检查磁盘和权限。") from None


async def _fetch(client, url: URL, write: Callable[[bytes], object], limit: int,
                 *, missing_ok=False) -> int | None:
    for _ in range(5):
        if not _allowed(url):
            raise RuntimeError("更新地址不受信任。")
        async with client.get(url, allow_redirects=False) as response:
            if response.status in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                if not location:
                    raise RuntimeError("更新地址无效。")
                # GitHub signs the asset query string. Keep its percent encoding.
                url = url.join(URL(location, encoded=True))
                continue
            if response.status == 404 and missing_ok:
                return None
            if response.status != 200:
                raise RuntimeError("发布文件暂时不可用。")
            if response.content_length is not None and response.content_length > limit:
                raise RuntimeError("更新文件过大。")
            size = 0
            async for chunk in response.content.iter_chunked(128 * 1024):
                size += len(chunk)
                if size > limit:
                    raise RuntimeError("更新文件过大。")
                write(chunk)
            return size
    raise RuntimeError("更新地址重定向次数过多。")


async def _latest(client) -> dict | None:
    raw = bytearray()
    size = await _fetch(client, URL(f"{RELEASES}/latest/download/{MANIFEST}"),
                        raw.extend, 8192, missing_ok=True)
    return None if size is None else verify_manifest(bytes(raw))


async def check() -> dict:
    """Read the signed manifest only. An unpublished channel offers no upgrade."""
    async with _session(12) as client:
        data = await _latest(client)
        if data and _version(data["version"]) > _version(__version__):
            return {"version": data["version"], "available": True}
        return {"version": __version__, "available": False}


async def stage(directory: Path, version: str) -> Path:
    """Return a verified file only if the selected version is still current."""
    try:
        name = file_name(version)
    except ValueError:
        raise RuntimeError("更新版本号无效。") from None
    if _version(version) <= _version(__version__):
        raise RuntimeError("在线升级仅接受更高的版本。")
    async with _session(180) as client:
        data = await _latest(client)
        if not data or data["version"] != version:
            raise RuntimeError("可用版本有变化，请重新检查。")
        url = URL(f"{RELEASES}/download/v{version}/{name}")
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / name
        digest = hashlib.sha256()
        with NamedTemporaryFile(dir=directory, suffix=".part", delete_on_close=False) as tmp:
            def write(chunk: bytes):
                digest.update(chunk)
                tmp.write(chunk)

            length = await _fetch(client, url, write, data["size"])
            if length != data["size"] or digest.hexdigest() != data["sha256"]:
                raise RuntimeError("更新文件不完整或校验失败。")
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            Path(tmp.name).replace(destination)
        return destination
