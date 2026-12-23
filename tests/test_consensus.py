"""Exercise saved review boundaries and evidence-based recovery decisions."""

import json

import pytest

from agentx import decisions, engine, prompts
from agentx.availability import Unavailable
from test_engine import Script, settle, team


@pytest.mark.parametrize("substitution", [False, True])
async def test_resume_half_review_then_redraft_keeps_real_actor_private(tmp_path, monkeypatch, substitution):
    cli = Script()
    service = engine.Engine(tmp_path / "host.sqlite", cli, mobile_workflow=True)
    first = {"outline": "尚待修订的草案", "workers": ["第一版"], "checks": ["兼容"]}
    issue = "缺少旧接口用例"
    cli.replies["draft"] = [first, TimeoutError()]
    cli.replies["review"] = [f"REVISE {issue}", TimeoutError()]
    if substitution:
        # Reviewer 2 has to serve duty 1. Later both providers are reset.
        cli.replies["review"] = [Unavailable("quota"), f"REVISE {issue}", Unavailable("quota")]
    try:
        await service.start()
        service.save_config("p", str(tmp_path), team(reviewers=2))
        original = service.submit("p", "补上测试")
        for _ in range(2):
            paused = await settle(service)
            assert paused["phase"] == "recovering" and not paused["plan"]
            assert issue not in json.dumps(paused, ensure_ascii=False)
            await service.stop()
            monkeypatch.setattr(engine, "_now", lambda: paused["recovery"]["retryAt"])
            await service.start()
        ready = await settle(service)
        assert ready["id"] == original["id"] and ready["phase"] == "awaiting_plan"
        assert ready["brief"]["passes"] == 2 and "execute" not in cli.steps
        # Restarting a review resumes the next duty. A *new* draft starts
        # with no votes, even from reviewers who approved the first draft.
        drafts = [c.payload for c in cli.calls if c.step == "draft"]
        reviews = [c.payload for c in cli.calls if c.step == "review"]
        assert len(drafts) == 3 and drafts[1] == drafts[2]
        assert drafts[1]["draft"] == first and drafts[1]["objections"] == [issue]
        assert drafts[1]["objectionSources"][0]["actor"] == (2 if substitution else 1)
        assert [v["number"] for v in reviews] == ([1] if substitution else []) + [1, 2, 2, 1, 2]
        assert all(r["draft"] == first for r in reviews[:-2])
        assert reviews[-2].get("previousObjection") == (None if substitution else issue)
        assert "previousObjection" not in reviews[-1]
        assert not service._db.execute("SELECT 1 FROM ax_resume").fetchone()
    finally:
        await service.stop()


def test_check_history_tracks_disagreement_regression_and_reworded_failure_after_restart():
    discussion = decisions.Discussion()
    discussion.verification([["PASS 1 兼容", "FAIL 2 没有测试"], ["PASS 1 兼容", "PASS 2 有测试"]])
    first = discussion.followup()["reconciliation"]
    assert first["preserveChecks"] == [1]
    assert first["unresolvedChecks"] == [dict(check=2, conflict=True, streak=1, regression=False)]
    saved = json.loads(json.dumps(discussion.snapshot()))
    resumed = decisions.Discussion(saved)
    resumed.verification([["FAIL 1 回归", "FAIL 2 缺少覆盖"], ["FAIL 1 失败", "FAIL 2 未覆盖"]])
    second = resumed.followup()["reconciliation"]
    assert second["passNumber"] == 3 and second["strategy"] != first["strategy"]
    assert second["unresolvedChecks"] == [
        dict(check=1, conflict=False, streak=1, regression=True),
        dict(check=2, conflict=False, streak=2, regression=False),
    ]
    assert saved == discussion.snapshot()
    resumed.verification([["PASS 1 兼容", "PASS 2 已覆盖"]])
    assert resumed.followup()["reconciliation"]["unresolvedChecks"] == []


def test_repeated_objections_count_rounds_instead_of_reviewers():
    discussion = decisions.Discussion()
    discussion.note(["缺少 API 测试", "缺少api测试"])
    assert not discussion.followup()["reconciliation"]["repeated"]
    resumed = decisions.Discussion(discussion.snapshot())
    resumed.note(["缺少 API 测试"])
    assert resumed.followup()["reconciliation"]["repeated"] == ["缺少 API 测试"]
    resumed.note(["新的问题"])
    update = resumed.followup()["reconciliation"]
    assert update["preserve"] == ["缺少 API 测试"] and not update["repeated"]


@pytest.mark.parametrize("count", range(1, 13))
def test_split_verification_preserves_every_original_number(count):
    plan = {"checks": ["验收"] * count}
    groups = prompts.verify_groups(plan)
    assert count == 1 or len(groups) > 1
    results = []
    for group in groups:
        assert 1 <= len(group) <= 3
        message = prompts.prompt("verify", approved=plan, checkNumbers=group, formatRetry=True)
        assert f"恰有 {len(group)} 条" in message and "不要重新编号" in message
        wire = json.dumps({"results": [f"FAIL {n}：未复现" for n in group]})
        results.extend(prompts.parse("verify", wire, count, check_numbers=group))
    assert results == [f"FAIL {n} 未复现" for n in range(1, count + 1)]


@pytest.mark.parametrize("raw", [
    "PASS 1 错误地重新编号", "通过 4 推断", "PASS 4：", "PASS 4 :", "PASS 4 通过 FAIL 4 失败",
    '{"results":["PASS 4 证据"],"action":"stop"}', "PASS 4 额外结论\nFAIL 5 失败",
])
def test_ambiguous_subcheck_cannot_approve(raw):
    with pytest.raises(prompts.InvalidReply):
        prompts.parse("verify", raw, 8, check_numbers=[4])


def test_inspection_requires_explicit_readonly_decision():
    message = prompts.prompt("inspect", role="lead", interrupted=dict(worker=1, direction="补测"))
    assert "全程只读" in message and "禁止重新触发副作用" in message
    for action in ("done", "retry", "stop"):
        response = dict(action=action, text="核对工作区记录")
        assert prompts.parse("inspect", json.dumps(response)) == response
    for raw in ("DONE 已执行", '{"action":"approve","text":"通过"}',
                '{"action":"done","text":"通过","worker":2}'):
        with pytest.raises(prompts.InvalidReply):
            prompts.parse("inspect", raw)
