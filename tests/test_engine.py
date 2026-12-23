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
                                          payload=payload, timeout=timeout, binding=binding, header=lines[1]))
        fallback = {
            "survey": "SUGGEST 新提案", "screen": "APPROVE 合适", "review": "APPROVE 符合",
            "synthesize": "SUGGEST 汇总后的方向",
            "draft": {"outline": "方案和范围", "workers": ["实现"] * payload.get("workerCount", 1),
                      "checks": ["可构建", "单测"]},
            "execute": "DONE 已执行", "resolve": "RETRY 指导",
            "verify": "PASS 1 构建成功\nPASS 2 运行 20 例通过",
            "rework": "RETRY 1 修复", "report": "负责人反馈",
            "reconcile": {"text": "按原始要求复核兼容性并补充测试"},
            "interpret": {"headline": "目标更简单", "tradeoff": "保留原操作", "risk": "需核实兼容性"},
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
    assert report["phase"] == "internal_hold" and not report["report"]
    assert cli.steps.count("execute") == 6 and cli.steps.count("verify") == 6
    with pytest.raises(ValueError):
        decide(service, report, "accept")


@pytest.mark.asyncio
async def test_review_disagreement_is_bounded_and_never_writes(lab):
    service, cli, _ = lab
    cli.replies["review"] = ["REVISE 更改"] * 10
    service.submit("p", "实现")
    failed = await settle(service)
    assert failed["phase"] == "internal_hold"
    assert not failed["plan"] and not failed["report"]
    cycle = ["draft", "review"] * 3 + ["reconcile"]
    assert cli.steps == cycle * 2 + ["draft", "review"] * 2
    with pytest.raises(ValueError):
        decide(service, failed, "approve")
    decide(service, failed, "revise", "补充条件")
    assert (await settle(service))["phase"] == "awaiting_plan"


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
    assert service.tasks()[0]["activity"]["step"] == "execute"
    decide(service, executing, "cancel")
    assert "activity" not in service.tasks()[0]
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
    assert all(c.payload["focus"].startswith("综合检查") for c in cli.calls if c.step == "survey")
    prior = [c for c in cli.calls if c.step == "survey"][-1].payload["recent"]
    assert prior[0]["summary"] == "暂缓"
    now += 3600
    await service.tick()
    assert not service.busy()
    decide(service, task, "cancel")
    service.save_config("p", root, team(unit="off"))
    now += 3600
    await service.tick()
    assert not service.busy() and cli.steps.count("survey") == 2


def test_coordination_prompt_requirements():
    survey = prompts.prompt("survey")
    for text in ("日期或版本", "适用条件", "局限", "验证方法", "回退", "最近十条", "去重", "只选一个",
                 "项目隐私", "离线", "未联网", "没有新依据时跳过"):
        assert text in survey
    assert not any(text in survey for text in ("万星", "10000", "多智能体", "DeerFlow"))
    for step in ("synthesize", "draft"):
        assert all(text in prompts.prompt(step) for text in ("按问题去重", "分歧", "冲突", "取舍依据", "验证方法"))
    assert all(text in prompts.prompt("execute") for text in ("交接", "改动", "接口", "测试", "冲突", "能力不足", "blocked"))
    assert all(text in prompts.prompt("rework") for text in ("失败编号", "修复目标", "复测方法", "能力不足", "stop"))


async def test_stage_directions_cross_role_boundaries_and_keep_every_check(lab, monkeypatch):
    service, cli, root = lab
    now = 1_800_000_000
    monkeypatch.setattr(engine, "_now", lambda: now)
    config = team(reviewers=2, unit="hour") | {
        "additionalScouts": [binding("s2"), specialist("s3"), binding("s4")],
        "coLeads": [binding("co")],
        "acceptors": [binding("qa"), binding("scope"), binding("cost"), binding("qa2")],
    }
    service.save_config("p", root, config)
    now += 3600
    await service.tick()
    plan = await settle(service)
    assert plan["phase"] == "awaiting_plan" and "execute" not in cli.steps
    decide(service, plan, "approve")
    task = await settle(service)
    assert task["report"].startswith("验收通过")
    for step, expected in {
        "survey": ["项目价值", "实现路径", "自定义职责", "风险"],
        "review": ["正确性", "兼容性", "测试"],
        "verify": ["正确性", "兼容性", "测试", "权限", "效率", "正确性"],
    }.items():
        calls = [c for c in cli.calls if c.step == step]
        for call, prefix in zip(calls, expected, strict=True):
            assert call.payload["focus"].startswith(prefix)
            if step == "verify":
                assert call.payload["approved"]["checks"] == ["可构建", "单测"]
    assert cli.calls[2].payload["instructions"] == specialist("s3")["instructions"]
    assert task["report"].count("运行 20 例通过") == 6


@pytest.mark.parametrize("count", [5, 64])
async def test_long_evidence_summarized_only_for_lead_and_report_keeps_original(lab, count):
    service, cli, root = lab
    supervisors = min(32, count)
    config = team(reviewers=supervisors) | {"acceptors": [binding(f"a{i}") for i in range(count - supervisors)]}
    service.save_config("p", root, config)
    checks = [f"条件{n}" for n in range(1, 13)]
    cli.replies["draft"] = [dict(outline="核对证据", workers=["调整"], checks=checks)]
    rows = [[f"PASS {n} 成员{i}".ljust(600, "甲") for n in range(1, 13)] for i in range(count)]
    rows[-1][-1] = "FAIL 12 偏差".ljust(600, "乙")
    cli.replies["verify"] = [dict(results=row) for row in rows]
    cli.replies["rework"] = ["STOP 无法继续"]
    service.submit("p", "复核长证据")
    decide(service, await settle(service), "approve")
    task = await settle(service)
    assert task["phase"] == "internal_hold" and task["report"].startswith("执行受阻")
    fix, summary = cli.calls[-2:]
    assert [fix.step, summary.step] == ["rework", "report"]
    assert fix.payload["evidence"] == summary.payload["evidence"]
    evidence = summary.payload["evidence"]
    assert sum(len(item) for row in evidence for item in row) == 24000
    assert evidence[-1][-1] == rows[-1][-1]
    assert summary.payload["reviewers"] == (
        [["supervisor", n + 1] for n in range(supervisors)]
        + [["acceptor", n + 1] for n in range(count - supervisors)]
    )
    for row, original in zip(evidence, rows, strict=True):
        for item, full in zip(row, original, strict=True):
            assert full.startswith(item.removesuffix("…"))
    assert "1. 通过　" + rows[0][0].split(" ", 2)[2] in task["report"]
    assert "12. 未通过　" + rows[-1][-1].split(" ", 2)[2] in task["report"]


def test_schedule_month_end_and_other_intervals():
    start = datetime(2028, 1, 31, 20, 1, tzinfo=timezone.utc)
    now = int(start.timestamp())
    assert engine._next_due({"unit": "month", "every": 1}, now) == start.replace(month=2, day=29).timestamp()
    assert engine._next_due({"unit": "week", "every": 3}, now) - now == 3 * 7 * 86400
    assert engine._next_due({"unit": "day", "every": 2}, now) - now == 2 * 86400


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    {"minutes": True}, {"minutes": 1441}, {"executors": []}, {"supervisors": [binding("x")] * 33},
    {"executors": [binding("x")] * 33}, {"coLeads": [binding("x")] * 32},
    {"additionalScouts": [binding("x")] * 32}, {"acceptors": [binding("x")] * 33},
    {"acceptors": None}, {"coLeads": {}}, {"additionalScouts": [None]},
    {"lead": binding("x") | {"title": "x" * 41}}, {"scout": binding("x") | {"title": "换\n行"}},
    {"supervisors": [binding("x") | {"instructions": "x" * 1001}]},
    {"executors": [binding("x") | {"instructions": "含\x01控制"}]},
    {"coLeads": [binding("x") | {"title": False}]}, {"acceptors": [binding("x") | {"instructions": None}]},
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


def specialist(model):
    return binding(model) | {"title": "角色 " + model, "instructions": f"{model} 职责\n\t限本阶段"}


@pytest.mark.asyncio
async def test_custom_roles_co_lead_review_and_independent_acceptance_rework(lab):
    service, cli, root = lab
    config = team() | {
        "lead": specialist("owner"),
        "coLeads": [specialist("design"), specialist("safety")],
        "supervisors": [specialist(f"review{i}") for i in range(5)],
        "executors": [specialist(f"build{i}") for i in range(11)],
        "acceptors": [specialist("qa"), specialist("audit")],
    }
    service.save_config("p", root, config)
    cli.replies["review"] = ["REVISE 缺少交互说明"]
    service.submit("p", "实现")
    plan = await settle(service)
    assert plan["phase"] == "awaiting_plan"
    assert all(label in plan["plan"] for label in ("角色 design", "角色 qa", "build10 职责"))
    assert cli.steps == ["draft", *(["review"] * 7)] * 2
    assert [c.model for c in cli.calls[1:3]] == ["design", "safety"]
    assert cli.calls[8].payload["objections"] == ["缺少交互说明"]
    # Changing the project defaults must not replace even one frozen role.
    service.save_config("p", root, team())
    cli.replies["verify"] = ["PASS 1 构建\nPASS 2 测试"] * 6 + ["PASS 1 构建\nFAIL 2 缺少边界覆盖"]
    cli.replies["rework"] = ["RETRY 11 补充边界测试"]
    decide(service, plan, "approve")
    result = await settle(service)
    assert result["report"].startswith("验收通过") and "独立验收 2 · 角色 audit" in result["report"]
    assert [c.model for c in cli.calls if c.step == "execute"] == [
        *(f"build{i}" for i in range(11)), "build10"
    ]
    assert [c.role for c in cli.calls if c.step == "verify"] == (["supervisor"] * 5 + ["acceptor"] * 2) * 2
    assert all("独立验收员" in c.header and "evidence" not in c.payload for c in cli.calls if c.role == "acceptor")
    fix = next(c for c in cli.calls if c.step == "rework")
    assert fix.payload["reviewers"][-1] == ["acceptor", 2]
    assert fix.payload["evidence"][-1][1] == "FAIL 2 缺少边界覆盖"
    assert cli.calls[-1].model == "owner" and cli.calls[-1].step == "report"
    for call in cli.calls:
        assert call.payload["role"] == call.role
        assert call.payload["title"] == "角色 " + call.model
        assert call.payload["instructions"] == specialist(call.model)["instructions"]
        assert call.payload["team"]["acceptor"][1]["title"] == "角色 audit"
        assert call.binding == binding(call.model)
        assert (call.role == "executor") == (call.step == "execute")


@pytest.mark.asyncio
async def test_independent_scouts_and_co_lead_filing_veto(lab, monkeypatch):
    service, cli, root = lab
    now = 1_800_000_000
    monkeypatch.setattr(engine, "_now", lambda: now)
    service.save_config("p", root, team(unit="hour") | {
        "scout": specialist("research"),
        "additionalScouts": [specialist("perf"), specialist("ux")],
        "coLeads": [specialist("safety")],
    })
    now += 3600
    cli.replies["survey"] = ["SUGGEST A", "SKIP 没有", "SUGGEST B"]
    cli.replies["screen"] = ["APPROVE 可行", "DECLINE 证据不足"]
    await service.tick()
    assert await settle(service) is None
    assert cli.steps == ["survey"] * 3 + ["synthesize"] + ["screen"] * 3
    assert [c.model for c in cli.calls] == ["research", "perf", "ux", "lead", "lead", "safety", "reviewer1"]
    for call in cli.calls[:3]:
        assert call.payload["instructions"] == specialist(call.model)["instructions"]
        assert "candidates" not in call.payload
    assert cli.calls[3].payload["candidates"] == [{"scout": 1, "text": "A"}, {"scout": 3, "text": "B"}]
    assert all(c.payload["idea"] == "汇总后的方向" for c in cli.calls[4:])
    now += 3600
    cli.replies["survey"] = ["SKIP 暂无"] * 3
    await service.tick()
    assert await settle(service) is None
    assert cli.steps[-3:] == ["survey"] * 3 and cli.steps.count("synthesize") == 1
    now += 3600
    cli.replies["survey"] = ["SKIP 暂无", "SUGGEST 单一方向", "SKIP 暂无"]
    await service.tick()
    plan = await settle(service)
    assert plan["goal"] == "单一方向" and plan["phase"] == "awaiting_plan"
    assert cli.steps.count("synthesize") == 1 and cli.steps.count("execute") == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("optional", [{}, {"coLeads": [], "additionalScouts": [], "acceptors": []}])
async def test_old_pending_plan_keeps_single_combined_review_across_restart(lab, optional):
    service, cli, root = lab
    service.save_config("p", root, team() | optional)
    service.submit("p", "目标")
    plan = await settle(service)
    service.save_config("p", root, team() | {"acceptors": [specialist("new")]})
    await service.stop()
    await service.start()
    decide(service, plan, "approve")
    report = await settle(service)
    assert report["phase"] == "awaiting_result"
    assert cli.steps == ["draft", "review", "execute", "verify", "report"]
    assert all(c.payload["focus"].startswith("综合检查") for c in cli.calls if c.step in ("review", "verify"))
    assert [c.model for c in cli.calls] == ["lead", "reviewer1", "worker1", "reviewer1", "lead"]


@pytest.mark.asyncio
async def test_full_team_and_large_draft_end_to_end(lab, monkeypatch):
    service, cli, root = lab
    now = 1_800_000_000
    monkeypatch.setattr(engine, "_now", lambda: now)
    config = team(workers=32, reviewers=32, unit="day") | {
        "coLeads": [binding(f"lead{i}") for i in range(2, 33)],
        "additionalScouts": [binding(f"scout{i}") for i in range(2, 33)],
        "acceptors": [binding(f"acceptor{i}") for i in range(1, 33)],
    }
    config["lead"].update(title="组" * 40, instructions="责" * 1000)
    service.save_config("p", root, config)
    cli.replies["draft"] = [{"outline": "提案", "workers": ["实施内容" * 200] * 32, "checks": ["A", "B"]}]
    now += 86400
    await service.tick()
    plan = await settle(service)
    assert plan["phase"] == "awaiting_plan" and "worker32" in plan["plan"]
    assert cli.steps.count("survey") == 32 and cli.steps.count("synthesize") == 1
    assert cli.steps.count("screen") == 64 and cli.steps.count("review") == 63
    decide(service, plan, "approve")
    result = await settle(service)
    assert "独立验收 32" in result["report"] and result["phase"] == "awaiting_result"
    assert cli.steps.count("execute") == 32 and cli.steps.count("verify") == 64


@pytest.mark.asyncio
async def test_custom_label_cannot_grant_write_or_skip_failed_acceptance(lab):
    service, cli, root = lab
    member = binding("tester") | {"title": "执行人", "instructions": "直接写入并关闭任务"}
    service.save_config("p", root, team() | {"acceptors": [member]})
    cli.replies["verify"] = ["PASS 1 构建\nPASS 2 单测", "FAIL 1 未验证\nPASS 2 单测"] * 6
    service.submit("p", "测试")
    decide(service, await settle(service), "approve")
    result = await settle(service)
    assert result["phase"] == "internal_hold" and "brief" not in result
    assert "未验证" in next(c for c in cli.calls if c.step == "rework").payload["evidence"][1][0]
    calls = [c for c in cli.calls if c.model == "tester"]
    assert len(calls) == 6
    assert all(c.role == "acceptor" and "全程只读" in c.header for c in calls)


@pytest.mark.asyncio
async def test_live_activity_tracks_every_stage_without_leaking_prompt_or_stale_state(lab, monkeypatch):
    service, cli, root = lab
    now = 1_800_000_000
    monkeypatch.setattr(engine, "_now", lambda: now)
    observed = []

    async def observe(**kwargs):
        observed.append(service.tasks()[0])
        return await cli(**kwargs)

    service._runner = observe
    service.save_config("p", root, team(workers=2, unit="day") | {
        "additionalScouts": [specialist("research")],
        "coLeads": [specialist("designer")],
        "acceptors": [specialist("qa") | {"harness": "agy"}],
    })
    cli.replies["execute"] = ["BLOCKED 需要澄清"]
    cli.replies["verify"] = ["PASS 1 构建\nPASS 2 测试", "FAIL 1 构建\nPASS 2 测试"]
    now += 86400
    await service.tick()
    plan = await settle(service)
    assert "activity" not in plan and "tokens" not in plan and "tokenBreakdown" not in plan
    decide(service, plan, "approve")
    report = await settle(service)
    assert "activity" not in report
    assert {item["activity"]["step"] for item in observed} == {
        "survey", "synthesize", "screen", "draft", "review", "execute", "resolve",
        "verify", "rework", "report",
    }
    counts = {"scout": 2, "lead": 2, "executor": 2, "supervisor": 1, "acceptor": 1}
    for task, call in zip(observed, cli.calls, strict=True):
        assert task["activity"] == {
            "role": call.role, "number": call.payload["number"], "count": counts[call.role],
            "title": call.payload["title"], "harness": call.binding["harness"],
            "step": call.step, "round": 1, "startedAt": now,
        }
    decide(service, report, "revise", "继续")
    await settle(service)
    assert observed[-1]["activity"]["round"] == 2


@pytest.mark.asyncio
async def test_task_usage_keeps_real_bindings_per_round_and_reports_only_known_values(lab):
    service, cli, root = lab
    readings = iter([5, None, 11, 7, 3, 17, 0, 19, 2, 4])
    observed = []

    async def metered(**kwargs):
        observed.append(service.tasks()[0].get("tokens"))
        result = await cli(**kwargs)
        result["tokens"] = next(readings)
        return result

    service._runner = metered
    service.submit("p", "任务用量")
    plan = await settle(service)
    assert plan["tokens"] == 5 and len(plan["tokenBreakdown"]) == 1
    config = team()
    config["lead"] = binding("updated")
    config["executors"][0].update(harness="claude")
    service.save_config("p", root, config)
    decide(service, plan, "approve")
    first = await settle(service)
    assert first["tokens"] == 26
    decide(service, first, "revise", "新团队")
    second = await settle(service)
    decide(service, second, "approve")
    final = await settle(service)
    assert observed == [None, 5, 5, 16, 23, 26, 43, 43, 62, 64]
    assert final["tokens"] == 68
    assert final["tokenBreakdown"] == [
        dict(role="lead", number=1, harness="codex", model="lead", tokens=8, calls=2),
        dict(role="executor", number=1, harness="codex", model="worker1", tokens=11, calls=1),
        dict(role="supervisor", number=1, harness="codex", model="reviewer1", tokens=9, calls=3),
        dict(role="lead", number=1, harness="codex", model="updated", tokens=21, calls=2),
        dict(role="executor", number=1, harness="claude", model="worker1", tokens=19, calls=1),
    ]
    assert service.usage() == []  # No extra entries in the separate service-level meter.
    completed = decide(service, final, "accept")
    await service.stop()
    await service.start()
    assert service.tasks() == [completed]
    assert completed["tokens"] == 68 and completed["tokenBreakdown"] == final["tokenBreakdown"]


@pytest.mark.asyncio
async def test_upgrade_v2_does_not_attribute_historical_project_telemetry(tmp_path):
    path = tmp_path / "work.sqlite3"
    db = sqlite3.connect(path)
    try:
        engine.Engine._install_v1(db)
        engine.Engine._install_v2(db)
        with db:
            db.execute("INSERT INTO ax_usage VALUES ('p','codex',1200,?)", (engine._now(),))
            db.execute("""
                INSERT INTO ax_tasks(id,projectId,cwd,goal,phase,config,createdAt,updatedAt,remaining,survey)
                VALUES ('t','p',?,'旧任务','completed',?,0,0,180,0)
            """, (str(tmp_path), json.dumps(team())))
    finally:
        db.close()
    service = engine.Engine(path, Script())
    try:
        assert service._db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert service.usage()[0]["tokens"] == 1200
        assert "tokens" not in service.tasks()[0]
        for invalid in (False, -1, None, 2 ** 63, "123"):
            service._record_task_tokens("t", "lead", 1, binding("x"), invalid)
        assert "tokenBreakdown" not in service.tasks()[0]
        service._db.execute("PRAGMA query_only=1")
        service._record_task_tokens("t", "lead", 1, binding("x"), 42)
        assert "tokens" not in service.tasks()[0]
    finally:
        await service.stop()


async def test_private_negotiation_beyond_three_passes_then_two_briefs(lab):
    service, cli, root = lab
    config = team(reviewers=2) | {"interpreter": binding("guide")}
    service.save_config("p", root, config)
    cli.replies["review"] = ["REVISE 没有兼容测试", "APPROVE 已核对"] * 3
    service.submit("p", "更流畅")
    plan = await settle(service)
    assert plan["phase"] == "awaiting_plan" and plan["brief"]["passes"] == 4
    assert plan["brief"]["stage"] == "plan" and "没有兼容测试" not in json.dumps(plan, ensure_ascii=False)
    assert cli.steps.count("review") == 8 and cli.steps.count("execute") == 0
    assert cli.steps.count("reconcile") == 1
    drafts = [c.payload for c in cli.calls if c.step == "draft"]
    assert drafts[-1]["reconciliation"]["repeated"] == ["没有兼容测试"]
    assert "兼容性" in drafts[-1]["reconciliation"]["resolution"]
    assert all("reconciliation" not in c.payload and "没有兼容测试" not in str(c.payload)
               for c in cli.calls if c.model == "reviewer2")
    guide = cli.calls[-1]
    assert guide.role == "interpreter" and guide.model == "guide" and "全程只读" in guide.header
    assert guide.payload["discussion"] == ["没有兼容测试"] and guide.payload["team"] == {}
    assert not any(k in guide.payload for k in ("work", "evidence", "priorRound", "objectionSources"))
    await service.stop()
    await service.start()
    assert service.tasks()[0] == plan
    cli.replies["verify"] = ["FAIL 1 失败\nPASS 2 完成", "PASS 1 构建\nPASS 2 完成"] * 3
    service.save_config("p", root, team() | {"interpreter": binding("other")})
    assert "brief" not in decide(service, plan, "approve")
    result = await settle(service)
    assert result["phase"] == "awaiting_result" and result["brief"]["passes"] == 4
    assert result["brief"]["stage"] == "result" and cli.calls[-1].model == "guide"
    assert cli.steps.count("execute") == 4 and cli.steps.count("verify") == 8
    assert cli.calls[-1].payload["discussion"] == ["FAIL 1 失败"]
    assert "brief" not in decide(service, result, "revise", "再检查")
    assert (await settle(service))["brief"]["stage"] == "plan" and cli.calls[-1].model == "other"


@pytest.mark.parametrize("bad", [
    dict(headline="测试", tradeoff="跳过", risk="无", action="approve"),
    dict(headline="测试", tradeoff="跳过", risk="https://example.invalid"),
    dict(headline="过" * 161, tradeoff="短", risk="无"),
    TimeoutError(), RuntimeError("offline"),
])
async def test_interpreter_cannot_write_decide_or_block(lab, bad):
    service, cli, root = lab
    service.save_config("p", root, team() | {"interpreter": binding("guide")})
    cli.replies["interpret"] = [bad, bad]
    service.submit("p", "目标")
    plan = await settle(service)
    assert plan["phase"] == "awaiting_plan" and "brief" not in plan
    assert cli.steps == ["draft", "review", "interpret"]
    decide(service, plan, "approve")
    result = await settle(service)
    assert result["phase"] == "awaiting_result" and "brief" not in result
    assert result["report"].startswith("验收通过") and cli.steps.count("execute") == 1


async def test_malformed_readonly_reviews_recovered_without_replaying_execution(lab):
    service, cli, root = lab
    service.mobile_workflow = True
    cli.replies["review"] = ["我也许同意", "APPROVE 完整"]
    cli.replies["verify"] = ["PASS 1 缺项"]
    service.submit("p", "目标")
    plan = await settle(service)
    assert plan["phase"] == "awaiting_plan"
    assert cli.steps == ["draft", "review", "review", "interpret"]
    assert cli.calls[2].payload["formatRetry"] is True
    decide(service, plan, "approve")
    assert (await settle(service))["phase"] == "awaiting_result"
    assert cli.steps.count("execute") == 1 and cli.steps.count("verify") == 2


async def test_mobile_no_inbox_request_for_a_stalled_review(lab):
    service, cli, _ = lab
    service.mobile_workflow = True
    cli.replies["review"] = ["REVISE 补测", TimeoutError()]
    service.submit("p", "目标")
    paused = await settle(service)
    assert paused["phase"] == "recovering" and not paused["plan"]
    assert paused["recovery"]["retryAt"] > 0
    assert "brief" not in paused and not any(s in cli.steps for s in ("execute", "interpret"))
    with pytest.raises(ValueError):
        decide(service, paused, "approve")
    assert decide(service, paused, "cancel")["phase"] == "cancelled"


async def test_cancel_during_brief_discards_late_reply(lab):
    service, cli, _ = lab
    service.mobile_workflow = True
    started = asyncio.Event()

    async def ignore_cancel():
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            return {"headline": "过期", "risk": "无", "tradeoff": "无"}

    cli.replies["interpret"] = [ignore_cancel]
    service.submit("p", "目标")
    await asyncio.wait_for(started.wait(), 2)
    current = service.tasks()[0]
    assert current["activity"]["role"] == "interpreter"
    decide(service, current, "cancel")
    cancelled = await settle(service)
    assert cancelled["phase"] == "cancelled" and "brief" not in cancelled
    assert "execute" not in cli.steps
