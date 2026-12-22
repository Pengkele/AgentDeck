import asyncio
import json
from pathlib import Path
from unittest.mock import Mock

import aiohttp
from aiohttp import web
import pytest
import pytest_asyncio

from agentx import __version__, discovery, network, service
from agentx.identity import Identity

MEMBER = {"harness": "codex", "model": "example", "effort": "high"}
CONFIG = {
    "lead": MEMBER, "executors": [MEMBER], "supervisors": [MEMBER], "scout": MEMBER,
    "minutes": 5, "schedule": {"unit": "off", "every": 1},
}


@pytest.mark.parametrize("ip,ok", [
    ("8.8.8.8", False), ("192.168.1.5", True), ("172.15.1.5", False),
    ("172.31.1.5", True), ("100.64.0.1", True), ("100.128.0.1", False),
    ("0.0.0.0", False), ("10.3.2.1", True), (None, False)
])
def test_private(ip, ok):
    assert network.private(ip) == ok


def test_pairing_expiry_rotation_and_restart(tmp_path):
    now = [60]
    window = []
    owner = Identity(tmp_path, window.append, lambda: now[0])
    owner.display(["https://10.0.0.1"])
    expired = json.loads(window[-1])
    now[0] += 601
    assert owner.pair(expired["code"]) is None
    owner.expire()
    assert window[-1] == ""
    owner.display(expired["urls"])
    code = json.loads(window[-1])["code"]
    assert owner.pair("错误的密钥") is None
    token = owner.pair(code)
    assert token and not owner.active and owner.pair(code) is None
    second = Identity(tmp_path, window.append)
    assert second.device_id == owner.device_id and second.fingerprint == owner.fingerprint
    assert second.authorized("Bearer " + token)
    assert not any(token.encode() in f.read_bytes() for f in tmp_path.iterdir())
    second.display(expired["urls"])
    assert second.pair(json.loads(window[-1])["code"])
    assert not second.authorized("Bearer " + token)


@pytest_asyncio.fixture
async def phone(tmp_path):
    events = []
    calls = []
    workspace = tmp_path / "Example"
    workspace.mkdir()
    project_id = discovery.project_id(workspace)

    async def runner(*, role, binding, cwd, prompt, timeout):
        assert binding == MEMBER and Path(cwd) == workspace and 0 < timeout <= 300
        step = prompt.splitlines()[0].split()[-1]
        calls.append(step)
        if role == "executor":
            (Path(cwd) / "result.txt").write_text("OK")
        result = {
            "draft": {"outline": "只更新示例文件", "workers": ["写入结果文件"], "checks": ["读取成功"]},
            "review": {"action": "approve", "text": "范围明确"},
            "execute": {"action": "done", "text": "结果已写入"},
            "verify": {"results": ["PASS 1 result.txt 实测 OK"]},
            "report": {"text": "结果已验收"},
            "interpret": {"headline": "写入示例内容", "tradeoff": "只更新一个文件", "risk": "注意兼容性"},
        }
        return {"text": json.dumps(result[step]), "tokens": 8}

    host = service.Service(tmp_path / "state", events.append, runner)
    host.tools = {"codex": dict(id="codex", name="Codex", version="0.1", auth="",
                                models=[dict(id="example", efforts=["high"])],
                                efforts=["high"], canRun=True, reason="")}
    host.projects = {project_id: dict(
        id=project_id, name=workspace.name, path=str(workspace), harnesses=["codex"], updatedAt=1
    )}
    await host.engine.start()
    server = web.AppRunner(host.application(), access_log=None)
    await server.setup()
    await web.TCPSite(server, "127.0.0.1", 0, ssl_context=host.identity.tls).start()
    base = "https://127.0.0.1:" + str(server.addresses[0][1])
    host.identity.display([base])
    qr = json.loads(events[-1])
    pin = aiohttp.Fingerprint(bytes.fromhex(qr["fingerprint"]))
    try:
        async with aiohttp.ClientSession(base_url=base) as client:
            with pytest.raises(aiohttp.ServerFingerprintMismatch):
                await client.get("/v1/state", ssl=aiohttp.Fingerprint(bytes(32)))

            async def request(method, path, expect=200, **kwargs):
                async with client.request(method, "/v1/" + path, ssl=pin, **kwargs) as response:
                    data = await response.json()
                    assert response.status == expect, data
                    return data

            await request("GET", "state", 401)
            await request("POST", "pair", 403, json={"code": ""})
            auth = await request("POST", "pair", json={"code": qr["code"], "clientName": "iPhone"})
            assert events[-1] == "" and auth["deviceId"] == qr["deviceId"]
            await request("POST", "pair", 403, json={"code": qr["code"]})
            client.headers["Authorization"] = "Bearer " + auth["token"]
            yield host, request, project_id, workspace, calls
    finally:
        await server.cleanup()
        await host.engine.stop()


async def wait_for_stage(host, phase):
    async with asyncio.timeout(3):
        while host.engine.tasks()[0]["phase"] != phase:
            if host.engine.tasks()[0]["phase"] == "failed":
                pytest.fail(host.engine.tasks()[0]["report"])
            await asyncio.sleep(.01)


async def test_git_configuration_over_paired_tls(phone):
    host, request, pid, root, calls = phone
    (root / ".git").mkdir()
    (root / ".git/config").write_text('[remote "origin"]\nurl = https://github.com/example/agent.git\n')
    options = dict(mode="merge", repository="example/agent")
    target = f"projects/{pid}/config"
    await request("PUT", target, 400, json=dict(CONFIG, gitDelivery=dict(options, repository="other/repo")))
    await request("PUT", target, 400, json=dict(CONFIG, gitDelivery=dict(options, command="push")))
    await request("PUT", target, json=dict(CONFIG, gitDelivery=options))
    state = await request("GET", "state")
    assert state["gitVersion"] == 1 and state["projects"][0]["config"]["gitDelivery"] == options
    await request("PUT", target, 400, json=CONFIG)
    await request("PUT", target, json=dict(CONFIG, gitDelivery=None))
    assert host.engine.config(pid) == CONFIG and not calls


async def test_real_tls_to_decision_and_feedback(phone):
    host, request, pid, root, calls = phone
    config = f"projects/{pid}/config"
    tasks = f"projects/{pid}/tasks"
    initial = await request("GET", "state")
    assert initial["version"] == __version__ and initial["protocolVersion"] == 1
    assert initial["projects"][0]["config"] is None
    await request("POST", tasks, 400, json={"goal": "执行"})
    await request("PUT", config, json=CONFIG)
    await request("POST", tasks, json={"goal": "执行"})
    await wait_for_stage(host, "awaiting_plan")
    assert calls == ["draft", "review", "interpret"] and not (root / "result.txt").exists()
    snapshot = await request("GET", "state")
    task = snapshot["tasks"][0]
    assert task["plan"] and not task["report"]
    roster_path = f"tasks/{task['id']}/team"
    team = await request("GET", roster_path)
    assert team["taskId"] == task["id"] and team["revision"] == task["revision"]
    assert len(team["members"]) == 5 and "members" not in task
    assert task["brief"]["stage"] == "plan" and task["brief"]["passes"] == 1
    assert all(isinstance(m["costume"], int) for m in team["members"])
    names = {(m["role"], m["number"]): m["nickname"] for m in team["members"]}
    assert len(set(names.values())) == 5 and all(m["nameCategory"] for m in team["members"])
    assert task["tokenBreakdown"] and all(
        row["nickname"] == names[row["role"], row["number"]] for row in task["tokenBreakdown"]
    )
    assert not any(field in member for member in team["members"] for field in ("prompt", "instructions", "cwd"))
    await request("GET", "tasks/invalid/team", 404)
    await request("GET", "tasks/00000000-0000-4000-8000-000000000000/team", 404)
    await request("POST", roster_path, 405)
    url = f"tasks/{task['id']}/decision"
    decision = {"revision": task["revision"], "action": "approve"}
    await request("POST", url, json=decision)
    await request("POST", url, 409, json=decision)
    await wait_for_stage(host, "awaiting_result")
    assert (root / "result.txt").read_text() == "OK"
    final = await request("GET", "state")
    assert calls == ["draft", "review", "interpret", "execute", "verify", "report", "interpret"]
    assert final["tasks"][0]["brief"]["stage"] == "result"
    assert final["usage"][0]["tokens"] == 56
    task = final["tasks"][0]
    assert "验收通过" in task["report"]
    await request("POST", url, json={"revision": task["revision"], "action": "accept"})
    assert (await request("GET", "state"))["tasks"][0]["phase"] == "completed"
    closed = await request("GET", roster_path)
    assert {(m["role"], m["number"]): m["nickname"] for m in closed["members"]} == names
    assert all(m["state"] != "working" for m in closed["members"])
    await request("DELETE", "pair")
    await request("GET", roster_path, 401)
    await request("GET", "state", 401)


async def test_replacing_directory_invalidates_authorization(phone):
    host, request, pid, root, calls = phone
    await request("PUT", f"projects/{pid}/config", json=CONFIG)
    await request("POST", f"projects/{pid}/tasks", json={"goal": "测试"})
    await wait_for_stage(host, "awaiting_plan")
    root.rename(root.with_name("old"))
    root.mkdir()
    task = host.engine.tasks()[0]
    await request("POST", f"tasks/{task['id']}/decision",
                  json={"revision": task["revision"], "action": "approve"})
    await wait_for_stage(host, "failed")
    assert calls == ["draft", "review", "interpret"] and not (root / "result.txt").exists()
    await request("PUT", f"projects/{pid}/config", 404, json=CONFIG)


async def test_no_direct_commands_or_paths(phone):
    host, request, pid, root, calls = phone
    config = f"projects/{pid}/config"
    await request("PUT", "projects/unknown/config", 404, json=CONFIG)
    await request("PUT", config, 400, json=dict(CONFIG, cwd=str(root)))
    for invalid in (dict(MEMBER, model="--help"), dict(MEMBER, effort="unsupported"),
                    dict(MEMBER, harness="custom"), dict(MEMBER, exe="untrusted")):
        await request("PUT", config, 400, json=dict(CONFIG, lead=invalid))
    await request("PUT", config, 400, data=b"invalid")
    await request("POST", "exec", 404, json={"cmd": "example"})
    assert not calls


async def test_update_requires_idle_and_valid_release(phone, monkeypatch, tmp_path):
    host, request, _, _, _ = phone
    launch = Mock()
    launch.return_value.wait.return_value = 0
    monkeypatch.setattr(service.windows, "start_upgrade", launch)
    monkeypatch.setattr(service.sys, "frozen", True, raising=False)
    version = "2.1.0"

    async def valid(directory, selected):
        assert directory == host.directory / "downloads" and selected == version
        return tmp_path / "signed.exe"

    async def invalid(*_):
        raise RuntimeError("签名错误")

    monkeypatch.setattr(service.updates, "stage", invalid)
    await request("POST", "update", 502, json={"version": version})
    assert not launch.called and not host.draining
    monkeypatch.setattr(service.updates, "stage", valid)
    await request("POST", "update", json={"version": version})
    launch.assert_called_once_with(tmp_path / "signed.exe")
    assert host.draining


async def test_large_roster_and_legacy_overwrite_protection(phone):
    host, request, pid, *_ = phone
    endpoint = f"projects/{pid}/config"
    detail = dict(MEMBER, title="回归测试", instructions="验证" * 500)
    team = dict(CONFIG, lead=detail, coLeads=[detail]*31, scout=detail, additionalScouts=[detail]*31,
                supervisors=[detail]*32, executors=[detail]*32, acceptors=[detail]*32)
    await request("PUT", endpoint, json=team)
    result = await request("GET", "state")
    assert result["teamVersion"] == 3 and result["projects"][0]["config"] == team
    await request("PUT", endpoint, 400, json=CONFIG)
    await request("PUT", endpoint, 400, json=dict(team, coLeads=[MEMBER]*32))
    await request("PUT", endpoint, 400, json=dict(team, acceptors=[dict(MEMBER, role="executor")]))
    await request("PUT", endpoint, 400, json=dict(team, additionalScouts=[dict(MEMBER, title="\n")]))
    await request("PUT", endpoint, json=dict(CONFIG, coLeads=[], additionalScouts=[], acceptors=[]))
    assert host.engine.config(pid)["acceptors"] == []


async def test_relay_enable_from_trusted_phone_restart_disable_revoke(phone, monkeypatch):
    from agentx import remote
    host, request, *_ = phone
    access = "A" * 43
    vault = {remote.SITE_CREDENTIAL: access.encode()}
    workers = []
    monkeypatch.setattr(remote.vault, "read", vault.get)
    monkeypatch.setattr(remote.vault, "write", vault.__setitem__)
    monkeypatch.setattr(remote.vault, "delete", lambda key: vault.pop(key, None))

    class Stub:
        def __init__(self, directory, device_id, seed, credential, port, fingerprint, *, roaming=False):
            assert not roaming
            assert credential == access and len(seed) == 32 and fingerprint == host.identity.fingerprint
            self.stopped, self.status = asyncio.Event(), "online"
            workers.append(self)

        def stop(self):
            self.stopped.set()

        async def run(self):
            await self.stopped.wait()

    async def check(value):
        if value != access:
            raise ValueError("站点拒绝")

    monkeypatch.setattr(remote.relay, "Relay", Stub)
    monkeypatch.setattr(remote.relay, "check_access", check)
    assert not host.remote.state()["enabled"]
    await request("PUT", "remote", 400, json={"access": "invalid"})
    await request("PUT", "remote", 400, json={"access": "B"*43})
    assert workers == []
    receipt = await request("PUT", "remote", json={"access": "automatic"})
    assert receipt == {"access": access, "enabled": True}
    state = await request("GET", "state")
    assert state["remote"]["enabled"] and access not in str(state)
    old = host.remote
    await old.shutdown(None)
    assert workers[0].stopped.is_set()
    restored = remote.Remote(host.directory, Identity(host.directory, lambda _: None))
    restored.restore()
    assert restored.state()["enabled"] and len(workers) == 2
    await restored.shutdown(None)
    old.closing = False
    await request("PUT", "remote", json={"access": ""})
    assert not old.state()["enabled"] and old.target not in vault
    await request("PUT", "remote", json={"access": access})
    await request("DELETE", "pair")
    assert workers[-1].stopped.is_set() and old.target not in vault


async def test_relay_pairing_change_during_network_check(phone, monkeypatch):
    from agentx import remote
    host, request, *_ = phone

    async def revoke(_access):
        host.identity.revoke()

    save = Mock()
    monkeypatch.setattr(remote.vault, "write", save)
    monkeypatch.setattr(remote.relay, "check_access", revoke)
    await request("PUT", "remote", 400, json={"access": "x"*43})
    assert not save.called and not host.remote.state()["enabled"]


async def test_encrypted_secondary_switch_is_pair_bound_and_has_no_user_url(phone, monkeypatch):
    from agentx import remote
    host, request, *_ = phone
    storage = {}
    monkeypatch.setattr(remote.vault, "read", storage.get)
    monkeypatch.setattr(remote.vault, "write", storage.__setitem__)
    monkeypatch.setattr(remote.vault, "delete", lambda key: storage.pop(key, None))

    async def passive(worker):
        await worker._stop.wait()

    monkeypatch.setattr(remote.stream.Stream, "run", passive)
    await request("PUT", "stream", 401, headers={"Authorization": "Bearer invalid"}, json={"enabled": True})
    for bad in [{"enabled": "true"}, {"enabled": 1}, {"enabled": None}, {},
                {"access": "automatic"}, {"enabled": True, "url": "https://invalid.example/"}]:
        await request("PUT", "stream", 400, json=bad)
    assert not storage and not host.remote.stream
    assert await request("PUT", "stream", json={"enabled": True}) == {"enabled": True}
    active = host.remote.stream
    assert active and not host.remote.worker
    assert (await request("GET", "state"))["remote"]["streamEnabled"]
    await request("PUT", "stream", json={"enabled": False})
    assert active._stop.is_set() and not storage and not host.remote.stream
    await request("PUT", "stream", json={"enabled": True})
    await request("DELETE", "pair")
    assert not storage and not host.remote.stream
