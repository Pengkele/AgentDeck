"""Read-only recovery of 2.x tasks that predate durable step checkpoints.

Only an explicit decision on a stopped task may use this adapter. The old
member ledger records *actors*, not necessarily their assigned duties. Its
summaries can help avoid replaying writes, never certify a passing check.
"""

import json

from . import delivery, prompts


def _safe_checkout(db, row, option, approved):
    state = delivery.read(db, row["id"])
    if option is None:
        return state == {}
    if not option or not isinstance(option, dict):
        return False
    if state == {}:
        return not approved  # Preparation may have failed before creating a checkout.
    # A commit or remote operation (even from an earlier round) needs the
    # delivery state machine to reconcile it. Never infer its outcome here.
    if (state.get("option") != option or state.get("branch") != "agentx/" + row["id"]
            or any(state.get(k) for k in ("passed", "retry", "pending", "commit", "pushed", "pr", "merged"))):
        return False
    if approved:
        return bool(state.get("base")) and state.get("status") in ("working", "blocked")
    return state.get("status") in ("preparing", "planning")


def stage(db, row) -> str | None:
    """Return the only stage the old records support, never a human decision."""
    if (row["phase"] not in ("internal_hold", "failed") or row["running"]
            or row["hidden"] or row["survey"]):
        return None
    started = db.execute("""
        SELECT 1 FROM ax_team_progress WHERE taskId=? AND round=?
        AND ((role='executor' AND step='execute')
            OR (role='lead' AND step IN ('resolve','rework','report'))
            OR (role IN ('supervisor','acceptor') AND step='verify')) LIMIT 1
    """, (row["id"], row["round"])).fetchone() is not None
    try:
        config = json.loads(row["config"])
        if not _safe_checkout(db, row, config.get("gitDelivery"), started):
            return None
        if not started:
            # An incomplete planning round must still reach awaiting_plan.
            if not row["plan"] and json.loads(row["proposal"]) == {}:
                return "planning"
            return None
        # A stored proposal alone also exists *before* the approval tap.
        # Require both an execution marker from this round and the matching
        # plan the user saw (possibly surrounded by Git and handoff notes).
        count = len(config["executors"])
        if not 1 <= count <= 32:
            return None
        plan = prompts.parse("draft", row["proposal"], count)
        if plan == json.loads(row["proposal"]) and prompts.plan_text(plan, config) in row["plan"]:
            return "executing"
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        # Incomplete or incompatible legacy records cannot authorize work.
        return None
    return None


def restore(db, row) -> dict:
    """Build a fresh checkpoint, without reusing old votes or agent prose."""
    phase = stage(db, row)
    if phase is None:
        raise ValueError("旧任务缺少可靠的阶段记录，无法直接继续")
    if phase == "planning":
        return {}
    workers = json.loads(row["proposal"])["workers"]
    key = row["id"], row["round"]
    seats = {number: (step, state) for number, step, state in db.execute("""
        SELECT number,step,state FROM ax_team_progress
        WHERE taskId=? AND round=? AND role='executor'
    """, key)}
    covered = db.execute("""
        SELECT 1 FROM ax_handoffs WHERE taskId=? AND round=?
            AND role='executor' AND step='execute' LIMIT 1
    """, key).fetchone()
    work = []
    progress = {"next": len(workers) + 1, "work": work, "checks": 0}
    # Missing seats, handoffs or out-of-order writes make the cursor
    # ambiguous. Start with full verification, then targeted repairs only.
    if not covered and set(seats) == set(range(1, len(workers) + 1)):
        for number, direction in enumerate(workers, 1):
            if seats[number] == ("execute", "done"):
                work.append(dict(worker=number, action="done", text="旧版记录已提交，须按当前文件重新核验。"))
                continue
            if all(seats[n] == ("", "queued") for n in range(number + 1, len(workers) + 1)):
                # Also inspect an apparently queued seat: the old progress
                # ledger was best effort and a process may have written files.
                progress.update(next=number, pending=dict(worker=number, direction=direction))
                if seats[number] == ("execute", "blocked"):
                    work.append(dict(worker=number, action="blocked", text="旧版执行受阻，需核实已完成部分。"))
            break
    return {"execution": progress}
