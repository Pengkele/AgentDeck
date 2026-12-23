"""Private, per-round deliberation. Only counters and final briefs cross the phone boundary."""

import json
import re


# Independent approvals remain mandatory. Limit the work per scheduling pass.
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
    """Private lead context carried across attempts, never a substitute for votes."""

    def __init__(self, saved=None):
        saved = saved or {}
        self.passes = saved.get("passes", 0)
        self.issues = {key: dict(item) for key, item in saved.get("issues", {}).items()}
        self.checks = [dict(item) for item in saved.get("checks", [])]

    def snapshot(self):
        return dict(passes=self.passes, checks=[dict(item) for item in self.checks],
                    issues={key: dict(item) for key, item in self.issues.items()})

    def note(self, texts):
        self.passes += 1
        for text in texts:
            key = re.sub(r"\s+", "", text).casefold()[:320]
            if key not in self.issues:
                self.issues[key] = dict(issue=text[:350], raised=0)
            item = self.issues[key]
            if item.get("last") != self.passes:
                item.update(raised=item["raised"] + 1, last=self.passes)
        # The full current objections and evidence are held separately.
        # Bound only the rolling lead/brief highlights across long recoveries.
        if len(self.issues) > 96:
            newest = sorted(self.issues.items(), key=lambda x: (x[1]["last"], x[1]["raised"]), reverse=True)
            self.issues = dict(newest[:96])

    def verification(self, evidence):
        """Track the approved criterion even when successive reviewers reword a failure."""
        self.note(item for review in evidence for item in review if item.startswith("FAIL "))
        checks = []
        for index, column in enumerate(zip(*evidence, strict=True)):
            old = self.checks[index] if self.checks else {}
            failures = sum(item.startswith("FAIL ") for item in column)
            streak = old.get("streak", 0) + 1 if failures else 0
            checks.append(dict(check=index + 1, conflict=0 < failures < len(column),
                               streak=streak, regression=bool(old and streak == 1)))
        self.checks = checks

    def brief_context(self):
        latest = sorted(self.issues.values(), key=lambda x: (x["last"], x["raised"]), reverse=True)
        return [x["issue"][:200] for x in latest[:6]]

    def followup(self):
        if not self.passes:
            return {}
        if self.checks:
            unresolved = [dict(x) for x in self.checks if x["streak"]]
            strategy = "按失败编号处理根因，给出最小修正、可复现命令和预期结果。"
            if any(x["regression"] for x in unresolved):
                strategy = "先定位哪次返工破坏了已通过项，隔离并修复相互影响的改动，避免来回回退。"
            elif any(x["streak"] > 1 for x in unresolved):
                strategy = "核实上轮修正为何无效，换用不同的排查方法、执行工具或合适的原分工，先验证根因再修改。"
            elif any(x["conflict"] for x in unresolved):
                strategy = "核对结论相冲突的证据，统一可复现环境和验证步骤，不按人数决定通过。"
            return dict(reconciliation=dict(
                passNumber=self.passes + 1, strategy=strategy, unresolvedChecks=unresolved,
                preserveChecks=[x["check"] for x in self.checks if not x["streak"]],
            ))
        actions = [
            "把每条异议对应到具体分工、验证步骤和完成标准。保留已通过部分。",
            "逐条核实重复问题的依据。对冲突要求比较两种做法，选择满足原目标且风险较小的方案并说明取舍。",
            "重新只读核实项目约束和工具能力，替换行不通的做法。先设计能复核的验证步骤，再倒推最小可行改动。",
            "反查最可能失败的场景，定位到具体文件和测试，用能复现的依据关闭各项异议。",
            "将互相依赖的工作按前置条件排序，先完成可独立验证的最小步骤，为每一步安排受支持的执行工具。",
            "核查阻塞条件是否属于原始要求。去掉额外假设，保留全部必要条件，明确给出等效可验收的替代实现。",
        ]
        repeats = sorted(self.issues.values(), key=lambda x: (x["raised"], x["last"]), reverse=True)
        return dict(reconciliation=dict(
            passNumber=self.passes + 1, strategy=actions[(self.passes - 1) % len(actions)],
            repeated=[x["issue"] for x in repeats if x["raised"] > 1 and x["last"] == self.passes][:6],
            preserve=[x["issue"] for x in repeats if x["last"] < self.passes][:6],
        ))
