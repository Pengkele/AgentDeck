"""Exercise the full manifest/asset flow offline with disposable signing keys."""

import asyncio
import hashlib
import json
from pathlib import Path
import shutil
import sys

import aiohttp
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from agentx import updates
from scripts import sign_release


ASSET = b"MZ\x00fake Windows binary"
VERSION = "2.1.3"
CDN = "https://release-assets.githubusercontent.com/file?token=AB%2FX"


@pytest.fixture
def key(monkeypatch):
    test_key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(updates, "PUBLIC_KEY", test_key.public_key().public_bytes_raw().hex())
    monkeypatch.setattr(updates, "__version__", "2.0.0")
    return test_key


def manifest(key, version=VERSION, **fields):
    data = dict(schema=1, protocol=updates.PROTOCOL, platform="windows-x64",
                file=updates.file_name(version), version=version, size=len(ASSET),
                sha256=hashlib.sha256(ASSET).hexdigest())
    data.update(fields)
    signature = key.sign(updates.signed_bytes(data)).hex()
    return json.dumps(dict(payload=data, signature=signature)).encode()


class Response:
    def __init__(self, blob=b"", *, status=200, location=None, length=None):
        self.status = status
        self.headers = {"Location": location} if location else {}
        self.blob = blob
        self.content_length = length
        self.content = self

    async def iter_chunked(self, limit):
        for i in range(0, len(self.blob), min(limit, 9)):
            yield self.blob[i:i+min(limit, 9)]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


@pytest.fixture
def http(monkeypatch):
    replies = []
    calls = []

    def fetch(self, url, *, allow_redirects):
        assert not allow_redirects
        calls.append(str(url))
        response = replies.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response

    monkeypatch.setattr(aiohttp.ClientSession, "get", fetch)
    return replies, calls


@pytest.mark.asyncio
async def test_signed_update_with_redirects(tmp_path, key, http):
    replies, calls = http
    for _ in range(2):
        replies.extend([Response(status=302, location="/Pengkele/AgentDeck/releases/download/"
                                                     f"v{VERSION}/agentx-windows.json"),
                        Response(manifest(key))])
    replies.extend([Response(status=302, location=CDN), Response(ASSET)])
    assert await updates.check() == {"version": VERSION, "available": True}
    path = await updates.stage(tmp_path, VERSION)
    assert calls[0] == "https://github.com/Pengkele/AgentDeck/releases/latest/download/agentx-windows.json"
    assert calls[-2] == f"{updates.RELEASES}/download/v{VERSION}/AgentX-Windows-{VERSION}.exe"
    assert calls[-1] == CDN
    assert path.name == f"AgentX-Windows-{VERSION}.exe"
    assert path.read_bytes() == ASSET
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.asyncio
async def test_no_release_or_old_release(key, http):
    replies, _ = http
    replies.extend([Response(status=404), Response(manifest(key, "1.7.0")),
                    Response(manifest(key, "2.0.0"))])
    for _ in range(3):
        assert await updates.check() == {"version": "2.0.0", "available": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("location", [
    "http://github.com/Pengkele/AgentDeck/releases/x",
    "https://example.com/untrusted",
    "https://github.com/Pengkele/Another/releases/download",
    "https://alias@github.com/Pengkele/AgentDeck/releases/download",
    "https://release-assets.githubusercontent.com:4433/test",
])
async def test_reject_untrusted_redirects(http, location):
    replies, calls = http
    replies.append(Response(status=302, location=location))
    with pytest.raises(RuntimeError, match="地址"):
        await updates.check()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_bad_manifest_or_http_error(http, key):
    replies, _ = http
    for response in [Response(b"{}"), Response(b"{{"), Response(length=8193),
                     Response(b"x" * 8193), Response(status=403), TimeoutError(),
                     aiohttp.ClientError("redact this error"), Response(status=301),
                     Response(manifest(key).replace(b"2.1.3", b"2.1.4"))]:
        replies.append(response)
        with pytest.raises(RuntimeError) as error:
            await updates.check()
        assert "redact this" not in str(error.value)
    replies.extend([Response(status=301, location=CDN) for _ in range(5)])
    with pytest.raises(RuntimeError, match="重定向"):
        await updates.check()


@pytest.mark.parametrize("fields", [
    {"schema": True}, {"protocol": 99}, {"platform": "linux"}, {"size": False},
    {"size": 0}, {"size": -1}, {"size": updates.MAX_FILE + 1}, {"file": "../app.exe"},
    {"sha256": "a" * 63}, {"url": "https://example.com"}, {"command": "anything"},
])
def test_strict_signed_fields(key, fields):
    with pytest.raises(RuntimeError):
        updates.verify_manifest(manifest(key, **fields))


def test_other_signer_and_ambiguous_payload(key):
    with pytest.raises(RuntimeError, match="签名"):
        updates.verify_manifest(manifest(Ed25519PrivateKey.generate()))
    with pytest.raises(RuntimeError):
        updates.verify_manifest(manifest(key).replace(b'"schema": 1', b'"schema": 1, "schema": 1'))


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["2.0.0", "1.0.0", "2.00.1", "2.0.1-beta", "2.٠.1",
                                     "2.1.65536", 12, None, "../example", "2.1.3.exe"])
async def test_bad_or_not_newer_version_never_downloads(tmp_path, http, version):
    with pytest.raises(RuntimeError):
        await updates.stage(tmp_path, version)
    assert http[1] == []
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_recheck_selection_before_download(tmp_path, key, http):
    replies, calls = http
    replies.extend([Response(manifest(key)), Response(manifest(key, "2.2.0")), Response(status=404)])
    assert (await updates.check())["available"]
    for _ in range(2):
        with pytest.raises(RuntimeError, match="变化"):
            await updates.stage(tmp_path, VERSION)
    assert len(calls) == 3 and all("latest/download" in call for call in calls)


@pytest.mark.asyncio
async def test_asset_failure_keeps_previous_file_and_removes_parts(tmp_path, http, key):
    replies, _ = http
    existing = tmp_path / updates.file_name(VERSION)
    existing.write_bytes(b"previous")
    for reply in [Response(status=404), Response(ASSET[:-1]), Response(ASSET + b"x"),
                  Response(b"X" * len(ASSET)), TimeoutError(), asyncio.CancelledError()]:
        replies.extend([Response(manifest(key)), reply])
        with pytest.raises(asyncio.CancelledError if isinstance(reply, asyncio.CancelledError)
                           else RuntimeError):
            await updates.stage(tmp_path, VERSION)
        assert existing.read_bytes() == b"previous"
        assert list(tmp_path.iterdir()) == [existing]


def test_local_signing(tmp_path, key, monkeypatch):
    monkeypatch.setattr(sign_release, "load_key", lambda: key)
    monkeypatch.setattr(sign_release, "verify_exe", lambda data, version: None)
    (tmp_path / updates.file_name(updates.__version__)).write_bytes(ASSET)
    path = sign_release.sign(tmp_path)
    payload = updates.verify_manifest(path.read_bytes())
    assert payload["sha256"] == hashlib.sha256(ASSET).hexdigest()
    assert payload["size"] == len(ASSET)
    monkeypatch.setattr(sign_release, "load_key", Ed25519PrivateKey.generate)
    with pytest.raises(RuntimeError, match="公钥"):
        sign_release.sign(tmp_path)


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI requires Windows")
def test_disposable_key_protection(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sign_release, "ROOT", tmp_path / "repo")
    public = sign_release.initialize()
    assert sign_release.load_key().public_key().public_bytes_raw().hex() == public
    with pytest.raises(FileExistsError):
        sign_release.initialize()
    assert sign_release.load_key().public_key().public_bytes_raw().hex() == public
    monkeypatch.setattr(sign_release, "ROOT", Path(tmp_path))
    with pytest.raises(RuntimeError, match="仓库外"):
        sign_release.key_path()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PE version resources")
def test_signed_windows_build_in_temporary_directory(tmp_path, monkeypatch):
    # Add a version resource to a disposable bootloader. Never execute the image.
    pyinstaller = pytest.importorskip("PyInstaller")
    from PyInstaller.utils.win32 import versioninfo

    template = (Path(pyinstaller.__file__).parent / "bootloader" /
                "Windows-64bit-intel" / "runw.exe")
    if not template.exists():
        pytest.skip("x64 bootloader unavailable")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sign_release, "ROOT", tmp_path / "repo")
    monkeypatch.setattr(updates, "PUBLIC_KEY", sign_release.initialize())
    version = tuple(map(int, updates.__version__.split("."))) + (0,)
    path = tmp_path / updates.file_name(updates.__version__)
    shutil.copyfile(template, path)
    info = versioninfo.VSVersionInfo(ffi=versioninfo.FixedFileInfo(filevers=version))
    versioninfo.write_version_info_to_executable(str(path), info)
    result = sign_release.sign(tmp_path)
    assert updates.verify_manifest(result.read_bytes())["file"] == path.name
    with pytest.raises(RuntimeError, match="版本"):
        sign_release.verify_exe(path.read_bytes(), "0.0.1")
