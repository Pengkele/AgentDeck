"""Exercise real service dispatch, assignment coverage, display and billing."""

import asyncio
from collections import Counter
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import pytest_asyncio

from agentx import discovery, handoff, harness_discovery, remote, service
from agentx.availability import Unavailable
from agentx.nicknames import nickname


def execution(source, model):
    return dict(harness=source, model=model, effort="low", title="岗位 " + model,
                instructions="只处理本人分工 " + model)


class Project:
    def __init__(self, root):
        self.cwd = root / "work"
        self.cwd.mkdir()
        self.project = discovery.project_id(self.cwd)
        self.host = service.Service(root / "data", lambda _: None, self.run)
        self.host.projects[self.project] = dict(id=self.project, path=str(self.cwd))
        self.host.tools = {tool: dict(canRun=True, id=tool) for tool in ("claude", "codex", "agy")}
        self.engine = self.host.engine
        primary = execution("codex", "chief")
        self.config = dict(
            lead=primary, scout=primary, supervisors=[primary],
            executors=[execution("claude", "a"), execution("claude", "b"),
                       execution("agy", "c"), execution("codex", "d")],
            minutes=5, schedule=dict(unit="off", every=1),
        )
        self.errors = {}
        self.runs = []
        self.events = []
        self.writes = []
        self.hook = None
        self.reject = 0
        self.rework = dict(action="retry", worker=1, text="补充检查")

    async def members(self):
        response = await self.host.team(Mock(match_info={"task": self.tid}))
        return {m["number"]: m for m in json.loads(response.body)["members"] if m["role"] == "executor"}

    async def run(self, *, role, binding, prompt, timeout, cwd):
        assert Path(cwd) == self.cwd
        stage = prompt.splitlines()[0].split()[-1]
        data = json.loads(prompt.splitlines()[-1])
        self.events.append((stage, data))
        if stage == "draft":
            result = dict(outline="更新索引", workers=self.assignments, checks=["内容完整"])
        elif stage == "review":
            result = dict(action="approve", text="方案通过")
        elif stage == "interpret":
            result = dict(headline="优化索引", tradeoff="按分区更新", risk="需核对全部分区")
        elif stage == "execute":
            activity = self.host.snapshot()["tasks"][0]["activity"]
            info = SimpleNamespace(binding=binding, payload=data, activity=activity,
                                   timeout=timeout, members=await self.members(), prompt=prompt)
            self.runs.append(info)
            if len(self.runs) > 70:
                raise AssertionError("unbounded handoff")
            if self.hook:
                await self.hook(info)
            if fault := self.errors.get(binding["model"]):
                raise fault
            self.writes.append((data["number"], activity["number"]))
            result = dict(action="done", text="已接续")
        elif stage == "verify":
            result = dict(results=["FAIL 1 需要补测" if self.reject else "PASS 1 已检查"])
            self.reject = max(0, self.reject - 1)
        elif stage == "rework":
            result = self.rework
        else:
            assert stage == "report"
            result = dict(text="已交付")
        return dict(text=json.dumps(result), tokens=13)

    async def settled(self):
        async with asyncio.timeout(5):
            while self.engine.busy():
                await asyncio.sleep(0)
        return self.engine.tasks()[0]

    async def begin(self):
        self.assignments = [f"索引分区 {n}" for n in range(1, len(self.config["executors"]) + 1)]
        self.engine.save_config(self.project, str(self.cwd), self.config)
        self.tid = self.engine.submit(self.project, "配置索引")["id"]
        self.plan = await self.settled()
        assert self.plan["phase"] == "awaiting_plan"
        assert not self.runs

    def approve(self):
        return self.engine.decide(self.tid, self.plan["revision"], "approve")


@pytest_asyncio.fixture
async def project(tmp_path, monkeypatch):
    monkeypatch.setattr(remote, "provisioned_access", lambda: "")
    project = Project(tmp_path)
    await project.engine.start()
    try:
        yield project
    finally:
        await project.engine.stop()


async def test_partial_work_chain_different_tools_and_rework(project):
    p = project
    p.errors = {"a": Unavailable("quota", tokens=9), "c": Unavailable("connection")}
    p.reject = 1
    marker = p.cwd / "started"

    async def partial(info):
        if len(p.runs) == 1:
            marker.write_text("existing")
            await asyncio.sleep(.01)
        if info.payload.get("handoff"):
            assert "先检查当前工作区" in info.prompt and "有副作用" in info.prompt
            assert marker.read_text() == "existing"
            assert info.payload["instructions"] == p.config["executors"][info.payload["number"] - 1]["instructions"]
    p.hook = partial
    await p.begin()
    # A new project configuration is not a license to switch to unrelated tools.
    p.engine.save_config(p.project, str(p.cwd), p.config | {"executors": [execution("codex", "other")]})
    p.approve()
    final = await p.settled()
    assert final["phase"] == "awaiting_result" and final["plan"] == p.plan["plan"]
    assert final["report"].startswith("验收通过") and "同岗位接替" in final["report"]
    assert [r.binding["model"] for r in p.runs] == ["a", "c", "d", "b", "d", "d", "d"]
    assert p.writes == [(1, 4), (2, 2), (3, 4), (4, 4), (1, 4)]
    assert p.runs[2].timeout < p.runs[0].timeout
    assert p.runs[2].payload["direction"] == "索引分区 1"
    assert p.runs[-1].payload["direction"] == "补充检查"
    assert [r.payload["number"] for r in p.runs] == [1, 1, 1, 2, 3, 4, 1]
    assert all(r.payload["approved"]["workers"] == p.assignments for r in p.runs)
    assert all(len([m for m in r.members.values() if m["state"] == "working"]) == 1 for r in p.runs)
    active = p.runs[2]
    assert active.activity["number"] == 4 and active.activity["assignedNumber"] == 1
    assert active.activity["nickname"] == active.members[4]["nickname"]
    assert active.members[1]["state"] == "skipped"
    assert "额度" in active.members[1]["detail"] and "接替" in active.members[4]["detail"]
    assert "索引分区 1" in active.members[4]["detail"] and "索引分区 4" not in active.members[4]["detail"]
    assert "只处理本人" not in json.dumps(active.members, ensure_ascii=False)
    review = next(e for step, e in p.events if step == "verify")
    assert review["work"][0]["acting"] == 4 and review["work"][0]["worker"] == 1
    fix = next(e for step, e in p.events if step == "rework")
    assert [row["actor"] for row in fix["executorCapabilities"]] == [4, 2, 4, 4]
    assert "沙箱内命令" in fix["executorCapabilities"][0]["capability"]
    assert fix["approved"]["workers"] == p.assignments
    stats = await p.members()
    assert stats[1]["tokens"] == 9 and stats[4]["tokens"] == 52
    assert "tokens" not in stats[3]
    assert stats[2]["calls"] == 1 and stats[4]["calls"] == 4
    assert sum(item["tokens"] for item in p.engine.usage()) == final["tokens"]
    assert "接替" in stats[4]["detail"] and stats[1]["state"] == stats[3]["state"] == "skipped"
    for i in (1, 3, 4):
        assert nickname(p.tid, "executor", i)[0] in final["report"]
    await p.engine.stop()
    await p.engine.start()
    assert await p.members() == stats
    assert p.engine.tasks()[0] == final


async def test_rework_uses_frozen_tools_after_codex_to_claude_handoff(project):
    p = project
    p.config["executors"] = [execution("codex", "a"), execution("claude", "b"), execution("agy", "c")]
    p.errors = {"a": Unavailable("quota")}
    p.reject = 1
    await p.begin()
    p.engine.save_config(p.project, str(p.cwd), p.config | {"executors": [execution("codex", "other")]})
    p.approve()
    final = await p.settled()
    assert final["phase"] == "awaiting_result" and p.writes == [(1, 2), (2, 2), (3, 3), (1, 2)]
    assert all(("executorCapabilities" in data) == (stage == "rework") for stage, data in p.events)
    fix = next(data for stage, data in p.events if stage == "rework")
    rows = fix["executorCapabilities"]
    assert [(r["worker"], r["actor"], r["harness"], r["model"]) for r in rows] == [
        (1, 2, "claude", "b"), (2, 2, "claude", "b"), (3, 3, "agy", "c")
    ]
    assert rows[0]["assignedHarness"] == "codex" and all(r["available"] for r in rows)
    assert "无终端命令" in rows[0]["capability"] and "策略限制" in rows[2]["capability"]
    assert all("能力不足" in call.prompt and "blocked" in call.prompt for call in p.runs)


async def test_no_available_executor_at_rework_waits_without_reporting_completion(project, monkeypatch):
    p = project
    p.reject = 1
    p.rework = dict(action="stop", text="没有可执行复测的成员")
    choose = handoff.Rotation.choose

    def lose_executors_after_work(rotation, members, role, seat, step):
        if step == "verify":
            # Simulate losing every tool after the last successful write.
            for n in range(1, len(members["executor"]) + 1):
                rotation.unavailable["executor", n] = "connection"
        return choose(rotation, members, role, seat, step)

    monkeypatch.setattr(handoff.Rotation, "choose", lose_executors_after_work)
    await p.begin()
    p.approve()
    final = await p.settled()
    assert final["phase"] == "recovering" and not final["report"]
    assert final["recovery"]["stage"] == "verifying" and final["recovery"]["retryAt"]
    assert len(p.runs) == 4 and [stage for stage, _ in p.events[-2:]] == ["verify", "rework"]
    fix = p.events[-1][1]
    rows = fix["executorCapabilities"]
    assert len(rows) == 4 and all(not row["available"] and row["actor"] is None for row in rows)
    assert fix["approved"]["workers"] == p.assignments
    assert fix["evidence"][0][0].startswith("FAIL 1 ")
    assert all(step != "report" for step, _ in p.events)


async def test_maximum_size_same_role_failure_is_finite_without_crossing_roles(project):
    p = project
    p.config["executors"] = [execution("claude", f"writer-{n}") for n in range(32)]
    p.errors = {m["model"]: Unavailable("connection") for m in p.config["executors"]}
    await p.begin()
    p.approve()
    task = await p.settled()
    assert task["phase"] == "recovering" and "同岗位" in task["recovery"]["reason"]
    assert task["recovery"]["stage"] == "executing" and task["recovery"]["retryAt"]
    assert len(p.runs) == 32 and len(set(r.binding["model"] for r in p.runs)) == 32
    assert not p.writes and not any(k == "verify" for k, _ in p.events)
    assert all(m["state"] != "working" for m in (await p.members()).values())
    with pytest.raises(ValueError):
        p.engine.decide(p.tid, task["revision"], "retry")
    assert task["plan"] == p.plan["plan"] and len(p.runs) == 32


async def test_avoid_a_second_cli_call_after_cancel_even_on_late_provider_failure(project):
    p = project
    entered = asyncio.Event()

    async def late(_):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise Unavailable("connection") from None

    p.hook = late
    await p.begin()
    action = p.approve()
    await asyncio.wait_for(entered.wait(), 2)
    p.engine.decide(p.tid, action["revision"], "cancel")
    assert (await p.settled())["phase"] == "cancelled" and len(p.runs) == 1 and not p.writes
    assert not any(m["state"] == "working" for m in (await p.members()).values())


@pytest.mark.parametrize("status,expected", [
    (dict(canRun=False, reason="不可用", unresponsive=True), "awaiting_result"),
    (dict(canRun=False, reason="登录失效"), "failed"),
    (dict(canRun=False, reason="无法确认权限控制"), "failed"),
])
async def test_only_unresponsive_tool_can_be_substituted_before_launch(project, status, expected):
    p = project
    await p.begin()
    p.host.tools["claude"].update(status)
    p.approve()
    result = await p.settled()
    assert result["phase"] == expected
    if expected == "failed":
        assert not p.runs
    else:
        assert Counter(n for n, _ in p.writes) == Counter(range(1, 5))
        assert all(r.binding["harness"] != "claude" for r in p.runs)


async def test_project_must_be_revalidated_on_each_substitution(project):
    p = project
    p.errors["a"] = Unavailable("connection")

    async def removed(_):
        p.host.projects.pop(p.project)
    p.hook = removed
    await p.begin()
    p.approve()
    final = await p.settled()
    assert final["phase"] == "failed" and "项目已移动" in final["report"]
    assert len(p.runs) == 1 and not p.writes


async def test_same_tool_other_model_before_identical_model_and_step_ownership(project):
    p = project
    p.config["executors"] = [execution("claude", model) for model in ("a", "a", "b")]
    p.errors["a"] = Unavailable("quota")
    await p.begin()
    p.approve()
    final = await p.settled()
    assert final["phase"] == "awaiting_result"
    assert [r.binding["model"] for r in p.runs] == ["a", "b", "a", "b", "b"]
    assert p.writes == [(1, 3), (2, 3), (3, 3)]


@pytest.mark.parametrize("version,reason,expected", [
    ("permission denied", "", False),
    ("unknown command", "", False),
    (None, "登录失效", False),
    (None, "", True),
])
def test_probe_failure_requires_confirmed_timeout(monkeypatch, tmp_path, version, reason, expected):
    def respond(*args, **kwargs):
        if version is None:
            raise subprocess.TimeoutExpired("command", 12)
        return SimpleNamespace(stdout=version.encode())

    monkeypatch.setattr(harness_discovery, "executable", lambda _: tmp_path / "unused.exe")
    monkeypatch.setattr(harness_discovery, "_claude", lambda _: ({}, "", reason, []))
    monkeypatch.setattr(subprocess, "run", respond)
    item = harness_discovery._inspect("claude")
    assert item["unresponsive"] is expected and not item["canRun"]
