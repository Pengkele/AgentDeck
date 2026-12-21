"""Lifecycle tests use fake executables, a temp directory and no registry/network."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentx import windows as win
from agentx.windows_pair import matrix


@pytest.fixture
def host(tmp_path, monkeypatch):
    root = tmp_path / "测试 用户" / "AgentX"
    (root / "data").mkdir(parents=True)
    startup, launches = [], []
    monkeypatch.setattr(win, "_startup", startup.append)
    monkeypatch.setattr(win, "_launch", lambda file, role: launches.append((file, role)))
    monkeypatch.setattr(win, "__version__", "2.0.0")

    def install(version="2.0.0", content=None, **options):
        path = tmp_path / "download.exe"
        path.write_bytes(content or version.encode())
        win._stage(root, path, version, **options)
        return win.Release.load(root)

    return SimpleNamespace(root=root, startup=startup, launches=launches, install=install)


def test_first_install_and_reopen_request_only_one_pairing(host):
    first = host.install()
    marker = host.root / "data" / "pair.request"
    assert marker.read_bytes() == b""
    marker.unlink()
    assert host.install() == first
    assert marker.exists()
    assert host.startup == [first.active.archive(host.root)] * 2
    assert host.launches[-1] == (host.startup[-1], "--watch")
    assert first.previous is first.pending is None
    with win._lock(host.root / "watch.lock") as owner:
        assert owner
        win._watch(host.root)
        assert len(host.launches) == 2


def test_verified_upgrade_launches_locally_without_prompt(host):
    release = host.install()
    exe = release.active.archive(host.root)
    win.start_upgrade(exe)
    assert host.launches[-1] == (exe.resolve(), "--upgrade")
    with pytest.raises(ValueError):
        win.start_upgrade(host.root / "release.json")


def test_version_order_immutability_and_rollback(host):
    v1 = host.install("2.9.9").active
    marker = host.root / "data" / "pair.request"
    marker.unlink()
    db = host.root / "data" / "db"
    db.write_bytes(b"existing")
    state = host.install("2.10.0")
    assert not marker.exists() and state.active == v1
    assert state.pending.version == "2.10.0"
    assert host.startup[-1] == v1.archive(host.root)
    win._settle(host.root, state.pending, True)
    assert win.Release.load(host.root) == win.Release(state.pending, v1)
    assert host.startup[-1] == state.pending.archive(host.root)
    with pytest.raises(ValueError, match="rollback"):
        host.install("2.9.9")
    with pytest.raises(ValueError, match="different contents"):
        host.install("2.10.0", b"changed")
    win._rollback(host.root)
    assert win.Release.load(host.root).pending == v1
    win._settle(host.root, v1, True)
    assert win.Release.load(host.root) == win.Release(v1, state.pending)
    assert db.read_bytes() == b"existing"


@pytest.mark.parametrize("corrupt", [False, True])
def test_failed_candidate_rolls_back_and_preserves_stable_listener(host, monkeypatch, corrupt):
    stable = host.install()
    candidate = host.install("2.1.0").pending
    if corrupt:
        candidate.archive(host.root).write_bytes(b"corrupt")
    starts = []

    def launch(file, role):
        assert role == "--worker" and file == host.root / "AgentX.exe"
        starts.append(file.read_text())
        if starts[-1] == "2.0.0":
            (host.root / "disabled").touch()
        return SimpleNamespace(wait=lambda: 1)

    monkeypatch.setattr(win, "_launch", launch)
    win._watch(host.root)
    assert starts == (["2.0.0"] if corrupt else ["2.1.0", "2.0.0"])
    assert win.Release.load(host.root) == stable


def test_crash_restarts_with_capped_backoff(host, monkeypatch):
    host.install()
    delays = []

    def wait(root, delay):
        delays.append(delay)
        if len(delays) == 9:
            (host.root / "disabled").touch()

    monkeypatch.setattr(win, "_backoff", wait)
    monkeypatch.setattr(win, "_launch", lambda *args: SimpleNamespace(wait=lambda: 1))
    win._watch(host.root)
    assert delays == [1, 2, 4, 8, 16, 32, 60, 60, 60]


def test_upgrade_interrupts_backoff_and_does_not_spawn_another_supervisor(host, monkeypatch):
    host.install()
    with win._lock(host.root / "watch.lock") as owner:
        assert owner
        host.install("2.1.0")
        assert len(host.launches) == 1
    monkeypatch.setattr(win.time, "sleep", lambda delay: pytest.fail("unexpected delay"))
    win._backoff(host.root, 60)


@pytest.mark.asyncio
async def test_ready_promotes_only_once_and_switch_requests_cooperative_stop(host, monkeypatch):
    stable = host.install()
    upgrade = host.install("2.1.0").pending
    monkeypatch.setattr(win, "__version__", "2.1.0")

    async def run(data_dir, show_pair, ready, stopping):
        assert data_dir == host.root / "data"
        assert not stopping()
        assert win.Release.load(host.root).active == stable.active
        ready()
        ready()
        assert win.Release.load(host.root).active == upgrade
        assert not stopping()
        host.install("2.1.1")
        assert stopping()

    await win._serve(host.root, run)
    assert host.startup.count(upgrade.archive(host.root)) == 2


@pytest.mark.asyncio
async def test_service_pair_request_and_upgrade_shutdown_are_connected(host, monkeypatch):
    from agentx import service, windows_pair

    host.install()
    events = []

    class Site:
        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            events.append("bound")

    class Beacon:
        zc = True

        def __init__(self, device):
            pass

        async def publish(self, ips):
            pass

        async def close(self):
            events.append("closed")

    async def scan(self):
        pass

    def display(payload):
        if payload:
            assert json.loads(payload)["urls"][0].startswith("https://192.168.1.8")
            events.append("pair")
            host.install("2.1.0")

    monkeypatch.setattr(service.web, "TCPSite", Site)
    monkeypatch.setattr(service.network, "Beacon", Beacon)
    monkeypatch.setattr(service.network, "addresses", lambda: ["192.168.1.8"])
    monkeypatch.setattr(service.Service, "scan", scan)
    monkeypatch.setattr(windows_pair, "PairWindow", lambda: display)
    await asyncio.wait_for(win._serve(host.root, service.run), timeout=10)
    assert events == ["bound", "pair", "closed"]
    assert not (host.root / "data" / "pair.request").exists()
    assert win.Release.load(host.root).pending.version == "2.1.0"


def test_uninstall_unregisters_and_keeps_mutable_state(host):
    stable = host.install()
    data = host.root / "data" / "user.db"
    data.touch()
    win._uninstall(host.root)
    assert host.startup[-1] is None
    assert data.exists() and (host.root / "disabled").exists()
    assert not stable.active.archive(host.root).exists()
    assert not (host.root / "data" / "pair.request").exists()


@pytest.mark.parametrize("bad", ["../x", "0.1", "02.3.3", "70000.0.0", "2.0.0-dev"])
def test_version_cannot_escape_archive_directory(bad):
    with pytest.raises(ValueError):
        win.Build(bad, "f" * 64).archive(Path("agentx"))


def test_pairing_matrix_margin_and_payload():
    image = matrix('{"name":"电脑","pair":"' + "x" * 520 + '"}')
    assert all(len(row) == len(image) for row in image)
    assert any(any(row) for row in image)
    assert all(not any(row) for row in image[:4] + image[-4:])


@pytest.mark.parametrize("failures", [0, 1, 2])
def test_wake_pipe_timeout_is_bounded_before_listener_start(monkeypatch, failures):
    initial = win.socket.getdefaulttimeout()
    timeouts = []

    def create():
        timeouts.append(win.socket.getdefaulttimeout())
        if len(timeouts) <= failures:
            raise TimeoutError
        return "new-loop"

    monkeypatch.setattr(win.asyncio, "new_event_loop", create)
    if failures < 2:
        assert win._startup_loop() == "new-loop"
    else:
        with pytest.raises(TimeoutError):
            win._startup_loop()
    assert timeouts == [8] * min(2, failures + 1)
    assert win.socket.getdefaulttimeout() == initial


def test_worker_loop_restores_socket_defaults_before_any_jobs():
    initial = win.socket.getdefaulttimeout()

    async def check():
        assert win.socket.getdefaulttimeout() == initial
        await asyncio.sleep(0)

    with asyncio.Runner(loop_factory=win._startup_loop) as runner:
        runner.run(check())
