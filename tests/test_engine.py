"""Run the real state machine and a local SQLite DB. No CLI or account is used."""

import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import pytest_asyncio

from agentx import engine, prompts


def binding(model):
    return {"harness": "codex", "model": model, "effort": ""}


def team(workers=1, reviewers=1, unit="off"):
    return {
        "lead": binding("lead"), "scout": binding("scout"),
        "executors": [binding(f"worker{i + 1}") for i in range(workers)],
        "supervisors": [binding(f"reviewer{i + 1}") for i in range(reviewers)],
        "schedule": {"unit": unit, "every": 1}, "minutes": 5,
    }


class Script:
    def __init__(self):
        self.calls = []
        self.replies = {}

    @property
    def steps(self):
        return [c.step for c in self.calls]

    async def __call__(self, *, role, binding, cwd, project_id, prompt, timeout):
        lines = prompt.splitlines()
        step = lines[0].split()[-1]
        payload = json.loads(lines[-1])
        self.calls.append(SimpleNamespace(step=step, role=role, model=binding["model"], cwd=cwd, project=project_id,
                                          payload=payload, timeout=timeout))
        fallback = {
            "survey": "SUGGEST 新提案", "screen": "APPROVE 合适", "review": "APPROVE 符合",
            "draft": {"outline": "方案和范围", "workers": ["实现"] * payload.get("workerCount", 1),
                      "checks": ["可构建", "单测"]},
            "execute": "DONE 已执行", "resolve": "RETRY 指导",
            "verify": "PASS 1 构建成功\nPASS 2 运行 20 例通过",
            "rework": "RETRY 1 修复", "report": "负责人反馈",
        }
        queue = self.replies.get(step)
        reply = queue.pop(0) if queue else fallback[step]
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            reply = await reply()
        if not isinstance(reply, str):
            reply = json.dumps(reply)
        return {"text": reply, "tokens": None}


async def settle(service):
    async with asyncio.timeout(3):
        while service.busy():
            await asyncio.sleep(0)
    return next(iter(service.tasks()), None)


def decide(service, task, action, note=""):
    return service.decide(task["id"], task["revision"], action, note)


@pytest_asyncio.fixture
async def lab(tmp_path):
    cli = Script()
    service = engine.Engine(tmp_path / "service.sqlite", cli)
    await service.start()
    root = str(tmp_path.resolve())
    service.save_config("p", root, team())
    try:
        yield service, cli, root
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_two_human_gates_and_frozen_bindings(lab):
    service, cli, root = lab
    service.save_config("p", root, team(workers=2, reviewers=2))
    cli.replies["review"] = ["REVISE 补充验收"]
    pending = service.submit("p", "  修复  ")
    assert pending["goal"] == "修复" and pending["phase"] == "planning"
    with pytest.raises(ValueError):
        decide(service, pending, "approve")
    plan = await settle(service)
    assert cli.steps == ["draft", "review", "review"] * 2
    assert cli.calls[3].payload["objections"] == ["补充验收"]
    assert plan["phase"] == "awaiting_plan" and "worker2" in plan["plan"]
    assert plan["report"] == ""
    with pytest.raises(ValueError):
        decide(service, pending, "approve")
    with pytest.raises(ValueError):
        service.submit("p", "重复")
    service.save_config("p", root, team())
    assert service.config("p") == team()
    decide(service, plan, "approve")
    with pytest.raises(ValueError):
        decide(service, plan, "approve")
    report = await settle(service)
    assert report["phase"] == "awaiting_result" and "负责人反馈" in report["report"]
    assert "监督 2" in report["report"] and "运行 20 例" in report["report"]
    assert [c.model for c in cli.calls[6:]] == ["worker1", "worker2", "reviewer1", "reviewer2", "lead"]
    assert {c.cwd for c in cli.calls} == {root}
    assert {c.project for c in cli.calls} == {"p"}
    assert all(0 < c.timeout <= 300 for c in cli.calls)
    assert all((c.role == "executor") == (c.step == "execute") for c in cli.calls)
    assert cli.calls[7].payload["work"][0]["text"] == "已执行"
    assert decide(service, report, "accept")["phase"] == "completed"
    service.submit("p", "新任务")
    assert (await settle(service))["phase"] == "awaiting_plan"


@pytest.mark.asyncio
async def test_revision_requires_feedback_and_fresh_approval(lab):
    service, cli, root = lab
    service.submit("p", "目标")
    plan = await settle(service)
    with pytest.raises(ValueError):
        decide(service, plan, "revise", "   ")
    config = team()
    config["lead"] = binding("another")
    service.save_config("p", root, config)
    decide(service, plan, "revise", "改方案")
    updated = await settle(service)
    assert updated["round"] == 2 and cli.calls[-2].model == "another"
    assert cli.calls[-2].payload["priorRound"]["feedback"] == "改方案"
    assert cli.calls[-1].payload["priorRound"]["feedback"] == "改方案"
    assert cli.calls[-1].payload["executors"] == config["executors"]
    assert cli.steps.count("execute") == 0
    decide(service, updated, "approve")
    report = await settle(service)
    decide(service, report, "revise", "再来一轮")
    revised = await settle(service)
    assert revised["round"] == 3 and revised["phase"] == "awaiting_plan"
    assert cli.calls[-2].payload["priorRound"]["report"] == report["report"]
    assert cli.steps.count("execute") == 1
    cancelled = decide(service, revised, "cancel")
    with pytest.raises(ValueError):
        decide(service, cancelled, "approve")


@pytest.mark.asyncio
async def test_blocker_then_targeted_rework_all_reviewers_reverify(lab):
    service, cli, root = lab
    service.save_config("p", root, team(workers=2, reviewers=2))
    cli.replies["execute"] = ["BLOCKED 缺少方案细节"]
    cli.replies["verify"] = ["PASS 1 证据一\nPASS 2 证据二", "PASS 1 证据一\nFAIL 2 测试失败"]
    cli.replies["rework"] = [{"action": "retry", "worker": 2, "text": "修测试"}]
    service.submit("p", "实现")
    decide(service, await settle(service), "approve")
    report = await settle(service)
    assert report["report"].startswith("验收通过")
    assert cli.steps[-1] == "report"
    assert cli.steps.count("verify") == 4 and cli.steps.count("resolve") == 1
    assert [(c.model, c.payload["direction"]) for c in cli.calls if c.step == "execute"] == [
        ("worker1", "实现"), ("worker1", "指导"), ("worker2", "实现"), ("worker2", "修测试")
    ]
    assert "测试失败" in next(c for c in cli.calls if c.step == "rework").payload["evidence"][1][1]


@pytest.mark.asyncio
async def test_failed_checks_never_report_green_even_after_retry_limit(lab):
    service, cli, _ = lab
    cli.replies["verify"] = ["FAIL 1 无法验证\nFAIL 2 失败"] * 20
    service.submit("p", "实现")
    decide(service, await settle(service), "approve")
    report = await settle(service)
    assert report["phase"] == "awaiting_result" and report["report"].startswith("存在未通过项")
    assert cli.steps.count("execute") == 3 and cli.steps.count("verify") == 3


@pytest.mark.asyncio
async def test_review_disagreement_is_bounded_and_never_writes(lab):
    service, cli, _ = lab
    cli.replies["review"] = ["REVISE 更改"] * 10
    service.submit("p", "实现")
    failed = await settle(service)
    assert failed["phase"] == "failed"
    assert cli.steps == ["draft", "review"] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    ("verify", "PASS 1 只写一条"),
    ("verify", "PASS 1 证据\nPASS 1 伪造编号"),
    ("execute", "意外输出"),
    ("execute", TimeoutError()),
    ("execute", RuntimeError("本机未授权")),
])
async def test_retry_never_replays_unverified_writes(lab, failure):
    service, cli, _ = lab
    cli.replies[failure[0]] = [failure[1]]
    service.submit("p", "目标")
    decide(service, await settle(service), "approve")
    failed = await settle(service)
    assert failed["phase"] == "failed" and "工作区" in failed["report"]
    decide(service, failed, "retry")
    retried = await settle(service)
    assert retried["phase"] == "awaiting_plan" and retried["round"] == 2
    assert cli.steps.count("execute") == 1


@pytest.mark.asyncio
async def test_replanning_after_failure_preserves_feedback(lab):
    service, cli, _ = lab
    service.submit("p", "目标")
    plan = await settle(service)
    cli.replies["draft"] = [RuntimeError("暂不可用")]
    decide(service, plan, "revise", "保留原有接口")
    decide(service, await settle(service), "retry")
    assert (await settle(service))["phase"] == "awaiting_plan"
    prior = cli.calls[-2].payload["priorRound"]
    assert prior["feedback"] == "保留原有接口" and prior["plan"] == plan["plan"]
    assert "暂不可用" in prior["interruption"]


@pytest.mark.asyncio
async def test_deadline_cancels_a_hanging_runner(lab):
    service, cli, _ = lab
    cancelled = asyncio.Event()

    async def hang():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    cli.replies["execute"] = [hang]
    service.submit("p", "目标")
    plan = await settle(service)
    with service._db:
        service._db.execute("UPDATE ax_tasks SET remaining=0.1")
    decide(service, plan, "approve")
    result = await settle(service)
    assert cancelled.is_set() and result["phase"] == "failed" and "超时" in result["report"]


@pytest.mark.asyncio
async def test_cancellation_discards_late_reply_and_unlocks_after_cleanup(lab):
    service, cli, _ = lab
    started = asyncio.Event()

    async def late():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return "DONE 返回迟到"

    cli.replies["execute"] = [late]
    service.submit("p", "实现")
    executing = decide(service, await settle(service), "approve")
    await asyncio.wait_for(started.wait(), 2)
    decide(service, executing, "cancel")
    with pytest.raises(ValueError):
        service.submit("p", "过早")
    assert (await settle(service))["phase"] == "cancelled"
    assert "verify" not in cli.steps
    service.submit("p", "现在可以")
    await settle(service)


@pytest.mark.asyncio
async def test_restart_preserves_pending_and_fails_interrupted_without_replay(lab):
    service, cli, _ = lab
    task = service.submit("p", "目标")
    plan = await settle(service)
    await service.stop()
    await service.start()
    assert service.tasks() == [plan] and service.config("p") == team()
    # Simulate abrupt host termination after persisting a running marker.
    with service._db:
        service._db.execute("UPDATE ax_tasks SET running=1, phase='executing' WHERE id=?", (task["id"],))
    await service.stop()
    await service.start()
    failed = await settle(service)
    assert failed["phase"] == "failed" and "意外中断" in failed["report"]
    assert "execute" not in cli.steps


@pytest.mark.asyncio
async def test_newer_db_is_preserved_on_downgrade(tmp_path):
    path = tmp_path / "db"
    service = engine.Engine(path, Script())
    assert service._db.execute("PRAGMA user_version").fetchone()[0] == 2
    service._db.execute("PRAGMA user_version=99")
    await service.stop()
    with pytest.raises(RuntimeError, match="请升级"):
        engine.Engine(path, Script())
    db = sqlite3.connect(path)
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 99
    finally:
        db.close()


@pytest.mark.asyncio
async def test_v1_to_v2_preserves_pending_and_aggregates_known_tokens(tmp_path, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(engine, "_now", lambda: now)
    path = tmp_path / "db"
    db = sqlite3.connect(path)
    try:
        engine.Engine._install_v1(db)
        with db:
            db.execute("INSERT INTO ax_projects VALUES (?,?,?,NULL)", ("p", str(tmp_path), json.dumps(team())))
            db.execute("""
                INSERT INTO ax_tasks(id,projectId,cwd,goal,phase,config,createdAt,updatedAt,remaining,survey)
                VALUES ('t','p',?,'保持状态','awaiting_plan',?,?,?,180,0)
            """, (str(tmp_path), json.dumps(team()), now, now))
    finally:
        db.close()
    service = engine.Engine(path, Script())
    try:
        assert service.config("p") == team()
        assert service.usage() == []
        for invalid in (None, False, -10, 2**63, "123"):
            service.record_usage("p", "agy", invalid)
        assert service.usage() == []
        service.record_usage("p", "codex", 10)
        now += 1
        service.record_usage("p", "codex", 20)
        service.record_usage("q", "codex", 30)
        service.record_usage("q", "claude", 25)
        assert service.usage()[-1] == {
            "harness": "codex", "label": "AgentX · 7 天", "usedPercent": None,
            "resetsAt": None, "tokens": 60, "cost": None, "detail": "仅含已上报的回合",
        }
        assert service.usage()[0]["tokens"] == 25
        await service.stop()
        await service.start()
        assert service.tasks()[0]["phase"] == "awaiting_plan"
        now += 7 * 86400 - 1
        assert service.usage()[-1]["tokens"] == 50
        now += 1
        assert service.usage() == []
        service._db.execute("PRAGMA query_only=1")
        service.record_usage("p", "codex", 9)
        assert service.usage() == []
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_concurrent_projects_but_no_duplicate_tree(lab):
    service, cli, root = lab
    service.save_config("alias", root, team())
    service.save_config("child", root + "/other", team())
    service.save_config("q", root + "_sibling", team())
    waiting = asyncio.Event()
    launched = asyncio.Event()

    async def slow():
        launched.set()
        await waiting.wait()
        return "APPROVE 通过"

    cli.replies["review"] = [slow]
    service.submit("p", "任务 1")
    await asyncio.wait_for(launched.wait(), 2)
    with pytest.raises(ValueError):
        service.submit("alias", "同工作区")
    with pytest.raises(ValueError):
        service.submit("child", "子目录")
    service.submit("q", "任务 2")
    await asyncio.sleep(0)
    assert {item["phase"] for item in service.tasks()} == {"planning", "awaiting_plan"}
    waiting.set()
    await settle(service)


@pytest.mark.asyncio
async def test_task_limit_keeps_every_pending_task(lab):
    service, _, root = lab
    service.save_config("q", root + "_sibling", team())
    pending = service.submit("q", "先建一个长期任务")
    await settle(service)
    for _ in range(52):
        service.submit("p", "目标")
        task = await settle(service)
        decide(service, task, "cancel")
    assert len(service.tasks()) == 51
    assert len(service.tasks(limit=None)) == 53
    assert [t["id"] for t in service.tasks(limit=0)] == [pending["id"]]


@pytest.mark.asyncio
async def test_scheduler_coalesces_ticks_and_requires_unanimous_filing(lab, monkeypatch):
    service, cli, root = lab
    now = 1_800_000_000
    monkeypatch.setattr(engine, "_now", lambda: now)
    service.save_config("p", root, team(unit="hour"))
    now += 3599
    await service.tick()
    assert not service.busy()
    service.save_config("p", root, team(reviewers=2, unit="hour"))
    now += 1
    cli.replies["screen"] = ["APPROVE 立案", "APPROVE 立案", "DECLINE 暂缓"]
    await service.tick()
    await service.tick()
    assert await settle(service) is None
    assert cli.steps == ["survey", "screen", "screen", "screen"]
    now += 8 * 3600
    await service.tick()
    task = await settle(service)
    assert task["goal"] == "新提案" and task["phase"] == "awaiting_plan"
    assert cli.steps.count("survey") == 2 and "execute" not in cli.steps
    prior = [c for c in cli.calls if c.step == "survey"][-1].payload["recent"]
    assert prior[0]["summary"] == "暂缓"
    now += 3600
    await service.tick()
    assert not service.busy()
    decide(service, task, "cancel")
    service.save_config("p", root, team(unit="off"))
    now += 3600
    await service.tick()
    assert not service.busy()


def test_schedule_month_end_and_other_intervals():
    start = datetime(2028, 1, 31, 20, 1, tzinfo=timezone.utc)
    now = int(start.timestamp())
    assert engine._next_due({"unit": "month", "every": 1}, now) == start.replace(month=2, day=29).timestamp()
    assert engine._next_due({"unit": "week", "every": 3}, now) - now == 3 * 7 * 86400
    assert engine._next_due({"unit": "day", "every": 2}, now) - now == 2 * 86400


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    {"minutes": True}, {"minutes": 1441}, {"executors": []}, {"supervisors": [binding("x")] * 5},
    {"scout": {}}, {"schedule": {"unit": "hour", "every": 0}}, {"lead": binding("--command")},
])
async def test_invalid_settings_do_not_overwrite_saved_team(lab, bad):
    service, _, root = lab
    with pytest.raises(ValueError):
        service.save_config("p", root, team() | bad)
    assert service.config("p") == team()


def test_fenced_json_and_clear_text_markers():
    assert prompts.parse("review", '```json\n{"action":"approve","text":"理由"}\n```')["action"] == "approve"
    assert prompts.parse("draft", "完整方案\n分工 1：实现\n验收 1：构建", 1)["checks"] == ["构建"]
    for ambiguous in ("我觉得可以", '{"action":"approve","action":"revise","text":"?"}',
                      "APPROVE", "APPROVE 可以\nREVISE 不满足"):
        with pytest.raises(prompts.InvalidReply):
            prompts.parse("review", ambiguous)
