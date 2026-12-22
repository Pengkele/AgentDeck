"""Acceptance tests for provider failures outside the execution role.

Use real workflow and telemetry code. The scripted CLI fails based on the actual
binding it is asked to run, independently of the seat named in the prompt.
"""

import asyncio
from collections import Counter, defaultdict
import json
from types import SimpleNamespace

import pytest
import pytest_asyncio

from agentx import engine
from agentx.availability import Unavailable
from agentx.nicknames import nickname


def seat(role, number):
    key = f"{role}-{number}"
    return dict(harness="codex" if number == 1 else "claude", model=key,
                effort="medium" if number == 1 else "high",
                title=f"岗位 {key}", instructions=f"仅负责 {key} 的独立核查")


def team():
    return {
        "lead": seat("lead", 1), "coLeads": [seat("lead", 2)],
        "scout": seat("scout", 1), "additionalScouts": [seat("scout", 2)],
        "supervisors": [seat("supervisor", n) for n in (1, 2)],
        "executors": [seat("executor", 1)],
        "acceptors": [seat("acceptor", n) for n in (1, 2)],
        "minutes": 4, "schedule": {"unit": "hour", "every": 1},
    }


APPROVED = {"outline": "保持现有接口", "workers": ["实现导出"], "checks": ["接口兼容", "测试通过"]}


class Provider:
    def __init__(self):
        self.calls = []
        self.down = {}
        self.replies = defaultdict(list)
        self.hook = None

    async def __call__(self, *, role, binding, cwd, project_id, prompt, timeout):
        # Each successful invocation contributes a different count. This catches
        # both attribution to the wrong seat and duplicate accounting.
        task = self.service.tasks()[0]
        payload = json.loads(prompt.splitlines()[-1])
        actor_role, number = binding["model"].rsplit("-", 1)
        call = SimpleNamespace(
            step=prompt.splitlines()[0].split()[-1], role=role, acting=int(number), actor_role=actor_role,
            binding=binding, target=payload["number"], payload=payload, timeout=timeout,
            activity=task["activity"], roster=self.service.team(task["id"])["members"],
            success=False, tokens=None,
        )
        self.calls.append(call)
        if len(self.calls) > 80:
            raise RuntimeError("循环未停止")
        if self.hook:
            await self.hook(call)
        error = self.down.get((call.step, role, call.acting))
        if error:
            call.tokens = getattr(error, "tokens", None)
            raise error
        key = call.step, role, call.target
        answer = self.replies[key].pop(0) if self.replies[key] else {
            "survey": f"SUGGEST 提案 {call.target}",
            "synthesize": "SUGGEST 汇总方向",
            "screen": "APPROVE 立项通过",
            "draft": APPROVED,
            "review": f"APPROVE 私有评审记录 {role}-{call.target}",
            "execute": "DONE 执行完成",
            "verify": f"PASS 1 交付记录 {role}-{call.target}\nPASS 2 独立测试",
            "rework": "RETRY 1 补充兼容测试",
            "report": "负责人最终反馈",
        }[call.step]
        call.success, call.tokens = True, 100 + len(self.calls)
        return {"text": answer if isinstance(answer, str) else json.dumps(answer), "tokens": call.tokens}

    def successful(self, step):
        return [call for call in self.calls if call.step == step and call.success]

    def check_identities(self):
        for call in self.calls:
            assert call.role == call.actor_role
            actor = seat(call.role, call.acting)
            assert all(call.binding[k] == actor[k] for k in ("harness", "model", "effort"))
            owner = seat(call.role, call.target)
            assert call.payload["title"] == owner["title"]
            assert call.payload["instructions"] == owner["instructions"]
            if call.acting != call.target:
                assert call.payload["handoff"]["acting"] == call.acting
                assert call.payload["handoff"]["assigned"] == call.target
                assert call.activity["assignedNumber"] == call.target
                covered = next(m for m in call.roster
                               if m["role"] == call.role and m["number"] == call.target)
                assert covered["state"] == "skipped" and "startedAt" not in covered
            assert (call.activity["role"], call.activity["number"]) == (call.role, call.acting)
            assert call.activity["harness"] == actor["harness"]
            working = [(m["role"], m["number"]) for m in call.roster if m["state"] == "working"]
            assert working == [(call.role, call.acting)]

    def check_usage(self, task):
        expected = defaultdict(Counter)
        for call in self.calls:
            if call.tokens is not None:
                key = call.role, call.acting, call.binding["harness"], call.binding["model"]
                expected[key].update(tokens=call.tokens, calls=1)
        actual = {(m["role"], m["number"], m["harness"], m["model"]):
                  dict(tokens=m["tokens"], calls=m["calls"]) for m in task.get("tokenBreakdown", [])}
        assert actual == expected
        assert task.get("tokens") == (sum(m["tokens"] for m in expected.values()) if expected else None)
        for member in self.service.team(task["id"])["members"]:
            key = member["role"], member["number"], member["harness"], member["model"]
            assert member.get("tokens") == expected.get(key, {}).get("tokens")
            assert member["state"] != "working"


@pytest_asyncio.fixture
async def lab(tmp_path, monkeypatch):
    cli = Provider()
    cli.now = 1_800_000_000
    cli.root = str(tmp_path)
    monkeypatch.setattr(engine, "_now", lambda: cli.now)
    service = engine.Engine(tmp_path / "roles.sqlite3", cli)
    cli.service = service
    await service.start()
    service.save_config("p", cli.root, team())
    try:
        yield service, cli
    finally:
        await service.stop()


async def settle(service):
    async with asyncio.timeout(4):
        while service.busy():
            await asyncio.sleep(0)
    return next(iter(service.tasks()), None)


def decide(service, task, action):
    return service.decide(task["id"], task["revision"], action)


async def plan_for(service, cli):
    service.submit("p", "修复导出")
    plan = await settle(service)
    assert plan["phase"] == "awaiting_plan"
    assert not cli.successful("execute")
    return plan


@pytest.mark.asyncio
@pytest.mark.parametrize(("step", "role", "faulty", "kind", "tokens"), [
    ("draft", "lead", 1, "quota", 7),
    ("review", "lead", 2, "connection", None),
    ("review", "supervisor", 1, "quota", None),
    ("verify", "supervisor", 2, "connection", 11),
    ("verify", "acceptor", 1, "quota", 19),
    ("report", "lead", 1, "connection", None),
])
async def test_handoff_keeps_every_duty_and_actual_binding(lab, step, role, faulty, kind, tokens):
    service, cli = lab
    cli.down[step, role, faulty] = Unavailable(kind, tokens=tokens)
    plan = await plan_for(service, cli)
    # Remove all stand-ins from the project defaults after the plan was frozen.
    changed = team()
    changed.update(coLeads=[], additionalScouts=[], supervisors=[seat("supervisor", 1)], acceptors=[])
    service.save_config("p", cli.root, changed)
    decide(service, plan, "approve")
    with pytest.raises(ValueError):
        decide(service, plan, "approve")
    result = await settle(service)
    assert result["phase"] == "awaiting_result" and result["plan"] == plan["plan"]
    assert result["report"].startswith("验收通过")
    assert len(cli.successful("execute")) == len(cli.successful("report")) == 1
    assert cli.successful("execute")[0].payload["approved"] == APPROVED
    assert any(c.role == role and c.target == faulty and c.acting != faulty for c in cli.successful(step))
    substitute = 3 - faulty
    stand_in = next(m for m in service.team(result["id"])["members"]
                    if (m["role"], m["number"]) == (role, substitute))
    assert stand_in["calls"] == sum(c.role == role and c.acting == substitute for c in cli.calls)
    for number in (faulty, substitute):
        assert nickname(result["id"], role, number)[0] in result["report"]
    if step == "verify":
        summary = cli.successful("report")[0].payload
        index = summary["reviewDuties"].index([role, faulty])
        assert summary["reviewers"][index] == [role, substitute]
        assert f"交付记录 {role}-{faulty}" in summary["evidence"][index][0]
    assert Counter((c.role, c.target) for c in cli.successful("review")) == Counter([
        ("lead", 2), ("supervisor", 1), ("supervisor", 2)
    ])
    assert Counter((c.role, c.target) for c in cli.successful("verify")) == Counter([
        ("supervisor", 1), ("supervisor", 2), ("acceptor", 1), ("acceptor", 2)
    ])
    # Never substitute a peer's vote or evidence for a fresh independent call.
    for check in cli.successful("verify"):
        assert check.payload["approved"] == APPROVED and "evidence" not in check.payload
        assert "交付记录" not in json.dumps(check.payload, ensure_ascii=False)
        assert f"交付记录 {check.role}-{check.target}" in result["report"]
    for review in cli.successful("review"):
        assert "私有评审记录" not in json.dumps(review.payload, ensure_ascii=False)
    cli.check_identities()
    cli.check_usage(result)
    assert decide(service, result, "accept")["phase"] == "completed"


@pytest.mark.asyncio
async def test_coverage_persists_across_approval_pause_and_restart_but_resets_next_round(lab):
    service, cli = lab
    cli.down["review", "supervisor", 1] = Unavailable("quota")
    plan = await plan_for(service, cli)
    assert all(nickname(plan["id"], "supervisor", n)[0] in plan["plan"] for n in (1, 2))
    await service.stop()
    cli.down.clear()
    await service.start()
    assert service.tasks() == [plan]
    decide(service, plan, "approve")
    report = await settle(service)
    assert report["phase"] == "awaiting_result"
    review = [(c.target, c.acting) for c in cli.successful("verify") if c.role == "supervisor"]
    assert sorted(review) == [(1, 2), (2, 2)]
    assert cli.successful("report")[0].payload["reviewers"].count(["supervisor", 2]) == 2
    service.decide(report["id"], report["revision"], "revise", "再检查一轮")
    revised = await settle(service)
    assert revised["round"] == 2 and revised["phase"] == "awaiting_plan"
    second_round = [(c.target, c.acting) for c in cli.successful("review")
                    if c.role == "supervisor" and c.activity["round"] == 2]
    assert sorted(second_round) == [(1, 1), (2, 2)]
    assert len(cli.successful("execute")) == 1
    cli.check_identities()
    cli.check_usage(revised)


@pytest.mark.asyncio
async def test_explicit_single_acceptor_failure_cannot_fall_back_to_supervisor_or_lead(lab):
    service, cli = lab
    service.save_config("p", cli.root, team() | {"acceptors": [seat("acceptor", 1)]})
    cli.down["verify", "acceptor", 1] = Unavailable("connection")
    decide(service, await plan_for(service, cli), "approve")
    failed = await settle(service)
    assert failed["phase"] == "failed"
    assert cli.calls[-1].role == "acceptor" and not cli.calls[-1].success
    assert [(c.role, c.target) for c in cli.successful("verify")] == [("supervisor", 1), ("supervisor", 2)]
    assert not cli.successful("report")
    cli.check_identities()


@pytest.mark.asyncio
@pytest.mark.parametrize(("step", "role", "faulty"), [
    ("survey", "scout", 1), ("synthesize", "lead", 1),
    ("screen", "lead", 2), ("screen", "supervisor", 2),
])
async def test_independent_scout_proposals_and_filing_votes(lab, step, role, faulty):
    service, cli = lab
    cli.down[step, role, faulty] = Unavailable("connection")
    cli.now += 3600
    await service.tick()
    task = await settle(service)
    assert task["phase"] == "awaiting_plan" and not cli.successful("execute")
    assert [c.target for c in cli.successful("survey")] == [1, 2]
    assert all("candidates" not in c.payload for c in cli.successful("survey"))
    assert cli.successful("synthesize")[0].payload["candidates"] == [
        {"scout": 1, "text": "提案 1"}, {"scout": 2, "text": "提案 2"}
    ]
    assert cli.successful("synthesize")[0].payload["candidateSources"] == [
        dict(role="scout", number=c.target, actor=c.acting, focus="自定义职责")
        for c in cli.successful("survey")
    ]
    assert Counter((c.role, c.target) for c in cli.successful("screen")) == Counter([
        ("lead", 1), ("lead", 2), ("supervisor", 1), ("supervisor", 2)
    ])
    assert any(c.role == role and c.target == faulty and c.acting != faulty for c in cli.successful(step))
    cli.check_identities()
    cli.check_usage(task)


async def test_private_duties_and_decisions_stay_out_of_other_seats_prompts(lab):
    service, cli = lab
    cli.now += 3600
    await service.tick()
    plan = await settle(service)
    assert plan["phase"] == "awaiting_plan" and not cli.successful("execute")
    decide(service, plan, "approve")
    assert (await settle(service))["phase"] == "awaiting_result"
    members = engine.team_progress.roster(team())
    for call in cli.calls:
        data = call.payload
        assert ("candidateSources" in data) == (call.step == "synthesize")
        assert ("objectionSources" in data) == (call.step == "draft")
        if call.step not in ("survey", "screen", "review", "verify"):
            continue
        peers = {(c.role, c.target) for c in cli.successful(call.step)} - {(call.role, call.target)}
        message = json.dumps(data, ensure_ascii=False)
        assert data["instructions"] == seat(call.role, call.target)["instructions"]
        assert data["team"].keys() == members.keys()
        for role, group in members.items():
            for n, (original, shown) in enumerate(zip(group, data["team"][role], strict=True), 1):
                assert shown["title"] == original["title"]
                if (role, n) in peers:
                    assert shown["instructions"] == "" and original["instructions"] not in message
                else:
                    assert shown["instructions"] == original["instructions"]
        assert not any(marker in message for marker in ("提案 1", "提案 2", "立项通过", "私有评审记录", "交付记录"))
        if call.step == "review":
            assert data["executors"] == team()["executors"] and data["draft"] == APPROVED
        if call.step == "screen":
            assert data["idea"] == "汇总方向"
        if call.step == "verify":
            assert data["approved"] == APPROVED and data["work"][0]["text"] == "执行完成"


async def test_same_actor_multiple_objections_refresh_each_pass(lab):
    service, cli = lab
    cli.down["review", "supervisor", 1] = Unavailable("quota")
    cli.replies["review", "lead", 2] = ["REVISE 保留入口"]
    cli.replies["review", "supervisor", 1] = ["REVISE 保留入口"]
    cli.replies["review", "supervisor", 2] = ["REVISE 删除入口", "REVISE 先补兼容测试"]
    plan = await plan_for(service, cli)
    drafts = [c.payload for c in cli.successful("draft")]
    assert len(drafts) == 3 and drafts[1]["objections"] == ["保留入口", "保留入口", "删除入口"]
    assert drafts[1]["objectionSources"] == [
        dict(role=role, number=n, actor=2, focus="自定义职责")
        for role, n in [("lead", 2), ("supervisor", 1), ("supervisor", 2)]
    ]
    assert drafts[2]["objections"] == ["先补兼容测试"]
    assert drafts[2]["objectionSources"] == drafts[1]["objectionSources"][-1:]
    reviews = cli.successful("review")
    assert [c.payload.get("previousObjection") for c in reviews] == [
        None, None, None, "保留入口", "保留入口", "删除入口", None, None, "先补兼容测试",
    ]
    assert all("objections" not in c.payload and "objectionSources" not in c.payload for c in reviews)
    cli.check_usage(plan)


async def test_unavailable_during_rereview_never_forwards_predecessor_objection(lab):
    service, cli = lab
    cli.replies["review", "supervisor", 1] = ["REVISE 前任专属异议"]
    cli.replies["review", "supervisor", 2] = ["REVISE 本人专属异议"]

    async def interrupt(call):
        if (call.step, call.role, call.acting) == ("review", "supervisor", 1) and len(cli.successful("draft")) == 2:
            cli.down["review", "supervisor", 1] = Unavailable("connection", tokens=2)

    cli.hook = interrupt
    plan = await plan_for(service, cli)
    first, retry, own = [c for c in cli.calls if c.step == "review" and c.role == "supervisor"][-3:]
    assert first.payload["previousObjection"] == "前任专属异议" and not first.success
    assert (retry.target, retry.acting) == (1, 2) and retry.success
    assert retry.payload["focus"] == first.payload["focus"]
    assert "previousObjection" not in retry.payload and "前任专属异议" not in str(retry.payload)
    assert own.payload["previousObjection"] == "本人专属异议"
    cli.check_identities()
    cli.check_usage(plan)


@pytest.mark.asyncio
async def test_replacement_can_veto_a_research_filing(lab):
    service, cli = lab
    cli.down["screen", "supervisor", 1] = Unavailable("quota")
    cli.replies["screen", "supervisor", 1].append("DECLINE 缺少独立证据")
    cli.now += 3600
    await service.tick()
    assert await settle(service) is None
    assert any(c.role == "supervisor" and c.acting == 2 and c.target == 1 for c in cli.successful("screen"))
    assert not cli.successful("draft")
    cli.check_identities()


@pytest.mark.asyncio
async def test_co_lead_substitute_objection_requires_a_new_plan_and_all_reviews(lab):
    service, cli = lab
    cli.down["review", "lead", 2] = Unavailable("connection")
    cli.replies["review", "lead", 2].append("REVISE 明确回退步骤")
    await plan_for(service, cli)
    drafts = cli.successful("draft")
    assert len(drafts) == 2 and "明确回退步骤" in str(drafts[1].payload["objections"])
    assert Counter((c.role, c.target) for c in cli.successful("review")) == {
        ("lead", 2): 2, ("supervisor", 1): 2, ("supervisor", 2): 2
    }
    cli.check_identities()


@pytest.mark.asyncio
async def test_failed_acceptance_by_stand_in_reaches_lead_and_all_repeat_after_rework(lab):
    service, cli = lab
    cli.down["verify", "acceptor", 1] = Unavailable("quota")
    cli.replies["verify", "acceptor", 1].append("FAIL 1 漏掉旧接口\nPASS 2 测试成功")
    cli.down["rework", "lead", 1] = Unavailable("connection", tokens=9)
    plan = await plan_for(service, cli)
    decide(service, plan, "approve")
    task = await settle(service)
    assert task["phase"] == "awaiting_result" and task["report"].startswith("验收通过")
    assert len(cli.successful("rework")) == 1
    rework = cli.successful("rework")[0]
    assert rework.acting == 2 and rework.target == 1
    assert "漏掉旧接口" in str(rework.payload["evidence"])
    # The same surviving verifier passed their own two checks but failed one
    # of the substituted checks. Neither decision may hide the other.
    first_pass = next(m for m in rework.roster if m["role"] == "acceptor" and m["number"] == 2)
    assert (first_pass["state"], first_pass["passedChecks"], first_pass["totalChecks"]) == ("failed", 3, 4)
    final_pass = next(m for m in service.team(task["id"])["members"]
                      if m["role"] == "acceptor" and m["number"] == 2)
    assert (final_pass["state"], final_pass["passedChecks"], final_pass["totalChecks"]) == ("done", 4, 4)
    assert [c.payload["direction"] for c in cli.successful("execute")] == ["实现导出", "补充兼容测试"]
    checks = cli.successful("verify")
    assert Counter((c.role, c.target) for c in checks) == {
        ("supervisor", 1): 2, ("supervisor", 2): 2, ("acceptor", 1): 2, ("acceptor", 2): 2
    }
    assert all(c.payload["approved"] == APPROVED and "evidence" not in c.payload for c in checks)
    assert all(c.acting == 2 for c in checks if c.role == "acceptor")
    cli.check_identities()
    cli.check_usage(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(("step", "role"), [
    ("survey", "scout"), ("draft", "lead"), ("review", "supervisor"),
    ("verify", "acceptor"), ("report", "lead"),
])
async def test_all_same_role_seats_unavailable_stop_without_borrowing_other_roles(lab, step, role):
    service, cli = lab
    cli.down[step, role, 1] = Unavailable("quota")
    cli.down[step, role, 2] = Unavailable("connection")
    if step == "survey":
        cli.now += 3600
        await service.tick()
    elif step in ("verify", "report"):
        decide(service, await plan_for(service, cli), "approve")
    else:
        service.submit("p", "不能突破岗位边界")
    failed = await settle(service)
    assert failed["phase"] == "failed"
    first = next(i for i, c in enumerate(cli.calls) if c.role == role and c.step == step)
    attempts = cli.calls[first:]
    assert len(attempts) == 2 and {c.acting for c in attempts} == {1, 2}
    assert all(c.role == role and c.step == step for c in attempts)
    assert "activity" not in failed
    await service.tick()
    assert not service.busy()
    cli.check_identities()
    cli.check_usage(failed)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    RuntimeError("quota 429"), TimeoutError("网络中断"), None,
    BrokenPipeError("CLI stdin closed"),
    ConnectionError("TLS handshake failed: untrusted certificate"),
    ConnectionError("access denied by sandbox"),
    ConnectionError("网络连接中断，任务已取消"),
])
async def test_untyped_errors_or_invalid_review_never_trigger_transfer(lab, error):
    service, cli = lab
    if error:
        cli.down["review", "supervisor", 1] = error
    else:
        cli.replies["review", "supervisor", 1].append("看上去没问题")
    service.submit("p", "方案")
    assert (await settle(service))["phase"] == "failed"
    assert [c.acting for c in cli.calls if c.role == "supervisor"] == [1]
    assert not cli.successful("execute")


@pytest.mark.asyncio
async def test_confirmed_transport_reset_hands_off_without_exposing_diagnostics(lab):
    service, cli = lab
    marker = "private-diagnostic-marker"
    cli.down["review", "supervisor", 1] = ConnectionResetError(f"peer reset: {marker}")
    task = await plan_for(service, cli)
    replacement = next(c for c in cli.successful("review") if c.role == "supervisor" and c.target == 1)
    assert replacement.acting == 2
    assert replacement.payload["handoff"]["cause"] == "connection"
    assert marker not in json.dumps([task, service.team(task["id"]), replacement.payload])
    cli.check_identities()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_during", ["original", "stand_in"])
async def test_cancel_while_original_or_stand_in_waits_prevents_late_handoff(lab, cancel_during):
    service, cli = lab
    paused = asyncio.Event()
    cli.down["verify", "acceptor", 1] = Unavailable("quota")

    async def freeze(call):
        if call.role == "acceptor" and call.acting == (1 if cancel_during == "original" else 2):
            paused.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # A late network error can arrive while the process tree drains.
                raise Unavailable("connection") from None

    cli.hook = freeze
    decide(service, await plan_for(service, cli), "approve")
    await asyncio.wait_for(paused.wait(), 2)
    before = len(cli.calls)
    decide(service, service.tasks()[0], "cancel")
    final = await settle(service)
    assert final["phase"] == "cancelled" and len(cli.calls) == before
    assert "activity" not in final and not cli.successful("report")
    cli.check_identities()


@pytest.mark.asyncio
async def test_replacement_shares_original_work_deadline(lab):
    service, cli = lab
    plan = await plan_for(service, cli)
    cli.down["verify", "supervisor", 1] = Unavailable("connection")
    with service._db:
        service._db.execute("UPDATE ax_tasks SET remaining=0.6 WHERE id=?", (plan["id"],))

    async def delayed(call):
        if call.role == "supervisor":
            if call.acting == 1:
                await asyncio.sleep(0.08)
            else:
                await asyncio.Event().wait()

    cli.hook = delayed
    decide(service, plan, "approve")
    failed = await settle(service)
    assert failed["phase"] == "failed" and "超时" in failed["report"]
    first, fallback = [c for c in cli.calls if c.step == "verify"]
    assert 0 < fallback.timeout < first.timeout - 0.04 < 0.6
    assert not cli.successful("report") and "activity" not in failed
    cli.check_identities()
