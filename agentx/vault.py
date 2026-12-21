"""Small Windows Credential Manager adapter for current-user, machine-local secrets."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
import sys


class _Credential(ct.Structure):
    _fields_ = [
        ("Flags", wt.DWORD), ("Type", wt.DWORD), ("TargetName", wt.LPWSTR),
        ("Comment", wt.LPWSTR), ("LastWritten", wt.FILETIME),
        ("CredentialBlobSize", wt.DWORD), ("CredentialBlob", ct.c_void_p),
        ("Persist", wt.DWORD), ("AttributeCount", wt.DWORD), ("Attributes", ct.c_void_p),
        ("TargetAlias", wt.LPWSTR), ("UserName", wt.LPWSTR),
    ]


_GENERIC = 1
_LOCAL_MACHINE = 2
_NOT_FOUND = 1168
if sys.platform == "win32":
    _api = ct.WinDLL("Advapi32.dll", use_last_error=True)
    _api.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ct.POINTER(ct.POINTER(_Credential))]
    _api.CredReadW.restype = wt.BOOL
    _api.CredFree.argtypes = [ct.c_void_p]
    _api.CredFree.restype = None
    _api.CredWriteW.argtypes = [ct.POINTER(_Credential), wt.DWORD]
    _api.CredWriteW.restype = wt.BOOL
    _api.CredDeleteW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD]
    _api.CredDeleteW.restype = wt.BOOL


def read(target: str) -> bytes | None:
    if sys.platform != "win32":
        return None
    value = ct.POINTER(_Credential)()
    if not _api.CredReadW(target, _GENERIC, 0, ct.byref(value)):
        code = ct.get_last_error()
        if code == _NOT_FOUND:
            return None
        raise ct.WinError(code)
    try:
        return ct.string_at(value.contents.CredentialBlob, value.contents.CredentialBlobSize)
    finally:
        _api.CredFree(value)


def write(target: str, value: bytes):
    if sys.platform != "win32":
        raise OSError("Windows credential manager unavailable")
    data = ct.create_string_buffer(value)
    credential = _Credential(Type=_GENERIC, TargetName=target, UserName="AgentX",
                             CredentialBlobSize=len(value), CredentialBlob=ct.addressof(data),
                             Persist=_LOCAL_MACHINE)
    if not _api.CredWriteW(ct.byref(credential), 0):
        raise ct.WinError(ct.get_last_error())


def delete(target: str):
    if sys.platform == "win32" and not _api.CredDeleteW(target, _GENERIC, 0):
        code = ct.get_last_error()
        if code != _NOT_FOUND:
            raise ct.WinError(code)
