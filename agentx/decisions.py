"""Private, per-round deliberation. Only counters and final briefs cross the phone boundary."""

import json
import re


# Independent approvals remain mandatory. These are ceilings, never a minimum.
PLAN_PASSES = 8
CHECK_PASSES = 6


def install(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ax_decisions(
            taskId TEXT NOT NULL, round INTEGER NOT NULL,
            passes INTEGER NOT NULL DEFAULT 0, brief TEXT,
            PRIMARY KEY(taskId, round)
        )
    """)


def record(db, row, *, passes=None, brief=None):
    with db:
        if passes is not None:
            db.execute("""
                INSERT INTO ax_decisions(taskId, round, passes) VALUES(?,?,?)
                ON CONFLICT(taskId, round) DO UPDATE SET passes=excluded.passes
            """, (row["id"], row["round"], passes))
        else:
            db.execute("UPDATE ax_decisions SET brief=? WHERE taskId=? AND round=?",
                       (json.dumps(brief, ensure_ascii=False), row["id"], row["round"]))


def public(db, row):
    saved = db.execute("SELECT passes,brief FROM ax_decisions WHERE taskId=? AND round=?",
                       (row["id"], row["round"])).fetchone()
    if not saved:
        return {}
    if row["phase"] in ("planning", "internal_hold"):
        return {"reviewPass": saved[0]}
    if saved[1] and row["phase"] in ("awaiting_plan", "awaiting_result", "completed",
                                     "merging", "delivering", "delivery_failed"):
        brief = json.loads(saved[1])
        expected = "plan" if row["phase"] == "awaiting_plan" else "result"
        if brief and brief.get("stage") == expected:
            return {"brief": brief}
    return {}


def freeze(config, default_interpreter):
    if default_interpreter and "interpreter" not in config:
        # Inherit the selected provider, never the lead's authority or instructions.
        config["interpreter"] = {k: config["lead"][k] for k in ("harness", "model", "effort")}
    return config


class Discussion:
    """Ephemeral issues available to the lead, never fed to other reviewers."""

    def __init__(self):
        self.issues = {}
        self.passes = 0

    def note(self, texts):
        self.passes += 1
        for text in dict.fromkeys(texts):
            key = re.sub(r"\s+", "", text).casefold()[:320]
            if key not in self.issues:
                self.issues[key] = dict(issue=text[:350], raised=0)
            item = self.issues[key]
            item.update(raised=item["raised"] + 1, last=self.passes)

    def brief_context(self):
        latest = sorted(self.issues.values(), key=lambda x: (x["last"], x["raised"]), reverse=True)
        return [x["issue"][:200] for x in latest[:6]]

    def followup(self):
        if not self.passes:
            return {}
        actions = [
            "把每条异议对应到具体分工、验证步骤和完成标准。保留已通过部分。",
            "逐条核实重复问题的依据。对冲突要求比较两种做法，选择满足原目标且风险较小的方案并说明取舍。",
            "重新只读核实项目约束和工具能力，替换行不通的做法。先设计能复核的验证步骤，再倒推最小可行改动。",
            "反查最可能失败的场景，定位到具体文件和测试，用能复现的依据关闭各项异议。",
        ]
        repeats = sorted(self.issues.values(), key=lambda x: (x["raised"], x["last"]), reverse=True)
        return dict(reconciliation=dict(
            passNumber=self.passes + 1, strategy=actions[min(self.passes - 1, len(actions) - 1)],
            repeated=[x["issue"] for x in repeats[:6] if x["raised"] > 1],
            preserve=[x["issue"] for x in repeats if x["last"] < self.passes][:6],
        ))
