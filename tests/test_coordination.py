from copy import deepcopy
import json

import pytest

from agentx import prompts
from agentx.coordination import Coordination


REVIEWERS = [("lead", 2), ("supervisor", 1), ("supervisor", 2)]
VERIFIERS = [("supervisor", 1), ("supervisor", 2), ("acceptor", 1)]


def team(**counts):
    sizes = dict(lead=2, scout=3, supervisor=2, executor=1, acceptor=1) | counts
    return {role: [dict(title=f"{role}-{n}") for n in range(1, count + 1)]
            for role, count in sizes.items()}


@pytest.mark.parametrize(("step", "seat", "participants", "inputs"), [
    ("survey", ("scout", 2), [("scout", n) for n in range(1, 4)], {"recent": [{"goal": "旧任务"}]}),
    ("screen", ("lead", 1), [("lead", 1), *REVIEWERS], {"idea": "待立案"}),
    ("screen", ("supervisor", 1), [("lead", 1), *REVIEWERS], {"idea": "待立案"}),
    ("review", ("lead", 2), REVIEWERS, dict(workerCount=1, executors=[{"model": "原执行人"}],
                                           budgetMinutes=60, priorRound={"feedback": "修改"},
                                           draft={"checks": ["验收"]})),
    ("verify", ("acceptor", 1), VERIFIERS, dict(approved={"checks": ["甲", "乙"]}, work=[{"text": "执行记录"}])),
])
def test_independent_prompt_only_shows_own_and_nonparticipant_duties(step, seat, participants, inputs):
    members = team()
    for entries in members.values():
        for entry in entries:
            entry["instructions"] = f"独有职责[{entry['title']}]" + "文" * 900
    roster = {role: [dict(title=m["title"], instructions=m["instructions"][:50] + "…") for m in entries]
              for role, entries in members.items()}
    shared = dict.fromkeys(("candidates", "candidateSources", "votes", "objections", "objectionSources",
                            "previousObjection", "evidence", "reviewers", "reviewDuties"), "他人结论") | inputs
    original = deepcopy((members, roster, shared))
    coordination = Coordination(members, roster, REVIEWERS, VERIFIERS)
    data = coordination.context(step, *seat, seat[1], shared)
    message = prompts.prompt(step, goal="目标", **data)
    assert "他人结论" not in message
    assert data["team"].keys() == roster.keys()
    for role, entries in roster.items():
        for n, (entry, shown) in enumerate(zip(entries, data["team"][role], strict=True), 1):
            if (role, n) in participants and (role, n) != seat:
                assert shown == dict(title=entry["title"], instructions="")
                assert f"独有职责[{entry['title']}]" not in message
            else:
                assert shown == entry
    duty = members[seat[0]][seat[1] - 1]
    assert data["title"] == duty["title"] and data["instructions"] == duty["instructions"]
    assert all(data[key] == value for key, value in inputs.items())
    assert ("focus" in data) == (step != "screen")
    assert (members, roster, shared) == original


@pytest.mark.parametrize(("step", "seat", "fields"), [
    ("draft", ("lead", 1), {"objections": ["缺测试"], "objectionSources": [{"number": 2}]}),
    ("synthesize", ("lead", 1), {"candidates": [{"scout": 3, "text": "提案"}]}),
    ("execute", ("executor", 1), {"direction": "实施", "work": []}),
    ("report", ("lead", 1), {"evidence": [["FAIL 1 未通过"]]}),
])
def test_other_steps_keep_team_and_inputs(step, seat, fields):
    roster = team()
    roster["supervisor"][0]["instructions"] = "保留"
    data = Coordination(roster, roster, REVIEWERS, VERIFIERS).context(step, *seat, 1, fields)
    assert data == dict(fields, role=seat[0], number=1, title=roster[seat[0]][0]["title"],
                        instructions="", team=roster)


@pytest.mark.parametrize("step,role", [
    ("survey", "scout"), ("review", "supervisor"), ("verify", "supervisor"),
])
def test_single_seat_is_comprehensive_unless_customized(step, role):
    seats = [("supervisor", 1)]
    for instructions in (" \n\t ", "专查边界条件"):
        roster = team(lead=1, scout=1, supervisor=1, acceptor=0)
        roster[role][0]["instructions"] = instructions
        data = Coordination(roster, roster, seats, seats).context(step, role, 1, 1, {})
        assert data["instructions"] == instructions
        if instructions.strip():
            assert data["focus"] == "自定义职责"
        else:
            assert "综合检查" in data["focus"] and "效率" in data["focus"]


def test_rotation_follows_stage_order_across_roles_even_on_handoff():
    roster = team(scout=5, supervisor=5, acceptor=5)
    reviewers = [("lead", 2), *(("supervisor", n) for n in range(1, 6))]
    verifiers = [("supervisor", 1), *(("acceptor", n) for n in range(1, 6))]
    coordination = Coordination(roster, roster, reviewers, verifiers)
    for step, seats, topics in [
        ("survey", [("scout", n) for n in range(1, 6)], ("价值", "实现", "效率", "风险")),
        ("review", reviewers, ("正确性", "兼容性", "测试", "权限", "效率")),
        ("verify", verifiers, ("正确性", "兼容性", "测试", "权限", "效率")),
    ]:
        focuses = [coordination.context(step, role, n, 1, {})["focus"] for role, n in seats]
        assert all(topic in focus for topic, focus in zip(topics, focuses[:-1], strict=True))
        assert focuses[-1] == focuses[0] and len(set(focuses)) == len(topics)


def test_candidate_sources_follow_original_seats_through_skips_and_substitution():
    roster = team()
    roster["scout"][2]["instructions"] = "关注构建"
    coordination = Coordination(roster, roster, REVIEWERS, VERIFIERS)
    surveys = [dict(action=action, text="重复建议") for action in ("suggest", "skip", "suggest")]
    coverage = {("scout", 1, "survey"): 3, ("scout", 3, "screen"): 1}
    candidates, sources = coordination.candidates(surveys, coverage)
    assert candidates == [dict(scout=n, text="重复建议") for n in (1, 3)]
    assert sources == [dict(role="scout", number=n, actor=3,
                            focus=coordination.context("survey", "scout", n, 3, {})["focus"]) for n in (1, 3)]
    assert "价值" in sources[0]["focus"] and sources[1]["focus"] == "自定义职责"


def test_duplicate_and_conflicting_votes_keep_separate_sources_and_private_history():
    roster = team(supervisor=3)
    reviewers = [*REVIEWERS, ("supervisor", 3)]
    coordination = Coordination(roster, roster, reviewers, VERIFIERS)
    coverage = {("lead", 2, "review"): 1, ("supervisor", 2, "review"): 1,
                ("supervisor", 3, "review"): 1, ("supervisor", 3, "verify"): 2}
    votes = [dict(action="revise", text=text) for text in ("保留接口", "保留接口", "删除接口")]
    votes.insert(1, dict(action="approve", text="通过意见"))
    original = deepcopy((votes, coverage))
    objections, sources, previous = coordination.objections(votes, coverage)
    assert objections == ["保留接口", "保留接口", "删除接口"]
    assert sources == [dict(role=role, number=n, actor=1,
                            focus=coordination.context("review", role, n, 1, {})["focus"])
                       for role, n in [("lead", 2), ("supervisor", 2), ("supervisor", 3)]]
    assert len({s["focus"] for s in sources}) == 3
    assert previous == {("lead", 2, 1): "保留接口", ("supervisor", 2, 1): "保留接口",
                        ("supervisor", 3, 1): "删除接口"}
    assert (votes, coverage) == original

    shared = {"draft": {"outline": "修订稿"}}
    own = coordination.context("review", "supervisor", 3, 1, shared, previous)
    assert own["previousObjection"] == "删除接口" and "保留接口" not in json.dumps(own, ensure_ascii=False)
    assert shared == {"draft": {"outline": "修订稿"}}
    # A failed attempt can be retried by a different actor on the same seat.
    shared["handoff"] = dict(assigned=3, acting=2, cause="quota")
    retry = coordination.context("review", "supervisor", 3, 2, shared, previous)
    assert "previousObjection" not in retry and retry["focus"] == own["focus"]
    assert retry["handoff"] == shared["handoff"]
    assert "previousObjection" not in coordination.context("review", "supervisor", 1, 1, {}, previous)
    assert "previousObjection" not in coordination.context("verify", "supervisor", 2, 1, {}, previous)

    next_votes = [votes[1], votes[1], votes[1], votes[-1]]
    _, _, updated = coordination.objections(next_votes, coverage)
    assert updated == {("supervisor", 3, 1): "删除接口"}
    assert "previousObjection" not in coordination.context("review", "lead", 2, 1, {}, updated)
    assert coordination.objections([votes[1]] * len(reviewers), coverage) == ([], [], {})


def test_only_exact_reviewer_can_recover_full_text_beyond_draft_limit():
    roster = team(supervisor=11)
    roster["lead"][1]["instructions"] = "核查兼容性"
    reviewers = [("lead", 2), *(("supervisor", n) for n in range(1, 12))]
    coordination = Coordination(roster, roster, reviewers, VERIFIERS)
    full = "异" * 2398 + "结尾"
    votes = [dict(action="revise", text=full)] + [dict(action="approve", text="通过")] * 11
    objections, sources, previous = coordination.objections(votes, {("lead", 2, "review"): 1})
    assert objections == [full[:28000 // len(votes)] + "…"]
    assert sources == [dict(role="lead", number=2, actor=1, focus="自定义职责")]
    own = coordination.context("review", "lead", 2, 1, {}, previous)
    assert own["previousObjection"] == full and own["instructions"] == "核查兼容性"
    for role, number, actor in [("supervisor", 2, 1), ("lead", 2, 2)]:
        other = coordination.context("review", role, number, actor, {}, previous)
        assert "previousObjection" not in other
