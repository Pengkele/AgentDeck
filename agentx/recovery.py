"""Durable continuation of one frozen round. The phone never supplies a cursor."""

import json

from . import legacy_resume


class Defer(Exception):
    def __init__(self, code):
        self.code = code


# Seconds until another attempt. Waiting never spends the active-work budget.
RETRY = {
    "restart": (5, 300, "服务恢复后将核对中断前的进度"),
    "connection": (10, 600, "同岗位连接暂不可用，恢复后继续"),
    "quota": (120, 3600, "同岗位用量受限，将自动重试"),
    "timeout": (15, 600, "本次调用超时，将核对进度后继续"),
    "format": (15, 600, "团队正在重新核对返回格式和证据"),
    "discussion": (30, 900, "负责人将带着未决问题继续协调"),
    "repair": (30, 900, "团队将核对受阻步骤，尝试其他做法"),
    "git": (15, 900, "正在等待 Git 恢复，以便核实远端结果"),
}
GIT = ("delivering", "merging")


def install(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS ax_resume(
            taskId TEXT PRIMARY KEY, round INTEGER NOT NULL, stage TEXT NOT NULL,
            progress TEXT NOT NULL, reason TEXT NOT NULL, streak INTEGER NOT NULL,
            retryAt INTEGER
        )
    """)


def read(db, row):
    return db.execute("SELECT * FROM ax_resume WHERE taskId=? AND round=?",
                      (row["id"], row["round"])).fetchone()


def save(db, row, stage, progress, reason="", streak=0, due=None):
    # Caller owns the same transaction as the corresponding workflow update.
    db.execute("INSERT OR REPLACE INTO ax_resume VALUES (?,?,?,?,?,?,?)",
               (row["id"], row["round"], stage, json.dumps(progress, ensure_ascii=False),
                reason, streak, due))


def remaining(db, row, saved):
    if saved:
        return max(0, row["remaining"])
    # Older hosts sometimes left remaining unchanged after a stopped execution.
    ms = db.execute("SELECT SUM(elapsedMs) FROM ax_team_progress WHERE taskId=? AND round=?",
                    (row["id"], row["round"])).fetchone()[0] or 0
    return max(0, min(row["remaining"], json.loads(row["config"])["minutes"] * 60 - ms / 1000))


def public(db, row):
    if row["phase"] not in ("internal_hold", "recovering", "failed"):
        return None
    saved = read(db, row)
    stage = saved["stage"] if saved else legacy_resume.stage(db, row)
    if not stage:
        return None
    due = saved["retryAt"] if saved else None
    needs_time = stage not in GIT and remaining(db, row, saved) <= 0
    if needs_time:
        minutes = json.loads(row["config"])["minutes"]
        reason = f"本轮工作时长已用完，可追加 {minutes} 分钟继续原任务"
    elif due:
        reason = RETRY[saved["reason"]][2]
    elif not saved:
        reason = "可核对已有改动，继续已批准的分工" if stage == "executing" else "可继续原任务的方案讨论"
    else:
        reason = "解决问题后可从原进度继续"
    return dict(stage=stage, reason=reason, retryAt=due, canResume=stage not in GIT,
                needsTime=needs_time)


def scheduled(db, row, code, now):
    previous = read(db, row)
    streak = previous["streak"] + 1 if previous and previous["reason"] == code else 1
    if code == "budget":
        return streak, None
    base, cap, _ = RETRY[code]
    return streak, now + min(base * 2 ** min(10, streak - 1), cap)


def prepare(db, row, *, manual):
    saved = read(db, row)
    if not manual and (not saved or not saved["retryAt"]):
        raise ValueError("无自动恢复记录")
    info = public(db, row)
    if not info or (manual and not info["canResume"]):
        raise ValueError("此阶段不能继续")
    stage = info["stage"]
    progress = json.loads(saved["progress"]) if saved else legacy_resume.restore(db, row)
    seconds = remaining(db, row, saved)
    if info["needsTime"]:
        if not manual:
            raise ValueError("工作时长已用完")
        seconds = json.loads(row["config"])["minutes"] * 60
    return stage, progress, seconds


def reopen(db, row):
    # Do not resurrect a failed model on every call. After backoff, only
    # reopen exhausted roles. A substitution for another duty stays intact.
    from .team_progress import roster
    for role, seats in roster(json.loads(row["config"])).items():
        if not seats:
            continue
        key = row["id"], row["round"], role
        count = db.execute("""SELECT COUNT(DISTINCT actor) FROM ax_handoffs
                              WHERE taskId=? AND round=? AND role=? AND outcome!='served'""", key).fetchone()
        if count[0] == len(seats):
            db.execute("DELETE FROM ax_handoffs WHERE taskId=? AND round=? AND role=?", key)
