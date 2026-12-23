"""Optional member telemetry. Only the task engine can transition a workflow."""

import json
import logging
import re
import sqlite3
import unicodedata

from . import handoff


def roster(config):
    """Use the round's frozen seats for both execution and the phone."""
    return {
        "lead": [config["lead"], *config.get("coLeads", [])],
        "scout": [config["scout"], *config.get("additionalScouts", [])],
        "supervisor": config["supervisors"],
        "executor": config["executors"],
        # Without dedicated acceptors a supervisor verifies once, in their own seat.
        "acceptor": config.get("acceptors", []),
        **({"interpreter": [config["interpreter"]]} if config.get("interpreter") else {}),
    }


def install(db):
    # No change to PRAGMA user_version or to any tables used by older services.
    db.execute("""
        CREATE TABLE IF NOT EXISTS ax_team_progress (
            taskId TEXT NOT NULL, round INTEGER NOT NULL, role TEXT NOT NULL, number INTEGER NOT NULL,
            state TEXT NOT NULL, step TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '',
            calls INTEGER NOT NULL DEFAULT 0, elapsedMs INTEGER NOT NULL DEFAULT 0,
            updatedAt INTEGER, passedChecks INTEGER, totalChecks INTEGER,
            PRIMARY KEY(taskId, round, role, number)
        )
    """)


def _write(db, sql, entries):
    try:
        with db:
            db.executemany(sql, entries)
    except sqlite3.Error:
        logging.warning("Could not save member progress")


def seed(db, row):
    """Create an explicit starting record. Never infer old work from a final phase."""
    def entries():
        for role, members in roster(json.loads(row["config"])).items():
            skip = role == "scout" and not row["survey"]
            for number in range(1, len(members) + 1):
                yield (row["id"], row["round"], role, number,
                       "skipped" if skip else "queued", "本轮无需调研" if skip else "")

    _write(db, """
        INSERT OR IGNORE INTO ax_team_progress(taskId,round,role,number,state,detail)
        VALUES (?,?,?,?,?,?)
    """, entries())


def queue_checks(db, row):
    # An approved change or a rework pass invalidates the previous verification.
    _write(db, """
        UPDATE ax_team_progress SET state='queued', detail='等待复核执行结果',
            passedChecks=NULL, totalChecks=NULL
        WHERE taskId=? AND round=? AND role IN ('supervisor','acceptor')
    """, [(row["id"], row["round"])])


def begin(db, row, activity):
    # This marker identifies an interrupted seat after a hard stop. A live
    # activity, never this marker alone, is required to display "working".
    _write(db, """
        INSERT INTO ax_team_progress(taskId,round,role,number,state,step,updatedAt)
        VALUES (?,?,?,?,'working',?,?)
        ON CONFLICT(taskId,round,role,number) DO UPDATE SET state='working',step=excluded.step,
            updatedAt=excluded.updatedAt,detail='',
            passedChecks=CASE WHEN excluded.step='verify' THEN passedChecks END,
            totalChecks=CASE WHEN excluded.step='verify' THEN totalChecks END
    """, [(row["id"], row["round"], activity["role"], activity["number"],
           activity["step"], activity["startedAt"])])
    if activity["step"] == "draft":
        _write(db, """
            UPDATE ax_team_progress SET state='queued',detail='等待审核新方案'
            WHERE taskId=? AND round=? AND step IN ('review','screen')
                AND (role='supervisor' OR (role='lead' AND number>1))
        """, [(row["id"], row["round"])])


_WORK = {
    "inspect": "正在核对中断前完成的改动",
    "interpret": "正在把团队结论整理成简报", "reconcile": "正在核对反复出现的分歧和可行解法",
    "survey": "正在调研项目和前沿资料", "synthesize": "正在汇总候选方向",
    "screen": "正在评估是否立案", "draft": "正在制定方案和验收标准",
    "review": "正在审核方案", "execute": "正在执行", "resolve": "正在协调执行障碍",
    "verify": "正在按方案逐项核验", "rework": "正在评估返工范围", "report": "正在汇总反馈",
}


def _outcome(step, answer):
    # Render only structured facts. No free text from a tool, review or private
    # exchange belongs in the member ledger.
    if step == "verify":
        passed = sum(item.startswith("PASS ") for item in answer)
        total = len(answer)
        return ("done" if passed == total else "failed",
                f"通过 {passed} 项，未通过 {total - passed} 项", passed, total)
    if step == "draft":
        return "done", f"已拟定 {len(answer['workers'])} 项分工、{len(answer['checks'])} 条验收标准", None, None
    if step == "reconcile":
        return "done", "已提出针对分歧的修正办法", None, None
    if step == "interpret":
        return "done", "已整理要点、取舍和风险", None, None
    if step == "report":
        return "done", "已向用户提交任务反馈", None, None
    action = answer["action"]
    if step == "inspect":
        detail = {"done": "已核对现有改动", "retry": "已定位待补部分", "stop": "正在核实阻碍"}[action]
        return "blocked" if action == "stop" else "done", detail, None, None
    blocked = action in {"decline", "revise", "blocked", "stop"}
    summary = {
        "suggest": "已提出候选方向", "skip": "本轮没有合适的候选方向",
        "approve": "同意立案" if step == "screen" else "已通过方案审核",
        "decline": "建议暂缓立案", "revise": "已提出修改意见",
        "done": "已提交执行结果", "blocked": "执行受阻",
        "retry": "已协调继续执行" if step == "resolve" else f"已安排执行人 {answer.get('worker')} 返工",
        "stop": "已中止后续执行",
    }
    return "blocked" if blocked else "done", summary[action], None, None


def finish(db, row, activity, answer, now, duration_ms, *, cancelled=False):
    if answer is None:
        state, detail = ("skipped", "调用已取消") if cancelled else ("failed", "调用中断或未取得有效结果")
        passed = total = None
    else:
        state, detail, passed, total = _outcome(activity["step"], answer)
        # One verifier may cover several distinct sets of responsibilities.
        # Keep every result in this pass until queue_checks invalidates it.
        if activity["step"] == "verify":
            previous = db.execute("""
                SELECT passedChecks,totalChecks FROM ax_team_progress
                WHERE taskId=? AND round=? AND role=? AND number=?
            """, (row["id"], row["round"], activity["role"], activity["number"])).fetchone()
            if previous and previous[1]:
                passed += previous[0]
                total += previous[1]
                state = "done" if passed == total else "failed"
                detail = f"多项职责共通过 {passed} 项，未通过 {total - passed} 项"
    # Calls and time refer to finished model responses, independent of token reporting.
    _write(db, """
        UPDATE ax_team_progress
        SET state=?,detail=?,calls=calls+?,elapsedMs=elapsedMs+?,updatedAt=?,passedChecks=?,totalChecks=?
        WHERE taskId=? AND round=? AND role=? AND number=? AND step=?
    """, [(state, detail, int(duration_ms is not None), duration_ms or 0,
           now, passed, total, row["id"], row["round"], activity["role"], activity["number"], activity["step"])])


_PRIVATE = re.compile(
    r"[<>`{}$|;&\\=]|https?://|(?:^|\s)-[-\w]|[a-z0-9_+/\-]{24,}|"
    r"\b(?:authorization|bearer|password|passwd|api[ _-]?key|token|secret|prompt|private key|"
    r"reasoning|analysis|chain.of.thought|cmd|powershell|pwsh|sudo|sh|bash|zsh|curl|wget|git|"
    r"pytest|npm|pip|python[0-9.]*|node|docker|ssh|echo|rm|del|ls|cat|cp|dir|cd|make|"
    r"dotnet|cargo|yarn|pnpm|npx|xcodebuild|swift|go build|go test|[a-z]+-[a-z]+item)\b|"
    r"sk-|gh[pousr]_|密钥|秘钥|口令|密码|令牌|提示词|私钥|凭据|思维链|内部思考|命令行", re.I | re.ASCII
)


def _assignment(text):
    # The sole text source is the public assignment displayed on the approval
    # screen. Never use a worker's response, CLI command or rework conversation.
    clauses = []
    for part in re.split(r"[\n\r。；;，,]", text):
        clean = unicodedata.normalize("NFKC", part)
        if _PRIVATE.search(clean) or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in clean):
            break
        if part.strip():
            clauses.append(" ".join(part.split()))
    return "，".join(clauses) or "具体分工见审批方案"


def snapshot(db, row, activity, usage):
    rotation = handoff.Rotation(db, row)
    seats = roster(json.loads(row["config"]))
    tasks = json.loads(row["proposal"]).get("workers", [])
    tokens = {(u["role"], u["number"], u["harness"], u["model"]): u["tokens"] for u in usage}
    history = {(r["role"], r["number"]): r for r in db.execute(
        "SELECT * FROM ax_team_progress WHERE taskId=? AND round=?", (row["id"], row["round"])
    )}
    members = []
    for role, group in seats.items():
        for number, binding in enumerate(group, 1):
            assigned = number
            record = history.get((role, number))
            state, step, detail = "unknown", "", "暂无本轮记录"
            member = dict(role=role, number=number, title=binding.get("title", ""),
                          harness=binding["harness"], model=binding["model"], effort=binding["effort"],
                          calls=0, elapsedSeconds=0)
            if record:
                state, step, detail = record["state"], record["step"], record["detail"]
                member.update(calls=record["calls"], elapsedSeconds=record["elapsedMs"] // 1000)
                for key in ("updatedAt", "passedChecks", "totalChecks"):
                    if record[key] is not None:
                        member[key] = record[key]
            if (activity and activity["round"] == row["round"]
                    and (activity["role"], activity["number"]) == (role, number)):
                state, step = "working", activity["step"]
                detail = _WORK[step]
                assigned = activity.get("assignedNumber", number)
                if assigned != number:
                    cause = rotation.unavailable.get((role, assigned))
                    detail = (f"{rotation.name(role, assigned)}{handoff.REASONS.get(cause, '暂不可用')}，"
                              f"接替其分工 · {detail}")
                member.update(startedAt=activity["startedAt"], updatedAt=activity["startedAt"])
            elif (role, number) in rotation.unavailable:
                cause = handoff.REASONS[rotation.unavailable[role, number]]
                interrupted, interrupted_step = rotation.interrupted[role, number]
                replacement = rotation.coverage.get((role, interrupted, interrupted_step))
                pending = (activity and activity["role"] == role and
                           activity.get("assignedNumber") == interrupted)
                if pending:
                    replacement = activity["number"]
                if replacement is not None and replacement != number:
                    state = "skipped"
                    detail = f"{cause}，由{rotation.name(role, replacement)}接替"
                else:
                    if row["phase"] == "recovering":
                        state, detail = "queued", f"{cause}，等待重连"
                    else:
                        state, detail = "failed", f"{cause}，本轮暂停"
                step = interrupted_step
                assigned = interrupted
            elif state == "working":
                # Stale markers after process loss or during cancellation.
                state, detail = {
                    "cancelled": ("skipped", "调用已取消"),
                    "failed": ("failed", "调用已中断"),
                }.get(row["phase"], ("unknown", "未收到完成记录"))
            elif state == "queued" and row["phase"] in ("completed", "cancelled", "failed", "awaiting_result", "internal_hold"):
                state, detail = "skipped", "本轮未执行后续工作"
            if state == "queued" and row["phase"] == "awaiting_plan" and role in ("executor", "acceptor"):
                detail = "等待用户批准"
            covered = [n for (r, n, s), actor in rotation.coverage.items()
                       if r == role and actor == number and s == step]
            if covered and state in {"done", "failed", "blocked"} and (role, number) not in rotation.unavailable:
                whom = "、".join(rotation.name(role, n) for n in covered[:2])
                if len(covered) > 2:
                    whom += f"等 {len(covered)} 人"
                detail = f"接替{whom} · {detail}"
            if role == "executor" and assigned <= len(tasks):
                assignment = _assignment(tasks[assigned - 1])
                if covered and state != "working" and assigned == number:
                    assignment = "原分工 " + assignment
                detail = f"{detail} · {assignment}" if detail else assignment
            token_key = (role, number, binding["harness"], binding["model"])
            if token_key in tokens:
                member["tokens"] = tokens[token_key]
            member.update(state=state, step=step, detail=detail if len(detail) <= 140 else detail[:139] + "…")
            members.append(member)
    return dict(taskId=row["id"], revision=row["revision"], round=row["round"],
                phase=row["phase"], members=members)
