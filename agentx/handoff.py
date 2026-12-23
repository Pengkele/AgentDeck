"""Bounded, same-role coverage for an approved roster. No raw CLI output here."""

from .nicknames import legacy_nickname, nickname


ROLES = {"lead": "负责人", "scout": "调研员", "supervisor": "监督人",
         "executor": "执行人", "acceptor": "验收员", "interpreter": "翻译员"}
REASONS = {"quota": "额度或频率受限", "connection": "连接失败", "format": "未返回完整核验记录"}


class Exhausted(RuntimeError):
    def __init__(self, role, causes):
        reasons = "、".join(dict.fromkeys(REASONS[cause] for cause in causes))
        self.kind = next(kind for kind in ("connection", "format", "quota") if kind in causes)
        super().__init__(f"{ROLES[role]}{reasons}，本轮没有可接手的同岗位成员")


def install(db):
    # Independent of the workflow schema. Rollback readers ignore this ledger.
    # Only failures and completed substitutions are stored, never CLI content.
    db.execute("""
        CREATE TABLE IF NOT EXISTS ax_handoffs (
            taskId TEXT NOT NULL, round INTEGER NOT NULL, role TEXT NOT NULL,
            seat INTEGER NOT NULL, actor INTEGER NOT NULL, step TEXT NOT NULL,
            outcome TEXT NOT NULL, PRIMARY KEY(taskId, round, role, seat, actor, step, outcome)
        )
    """)


class Rotation:
    """One round, including the approval pause and a possible service upgrade."""

    def __init__(self, db, row):
        self.key = row["id"], row["round"]
        self.unavailable = {}
        self.interrupted = {}
        self.coverage = {}
        for record in db.execute("""
            SELECT role, seat, actor, step, outcome FROM ax_handoffs
            WHERE taskId=? AND round=? ORDER BY rowid
        """, self.key):
            self._apply(*record)

    def _apply(self, role, seat, actor, step, outcome):
        if outcome in REASONS:
            self.unavailable[role, actor] = outcome
            self.interrupted[role, actor] = seat, step
        elif outcome == "served":
            self.coverage[role, seat, step] = actor

    def record(self, db, role, seat, actor, step, outcome):
        # There is at most one failure per seat per round. An unavailable
        # member never gets the same job again, even across the human gate.
        args = role, seat, actor, step, outcome
        with db:
            db.execute("""
                INSERT OR IGNORE INTO ax_handoffs(taskId, round, role, seat, actor, step, outcome)
                VALUES (?,?,?,?,?,?,?)
            """, (*self.key, *args))
        self._apply(*args)

    def choose(self, members, role, seat, step):
        """Prefer the original, then an independent tool, then a different model."""
        group = members[role]
        origin = group[seat - 1]
        current = self.coverage.get((role, seat, step), seat)
        available = [n for n in range(1, len(group) + 1) if (role, n) not in self.unavailable]
        if not available:
            raise Exhausted(role, [cause for (r, _), cause in self.unavailable.items() if r == role])
        if current in available:
            return current

        failed_tools = {group[i - 1]["harness"] for r, i in self.unavailable if r == role}

        def priority(n):
            candidate = group[n - 1]
            return (candidate["harness"] in failed_tools, candidate["harness"] == origin["harness"],
                    candidate["model"] == origin["model"], (n - seat) % len(group))

        return min(available, key=priority)

    def name(self, role, n):
        return nickname(self.key[0], role, n)[0]

    def relabel(self, text):
        # Only translate system-generated suffixes with an exact v1 seat match.
        body, marker, suffix = text.rpartition("\n\n同岗位接替\n")
        if not marker or not self.unavailable:
            return text
        replacements = {}
        for role, seat in self.unavailable:
            if role == "interpreter":
                continue
            old = legacy_nickname(self.key[0], role, seat)[0]
            if f"{ROLES[role]} {seat} · {old}" not in suffix:
                continue
            replacements[old] = self.name(role, seat)
            for (r, n, _), actor in self.coverage.items():
                if r == role and n == seat:
                    previous = legacy_nickname(self.key[0], role, actor)[0]
                    replacements[previous] = self.name(role, actor)
                    body = body.replace(f" · 由{previous}接替\n", f" · 由{self.name(role, actor)}接替\n")
        if replacements:
            import re
            suffix = re.sub("|".join(map(re.escape, sorted(replacements, key=len, reverse=True))),
                            lambda m: replacements[m[0]], suffix)
        return body + marker + suffix

    def summary(self):
        # Distinguish actual people from covered duties, including multiple
        # duties reviewed separately by the same remaining reviewer.
        if not self.unavailable:
            return ""
        lines = ["", "同岗位接替"]
        for (role, n), cause in self.unavailable.items():
            names = dict.fromkeys(self.name(r, actor) for (r, seat, _), actor in self.coverage.items()
                                  if r == role and seat == n)
            suffix = "，由" + "、".join(names) + "接手" if names else "，本轮暂停"
            lines.append(f"{ROLES[role]} {n} · {self.name(role, n)}{REASONS[cause]}{suffix}")
        return "\n" + "\n".join(lines)
