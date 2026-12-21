"""One asyncio owner per database. Model output is data, never a user decision."""

import asyncio
import calendar
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from . import prompts


_PUBLIC = "id projectId goal phase plan report revision updatedAt createdAt round".split()
_ACTIVE = {"research", "planning", "executing", "verifying"}
_CLOSED = {"completed", "cancelled"}
_SECONDS = {"hour": 3600, "day": 86400, "week": 604800}
_MAX_CORRECTIONS = 2
_SCHEMA = 2


def _now():
    return int(time.time())


def _next_due(schedule, now):
    unit, every = schedule["unit"], schedule["every"]
    if unit == "off":
        return None
    if unit != "month":
        return now + every * _SECONDS[unit]
    current = datetime.fromtimestamp(now, timezone.utc)
    extra_years, month = divmod(current.month - 1 + every, 12)
    year = current.year + extra_years
    last = calendar.monthrange(year, month + 1)[1]
    return int(current.replace(year=year, month=month + 1, day=min(last, current.day)).timestamp())


def _validate(config):
    def bounded(value, upper):
        return type(value) is int and 1 <= value <= upper

    def binding(value):
        if not isinstance(value, dict) or value.get("harness") not in ("codex", "claude", "agy"):
            raise ValueError("请指定本机的执行工具")
        for key in ("model", "effort"):
            field = value.get(key)
            if (not isinstance(field, str) or len(field) > 256 or field.startswith("-")
                    or not all(c.isprintable() for c in field)):
                raise ValueError("模型或思考强度不正确")

    if not isinstance(config, dict) or not bounded(config.get("minutes"), 1440):
        raise ValueError("工作时长范围是 1–1440 分钟")
    schedule = config.get("schedule")
    if (not isinstance(schedule, dict) or schedule.get("unit") not in (*_SECONDS, "off", "month")
            or not bounded(schedule.get("every"), 99)):
        raise ValueError("调研周期不正确")
    binding(config.get("lead"))
    binding(config.get("scout"))
    for key, maximum in (("supervisors", 4), ("executors", 8)):
        group = config.get(key)
        if not isinstance(group, list) or not bounded(len(group), maximum):
            raise ValueError("需指定 1–4 名监督人及 1–8 名执行人")
        for member in group:
            binding(member)


def _public(row):
    return {key: row[key] for key in _PUBLIC}


def _encode(data):
    return json.dumps(data, ensure_ascii=False)


def _overlap(first, second):
    # Both are real paths recorded at registration. Compare complete path components.
    a, b = (p.casefold().rstrip(os.sep) + os.sep for p in (first, second))
    return a.startswith(b) or b.startswith(a)


class Engine:
    def __init__(self, db_path: Path, runner):
        self._path, self._runner = db_path, runner
        self._started = False
        self._jobs = {}
        self._db = self._connect()

    def _connect(self):
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > _SCHEMA:
                raise RuntimeError("任务数据库版本较新，请升级 AgentX 服务")
            conn.execute("PRAGMA journal_mode=WAL")
            for migration in (self._install_v1, self._install_v2)[version:]:
                migration(conn)
            return conn
        except Exception:
            conn.close()
            raise

    @staticmethod
    def _install_v1(conn):
        # Commit the schema and its version in one transaction, even after a power cut.
        conn.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS ax_projects (
                id TEXT PRIMARY KEY, cwd TEXT NOT NULL, config TEXT NOT NULL, due INTEGER
            );
            CREATE TABLE IF NOT EXISTS ax_tasks (
                id TEXT PRIMARY KEY, projectId TEXT NOT NULL, cwd TEXT NOT NULL,
                goal TEXT NOT NULL, phase TEXT NOT NULL, config TEXT NOT NULL,
                plan TEXT NOT NULL DEFAULT '', report TEXT NOT NULL DEFAULT '',
                revision INTEGER NOT NULL DEFAULT 1, round INTEGER NOT NULL DEFAULT 1,
                createdAt INTEGER NOT NULL, updatedAt INTEGER NOT NULL,
                remaining REAL NOT NULL, running INTEGER NOT NULL DEFAULT 0,
                survey INTEGER NOT NULL, hidden INTEGER NOT NULL DEFAULT 0,
                proposal TEXT NOT NULL DEFAULT '{}', previous TEXT NOT NULL DEFAULT '{}'
            );
            CREATE UNIQUE INDEX IF NOT EXISTS ax_one_project ON ax_tasks(projectId)
                WHERE phase NOT IN ('completed','cancelled');
            CREATE UNIQUE INDEX IF NOT EXISTS ax_one_tree ON ax_tasks(cwd COLLATE NOCASE)
                WHERE phase NOT IN ('completed','cancelled');
            CREATE INDEX IF NOT EXISTS ax_recent ON ax_tasks(updatedAt) WHERE hidden=0;
            PRAGMA user_version=1;
            COMMIT;
        """)

    @staticmethod
    def _install_v2(conn):
        conn.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE ax_usage (
                projectId TEXT NOT NULL, harness TEXT NOT NULL, tokens INTEGER NOT NULL,
                recordedAt INTEGER NOT NULL
            );
            CREATE INDEX ax_usage_by_time ON ax_usage(recordedAt);
            PRAGMA user_version=2;
            COMMIT;
        """)

    def record_usage(self, project_id: str, harness_id: str, tokens: int | None):
        """Best effort. Missing telemetry must never turn a successful CLI call into a failure."""
        if (self._db is None or type(tokens) is not int or not 0 <= tokens < 2**63
                or not isinstance(project_id, str) or harness_id not in ("codex", "claude", "agy")):
            return
        now = _now()
        try:
            with self._db:
                self._db.execute("DELETE FROM ax_usage WHERE recordedAt<=?", (now - _SECONDS["week"],))
                self._db.execute(
                    "INSERT INTO ax_usage(projectId,harness,tokens,recordedAt) VALUES (?,?,?,?)",
                    (project_id, harness_id, tokens, now),
                )
        except (sqlite3.Error, UnicodeError, OverflowError):
            logging.warning("Could not record CLI usage")

    def usage(self) -> list[dict]:
        if self._db is None:
            return []
        now = _now()
        try:
            rows = self._db.execute("""
                SELECT harness, SUM(tokens) FROM ax_usage WHERE recordedAt>? AND recordedAt<=?
                GROUP BY harness ORDER BY harness
            """, (now - _SECONDS["week"], now))
            return [
                dict(harness=source, label="AgentX · 7 天", usedPercent=None, resetsAt=None,
                     tokens=count, cost=None, detail="仅含已上报的回合")
                for source, count in rows
            ]
        except sqlite3.Error:
            logging.warning("Could not read CLI usage")
            return []

    async def start(self):
        if self._started:
            return
        if self._db is None:
            self._db = self._connect()
        # Unknown side effects after a crash. Never replay an interrupted CLI invocation.
        for row in self._db.execute("SELECT * FROM ax_tasks WHERE running=1").fetchall():
            self._fail(row["id"], "服务曾意外中断")
        self._started = True
        await self.tick()

    async def stop(self):
        self._started = False
        jobs = [job for _, job in self._jobs.values()]
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self._jobs.clear()
        if self._db is not None:
            self._db.close()
            self._db = None

    def busy(self):
        return any(not task.done() for _, task in self._jobs.values())

    def _row(self, task_id):
        row = self._db.execute("SELECT * FROM ax_tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        return row

    def _project(self, project_id):
        return self._db.execute("SELECT * FROM ax_projects WHERE id=?", (project_id,)).fetchone()

    def config(self, project_id):
        row = self._project(project_id)
        return json.loads(row["config"]) if row else None

    def save_config(self, project_id, cwd, config):
        _validate(config)
        if not cwd or not project_id:
            raise ValueError("未指定项目")
        cwd = os.path.realpath(cwd)
        old = self._project(project_id)
        if old and old["cwd"] != cwd and self._occupied(project_id, old["cwd"]):
            raise ValueError("任务结束前不能更换工作目录")
        schedule = config["schedule"]
        # Editing an unrelated setting must not postpone the next survey.
        due = (old["due"] if old and json.loads(old["config"])["schedule"] == schedule
               else _next_due(schedule, _now()))
        with self._db:
            self._db.execute("""
                INSERT INTO ax_projects(id,cwd,config,due) VALUES (?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET cwd=excluded.cwd, config=excluded.config, due=excluded.due
            """, (project_id, cwd, _encode(config), due))

    def tasks(self, limit=50):
        rows = self._db.execute("""
            SELECT * FROM ax_tasks WHERE rowid IN (
                SELECT rowid FROM ax_tasks WHERE phase NOT IN ('completed','cancelled')
                UNION ALL
                SELECT * FROM (
                    SELECT rowid FROM ax_tasks WHERE hidden=0 AND phase IN ('completed','cancelled')
                    ORDER BY updatedAt DESC,rowid DESC LIMIT ?
                )
            ) ORDER BY updatedAt DESC,rowid DESC
        """, (-1 if limit is None else max(0, limit),))
        return [_public(row) for row in rows]

    def _occupied(self, project_id, cwd):
        # A cancelled child may still be unwinding its process tree.
        if any(not task.done() and _overlap(key, cwd) for key, task in self._jobs.values()):
            return True
        pending = self._db.execute("""
            SELECT projectId,cwd FROM ax_tasks WHERE phase NOT IN ('completed','cancelled')
        """)
        return any(p["projectId"] == project_id or _overlap(p["cwd"], cwd) for p in pending)

    def _create(self, project, goal, survey):
        now, task_id = _now(), str(uuid4())
        cfg = json.loads(project["config"])
        with self._db:
            self._db.execute("""
                INSERT INTO ax_tasks(id,projectId,cwd,goal,phase,config,createdAt,updatedAt,remaining,survey)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (task_id, project["id"], project["cwd"], goal, "research" if survey else "planning",
                  project["config"], now, now, cfg["minutes"] * 60, survey))
            if survey:
                # Fold missed intervals into one survey after sleep or network downtime.
                self._db.execute("UPDATE ax_projects SET due=? WHERE id=?",
                                 (_next_due(cfg["schedule"], now), project["id"]))
        return self._row(task_id)

    def submit(self, project_id, goal):
        project = self._project(project_id)
        if project is None:
            raise KeyError(project_id)
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 8000:
            raise ValueError("目标应包含 1–8000 字")
        if self._occupied(project_id, project["cwd"]):
            raise ValueError("当前工作目录或关联的父子目录已有未结任务")
        row = self._create(project, goal.strip(), False)
        self._launch(row)
        return _public(row)

    def _change(self, row, phase, **fields):
        # Callers supply only internal column names. Revisions serialize phone decisions.
        fields.update(phase=phase, updatedAt=_now(), revision=row["revision"] + 1)
        columns = ", ".join(f"{key}=?" for key in fields)
        with self._db:
            result = self._db.execute(
                f"UPDATE ax_tasks SET {columns} WHERE id=? AND revision=?",
                (*fields.values(), row["id"], row["revision"]),
            )
            if not result.rowcount:
                raise ValueError("任务已更新，请刷新后再操作")
        return self._row(row["id"])

    def decide(self, task_id, revision, action, note=""):
        row = self._row(task_id)
        if type(revision) is not int or row["revision"] != revision:
            raise ValueError("任务已更新，请刷新后再操作")
        if not isinstance(note, str) or len(note) > 2000:
            raise ValueError("意见不能超过 2000 字")
        phase = row["phase"]
        if action == "cancel" and phase not in _CLOSED:
            row = self._change(row, "cancelled", running=0)
            if task_id in self._jobs:
                self._jobs[task_id][1].cancel()
        elif action == "approve" and phase == "awaiting_plan":
            row = self._change(row, "executing")
        elif action == "accept" and phase == "awaiting_result":
            row = self._change(row, "completed")
        elif ((action == "revise" and phase in ("awaiting_plan", "awaiting_result"))
              or (action == "retry" and phase == "failed")):
            if action == "revise" and not note.strip():
                raise ValueError("请填写修改意见")
            previous = json.loads(row["previous"]) if action == "retry" else {}
            if row["plan"] or action == "revise":
                previous.update(plan=row["plan"], report=row["report"])
            if note.strip():
                previous["feedback"] = note.strip()
            if action == "retry":
                previous["interruption"] = row["report"]
            config = self.config(row["projectId"])
            row = self._change(
                row, "research" if row["survey"] else "planning",
                round=row["round"] + 1, config=_encode(config), remaining=config["minutes"] * 60,
                plan="", report="", proposal="{}", previous=_encode(previous),
            )
        else:
            raise ValueError("此阶段不支持该操作")
        self._launch(row)
        return _public(row)

    async def tick(self):
        if not self._started:
            return
        due = self._db.execute("SELECT * FROM ax_projects WHERE due<=?", (_now(),)).fetchall()
        for project in due:
            if not self._occupied(project["id"], project["cwd"]):
                self._create(project, "自主调研", True)
        for row in self._db.execute("""
            SELECT * FROM ax_tasks WHERE phase IN ('research','planning','executing','verifying')
        """).fetchall():
            self._launch(row)

    def _launch(self, row):
        if not self._started or row["phase"] not in _ACTIVE or row["running"]:
            return
        key = row["id"]
        if key in self._jobs and not self._jobs[key][1].done():
            return
        job = asyncio.create_task(self._run(row), name=f"AgentX {key}")
        self._jobs[key] = (row["cwd"], job)

        def finished(task):
            current = self._jobs.get(key)
            if current and current[1] is task:
                self._jobs.pop(key)

        job.add_done_callback(finished)

    def _fail(self, task_id, reason):
        row = self._row(task_id)
        if row["phase"] in _ACTIVE:
            warning = "可能已写入部分修改，请先核对工作区。" if row["phase"] in ("executing", "verifying") else ""
            self._change(row, "failed", running=0, report=f"{reason}。{warning}重试需重新审批方案。")

    async def _run(self, row):
        task_id = row["id"]
        try:
            with self._db:
                acquired = self._db.execute("""
                    UPDATE ax_tasks SET running=1 WHERE id=? AND revision=? AND running=0
                """, (task_id, row["revision"]))
                if not acquired.rowcount:
                    return
            deadline = asyncio.get_running_loop().time() + row["remaining"]
            async with asyncio.timeout_at(deadline):
                await _Round(self, row, deadline).run()
        except asyncio.CancelledError:
            self._fail(task_id, "服务中断")
            raise
        except TimeoutError:
            self._fail(task_id, "工作已超时")
        except (prompts.InvalidReply, RuntimeError) as error:
            self._fail(task_id, str(error)[:400])
        except Exception:
            logging.exception("Unexpected error coordinating task %s", task_id)
            self._fail(task_id, "协调任务时出错")


class _Round:
    """A frozen set of bindings from planning through the user's result decision."""

    def __init__(self, engine, row, deadline):
        self.engine, self.row, self.deadline = engine, row, deadline
        self.config = json.loads(row["config"])
        self.workers = len(self.config["executors"])
        self.supervisors = range(1, len(self.config["supervisors"]) + 1)
        self.plan = json.loads(row["proposal"])

    def _remaining(self):
        return self.deadline - asyncio.get_running_loop().time()

    def _guard(self):
        if (not self.engine._started
                or self.engine._row(self.row["id"])["revision"] != self.row["revision"]):
            raise asyncio.CancelledError
        if self._remaining() <= 0:
            raise TimeoutError

    def _advance(self, phase, **fields):
        self._guard()
        self.row = self.engine._change(self.row, phase, **fields)

    async def _ask(self, step, role, number=None, **context):
        self._guard()
        if number is None:
            binding = self.config[role]
        else:
            binding = self.config[role + "s"][number - 1]
            context["number"] = number
        message = prompts.prompt(step, goal=self.row["goal"], **context)
        result = await self.engine._runner(
            role=role, binding=binding.copy(), cwd=self.row["cwd"], project_id=self.row["projectId"],
            prompt=message, timeout=self._remaining(),
        )
        self._guard()  # Ignore a late reply even if the runner swallowed cancellation.
        count = len(self.plan["checks"]) if step == "verify" else self.workers
        try:
            return prompts.parse(step, result.get("text"), count)
        except prompts.InvalidReply as error:
            raise prompts.InvalidReply(f"{role} · {error}") from error

    async def run(self):
        if self.row["phase"] == "research" and not await self._survey():
            return
        if self.row["phase"] == "planning":
            await self._plan()
        elif self.row["phase"] == "executing":
            await self._execute()
        else:
            raise RuntimeError("阶段异常，已停止执行")

    async def _survey(self):
        prior = self.engine._db.execute("""
            SELECT goal,phase,report FROM ax_tasks WHERE projectId=? AND id<>?
            ORDER BY updatedAt DESC,rowid DESC LIMIT 10
        """, (self.row["projectId"], self.row["id"]))
        recent = [dict(goal=r["goal"][:300], outcome=r["phase"], summary=r["report"][:200]) for r in prior]
        idea = await self._ask("survey", "scout", recent=recent)
        reason = idea["text"] if idea["action"] == "skip" else ""
        if not reason:
            votes = [await self._ask("screen", "lead", idea=idea["text"])]
            votes += [await self._ask("screen", "supervisor", n, idea=idea["text"]) for n in self.supervisors]
            reason = "\n".join(vote["text"] for vote in votes if vote["action"] != "approve")
        if reason:
            self._advance("completed", hidden=1, running=0, goal=idea["text"], report=reason)
            return False
        self._advance("planning", goal=idea["text"], survey=0)
        return True

    async def _plan(self):
        objections = []
        context = dict(workerCount=self.workers, executors=self.config["executors"],
                       budgetMinutes=self.config["minutes"], priorRound=json.loads(self.row["previous"]))
        for _ in range(_MAX_CORRECTIONS + 1):
            self.plan = await self._ask(
                "draft", "lead", **context, draft=self.plan, objections=objections,
            )
            votes = [await self._ask("review", "supervisor", n, **context, draft=self.plan)
                     for n in self.supervisors]
            objections = [v["text"] for v in votes if v["action"] != "approve"]
            if not objections:
                self._advance("awaiting_plan", running=0, remaining=self._remaining(),
                              plan=prompts.plan_text(self.plan, self.config), proposal=_encode(self.plan))
                return
        raise RuntimeError("负责人和监督人多次讨论后仍未达成一致")

    async def _perform(self, worker, direction, work):
        for attempt in range(_MAX_CORRECTIONS + 1):
            answer = await self._ask("execute", "executor", worker, approved=self.plan,
                                     direction=direction, work=work)
            work.append({"worker": worker, **answer})
            if answer["action"] == "done":
                return ""
            if attempt == _MAX_CORRECTIONS:
                return "已达协调次数上限，执行仍受阻"
            reply = await self._ask("resolve", "lead", approved=self.plan, work=work)
            if reply["action"] == "stop":
                return reply["text"]
            direction = reply["text"]

    async def _execute(self):
        work = []
        for worker, direction in enumerate(self.plan["workers"], 1):
            blocked = await self._perform(worker, direction, work)
            if blocked:
                break
        for attempt in range(_MAX_CORRECTIONS + 1):
            self._advance("verifying")
            evidence = [await self._ask("verify", "supervisor", n, approved=self.plan, work=work)
                        for n in self.supervisors]
            passed = all(item.startswith("PASS ") for review in evidence for item in review)
            if blocked or passed or attempt == _MAX_CORRECTIONS:
                break
            fix = await self._ask("rework", "lead", approved=self.plan, work=work, evidence=evidence)
            if fix["action"] == "stop":
                blocked = fix["text"]
                break
            self._advance("executing")
            blocked = await self._perform(fix["worker"], fix["text"], work)
        summary = await self._ask("report", "lead", approved=self.plan, work=work,
                                  evidence=evidence, blocked=blocked)
        verdict = "执行受阻" if blocked else ("验收通过" if passed else "存在未通过项")
        lines = [verdict, summary["text"]]
        if blocked:
            lines.append(blocked)
        for n, review in enumerate(evidence, 1):
            lines.extend(["", f"监督 {n} · 验收记录"])
            for item in review:
                status, number, proof = item.split(" ", 2)
                lines.append(f"{number}. {'通过' if status == 'PASS' else '未通过'}　{proof}")
        self._advance("awaiting_result", running=0, report="\n".join(lines))
