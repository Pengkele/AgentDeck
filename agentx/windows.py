"""Per-user Windows installation and supervision for the frozen AgentX executable."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
import time

from agentx import __version__


def _version(value: str) -> tuple[int, ...]:
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}", value):
        raise ValueError("Invalid version")
    parts = tuple(map(int, value.split(".")))
    if max(parts) > 65535:
        raise ValueError("Version exceeds Windows file version range")
    return parts


@dataclass(frozen=True)
class Build:
    version: str
    sha256: str

    def __post_init__(self):
        _version(self.version)
        if not re.fullmatch(r"[a-f0-9]{64}", self.sha256):
            raise ValueError("Invalid release digest")

    def archive(self, root: Path) -> Path:
        return root / "versions" / self.version / "AgentX.exe"


@dataclass(frozen=True)
class Release:
    active: Build
    previous: Build | None = None
    pending: Build | None = None

    @property
    def target(self):
        return self.pending or self.active

    @classmethod
    def load(cls, root: Path) -> Release:
        info = json.loads((root / "release.json").read_text(encoding="utf-8"))
        if info.pop("schema") != 1:
            raise ValueError("Unsupported release schema")
        return cls(**{key: Build(**value) if value is not None else None
                      for key, value in info.items()})

    def save(self, root: Path):
        data = json.dumps({"schema": 1, **asdict(self)}, indent=2)
        _write_atomic(root / "release.json", data.encode())


def _write_atomic(path: Path, content: bytes):
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        _replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _replace(temp: Path, target: Path):
    # Windows readers and file scanners can briefly deny FILE_SHARE_DELETE.
    for attempt in range(10):
        try:
            temp.replace(target)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05)


@contextmanager
def _lock(path: Path, wait=False):
    # A locked byte is released by Windows even after an abnormal process exit.
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            else:  # Portable tests
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except OSError:
            if wait:
                raise
            yield False
            return
        yield True


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _copy(source: Path, destination: Path, build: Build):
    if destination.is_file() and _digest(destination) == build.sha256:
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        shutil.copyfile(source, temp)
        if _digest(temp) != build.sha256:
            raise ValueError("Release checksum mismatch")
        _replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)


def _startup(exe: Path | None):
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                          r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
        if exe is None:
            try:
                winreg.DeleteValue(key, "AgentX")
            except FileNotFoundError:
                pass
        else:
            cmd = f'"{exe}" --watch'
            if len(cmd) > 260:
                raise ValueError("Startup path too long")
            winreg.SetValueEx(key, "AgentX", 0, winreg.REG_SZ, cmd)


def _launch(exe: Path, role: str):
    # Each one-file process needs a separate extraction directory, even if its
    # launching installer exits immediately or its supervisor is replaced.
    return subprocess.Popen(
        [str(exe), role], cwd=exe.parent, creationflags=subprocess.CREATE_NO_WINDOW,
        env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def start_upgrade(path: Path) -> subprocess.Popen:
    """Start an already authenticated local release, without a pairing window.

    The caller must verify a trusted publisher, version and payload digest before
    invoking this function. Neither a URL nor an arbitrary client path is safe.
    """
    exe = path.resolve(strict=True)
    if not exe.is_file() or exe.suffix.lower() != ".exe":
        raise ValueError("Expected a Windows installer")
    return _launch(exe, "--upgrade")


def _stage(root: Path, source: Path, version: str, *, prompt=True):
    """Publish only a pending version. The new worker commits on successful bind."""
    with _lock(root / "install.lock", wait=True):
        candidate = Build(version, _digest(source))
        try:
            release = Release.load(root)
        except FileNotFoundError:
            release = Release(candidate)
        if _version(version) < _version(release.target.version):
            raise ValueError("Use --rollback to downgrade")
        archive = candidate.archive(root)
        if archive.exists() and _digest(archive) != candidate.sha256:
            raise ValueError("Version already exists with different contents")
        if version == release.target.version and candidate != release.target:
            raise ValueError("A changed binary needs a new version")
        _copy(source, archive, candidate)
        if release.active != candidate:
            release = replace(release, pending=candidate)
        release.save(root)
        if prompt and not release.pending:
            (root / "data" / "pair.request").touch()
        _enable(root, release.active)


def _enable(root: Path, active: Build):
    exe = active.archive(root)
    if _digest(exe) != active.sha256:
        raise ValueError("Supervisor checksum mismatch")
    _startup(exe)
    (root / "disabled").unlink(missing_ok=True)
    with _lock(root / "watch.lock") as free:
        if not free:
            return
    _launch(exe, "--watch")


def _rollback(root: Path):
    with _lock(root / "install.lock", wait=True):
        release = Release.load(root)
        if not release.previous or release.pending:
            raise ValueError("No prior version available or upgrade in progress")
        replace(release, pending=release.previous).save(root)
        _enable(root, release.active)


def _settle(root: Path, candidate: Build, success: bool):
    with _lock(root / "install.lock", wait=True):
        state = Release.load(root)
        if state.pending != candidate:
            return
        if success and not (root / "disabled").exists():
            _startup(candidate.archive(root))
            Release(candidate, state.active).save(root)
        else:
            replace(state, pending=None).save(root)


def _log(root: Path, message: str):
    # Never persist tokens, project paths, exception messages or QR contents.
    try:
        path = root / "watch.log"
        with path.open("a" if not path.exists() or path.stat().st_size < 256_000 else "w",
                       encoding="utf-8") as log:
            log.write(f"{datetime.now().isoformat(timespec='seconds')} {__version__} {message}\n")
    except OSError:
        pass


def _watch(root: Path):
    with _lock(root / "watch.lock") as owner:
        if not owner:
            return
        delay = 1
        while not (root / "disabled").exists():
            state = Release.load(root)
            target = state.target
            start = time.monotonic()
            try:
                with _lock(root / "worker.lock") as free:
                    if not free:  # A worker may have survived its old supervisor.
                        time.sleep(1)
                        continue
                    # Keep the listener path unchanged across firewall upgrades.
                    worker = root / "AgentX.exe"
                    _copy(target.archive(root), worker, target)
                    handle = _launch(worker, "--worker")
                code = handle.wait()
                _log(root, f"worker {target.version} exited {code}")
            except (OSError, ValueError) as exc:
                _log(root, f"worker {target.version} startup {type(exc).__name__}")
            if (root / "disabled").exists():
                return
            if state.pending:
                # No-op after a healthy worker committed its version. A failure
                # before ready() leaves the previous installation selected.
                _settle(root, target, False)
            if Release.load(root).target != target:
                delay = 1
                continue
            if time.monotonic() - start >= 60:
                delay = 1
            _backoff(root, delay)
            delay = min(delay * 2, 60)


def _backoff(root: Path, seconds: int):
    for _ in range(seconds):
        if (root / "disabled").exists() or Release.load(root).pending:
            return
        time.sleep(1)


async def _serve(root: Path, run):
    from agentx.windows_pair import PairWindow
    candidate = Release.load(root).target
    if candidate.version != __version__:
        return
    pair = PairWindow()
    ready = asyncio.Event()

    def on_ready():
        if not ready.is_set():
            _settle(root, candidate, True)
            ready.set()
            _log(root, "listener ready")

    def stopping():
        return (root / "disabled").exists() or Release.load(root).target != candidate

    service = asyncio.create_task(run(root / "data", pair, on_ready, stopping))
    startup = asyncio.create_task(ready.wait())
    try:
        done, _ = await asyncio.wait([service, startup], timeout=90,
                                     return_when=asyncio.FIRST_COMPLETED)
        if not done:
            raise TimeoutError("AgentX startup timed out")
        await service
    finally:
        for task in (service, startup):
            task.cancel()
        await asyncio.gather(service, startup, return_exceptions=True)
        pair("")


def _startup_loop():
    # Windows creates the asyncio wake-up pipe with a TCP loopback accept.
    # If that handshake stalls, _serve's startup timeout cannot run yet.
    # This process has no service threads or CLI jobs at this point. Restore
    # the socket defaults before starting any application work.
    previous = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(8 if previous is None else min(8, previous))
        try:
            return asyncio.new_event_loop()
        except TimeoutError:
            return asyncio.new_event_loop()
    finally:
        socket.setdefaulttimeout(previous)


def _worker(root: Path):
    with _lock(root / "worker.lock", wait=True):
        if (root / "disabled").exists():
            return
        from agentx.service import run
        # Do not leak the frozen application's DLL search path to harnesses.
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)
        with asyncio.Runner(loop_factory=_startup_loop) as runner:
            runner.run(_serve(root, run))


def _uninstall(root: Path):
    with _lock(root / "install.lock", wait=True):
        (root / "disabled").touch()
        (root / "data" / "pair.request").unlink(missing_ok=True)
        _startup(None)
    # Leave mutable data intact. A locked file can belong to an agent finishing
    # work. Never terminate it or recursively delete the installation directory.
    with _lock(root / "watch.lock", wait=True), _lock(root / "worker.lock", wait=True):
        for exe in [root / "AgentX.exe", *(root / "versions").glob("*/AgentX.exe")]:
            if exe.parent != root and not re.fullmatch(r"\d+\.\d+\.\d+", exe.parent.name):
                continue
            if exe.name == "AgentX.exe" and exe.is_file() and not exe.is_symlink():
                if exe.resolve() == root.resolve() / exe.relative_to(root):
                    exe.unlink()
        (root / "release.json").unlink(missing_ok=True)


async def _self_test():
    """Exercise the frozen imports, TLS identity and database without listening."""
    import tkinter
    from agentx.service import Service
    from agentx.windows_pair import matrix
    if tkinter.TkVersion < 8.6 or not matrix("x" * 520):
        return 1
    with TemporaryDirectory() as name:
        service = Service(Path(name), lambda _: None)
        try:
            service.application()
            return int(service.snapshot()["version"] != __version__)
        finally:
            await service.engine.stop()


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        # Packaging smoke test. No network, GUI, registry or persistent state.
        try:
            with asyncio.Runner(loop_factory=_startup_loop) as runner:
                return runner.run(_self_test())
        except Exception:
            return 1
    if not getattr(sys, "frozen", False) or sys.platform != "win32":
        raise RuntimeError("Use python -m agentx for development")
    root = Path(os.environ["LOCALAPPDATA"]) / "AgentX"
    (root / "data").mkdir(parents=True, exist_ok=True)
    try:
        if argv == ["--watch"]:
            _watch(root)
        elif argv == ["--worker"]:
            _worker(root)
        elif argv == ["--uninstall"]:
            _uninstall(root)
        elif argv == ["--rollback"]:
            _rollback(root)
        elif argv in ([], ["--upgrade"]):
            _stage(root, Path(sys.executable), __version__, prompt=not argv)
        else:
            return 2
    except Exception as exc:
        _log(root, f"{argv[0] if argv else 'install'} failed {type(exc).__name__}")
        if argv in ([], ["--rollback"], ["--uninstall"]):
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, "操作未完成，请检查版本及 %LOCALAPPDATA%\\AgentX\\watch.log。",
                "AgentX", 0x30)
        return 1
    return 0
