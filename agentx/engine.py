"""One asyncio owner per database. Model output is data, never a user decision."""

import asyncio
import calendar
import json
import logging
import os
import sqlite3
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from . import decisions, delivery, git_host, handoff, prompts, recovery, team_progress
from .availability import Unavailable, has_peer, network_failure
from .coordination import Coordination
from .feedback import evidence_summary


_PUBLIC = "id projectId goal phase plan report revision updatedAt createdAt round".split()
_GIT_ACTIVE = {"delivering", "merging"}
_ACTIVE = {"research", "planning", "executing", "verifying"} | _GIT_ACTIVE
_CLOSED = {"completed", "cancelled"}
_SECONDS = {"hour": 3600, "day": 86400, "week": 604800}
_MAX_CORRECTIONS = 2
_MAX_MEMBERS = 32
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
        title, duties = value.get("title", ""), value.get("instructions", "")
        if (not isinstance(title, str) or len(title) > 40
                or any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in title)):
            raise ValueError("角色名称应在 40 字以内并使用单行文本")
        if (not isinstance(duties, str) or len(duties) > 1000
                or any(c not in "\r\n\t" and unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in duties)):
            raise ValueError("职责说明应在 1000 字以内")

    if not isinstance(config, dict) or not bounded(config.get("minutes"), 1440):
        raise ValueError("工作时长范围是 1–1440 分钟")
    schedule = config.get("schedule")
    if (not isinstance(schedule, dict) or schedule.get("unit") not in (*_SECONDS, "off", "month")
            or not bounded(schedule.get("every"), 99)):
        raise ValueError("调研周期不正确")
    binding(config.get("lead"))
    binding(config.get("scout"))
    if "interpreter" in config:
        binding(config["interpreter"])
    for key in ("coLeads", "additionalScouts", "supervisors", "executors", "acceptors"):
        # Primary lead and first scout remain separate fields in both wire formats.
        included = int(key in ("coLeads", "additionalScouts"))
        group = config.get(key, [])
        if key == "acceptors" and group == []:
            continue
        if not isinstance(group, list) or not bounded(len(group) + included, _MAX_MEMBERS):
            raise ValueError(f"每类角色应指定 1–{_MAX_MEMBERS} 人，含首位负责人和调研员")
        for member in group:
            binding(member)


def _encode(data):
    return json.dumps(data, ensure_ascii=False)


def _short(text, size):
    return text if len(text) <= size else text[:size] + "…"


def _work_summary(events):
    # The last event may be an unanswered blocker. Preserve it in full.
    if not events:
        return []
    limit = 18000 // len(events)
    return [dict(event, text=_short(event["text"], limit)) for event in events[:-1]] + [events[-1]]


def _overlap(first, second):
    # Both are real paths recorded at registration. Compare complete path components.
    a, b = (p.casefold().rstrip(os.sep) + os.sep for p in (first, second))
    return a.startswith(b) or b.startswith(a)


class Engine:
    def __init__(self, db_path: Path, runner, *, mobile_workflow=False):
        self.mobile_workflow = mobile_workflow
        self._path, self._runner = db_path, runner
        self._started = False
        self._jobs = {}
        self._deadlines = {}
        self._activities = {}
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
            # Optional telemetry is separate from the workflow schema. A 2.0
            # service can still reopen this database after a package rollback.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ax_task_tokens (
                    taskId TEXT NOT NULL, role TEXT NOT NULL, number INTEGER NOT NULL,
                    harness TEXT NOT NULL, model TEXT NOT NULL,
                    tokens INTEGER NOT NULL, calls INTEGER NOT NULL,
                    PRIMARY KEY(taskId, role, number, harness, model)
                )
            """)
            team_progress.install(conn)
            handoff.install(conn)
            delivery.install(conn)
            decisions.install(conn)
            recovery.install(conn)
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

    def _record_task_tokens(self, task_id, role, number, binding, tokens):
        # The task may span several rounds, with different bindings in the same
        # seat. Capture the exact frozen binding of this invocation, never the
        # project's current defaults. The 7-day dashboard is accounted separately.
        if self._db is None or type(tokens) is not int or not 0 <= tokens < 2**63:
            return
        try:
            with self._db:
                spent = self._db.execute(
                    "SELECT COALESCE(SUM(tokens),0) FROM ax_task_tokens WHERE taskId=?", (task_id,)
                ).fetchone()[0]
                if spent + tokens >= 2**63:
                    return
                self._db.execute("""
                    INSERT INTO ax_task_tokens(taskId,role,number,harness,model,tokens,calls)
                    VALUES (?,?,?,?,?,?,1)
                    ON CONFLICT(taskId,role,number,harness,model) DO UPDATE SET
                        tokens=tokens+excluded.tokens, calls=calls+1
                """, (task_id, role, number, binding["harness"], binding["model"], tokens))
        except (sqlite3.Error, UnicodeError, OverflowError):
            logging.warning("Could not record task usage")

    def _public(self, row):
        result = {key: row[key] for key in _PUBLIC}
        result.update(decisions.public(self._db, row))
        if self.mobile_workflow and (info := recovery.public(self._db, row)):
            result["recovery"] = info
            if row["phase"] == "failed" and info["canResume"]:
                result["report"] = result["report"].removesuffix("重试需重新审批方案。")
        if "同岗位接替" in row["plan"] or "同岗位接替" in row["report"]:
            rotation = handoff.Rotation(self._db, row)
            for field in ("plan", "report"):
                result[field] = rotation.relabel(result[field])
        if data := delivery.public(self._db, row):
            result["delivery"] = data
        activity = self._activities.get(row["id"])
        if activity and row["running"] and row["phase"] in _ACTIVE:
            result["activity"] = activity.copy()
        try:
            entries = self._db.execute("""
                SELECT role,number,harness,model,tokens,calls FROM ax_task_tokens
                WHERE taskId=? ORDER BY rowid
            """, (row["id"],))
            breakdown = [dict(entry) for entry in entries]
        except sqlite3.Error:
            logging.warning("Could not read task usage")
            return result
        if breakdown:
            result["tokenBreakdown"] = breakdown
            result["tokens"] = sum(item["tokens"] for item in breakdown)
        return result

    async def start(self):
        if self._started:
            return
        if self._db is None:
            self._db = self._connect()
        # Only resume a job with a durable cursor. An interrupted writer must
        # be inspected before a further write can be authorized.
        for row in self._db.execute("SELECT * FROM ax_tasks WHERE running=1").fetchall():
            if self.mobile_workflow and recovery.read(self._db, row):
                self._defer(row["id"], "restart")
            else:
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
        self._activities.clear()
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
        git_host.validate(config.get("gitDelivery"), cwd)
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
                SELECT rowid FROM ax_tasks WHERE hidden=0 AND phase NOT IN ('completed','cancelled')
                UNION ALL
                SELECT * FROM (
                    SELECT rowid FROM ax_tasks WHERE hidden=0 AND phase IN ('completed','cancelled')
                    ORDER BY updatedAt DESC,rowid DESC LIMIT ?
                )
            ) ORDER BY updatedAt DESC,rowid DESC
        """, (-1 if limit is None else max(0, limit),))
        return [self._public(row) for row in rows]

    def team(self, task_id):
        if not isinstance(task_id, str):
            raise ValueError("任务不存在")
        row = self._db.execute(
            "SELECT * FROM ax_tasks WHERE id=? AND hidden=0", (task_id,)
        ).fetchone()
        if row is None:
            raise ValueError("任务不存在")
        task = self._public(row)
        return team_progress.snapshot(self._db, row, task.get("activity"), task.get("tokenBreakdown", []))

    def _occupied(self, project_id, cwd):
        # A cancelled child may still be unwinding its process tree.
        if any(not task.done() and _overlap(key, cwd) for key, task in self._jobs.values()):
            return True
        pending = self._db.execute("""
            SELECT projectId,cwd FROM ax_tasks WHERE phase NOT IN ('completed','cancelled')
        """)
        return any(p["projectId"] == project_id or _overlap(p["cwd"], cwd) for p in pending)

    def managed_workspace(self, project_id, cwd):
        # Only the live job can authorize its own service-created checkout.
        for key, (_, job) in self._jobs.items():
            if asyncio.current_task() is job:
                row = self._row(key)
                if (row["projectId"] == project_id and row["running"]
                        and json.loads(row["config"]).get("gitDelivery")):
                    git = delivery.Delivery(self, row)
                    git.guard()
                    return git.tree == Path(cwd)
        return False

    def _create(self, project, goal, survey):
        now, task_id = _now(), str(uuid4())
        cfg = decisions.freeze(json.loads(project["config"]), self.mobile_workflow)
        with self._db:
            self._db.execute("""
                INSERT INTO ax_tasks(id,projectId,cwd,goal,phase,config,createdAt,updatedAt,remaining,survey)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (task_id, project["id"], project["cwd"], goal, "research" if survey else "planning",
                  _encode(cfg), now, now, cfg["minutes"] * 60, survey))
            if survey:
                # Fold missed intervals into one survey after sleep or network downtime.
                self._db.execute("UPDATE ax_projects SET due=? WHERE id=?",
                                 (_next_due(cfg["schedule"], now), project["id"]))
        row = self._row(task_id)
        team_progress.seed(self._db, row)
        return row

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
        return self._public(row)

    def _change(self, row, phase, *, continuation=None, **fields):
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
            if continuation:
                recovery.save(self._db, row, *continuation)
                if phase in _ACTIVE:
                    recovery.reopen(self._db, row)
            elif phase in (*_CLOSED, "awaiting_plan", "awaiting_result", "delivery_failed") or "round" in fields:
                self._db.execute("DELETE FROM ax_resume WHERE taskId=?", (row["id"],))
            elif phase in _ACTIVE:
                self._db.execute("UPDATE ax_resume SET stage=? WHERE taskId=? AND round=?",
                                 (phase, row["id"], row["round"]))
        return self._row(row["id"])

    def _resume(self, row, *, manual):
        stage, progress, seconds = recovery.prepare(self._db, row, manual=manual)
        if stage not in _ACTIVE:
            raise ValueError("无效的恢复阶段")
        saved = recovery.read(self._db, row)
        previous = (saved["reason"], saved["streak"]) if saved else ("", 0)
        return self._change(row, stage, running=0, remaining=seconds,
                            continuation=(stage, progress, *previous),
                            **({} if stage in _GIT_ACTIVE else {"report": ""}))

    def _defer(self, task_id, code):
        row = self._row(task_id)
        if row["phase"] not in _ACTIVE:
            return
        seconds = self._seconds_left(row)
        if not seconds and row["phase"] not in _GIT_ACTIVE:
            code = "budget"
        saved = recovery.read(self._db, row)
        progress = json.loads(saved["progress"]) if saved else {}
        streak, due = recovery.scheduled(self._db, row, code, _now())
        self._change(row, "recovering" if due else "internal_hold", running=0, remaining=seconds,
                     continuation=(row["phase"], progress, code, streak, due))

    def _seconds_left(self, row):
        deadline = self._deadlines.get(row["id"])
        if deadline is None:
            return max(0, row["remaining"])
        return max(0, deadline - asyncio.get_running_loop().time())

    def decide(self, task_id, revision, action, note=""):
        row = self._row(task_id)
        if type(revision) is not int or row["revision"] != revision:
            raise ValueError("任务已更新，请刷新后再操作")
        if not isinstance(note, str) or len(note) > 2000:
            raise ValueError("意见不能超过 2000 字")
        phase = row["phase"]
        config = json.loads(row["config"])
        managed = bool(config.get("gitDelivery"))
        if phase in _GIT_ACTIVE:
            raise ValueError("Git 正在核对远端结果，请稍后刷新")
        if action == "cancel" and phase not in _CLOSED:
            row = self._change(row, "cancelled", running=0)
            if task_id in self._jobs:
                self._jobs[task_id][1].cancel()
        elif action == "resume" and self.mobile_workflow:
            row = self._resume(row, manual=True)
        elif phase == "awaiting_plan" and action == ("approveGit" if managed else "approve"):
            row = self._change(row, "executing")
            team_progress.queue_checks(self._db, row)
        elif managed and action == "retryGit" and phase == "delivery_failed":
            stage = delivery.read(self._db, task_id).get("retry")
            if stage not in _GIT_ACTIVE:
                raise ValueError("请核对交付状态")
            row = self._change(row, stage)
        elif managed and phase == "awaiting_result" and action != "revise":
            state = delivery.read(self._db, task_id)
            mode = config["gitDelivery"]["mode"]
            if action == "mergeGit" and mode == "merge" and state.get("status") == "open":
                if (not state.get("passed") or not state.get("commit")
                        or state.get("pushed") != state["commit"] or not state.get("pr")):
                    raise ValueError("提交尚未核验")
                row = self._change(row, "merging")
            elif action == "acceptGit" and state.get("status") in (
                    "unchanged", {"commit": "committed", "push": "pushed", "pr": "open"}.get(mode, "")):
                row = self._change(row, "completed")
            else:
                raise ValueError("请核对 Git 交付状态，未通过的任务需要返工或取消")
        elif not managed and action == "accept" and phase == "awaiting_result":
            row = self._change(row, "completed")
        elif ((action == "revise" and phase in ("awaiting_plan", "awaiting_result", "internal_hold"))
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
            config = decisions.freeze(self.config(row["projectId"]), self.mobile_workflow)
            # A new round may change the team, never its repository, delivery
            # permissions or the checkout containing previous work.
            config.pop("gitDelivery", None)
            if managed:
                config["gitDelivery"] = json.loads(row["config"])["gitDelivery"]
            row = self._change(
                row, "research" if row["survey"] else "planning",
                round=row["round"] + 1, config=_encode(config), remaining=config["minutes"] * 60,
                plan="", report="", proposal="{}", previous=_encode(previous),
            )
            team_progress.seed(self._db, row)
        else:
            raise ValueError("此阶段不支持该操作")
        self._launch(row)
        return self._public(row)

    async def tick(self):
        if not self._started:
            return
        if self.mobile_workflow:
            # Persist active time without changing the decision revision. A
            # crash loses at most one tick. A powered-off PC spends no time.
            if self._deadlines:
                now = asyncio.get_running_loop().time()
                with self._db:
                    self._db.executemany("UPDATE ax_tasks SET remaining=? WHERE id=? AND running=1",
                                         [(max(0, end - now), key) for key, end in self._deadlines.items()])
            for row in self._db.execute("""
                SELECT t.* FROM ax_tasks t JOIN ax_resume r ON t.id=r.taskId AND t.round=r.round
                WHERE t.phase='recovering' AND t.running=0 AND r.retryAt<=?
            """, (_now(),)).fetchall():
                self._resume(row, manual=False)
        due = self._db.execute("SELECT * FROM ax_projects WHERE due<=?", (_now(),)).fetchall()
        for project in due:
            if not self._occupied(project["id"], project["cwd"]):
                self._create(project, "自主调研", True)
        for row in self._db.execute("""
            SELECT * FROM ax_tasks WHERE phase IN ('research','planning','executing','verifying','delivering','merging')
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
        if row["phase"] in _GIT_ACTIVE:
            delivery.Delivery(self, row).save(error=reason, retry=row["phase"])
            self._change(row, "delivery_failed", running=0)
        elif row["phase"] in _ACTIVE:
            warning = "可能已写入部分修改，请先核对工作区。" if row["phase"] in ("executing", "verifying") else ""
            if self.mobile_workflow and recovery.read(self._db, row):
                self._change(row, "failed", running=0, remaining=self._seconds_left(row),
                             report=f"{reason}。{warning}")
            else:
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
                if self.mobile_workflow and not recovery.read(self._db, row):
                    recovery.save(self._db, row, row["phase"], {})
            if row["phase"] not in _GIT_ACTIVE:
                deadline = asyncio.get_running_loop().time() + row["remaining"]
                self._deadlines[task_id] = deadline
                async with asyncio.timeout_at(deadline):
                    job = _Round(self, row, deadline)
                    await job.run()
                    row = job.row
                self._deadlines.pop(task_id, None)
            if row["phase"] in _GIT_ACTIVE:
                merge = row["phase"] == "merging"
                async with asyncio.timeout(360):
                    await delivery.Delivery(self, row).finish(merge)
                self._change(row, "completed" if merge else "awaiting_result", running=0)
        except asyncio.CancelledError:
            if self.mobile_workflow:
                self._defer(task_id, "restart")
            else:
                self._fail(task_id, "服务中断")
            raise
        except recovery.Defer as error:
            self._defer(task_id, error.code)
        except TimeoutError:
            current = self._row(task_id)
            if self.mobile_workflow:
                self._defer(task_id, "git" if current["phase"] in _GIT_ACTIVE else "timeout")
            elif (current["phase"] == "planning"
                    and decisions.public(self._db, current).get("reviewPass", 0) > 1):
                self._change(current, "internal_hold", running=0)
            else:
                self._fail(task_id, "工作已超时")
        except prompts.InvalidReply as error:
            if self.mobile_workflow:
                self._defer(task_id, "format")
            else:
                self._fail(task_id, str(error)[:400])
        except git_host.Transient as error:
            if self.mobile_workflow:
                self._defer(task_id, "git")
            else:
                self._fail(task_id, str(error)[:400])
        except RuntimeError as error:
            if self.mobile_workflow and str(error) in (
                    "未收到完整的代理回复", "本机命令行通信失败", "命令行调用失败，请检查本机登录、版本和网络"):
                self._defer(task_id, "connection")
            else:
                self._fail(task_id, str(error)[:400])
        except Exception as exc:
            logging.warning("Unexpected error coordinating task %s (%s)", task_id, type(exc).__name__)
            self._fail(task_id, "协调任务时出错")
        finally:
            self._deadlines.pop(task_id, None)


class _Round:
    """A frozen set of bindings from planning through the user's result decision."""

    def __init__(self, engine, row, deadline):
        self.engine, self.row, self.deadline = engine, row, deadline
        self.resilient = engine.mobile_workflow
        saved = recovery.read(engine._db, row) if self.resilient else None
        self.progress = json.loads(saved["progress"]) if saved else {}
        self.config = json.loads(row["config"])
        self.git = delivery.Delivery(engine, row) if self.config.get("gitDelivery") else None
        self.members = team_progress.roster(self.config)
        self.rotation = handoff.Rotation(engine._db, row)
        self.workers = len(self.members["executor"])
        self.reviewers = [("lead", n) for n in range(2, len(self.members["lead"]) + 1)]
        self.reviewers.extend(("supervisor", n) for n in range(1, len(self.members["supervisor"]) + 1))
        self.verifiers = [(role, n) for role in ("supervisor", "acceptor")
                          for n in range(1, len(self.members[role]) + 1)]
        limit = 14000 // sum(map(len, self.members.values()))
        self.roster = {
            role: [dict(title=m.get("title", ""), instructions=_short(m.get("instructions", ""), limit))
                   for m in members]
            for role, members in self.members.items()
        }
        self.coord = Coordination(self.members, self.roster, self.reviewers, self.verifiers)
        self.previous_objections = {}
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

    def _checkpoint(self):
        """Commit a write intent *before* launch and its result before moving on."""
        self._guard()
        with self.engine._db as db:
            db.execute("UPDATE ax_resume SET progress=? WHERE taskId=? AND round=?",
                       (_encode(self.progress), self.row["id"], self.row["round"]))
            db.execute("UPDATE ax_tasks SET remaining=? WHERE id=?",
                       (self._remaining(), self.row["id"]))

    def _defer(self, reason):
        self._checkpoint()
        raise recovery.Defer(reason)

    async def _ask(self, step, role, number=1, **context):
        # One logical duty can be served by several successive CLI sessions.
        # Never change its role, instructions, task revision or deadline.
        while True:
            self._guard()
            try:
                actor = self.rotation.choose(self.members, role, number, step)
            except handoff.Exhausted as exc:
                if not self.resilient:
                    raise
                self._defer(exc.kind)
            try:
                answer = await self._invoke(step, role, number, actor, context)
            except prompts.InvalidReply:
                if not context.get("checkNumbers"):
                    raise
                # A full reply, format correction and focused batch all
                # failed. Retire this verifier for now, never record a vote.
                self._guard()
                self.rotation.record(self.engine._db, role, number, actor, step, "format")
                raise
            except Unavailable as exc:
                self._guard()
                self.rotation.record(self.engine._db, role, number, actor, step, exc.kind)
                await asyncio.sleep(0)  # Pending cancellation wins before another process starts.
                if context.get("checkNumbers"):
                    # The substitute must verify every batch independently.
                    raise
                continue
            if actor != number:
                self.rotation.record(self.engine._db, role, number, actor, step, "served")
            return answer

    async def _invoke(self, step, role, number, actor, context):
        self._guard()
        binding = self.members[role][actor - 1]
        if actor != number:
            context = dict(context, handoff=dict(
                assigned=number, acting=actor, cause=self.rotation.unavailable[role, number],
            ))
        # Never cache private feedback in the context shared by retry attempts.
        data = self.coord.context(step, role, number, actor, context, self.previous_objections)
        workspace = self.row["cwd"]
        if self.git and "base" in self.git.state:
            self.git.guard()
            workspace = str(self.git.tree)
            if step != "interpret":
                data["gitDelivery"] = self.git.description()
        goal = self.row["goal"] if step != "interpret" else _short(self.row["goal"], 600)
        message = prompts.prompt(step, goal=goal, **data)
        task_id = self.row["id"]
        # Progress is ephemeral and never changes an approval revision. It cannot
        # survive cancellation, a failed CLI invocation or a host restart.
        activity = dict(
            role=role, number=actor, count=len(self.members[role]), title=binding.get("title", ""),
            harness=binding["harness"], step=step, round=self.row["round"], startedAt=_now(),
        )
        if actor != number:
            activity.update(assignedNumber=number, title="接替" + self.rotation.name(role, number))
        team_progress.begin(self.engine._db, self.row, activity)
        self.engine._activities[task_id] = activity
        started_ns = time.monotonic_ns()
        answer, elapsed_ms, cancelled = None, None, False
        try:
            try:
                available = any(n != actor and (role, n) not in self.rotation.unavailable
                                for n in range(1, len(self.members[role]) + 1))
                timeout = self._remaining()
                if self.resilient:
                    # A hung CLI shouldn't spend the entire multi-hour project budget.
                    timeout = min(timeout, 2700 if step == "execute" else 1200)
                with has_peer.set(available):
                    async with asyncio.timeout(timeout):
                        result = await self.engine._runner(
                            role=role, binding={key: binding[key] for key in ("harness", "model", "effort")},
                            cwd=workspace, project_id=self.row["projectId"],
                            prompt=message, timeout=timeout,
                        )
            except ConnectionError as exc:
                if not network_failure(exc):
                    raise RuntimeError("本机命令行通信失败") from None
                raise Unavailable("connection") from None
            elapsed_ms = (time.monotonic_ns() - started_ns) // 1_000_000
            self.engine._record_task_tokens(task_id, role, actor, binding, result.get("tokens"))
            self._guard()  # Ignore a late reply even if the runner swallowed cancellation.
            count = len(self.plan["checks"]) if step == "verify" else self.workers
            answer = prompts.parse(step, result.get("text"), count, check_numbers=data.get("checkNumbers"))
            return answer
        except Unavailable as exc:
            # Some clients report partial usage on an interrupted stream.
            if exc.tokens is not None:
                elapsed_ms = (time.monotonic_ns() - started_ns) // 1_000_000
                self.engine._record_task_tokens(task_id, role, actor, binding, exc.tokens)
            raise
        except prompts.InvalidReply as error:
            raise prompts.InvalidReply(f"{role} · {error}") from error
        except asyncio.CancelledError:
            cancelled = self.engine._row(task_id)["phase"] == "cancelled"
            raise
        finally:
            self.engine._activities.pop(task_id, None)
            team_progress.finish(self.engine._db, self.row, activity, answer, _now(),
                                 elapsed_ms, cancelled=cancelled)

    async def run(self):
        if self.row["phase"] == "research" and not await self._survey():
            return
        if self.row["phase"] == "planning":
            if self.git:
                await self.git.prepare()
            await self._plan()
        elif self.row["phase"] == "executing" or (self.resilient and self.row["phase"] == "verifying"):
            if self.git:
                await self.git.begin()
            if self.resilient:
                team_progress.queue_checks(self.engine._db, self.row)
            await self._execute()
        else:
            raise RuntimeError("阶段异常，已停止执行")

    async def _survey(self):
        prior = self.engine._db.execute("""
            SELECT goal,phase,report FROM ax_tasks WHERE projectId=? AND id<>?
            ORDER BY updatedAt DESC,rowid DESC LIMIT 10
        """, (self.row["projectId"], self.row["id"]))
        recent = [dict(goal=r["goal"][:300], outcome=r["phase"], summary=r["report"][:200]) for r in prior]
        surveys = [await self._ask("survey", "scout", n, recent=recent)
                   for n in range(1, len(self.members["scout"]) + 1)]
        candidates, sources = self.coord.candidates(surveys, self.rotation.coverage)
        if not candidates:
            reasons = "\n".join(_short(item["text"], 300) for item in surveys)
            self._advance("completed", hidden=1, running=0, report=reasons)
            return False
        if len(candidates) > 1:
            chosen = await self._ask("synthesize", "lead", candidates=candidates,
                                     candidateSources=sources, recent=recent)
            if chosen["action"] == "skip":
                self._advance("completed", hidden=1, running=0, report=chosen["text"])
                return False
            idea = chosen["text"]
        else:
            idea = candidates[0]["text"]
        votes = [await self._ask("screen", role, n, idea=idea)
                 for role, n in [("lead", 1), *self.reviewers]]
        reason = "\n".join(vote["text"] for vote in votes if vote["action"] != "approve")
        if reason:
            self._advance("completed", hidden=1, running=0, goal=idea, report=reason)
            return False
        self._advance("planning", goal=idea, survey=0)
        return True

    async def _read(self, step, role, number=1, **context):
        # A malformed read-only decision can be requested again. Never replay
        # an executor, infer an approval, or leak the malformed reply.
        try:
            return await self._ask(step, role, number, **context)
        except prompts.InvalidReply:
            if not self.engine.mobile_workflow:
                raise
            self._guard()
            try:
                return await self._ask(step, role, number, formatRetry=True, **context)
            except prompts.InvalidReply:
                if step != "verify":
                    raise
            # Keep the entire approved plan, with original numbering. A
            # partially returned batch can never stand in for the whole set.
            while True:
                rows = []
                try:
                    for group in prompts.verify_groups(self.plan):
                        rows.extend(await self._ask(step, role, number, formatRetry=True,
                                                    checkNumbers=group, **context))
                except (Unavailable, prompts.InvalidReply):
                    continue  # _ask retires that actor before returning here.
                return rows

    async def _brief(self, stage, passes, discussion, conclusion):
        if "interpreter" not in self.members:
            return
        self._guard()
        # Explanation is optional. Leave the original proposal, evidence,
        # workflow deadline and Git permissions under the engine's control.
        allowance = min(75.0, self._remaining() * 0.12)
        if allowance < 1:
            return
        try:
            async with asyncio.timeout(allowance):
                brief = await self._invoke("interpret", "interpreter", 1, 1, dict(
                    stage=stage, conclusion=_short(conclusion, 3400),
                    discussion=discussion, passes=passes,
                ))
        except (RuntimeError, prompts.InvalidReply, TimeoutError, OSError):
            self._guard()
            return
        self._guard()
        decisions.record(self.engine._db, self.row, brief=dict(stage=stage, passes=passes, **brief))

    async def _plan(self):
        # The candidate and its votes are one private checkpoint. A draft
        # change invalidates every vote, including those of substitute actors.
        state = self.progress.setdefault("planning", {}) if self.resilient else {}
        self.plan = state.get("draft", self.plan)
        discussion = decisions.Discussion(state.get("discussion"))

        def feedback(votes):
            coverage = {(role, n, "review"): vote["actor"]
                        for (role, n), vote in zip(self.reviewers, votes, strict=True)}
            return self.coord.objections(votes, coverage)

        objections, sources = [], []
        if "priorVotes" in state:
            objections, sources, self.previous_objections = feedback(state["priorVotes"])
        prior = json.loads(self.row["previous"])
        if "report" in prior:
            prior["report"] = _short(prior["report"], 18000)
        context = dict(workerCount=self.workers, executors=self.config["executors"],
                       budgetMinutes=self.config["minutes"], priorRound=prior)
        while True:
            self._guard()
            attempt = discussion.passes + 1
            decisions.record(self.engine._db, self.row, passes=attempt)
            if "votes" not in state:
                inputs = dict(**context, draft=self.plan, objections=objections, objectionSources=sources,
                              **discussion.followup())
                if discussion.passes and discussion.passes % 3 == 0:
                    # This advice cannot bypass a single reviewer.
                    if "memo" not in state:
                        try:
                            state["memo"] = (await self._ask("reconcile", "lead", **inputs))["text"]
                        except prompts.InvalidReply:
                            state["memo"] = ""
                        if self.resilient:
                            self._checkpoint()
                    if state["memo"]:
                        inputs["reconciliation"]["resolution"] = state["memo"]
                self.plan = await self._read("draft", "lead", **inputs)
                state.pop("memo", None)
                state.update(draft=self.plan, votes=[])
                if self.resilient:
                    self._checkpoint()
            votes = state["votes"]
            for role, n in self.reviewers[len(votes):]:
                vote = await self._read("review", role, n, **context, draft=self.plan)
                actor = self.rotation.coverage.get((role, n, "review"), n)
                votes.append(dict(actor=actor, action=vote["action"],
                                  text=vote["text"] if vote["action"] != "approve" else ""))
                if self.resilient:
                    self._checkpoint()
            objections, sources, self.previous_objections = feedback(votes)
            discussion.note(objections)
            if not objections:
                await self._brief("plan", attempt, discussion.brief_context(), self.plan["outline"])
                intro = self.git.description() + "\n\n" if self.git else ""
                self._advance("awaiting_plan", running=0, remaining=self._remaining(),
                              plan=intro + prompts.plan_text(self.plan, self.config) + self.rotation.summary(),
                              proposal=_encode(self.plan))
                return
            state.update(priorVotes=state.pop("votes"), discussion=discussion.snapshot())
            if self.resilient:
                self._checkpoint()
            if attempt % decisions.PLAN_PASSES == 0:
                if self.resilient:
                    self._defer("discussion")
                # Legacy sessions retain their original bounded behavior.
                self._advance("internal_hold", running=0, remaining=self._remaining())
                return

    async def _perform(self, worker, direction, work):
        state = self.progress["execution"]
        if pending := state.get("pending"):
            # Check the actual files first, even if the previous process died
            # between producing its final response and saving the cursor.
            if pending["worker"] != worker:
                raise RuntimeError("执行记录与分工不符，请检查任务")
            inspected = await self._read("inspect", "lead", approved=self.plan,
                                         interrupted=pending, work=_work_summary(work))
            if inspected["action"] == "stop":
                pending["lastStop"] = inspected["text"][:800]
                self._defer("repair")
            if inspected["action"] == "done":
                work.append(dict(worker=worker, inspected=True, **inspected))
                return ""
            direction = "先检查当前工作区，只补做未完成部分，避免重复有副作用的操作。\n" + inspected["text"]
        for attempt in range(_MAX_CORRECTIONS + 1):
            if self.resilient:
                state["pending"] = dict(worker=worker, direction=direction)
                self._checkpoint()
            answer = await self._ask("execute", "executor", worker, approved=self.plan,
                                     direction=direction, work=_work_summary(work))
            event = {"worker": worker, **answer}
            if actor := self.rotation.coverage.get(("executor", worker, "execute")):
                event["acting"] = actor
            work.append(event)
            del work[:-96]
            if answer["action"] == "done":
                return ""
            if self.resilient:
                self._checkpoint()
            if attempt == _MAX_CORRECTIONS:
                if self.resilient:
                    self._defer("repair")
                return "已达协调次数上限，执行仍受阻"
            previous = pending.get("lastStop") if pending else None
            reply = await self._read("resolve", "lead", approved=self.plan, work=_work_summary(work),
                                     **({"recovery": dict(lastStop=previous)} if previous else {}))
            if reply["action"] == "stop":
                if self.resilient:
                    state["pending"]["lastStop"] = reply["text"][:800]
                    self._defer("repair")
                return reply["text"]
            direction = reply["text"]

    def _rework_capabilities(self):
        # Worker numbers index approved.workers. Preview the same frozen rotation
        # as execute, without recording a handoff or promising tool availability.
        rows = []
        for worker, original in enumerate(self.members["executor"], 1):
            row = dict(worker=worker, assignedHarness=original["harness"])
            try:
                actor = self.rotation.choose(self.members, "executor", worker, "execute")
            except RuntimeError:
                # The lead can still stop and report when nobody can take over.
                row.update(available=False, actor=None)
            else:
                binding = self.members["executor"][actor - 1]
                tool = binding["harness"]
                row.update(available=True, actor=actor, harness=tool, model=binding["model"],
                           capability=prompts.EXECUTOR_CAPABILITIES[tool])
            rows.append(row)
        return rows

    async def _execute(self):
        state = self.progress.setdefault("execution", dict(next=1, work=[], checks=0))
        work = state["work"]
        blocked = ""
        discussion = decisions.Discussion(state.get("discussion"))
        while True:
            # A rework target is separate from the forward cursor. Completing
            # it must never cause subsequent workers to execute a second time.
            while "repair" in state or state["next"] <= self.workers:
                if "repair" in state:
                    worker, direction = state["repair"]["worker"], state["repair"]["text"]
                else:
                    worker = state["next"]
                    direction = self.plan["workers"][worker - 1]
                if self.row["phase"] != "executing":
                    self._advance("executing")
                blocked = await self._perform(worker, direction, work)
                if blocked:
                    break
                state.pop("pending", None)
                if not state.pop("repair", None):
                    state["next"] += 1
                if self.resilient:
                    # Bound long-running internal correction histories.
                    del work[:-96]
                    self._checkpoint()
            self._advance("verifying")
            candidate = await self.git.snapshot() if self.git and not blocked else None
            # Each verifier sees the same approved plan, never a peer's decision.
            history = _work_summary(work)
            evidence = [await self._read("verify", role, n, approved=self.plan, work=history)
                        for role, n in self.verifiers]
            reviewers = [(role, self.rotation.coverage.get((role, n, "verify"), n))
                         for role, n in self.verifiers]
            feedback = dict(approved=self.plan, work=history, evidence=evidence_summary(evidence),
                            reviewers=reviewers)
            if reviewers != self.verifiers:
                feedback["reviewDuties"] = self.verifiers
            passed = all(item.startswith("PASS ") for review in evidence for item in review)
            discussion.verification(evidence)
            state.update(checks=discussion.passes, discussion=discussion.snapshot())
            if self.resilient:
                self._checkpoint()
            if blocked or passed or (not self.resilient and discussion.passes >= decisions.CHECK_PASSES):
                break
            fix = await self._read("rework", "lead", **feedback, **discussion.followup(),
                                   executorCapabilities=self._rework_capabilities(),
                                   **({"recovery": state["recovery"]} if "recovery" in state else {}))
            if fix["action"] == "stop":
                if self.resilient:
                    state["recovery"] = dict(lastStop=fix["text"][:800])
                    self._defer("repair")
                blocked = fix["text"]
                break
            state.pop("recovery", None)
            state["repair"] = fix
            if self.resilient:
                self._checkpoint()
                if discussion.passes % decisions.CHECK_PASSES == 0:
                    self._defer("repair")
            self._advance("executing")
            team_progress.queue_checks(self.engine._db, self.row)
        if not passed and not blocked:
            if self.git:
                self.git.save(status="blocked", passed=False, error="复核未通过，本轮代码保留在任务目录")
            self._advance("internal_hold", running=0, remaining=self._remaining())
            return
        summary = await self._read("report", "lead", **feedback, blocked=blocked)
        if not blocked and passed:
            await self._brief("result", discussion.passes, discussion.brief_context(), summary["text"])
        verdict = "执行受阻" if blocked else "验收通过"
        lines = [verdict, summary["text"]]
        if blocked:
            lines.append(blocked)
        for (role, n), review in zip(self.verifiers, evidence, strict=True):
            kind = "监督" if role == "supervisor" else "独立验收"
            title = self.members[role][n - 1].get("title") or "验收记录"
            actor = self.rotation.coverage.get((role, n, "verify"), n)
            source = f" · 由{self.rotation.name(role, actor)}接替" if actor != n else ""
            lines.extend(["", f"{kind} {n} · {title}{source}"])
            for item in review:
                status, number, proof = item.split(" ", 2)
                lines.append(f"{number}. {'通过' if status == 'PASS' else '未通过'}　{proof}")
        report = "\n".join(lines) + self.rotation.summary()
        if self.git:
            if blocked or not passed:
                self.git.save(status="blocked", passed=False, error="未通过全部检查，未交付本轮代码")
            elif await self.git.reviewed(candidate, summary.get("commitTitle"), len(self.plan["checks"])):
                self._advance("delivering", running=1, report=report)
                return
        self._advance("internal_hold" if blocked else "awaiting_result", running=0, report=report)
