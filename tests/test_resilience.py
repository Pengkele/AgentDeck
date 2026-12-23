"""Failure injection against the phone workflow. Real SQLite, scripted local tools."""

import asyncio
import json
import sqlite3
from contextlib import closing

import pytest
import pytest_asyncio

from agentx import engine
from agentx.availability import Unavailable
from test_engine import Script, decide, settle, team


@pytest_asyncio.fixture
async def mobile(tmp_path, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(engine, "_now", lambda: now)
    cli = Script()
    service = engine.Engine(tmp_path / "host.db", cli, mobile_workflow=True)
    await service.start()
    try:
        yield service, cli
    finally:
        await service.stop()


async def propose(service, root, **kwargs):
    service.save_config("p", str(root), team(**kwargs))
    service.submit("p", "在原批准范围内完成")
    return await settle(service)


async def wake(service, monkeypatch):
    task = service.tasks()[0]
    assert task["phase"] == "recovering"
    due = task["recovery"]["retryAt"]
    assert due >= engine._now()
    monkeypatch.setattr(engine, "_now", lambda: due)
    # Two consecutive ticks must not start two copies of the same work.
    await service.tick()
    await service.tick()
    return await settle(service)


def assert_ready(task, approved):
    assert task["phase"] == "awaiting_result", task
    assert task["id"] == approved["id"] and task["round"] == approved["round"]
    assert task["plan"] == approved["plan"] and task["report"].startswith("验收通过")
    assert "recovery" not in task


@pytest.mark.parametrize("outcome", ["done", "retry"])
async def test_power_loss_after_second_write_requires_inspection(mobile, tmp_path, monkeypatch, outcome):
    service, cli = mobile
    marker = tmp_path / "partial-work"
    written = asyncio.Event()

    async def write_then_lose_receipt():
        marker.write_text("worker2", encoding="utf-8")
        written.set()
        await asyncio.Event().wait()

    cli.replies["execute"] = ["DONE 第一项已完成", write_then_lose_receipt]
    cli.replies["inspect"] = [dict(action=outcome, text="第一段已落盘，仅剩测试")]
    approved = await propose(service, tmp_path, workers=3)
    decide(service, approved, "approve")
    await asyncio.wait_for(written.wait(), timeout=2)
    # Snapshot *during* the call, before any orderly shutdown handler can
    # run. The new process sees precisely the committed prefix of the WAL.
    crash = tmp_path / "crash.db"
    with closing(sqlite3.connect(crash)) as saved:
        service._db.backup(saved)
    await service.stop()
    position = len(cli.calls)
    restarted = engine.Engine(crash, cli, mobile_workflow=True)
    try:
        await restarted.start()
        task = await settle(restarted)
        if task["phase"] == "recovering":
            task = await wake(restarted, monkeypatch)
        assert_ready(task, approved)
        first = cli.calls[position]
        assert first.step == "inspect" and first.role == "lead" and "只读" in first.header
        assert first.payload["interrupted"]["worker"] == 2
        assert marker.read_text(encoding="utf-8") == "worker2"
        workers = [call.payload["number"] for call in cli.calls if call.step == "execute"]
        assert workers == ([1, 2, 3] if outcome == "done" else [1, 2, 2, 3])
        if outcome == "retry":
            retry = next(c for c in cli.calls[position:] if c.step == "execute")
            assert "仅剩测试" in retry.payload["direction"]
        assert cli.steps.count("draft") == 1 and cli.steps.count("verify") == 1
    finally:
        await restarted.stop()


async def test_approval_survives_quota_exhaustion_and_restart(mobile, tmp_path, monkeypatch):
    service, cli = mobile
    cli.replies["verify"] = [Unavailable("quota"), Unavailable("quota")]
    approved = await propose(service, tmp_path, reviewers=2)
    decide(service, approved, "approve")
    pending = await settle(service)
    assert pending["phase"] == "recovering" and "brief" not in pending
    due = pending["recovery"]["retryAt"]
    assert due > engine._now() and cli.steps.count("verify") == 2
    with pytest.raises(ValueError):
        decide(service, pending, "accept")
    with pytest.raises(ValueError):
        service.submit("p", "不能占用已保留的任务目录")
    # A team edit while offline must not replace the already approved team.
    service.save_config("p", str(tmp_path), team(reviewers=1))
    await service.stop()
    monkeypatch.setattr(engine, "_now", lambda: due - 1)
    await service.start()
    await service.tick()
    assert await settle(service) == pending
    task = await wake(service, monkeypatch)
    assert_ready(task, approved)
    assert cli.steps.count("execute") == cli.steps.count("draft") == 1
    assert [c.model for c in cli.calls if c.step == "verify"][-2:] == ["reviewer1", "reviewer2"]
    with pytest.raises(ValueError):
        decide(service, pending, "resume")


async def test_cancel_in_backoff_is_final(mobile, tmp_path, monkeypatch):
    service, cli = mobile
    cli.replies["verify"] = [Unavailable("connection")]
    approved = await propose(service, tmp_path)
    decide(service, approved, "approve")
    pending = await settle(service)
    assert pending["phase"] == "recovering"
    called = cli.steps
    cancelled = decide(service, pending, "cancel")
    assert cancelled["phase"] == "cancelled" and "recovery" not in cancelled
    monkeypatch.setattr(engine, "_now", lambda: pending["recovery"]["retryAt"] + 60)
    await service.stop()
    await service.start()
    await service.tick()
    assert (await settle(service))["phase"] == "cancelled" and cli.steps == called
    with pytest.raises(ValueError):
        decide(service, cancelled, "resume")


async def test_repeated_outage_backs_off_and_sleep_does_not_spend_work_time(mobile, tmp_path, monkeypatch):
    service, cli = mobile
    cli.replies["verify"] = [Unavailable("connection"), Unavailable("connection")]
    approved = await propose(service, tmp_path)
    decide(service, approved, "approve")
    first = await settle(service)
    delay = first["recovery"]["retryAt"] - engine._now()
    second = await wake(service, monkeypatch)
    assert second["recovery"]["retryAt"] - engine._now() > delay > 0
    # This sleep is much longer than the five-minute allowance.
    monkeypatch.setattr(engine, "_now", lambda: second["recovery"]["retryAt"] + 3600)
    await service.tick()
    assert_ready(await settle(service), approved)
    assert cli.steps.count("verify") == 3 and cli.steps.count("execute") == 1


async def test_uncertain_write_cannot_be_replayed_or_accepted(mobile, tmp_path):
    service, cli = mobile
    cli.replies["execute"] = [Unavailable("connection")]
    cli.replies["inspect"] = [dict(action="stop", text="无法核实写入是否已生效")]
    approved = await propose(service, tmp_path)
    decide(service, approved, "approve")
    pending = await settle(service)
    assert pending["phase"] == "recovering" and pending["recovery"]["canResume"]
    decide(service, pending, "resume")
    stopped = await settle(service)
    assert stopped["phase"] in ("recovering", "internal_hold")
    assert cli.steps.count("execute") == 1 and cli.steps.count("inspect") == 1
    assert "verify" not in cli.steps and "report" not in cli.steps
    with pytest.raises(ValueError):
        decide(service, stopped, "accept")


async def test_cancel_while_reconciling_beats_a_late_retry(mobile, tmp_path):
    service, cli = mobile
    started = asyncio.Event()

    async def late_inspection():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return dict(action="retry", text="迟到的补做建议")

    cli.replies["execute"] = [TimeoutError()]
    cli.replies["inspect"] = [late_inspection]
    approved = await propose(service, tmp_path)
    decide(service, approved, "approve")
    pending = await settle(service)
    decide(service, pending, "resume")
    await asyncio.wait_for(started.wait(), timeout=2)
    current = service.tasks()[0]
    assert current["activity"]["step"] == "inspect"
    assert any(m["role"] == "lead" and m["state"] == "working"
               for m in service.team(current["id"])["members"])
    decide(service, current, "cancel")
    assert (await settle(service))["phase"] == "cancelled"
    assert cli.steps[-1] == "inspect" and cli.steps.count("execute") == 1


async def test_blocked_second_member_does_not_skip_the_third(mobile, tmp_path, monkeypatch):
    service, cli = mobile
    cli.replies["execute"] = ["DONE 已添加入口", "BLOCKED 依赖不可用", "DONE 已补测试", "DONE 已补说明"]
    cli.replies["resolve"] = ["STOP 当前依赖不可用"]
    cli.replies["inspect"] = [dict(action="retry", text="依赖已恢复，仅补第二项测试")]
    approved = await propose(service, tmp_path, workers=3)
    decide(service, approved, "approve")
    pending = await settle(service)
    assert pending["phase"] == "recovering"
    assert "verify" not in cli.steps and "report" not in cli.steps
    task = await wake(service, monkeypatch)
    assert_ready(task, approved)
    executions = [c.payload for c in cli.calls if c.step == "execute"]
    assert [item["number"] for item in executions] == [1, 2, 2, 3]
    assert "仅补第二项测试" in executions[2]["direction"]
    assert cli.steps.index("inspect") > cli.steps.index("resolve")
    verification = next(c for c in cli.calls if c.step == "verify")
    assert verification.payload["work"][-1]["text"] == "已补说明"


async def test_repair_receipt_loss_inspects_only_the_repair_then_rechecks_everyone(mobile, tmp_path, monkeypatch):
    service, cli = mobile
    cli.replies["execute"] = ["DONE 添加入口", "DONE 测试", "已完成但缺少协议标记"]
    cli.replies["verify"] = ["PASS 1 构建\nFAIL 2 缺边界测试", "PASS 1 构建\nPASS 2 用例通过"]
    cli.replies["rework"] = ["RETRY 2 补边界测试"]
    cli.replies["inspect"] = [dict(action="done", text="已确认边界测试已存在并运行成功")]
    approved = await propose(service, tmp_path, workers=2, reviewers=2)
    decide(service, approved, "approve")
    pending = await settle(service)
    assert pending["phase"] == "recovering" and "report" not in cli.steps
    task = await wake(service, monkeypatch)
    assert_ready(task, approved)
    checkpoint = next(c for c in cli.calls if c.step == "inspect")
    assert checkpoint.payload["interrupted"]["worker"] == 2
    assert "补边界测试" in checkpoint.payload["interrupted"]["direction"]
    assert [c.model for c in cli.calls if c.step == "execute"] == ["worker1", "worker2", "worker2"]
    assert [c.model for c in cli.calls if c.step == "verify"] == ["reviewer1", "reviewer2"] * 2


async def test_manually_resume_before_retry_time_without_duplicate_work(mobile, tmp_path, monkeypatch):
    service, cli = mobile
    cli.replies["verify"] = [Unavailable("connection")]
    approved = await propose(service, tmp_path)
    decide(service, approved, "approve")
    pending = await settle(service)
    assert pending["phase"] == "recovering" and pending["recovery"]["canResume"]
    decide(service, pending, "resume")
    with pytest.raises(ValueError):
        decide(service, pending, "resume")
    task = await settle(service)
    assert_ready(task, approved)
    monkeypatch.setattr(engine, "_now", lambda: pending["recovery"]["retryAt"] + 60)
    await service.tick()
    assert await settle(service) == task
    assert cli.steps.count("execute") == 1 and cli.steps.count("verify") == 2


async def test_exhausted_time_needs_extension_not_reapproval(mobile, tmp_path, monkeypatch):
    service, cli = mobile
    cancelled = asyncio.Event()

    async def hang():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    cli.replies["verify"] = [hang]
    approved = await propose(service, tmp_path)
    with service._db:
        service._db.execute("UPDATE ax_tasks SET remaining=0.25 WHERE id=?", (approved["id"],))
    decide(service, approved, "approve")
    held = await settle(service)
    assert cancelled.is_set()
    assert held["phase"] == "internal_hold" and held["recovery"]["needsTime"]
    assert held["recovery"]["canResume"] and not held["recovery"].get("retryAt")
    monkeypatch.setattr(engine, "_now", lambda: 1_900_000_000)
    await service.tick()
    assert await settle(service) == held
    decide(service, held, "resume")
    assert_ready(await settle(service), approved)
    assert cli.steps.count("draft") == cli.steps.count("execute") == 1
    assert cli.steps.count("verify") == 2


async def test_old_pass_limits_do_not_end_the_workflow(mobile, tmp_path, monkeypatch):
    service, cli = mobile
    cli.replies["review"] = ["REVISE 需要验证数值范围"] * 8
    cli.replies["verify"] = ["PASS 1 编译成功\nFAIL 2 越界检查失败"] * 6
    planning = await propose(service, tmp_path)
    assert planning["phase"] == "recovering"
    assert "execute" not in cli.steps and "interpret" not in cli.steps
    with pytest.raises(ValueError):
        decide(service, planning, "approve")
    approved = await wake(service, monkeypatch)
    assert approved["phase"] == "awaiting_plan" and approved["round"] == 1
    assert cli.steps.count("review") == 9 and "execute" not in cli.steps
    assert "需要验证数值范围" in [c for c in cli.calls if c.step == "draft"][-1].payload["objections"]
    decide(service, approved, "approve")
    verifying = await settle(service)
    assert verifying["phase"] == "recovering"
    assert cli.steps.count("verify") == 6 and "report" not in cli.steps
    with pytest.raises(ValueError):
        decide(service, verifying, "accept")
    task = await wake(service, monkeypatch)
    assert_ready(task, approved)
    assert cli.steps.count("review") == 9 and cli.steps.count("verify") >= 7
    assert cli.steps.count("report") == 1


async def test_two_malformed_twelve_point_reviews_recover_without_skipping_checks(mobile, tmp_path):
    service, cli = mobile
    cli.replies["draft"] = [dict(outline="检查全部", workers=["实现"],
                                 checks=[f"验收标准 {n}" for n in range(1, 13)])]

    async def batch():
        data = cli.calls[-1].payload
        assert len(data["approved"]["checks"]) == 12
        return {"results": [f"PASS {n} 证据第{n}项" for n in data["checkNumbers"]]}

    cli.replies["verify"] = ["格式错误", "PASS 1 只有一项"] + [batch] * 4
    approved = await propose(service, tmp_path)
    decide(service, approved, "approve")
    task = await settle(service)
    assert_ready(task, approved)
    indices = [n for c in cli.calls if c.step == "verify" for n in c.payload.get("checkNumbers", [])]
    assert indices == list(range(1, 13))
    assert cli.steps.count("execute") == 1 and cli.steps.count("report") == 1
    assert all(f"证据第{n}项" in task["report"] for n in indices)
    assert "格式错误" not in json.dumps(task, ensure_ascii=False)


@pytest.mark.parametrize("fault", [Unavailable("connection"), "PASS 1 错误的编号"])
async def test_partial_verification_is_restarted_when_a_peer_takes_over(mobile, tmp_path, fault):
    service, cli = mobile
    cli.replies["verify"] = [
        "不完整", "不完整", "PASS 1 前任的局部证据", fault,
        "PASS 1 接替者重新检查", "PASS 2 接替者逐条验证",
        "PASS 1 本人职责一\nPASS 2 本人职责二",
    ]
    approved = await propose(service, tmp_path, reviewers=2)
    decide(service, approved, "approve")
    task = await settle(service)
    assert_ready(task, approved)
    assert "前任的局部证据" not in task["report"] and "接替者重新检查" in task["report"]
    checks = [c for c in cli.calls if c.step == "verify" and c.model == "reviewer2"]
    assert [(c.payload["number"], c.payload.get("checkNumbers")) for c in checks] == [
        (1, [1]), (1, [2]), (2, None),
    ]
    assert cli.steps.count("execute") == 1


async def test_invalid_single_reviewer_backoff_is_finite(mobile, tmp_path, monkeypatch):
    service, cli = mobile
    cli.replies["verify"] = ["格式错误"] * 3
    approved = await propose(service, tmp_path)
    decide(service, approved, "approve")
    pending = await settle(service)
    assert pending["phase"] == "recovering" and "格式" in pending["recovery"]["reason"]
    assert cli.steps.count("verify") == 3 and "report" not in cli.steps
    assert_ready(await wake(service, monkeypatch), approved)
    assert cli.steps.count("execute") == 1
