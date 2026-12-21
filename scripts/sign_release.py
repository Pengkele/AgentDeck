"""Local Windows maintainer tool. Run from the repo with -m scripts.sign_release."""

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agentx import updates


ROOT = Path(__file__).resolve().parents[1]


def _dpapi(raw: bytes, *, protect: bool) -> bytes:
    """User-bound DPAPI, no local-machine flag and no interactive fallback."""
    if sys.platform != "win32":
        raise RuntimeError("仅支持 Windows 发行环境。")

    class Blob(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    crypto = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    call = crypto.CryptProtectData if protect else crypto.CryptUnprotectData
    call.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                     ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob)]
    call.restype = ctypes.c_int
    buf = ctypes.create_string_buffer(raw, len(raw))
    src, dst = Blob(len(raw), ctypes.addressof(buf)), Blob()
    try:
        if not call(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):
            raise OSError("无法使用当前 Windows 用户的 DPAPI。")
        return ctypes.string_at(dst.data, dst.length)
    finally:
        ctypes.memset(src.data, 0, src.length)
        if dst.data:
            ctypes.memset(dst.data, 0, dst.length)
            kernel.LocalFree(dst.data)


def key_path() -> Path:
    directory = (Path(os.environ["LOCALAPPDATA"]) / "AgentX-Release").resolve()
    path = directory / "signing.dpapi"
    if directory.is_relative_to(ROOT) or path.is_symlink():
        raise RuntimeError("密钥必须单独保存在仓库外。")
    return path


def initialize() -> str:
    path = key_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    protected = _dpapi(key.private_bytes_raw(), protect=True)
    with path.open("xb") as handle:  # Never overwrite an existing signing key.
        handle.write(protected)
        handle.flush()
        os.fsync(handle.fileno())
    return key.public_key().public_bytes_raw().hex()


def load_key() -> Ed25519PrivateKey:
    protected = key_path().read_bytes()
    return Ed25519PrivateKey.from_private_bytes(_dpapi(protected, protect=False))


def verify_exe(blob: bytes, version: str):
    # pefile is a Windows build dependency of PyInstaller, never shipped to clients.
    import pefile
    with pefile.PE(data=blob, fast_load=True) as exe:
        exe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        info = exe.VS_FIXEDFILEINFO[0]
        actual = (info.FileVersionMS >> 16, info.FileVersionMS & 65535,
                  info.FileVersionLS >> 16, info.FileVersionLS & 65535)
        if exe.FILE_HEADER.Machine != 0x8664 or actual != (*map(int, version.split(".")), 0):
            raise RuntimeError("发行文件的架构或版本与服务不一致。")


def sign(directory: Path) -> Path:
    version = updates.__version__
    name = updates.file_name(version)
    path = directory / name
    if path.is_symlink() or not 0 < path.stat().st_size <= updates.MAX_FILE:
        raise RuntimeError("发行文件无效。")
    blob = path.read_bytes()
    verify_exe(blob, version)
    key = load_key()
    if key.public_key().public_bytes_raw().hex() != updates.PUBLIC_KEY:
        raise RuntimeError("本机发行密钥与程序中的公钥不匹配。")
    payload = dict(schema=1, platform="windows-x64", protocol=updates.PROTOCOL,
                   version=version, file=name, size=len(blob), sha256=hashlib.sha256(blob).hexdigest())
    signature = key.sign(updates.signed_bytes(payload)).hex()
    manifest = json.dumps(dict(payload=payload, signature=signature), indent=2).encode() + b"\n"
    updates.verify_manifest(manifest)
    target = directory / updates.MANIFEST
    if target.is_symlink():
        raise RuntimeError("签名清单路径无效。")
    target.write_bytes(manifest)
    return target


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["init-key", "public-key", "sign"])
    args = cli.parse_args()
    try:
        if args.action == "init-key":
            print(initialize())
        elif args.action == "public-key":
            print(load_key().public_key().public_bytes_raw().hex())
        else:
            print(sign(ROOT / "dist"))
    except FileExistsError:
        cli.error("已有本机发行密钥，拒绝覆盖。")
    except (KeyError, ValueError, OSError, AttributeError, IndexError, RuntimeError):
        cli.error("操作失败，请核对发行用户、文件架构、版本、公钥和密钥文件。")


if __name__ == "__main__":
    main()
