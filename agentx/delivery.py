"""Task-scoped checkout, verification snapshot and resumable delivery."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4

from . import discovery
from .git_host import GitError, GitHub, MODES, SHA, Transient, command, repository


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ax_delivery(
        taskId TEXT PRIMARY KEY, data TEXT NOT NULL)""")


def read(db, key):
    row = db.execute("SELECT data FROM ax_delivery WHERE taskId=?", (key,)).fetchone()
    return json.loads(row[0]) if row else {}


def public(db, row):
    option = json.loads(row["config"]).get("gitDelivery")
    if not option:
        return None
    data = read(db, row["id"])
    return {**option, **{k: data[k] for k in (
        "branch", "base", "commit", "title", "pr", "merged", "status", "files", "additions",
        "deletions", "paths", "error", "pushed", "retry", "checks", "passed", "workspace"
    ) if k in data}}


def _hash(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def _check_name(path):
    parts = path.casefold().split("/")
    name = parts[-1]
    if (not path or not path.isprintable() or len(path) > 500 or "\\" in path
            or any(x in ("", ".", "..", ".git", ".ssh", ".aws", ".azure", ".gnupg") for x in parts)
            or name.startswith(".env") or name.endswith((".pem", ".key", ".p12", ".pfx", ".dpapi",
                                                        ".sqlite", ".sqlite3", ".jks", ".mobileprovision"))
            or name in (".gitmodules", ".netrc", ".npmrc", "credentials", "id_rsa", "id_ed25519",
                        "agentxstreamconsent.bin") or parts[:2] == [".github", "workflows"]):
        raise GitError("包含敏感文件、自动化工作流或不支持的路径，请检查后再交付")


_SECRET = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|github_pat_[\w]{20,}|"
                     r"gh[pousr]_[A-Za-z0-9]{28,}|sk-[A-Za-z0-9_-]{22,}|AKIA[A-Z0-9]{16}|"
                     r"(?i:bearer [a-z0-9._-]{22,}|https?://[^/\s]+:[^/\s]+@)")


def _sha(value):
    if not SHA.fullmatch(value):
        raise GitError("无法核实 Git 对象")
    return value


def _title(text, paths):
    # Never use the private task goal, review transcripts or shell arguments.
    if (isinstance(text, str) and 4 <= len(text) <= 80 and text.isprintable()
            and not _SECRET.search(text) and not re.search(r"[@#<>/\\]|(?i:https?:|[a-f0-9]{32})", text)):
        return text.strip()
    name = paths[0].split("/")[-1][:45]
    if _SECRET.search(name) or not re.fullmatch(r"[\w.-]+", name):
        name = "项目文件"
    return f"更新 {name}" + (f" 等 {len(paths)} 个文件" if len(paths) > 1 else "")


class Delivery:
    def __init__(self, engine, row):
        self.engine, self.key = engine, row["id"]
        self.source = Path(row["cwd"])
        self.pid = row["projectId"]
        self.option = json.loads(row["config"])["gitDelivery"]
        self.mode = self.option["mode"]
        self.state = read(engine._db, self.key)
        reuse = "base" in self.state or self.state.get("fetching")
        folder = self.state.get("folder") if reuse else uuid4().hex[:12]
        self.area = engine._path.resolve().parent / "git" / (self.key + "-" + folder)
        self.tree = self.area / "work"
        self.meta = self.area / "meta"
        self.host = GitHub(self.option["repository"], self.area)

    def save(self, **values):
        self.state.update(values)
        with self.engine._db:
            self.engine._db.execute("INSERT OR REPLACE INTO ax_delivery VALUES (?,?)",
                                    (self.key, json.dumps(self.state, ensure_ascii=False)))

    def source_guard(self):
        if (discovery.project_path(self.source) != self.source
                or discovery.project_id(self.source) != self.pid
                or repository(self.source) != self.option["repository"]
                or self.state.get("option", self.option) != self.option):
            raise GitError("原项目或 GitHub 地址已改变，已暂停交付")

    def guard(self):
        self.source_guard()
        # Metadata is kept outside the agent directory. Fail closed even if a
        # runner changed .git, the remote, a directory identity or a gitfile.
        if (discovery._local(self.tree) != self.tree or discovery._local(self.meta) != self.meta
                or discovery.project_id(self.tree) != self.state.get("identity")
                or discovery.project_id(self.meta) != self.state.get("metadata")
                or (self.tree / ".git").is_symlink()
                or _hash(self.tree / ".git") != self.state.get("pointer")
                or _hash(self.meta / "config") != self.state.get("config")
                or (self.meta / "config.worktree").exists()
                or (self.meta / "commondir").exists()):
            raise GitError("任务工作区或 Git 配置已变化，请人工检查")

    async def git(self, *args, **kwargs):
        return await command(self.tree, *args, **kwargs)

    async def prepare(self):
        self.source_guard()
        if "base" in self.state:
            self.guard()
            self.save(status="planning", error="", passed=False)
            return
        # Reuse a guarded but still empty checkout during an extended outage.
        # Interrupted init/checkout operations get a fresh directory instead.
        if not self.state.get("fetching"):
            parent = self.area.parent
            parent.mkdir(exist_ok=True, parents=True)
            if discovery._local(parent) != parent:
                raise GitError("任务目录不可用")
            if self.area.exists():
                raise GitError("任务副本目录已被占用，请重新拟案")
            self.save(status="preparing", option=self.option, branch=f"agentx/{self.key}",
                      folder=self.area.name.rsplit("-", 1)[1])
            self.area.mkdir()
            await command(self.area, "init", "--quiet", "--initial-branch=dev",
                          f"--separate-git-dir={self.meta}", str(self.tree))
            self.save(fetching=True, identity=discovery.project_id(self.tree),
                      metadata=discovery.project_id(self.meta), pointer=_hash(self.tree / ".git"),
                      config=_hash(self.meta / "config"))
        self.guard()
        await self.host.check_route(self.tree)
        for attempt in range(3):
            try:
                await self.git("fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
                               self.host.url, "refs/heads/dev:refs/heads/base-dev", remote=True, timeout=180)
                break
            except Transient:
                if attempt == 2:
                    raise
                await asyncio.sleep(2 ** attempt)
        base = _sha(await self.git("rev-parse", "refs/heads/base-dev"))
        self.save(fetching=False)
        await self.git("checkout", "--quiet", "--detach", base)
        self.save(status="planning", base=base, error="", workspace=str(self.tree))
        self.guard()

    def description(self):
        return (f"Git 交付 · {self.option['repository']} · dev @ {self.state['base'][:8]}\n"
                f"{MODES[self.mode]}。独立目录仅使用远端 dev 已提交的内容。"
                "执行人不操作 Git，全部检查通过后由服务交付。不会合并 main 或发布。")

    async def begin(self):
        self.guard()
        branch = self.state["branch"]
        if await self.git("rev-parse", "--abbrev-ref", "HEAD") == "HEAD":
            # A crash can leave the ref created but HEAD still detached. Only
            # adopt that ref at the original base, never reset a changed tip.
            base = self.state["base"]
            if (self.state.get("status") != "planning" or self.state.get("commit")
                    or await self.git("rev-parse", "HEAD") != base):
                raise GitError("任务分支或提交已被改动，请检查工作区")
            tip = await self.git("for-each-ref", "--format=%(objectname)", "refs/heads/" + branch)
            if not tip:
                await self.git("switch", "--quiet", "-c", branch, base)
            elif tip == base:
                await self.git("switch", "--quiet", branch)
            else:
                raise GitError("任务分支已被占用，未覆盖任何提交")
        await self.head()
        self.save(status="working", error="", retry="", passed=False)

    async def head(self, pending=False):
        self.guard()
        head = _sha(await self.git("rev-parse", "HEAD"))
        if (await self.git("symbolic-ref", "HEAD") != "refs/heads/" + self.state["branch"]
                or not (head == self.state.get("commit", self.state["base"])
                        or pending and head == self.state.get("pending"))):
            raise GitError("任务分支或提交已被改动，请检查工作区")
        return head

    async def snapshot(self, *, pending=False):
        # A separate index ignores the agent's staging choices and never
        # changes the user's index. A unique file also isolates stale locks
        # left by a previous process that died during git add.
        head = await self.head(pending=pending)
        index = self.area / f"review-{uuid4().hex}.index"
        try:
            await self.git("read-tree", head, index=index)
            await self.git("add", "--all", "--", ".", index=index)
            return _sha(await self.git("write-tree", index=index))
        finally:
            index.unlink(missing_ok=True)

    async def reviewed(self, tree, title, checks):
        if await self.snapshot() != tree:
            raise GitError("核验期间代码发生变化，请重新审核")
        base = self.state["base"]
        changes = await self.git("diff", "--no-renames", "--numstat", "-z", base, tree)
        paths, adds, deletes = [], 0, 0
        for record in changes.rstrip("\0").split("\0") if changes else []:
            plus, minus, path = record.split("\t", 2)
            _check_name(path)
            if not (plus.isdigit() and minus.isdigit()):
                raise GitError("检测到二进制变更，请人工检查后交付")
            paths.append(path)
            adds += int(plus)
            deletes += int(minus)
        if not paths:
            if self.state.get("commit"):
                raise GitError("修改已撤回至原始版本，请检查之前的任务分支与 PR")
            self.save(status="unchanged", files=0, checks=checks, passed=True)
            return False
        if len(paths) > 500 or adds + deletes > 100000:
            raise GitError("改动过大，请拆分后再提交")
        raw = await self.git("diff", "--raw", "--no-renames", "--no-abbrev", base, tree)
        if any(line.split()[1] not in ("000000", "100644", "100755") for line in raw.splitlines()):
            raise GitError("不自动提交链接和子模块变更")
        patch = await self.git("diff", "--no-ext-diff", "--no-textconv", "-U0", base, tree)
        if any(line.startswith("+") and _SECRET.search(line) for line in patch.splitlines()):
            raise GitError("发现疑似密钥，已停止交付，请先移除敏感内容")
        self.save(status="verified", tree=tree, files=len(paths), paths=[p[:140] for p in paths[:15]],
                  additions=adds, deletions=deletes, checks=checks, passed=True, error="",
                  title=_title(title, paths), pending=None, retry="")
        return True

    async def _commit(self):
        s = self.state
        head = await self.head(pending=True)
        # update-ref may have succeeded before its receipt was recorded.
        # Reuse the persisted commit, but never ignore intervening edits.
        if await self.snapshot(pending=True) != s["tree"]:
            raise GitError("已审核的文件发生变化，已停止提交")
        if not s.get("pending"):
            if await self.git("rev-parse", f"{head}^{{tree}}") == s["tree"]:
                if not s.get("commit"):
                    raise GitError("没有可提交的内容")
                self.save(status="committed")
                return
            message = (f"{s['title']}\n\n本任务累计改动 {s['files']} 个文件，"
                       f"新增 {s['additions']} 行，删除 {s['deletions']} 行。\n"
                       f"本轮 {s['checks']} 条验收标准均通过。\n\nAgentX-Task: {self.key}\n")
            sha = await self.git("-c", "user.name=AgentX", "-c", "user.email=agentx@localhost.invalid",
                                 "commit-tree", s["tree"], "-p", head, data=message.encode())
            self.save(pending=_sha(sha))
        if head != s["pending"]:
            await self.git("update-ref", "refs/heads/" + s["branch"], s["pending"], head)
        await self.git("read-tree", s["pending"])
        self.save(commit=s["pending"], pending=None, status="committed")

    async def _remote(self, branch):
        result = await self.git("ls-remote", "--heads", self.host.url,
                                "refs/heads/" + branch, remote=True)
        if not result:
            return None
        sha, _, ref = result.partition("\t")
        if ref != "refs/heads/" + branch:
            raise GitError("无法核对远端分支")
        return _sha(sha)

    async def _publish(self):
        s = self.state
        await self._commit()
        if self.mode == "commit":
            return
        await self.host.check_route(self.tree)
        if await self._remote("dev") != s["base"]:
            raise GitError("远端 dev 已更新，请按最新代码重新发起，未覆盖任何分支")
        remote = await self._remote(s["branch"])
        if remote != s["commit"]:
            if remote != s.get("pushed"):
                raise GitError("远端任务分支被修改，未强制推送")
            self.guard()
            await self.git("push", "--no-follow-tags", "--no-recurse-submodules", self.host.url,
                           s["commit"] + ":refs/heads/" + s["branch"], remote=True, timeout=100)
            if await self._remote(s["branch"]) != s["commit"]:
                raise Transient("未收到远端分支确认")
        self.save(status="pushed", pushed=s["commit"])
        if self.mode in ("pr", "merge"):
            number = await self.host.pull(s)
            self.save(status="open", pr=number)

    async def finish(self, merge):
        for attempt in range(3):
            self.guard()
            if not self.state.get("passed") or not self.state.get("tree"):
                raise GitError("缺少本轮验证记录")
            # The delivery receipt and the engine phase are separate database
            # writes. A restart between them must not reissue a completed
            # operation, even when GitHub is unreachable after the restart.
            final = ("merged" if merge else
                     {"commit": "committed", "push": "pushed", "pr": "open", "merge": "open"}[self.mode])
            if (self.state.get("status") == final and self.state.get("commit")
                    and (self.mode == "commit" or self.state.get("pushed") == self.state["commit"])
                    and (self.mode not in ("pr", "merge") or self.state.get("pr"))
                    and (not merge or (self.mode == "merge" and self.state.get("merged")))):
                self.save(error="", retry="")
                return
            try:
                if merge:
                    if (self.mode != "merge" or not self.state.get("pr")
                            or self.state.get("pushed") != self.state.get("commit")):
                        raise GitError("缺少与验收匹配的 PR")
                    self.save(status="merging")
                    self.save(status="merged", merged=await self.host.merge(self.state), error="", retry="")
                else:
                    await self._publish()
                    self.save(error="", retry="")
                return
            except Transient:
                self.save(status="reconnecting")
                if attempt == 2:
                    raise
                await asyncio.sleep(2 ** attempt)
