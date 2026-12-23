"""Recover old rows without granting new authority or replaying uncertain writes."""

import json
import sqlite3

import pytest

from agentx import delivery, handoff, legacy_resume, prompts, recovery, team_progress


@pytest.fixture
def old():
    conn = sqlite3.connect(":memory:")
    team_progress.install(conn)
    handoff.install(conn)
    delivery.install(conn)
    member = dict(harness="codex", model="", effort="")
    config = dict(minutes=60, lead=member, scout=member, supervisors=[member], executors=[member] * 3)
    plan = dict(outline="approved outline", workers=["first", "second", "third"], checks=["test"])
    row = dict(id="old", round=3, phase="internal_hold", running=0, survey=0, hidden=0,
               config=json.dumps(config), report="old report is not evidence",
               plan=prompts.plan_text(plan, config), proposal=json.dumps(plan))
    team_progress.seed(conn, row)
    try:
        yield conn, row
    finally:
        conn.close()


def _workers(db, *states):
    db.executemany("""
        UPDATE ax_team_progress SET state=?,step='execute'
        WHERE taskId='old' AND round=3 AND role='executor' AND number=?
    """, [(state, n) for n, state in enumerate(states, 1)])


def _checkout(db, row, **updates):
    config = json.loads(row["config"])
    option = dict(mode="merge", repository="org/repo")
    config["gitDelivery"] = option
    row["config"] = json.dumps(config)
    state = dict(option=option, base="a" * 40, branch="agentx/old", status="working", passed=False, retry="")
    state.update(updates)
    db.execute("INSERT OR REPLACE INTO ax_delivery VALUES ('old',?)", (json.dumps(state),))


@pytest.mark.parametrize("phase", ["failed", "internal_hold"])
def test_blocked_worker_must_be_inspected_before_continuing(old, phase):
    db, row = old
    row["phase"] = phase
    _workers(db, "done", "blocked")
    db.execute("PRAGMA query_only=ON")
    assert legacy_resume.stage(db, row) == "executing"
    state = legacy_resume.restore(db, row)["execution"]
    assert state["next"] == 2 and state["pending"] == {"worker": 2, "direction": "second"}
    assert [(item["worker"], item["action"]) for item in state["work"]] == [(1, "done"), (2, "blocked")]
    assert row["report"] not in str(state)


@pytest.mark.parametrize("status", ["working", "blocked"])
def test_approved_git_hold_after_last_worker_restarts_at_full_verification(old, status):
    db, row = old
    _workers(db, "done", "done", "done")
    row["plan"] = "Git header\n\n" + row["plan"] + "\n\nHandoff notes"
    _checkout(db, row, status=status)
    state = legacy_resume.restore(db, row)["execution"]
    assert state["next"] == 4 and state["checks"] == 0 and "pending" not in state
    assert [item["worker"] for item in state["work"]] == [1, 2, 3]


@pytest.mark.parametrize("updates", [
    {"pending": "sha"}, {"commit": "sha"}, {"pr": 2}, {"merged": True}, {"pushed": "sha"},
    {"status": "verified"}, {"status": "merging"}, {"retry": "delivering"}, {"passed": True},
    {"base": ""}, {"option": {"mode": "push"}}, {"branch": "agentx/other"},
])
def test_delivery_or_changed_checkout_is_never_replayed(old, updates):
    db, row = old
    _workers(db, "done")
    _checkout(db, row, **updates)
    assert legacy_resume.stage(db, row) is None
    with pytest.raises(ValueError):
        legacy_resume.restore(db, row)


@pytest.mark.parametrize("changes", [
    {"phase": phase} for phase in ("completed", "cancelled", "awaiting_plan", "awaiting_result",
                                  "delivery_failed", "delivering", "merging", "executing")
] + [{"round": 4}, {"hidden": 1}, {"survey": 1}, {"running": 1}, {"proposal": "{"},
     {"proposal": "{}"}, {"plan": "different plan"}, {"plan": ""}])
def test_no_implicit_approval_or_incomplete_execution_records(old, changes):
    db, row = old
    _workers(db, "done")
    row.update(changes)
    assert legacy_resume.stage(db, row) is None


def test_planning_does_not_inherit_approval_or_seats_from_previous_round(old):
    db, row = old
    _workers(db, "done")
    row.update(round=4, plan="", proposal="{}")
    assert legacy_resume.stage(db, row) == "planning" and legacy_resume.restore(db, row) == {}
    _checkout(db, row, status="planning")
    assert legacy_resume.stage(db, row) == "planning"
    row["round"] = 3
    assert legacy_resume.stage(db, row) is None


@pytest.mark.parametrize("cause", ["handoff", "missing", "gap"])
def test_ambiguous_actor_history_requires_verification_before_repair(old, cause):
    db, row = old
    _workers(db, "done", "failed")
    if cause == "handoff":
        db.execute("INSERT INTO ax_handoffs VALUES ('old',3,'executor',2,1,'execute','served')")
    elif cause == "missing":
        db.execute("DELETE FROM ax_team_progress WHERE role='executor' AND number=3")
    else:
        _workers(db, "done", "failed", "done")
    state = legacy_resume.restore(db, row)["execution"]
    assert state["next"] == 4 and state["checks"] == 0 and "pending" not in state


@pytest.mark.parametrize("last", ["working", "failed", "queued"])
def test_missing_reply_never_triggers_an_immediate_second_write(old, last):
    db, row = old
    if last == "queued":
        _workers(db, "done")
    else:
        _workers(db, "done", last)
    state = legacy_resume.restore(db, row)["execution"]
    assert state["next"] == 2 and state["pending"]["worker"] == 2
    assert [item["worker"] for item in state["work"]] == [1]


def test_upgrade_offers_manual_resume_without_restarting_or_refilling_budget(old):
    db, row = old
    recovery.install(db)
    _workers(db, "done", "blocked")
    row["remaining"] = 3500
    db.execute("UPDATE ax_team_progress SET elapsedMs=300000 WHERE role='executor' AND number=1")
    db.execute("PRAGMA query_only=ON")
    assert recovery.public(db, row)["canResume"]
    with pytest.raises(ValueError):
        recovery.prepare(db, row, manual=False)
    stage, cursor, seconds = recovery.prepare(db, row, manual=True)
    assert stage == "executing" and cursor["execution"]["next"] == 2
    assert seconds == 3300
