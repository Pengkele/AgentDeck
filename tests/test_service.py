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
    assert calls == ["draft", "review"] and not (root / "result.txt").exists()
    snapshot = await request("GET", "state")
    task = snapshot["tasks"][0]
    assert task["plan"] and not task["report"]
    url = f"tasks/{task['id']}/decision"
    decision = {"revision": task["revision"], "action": "approve"}
    await request("POST", url, json=decision)
    await request("POST", url, 409, json=decision)
    await wait_for_stage(host, "awaiting_result")
    assert (root / "result.txt").read_text() == "OK"
    final = await request("GET", "state")
    assert calls == ["draft", "review", "execute", "verify", "report"]
    assert final["usage"][0]["tokens"] == 40
    task = final["tasks"][0]
    assert "验收通过" in task["report"]
    await request("POST", url, json={"revision": task["revision"], "action": "accept"})
    assert (await request("GET", "state"))["tasks"][0]["phase"] == "completed"
    await request("DELETE", "pair")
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
    assert calls == ["draft", "review"] and not (root / "result.txt").exists()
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
