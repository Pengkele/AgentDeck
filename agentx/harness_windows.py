"""Give each CLI its own kill-on-close Windows job before its first instruction."""

import ctypes
from ctypes import wintypes as wt

import psutil


CREATE_SUSPENDED = 0x00000004
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wt.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wt.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wt.DWORD),
        ("SchedulingClass", wt.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", ctypes.c_ulonglong * 6),
        ("MemoryLimits", ctypes.c_size_t * 4),
    ]


_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel.CreateJobObjectW.argtypes = [wt.LPVOID, wt.LPCWSTR]
_kernel.CreateJobObjectW.restype = wt.HANDLE
_kernel.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD]
_kernel.SetInformationJobObject.restype = wt.BOOL
_kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel.OpenProcess.restype = wt.HANDLE
_kernel.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
_kernel.AssignProcessToJobObject.restype = wt.BOOL
_kernel.CloseHandle.argtypes = [wt.HANDLE]
_kernel.CloseHandle.restype = wt.BOOL
_kernel.GetNamedPipeClientProcessId.argtypes = [wt.HANDLE, ctypes.POINTER(wt.ULONG)]
_kernel.GetNamedPipeClientProcessId.restype = wt.BOOL


def client_pid(handle):
    pid = wt.ULONG()
    return pid.value if _kernel.GetNamedPipeClientProcessId(handle, ctypes.byref(pid)) else None


class Job:
    def __init__(self, pid: int):
        self.handle = _kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not _kernel.SetInformationJobObject(
                self.handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limits), ctypes.sizeof(limits),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            process = _kernel.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
            if not process:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                if not _kernel.AssignProcessToJobObject(self.handle, process):
                    raise ctypes.WinError(ctypes.get_last_error())
            finally:
                _kernel.CloseHandle(process)
            psutil.Process(pid).resume()
        except (OSError, psutil.Error):
            self.close()
            raise RuntimeError("不能限制命令行进程树，已停止执行") from None

    def close(self):
        if self.handle:
            _kernel.CloseHandle(self.handle)
            self.handle = None
