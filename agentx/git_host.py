"""Non-interactive Git and GitHub.com transport. Only fixed service operations."""

from __future__ import annotations

import asyncio
from configparser import ConfigParser, Error as ConfigError
import os
from pathlib import Path
import re
import shutil
import subprocess

import aiohttp

from . import discovery
from .relay import _proxy, _ProxyError


class GitError(RuntimeError):
    """Only constant diagnostics may cross the phone boundary."""


class Transient(GitError):
    pass


class _CheckPull(GitError):
    """Creation was rejected, possibly because a previous POST succeeded."""


REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}")
SHA = re.compile(r"[0-9a-f]{40}")
MODES = {"commit": "仅提交到本机任务分支", "push": "提交并推送任务分支",
         "pr": "推送任务分支并创建 PR", "merge": "创建 PR，手机验收后合并到 dev"}


def valid_name(name):
    return (isinstance(name, str) and REPOSITORY.fullmatch(name) is not None
            and not name.split("/")[1].startswith(".") and ".." not in name
            and not name.endswith((".", ".git")))


def repository(path):
    # Discovery reads only metadata. Never run commands, includes, filters or
    # credential helpers from a discovered project.
    root = Path(path)
    folder = root / ".git"
    file = folder / "config"
    try:
        if (discovery._local(folder) != folder or file.is_symlink()
                or not file.is_file() or file.stat().st_size > 262144):
            return None
        conf = ConfigParser(interpolation=None, strict=True, delimiters=("=",))
        conf.read_string(file.read_text(encoding="utf-8-sig"))
        origin = conf['remote "origin"']
        if "pushurl" in origin or any(s.lower().startswith(("include", "url ")) for s in conf):
            return None
        value = origin["url"].strip().removesuffix("/").removesuffix(".git")
        if value.startswith("https://github.com/"):
            name = value.removeprefix("https://github.com/")
            if valid_name(name):
                return name
    except (ConfigError, KeyError, OSError, UnicodeError, ValueError):
        pass
    return None


def validate(option, path):
    if option is None:
        return
    if (not isinstance(option, dict) or option.keys() != {"repository", "mode"}
            or not isinstance(option["mode"], str) or option["mode"] not in MODES
            or not valid_name(option["repository"])
            or repository(path) != option["repository"]):
        raise ValueError("Git 交付需要项目当前的 GitHub HTTPS origin 和有效的交付方式")


def _git():
    # Prefer system Git even when a repo includes an executable with that name.
    if os.name == "nt":
        for key, suffix in (("ProgramFiles", "Git/cmd/git.exe"), ("LOCALAPPDATA", "Programs/Git/cmd/git.exe")):
            base = os.getenv(key)
            if base and Path(base).is_absolute() and (candidate := Path(base, suffix)).is_file():
                return str(candidate)
    for folder in os.get_exec_path():
        if not Path(folder).is_absolute() or Path(folder) == Path.cwd() or folder.startswith("\\\\"):
            continue
        if exe := shutil.which("git.exe" if os.name == "nt" else "git", path=folder):
            return exe
    raise GitError("Windows 未找到 Git，请安装 Git for Windows")


def _environment():
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("GIT_", "GCM_"))}
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_NO_REPLACE_OBJECTS="1",
               GIT_ALLOW_PROTOCOL="https", LC_ALL="C", GIT_LITERAL_PATHSPECS="1")
    return env


def _git_failure(reason, remote):
    lower = reason.lower()
    # Match actual HTTP diagnostics only. Object IDs and task branch names
    # can contain "401" or "403" even when a push merely lost its response.
    status = re.search(rb"(?:returned error:|http(?:/[\d.]+)?|status(?: code)?[=:]?)\s*([45]\d\d)\b", lower)
    code = int(status[1]) if status else None
    if code in (401, 403) or any(key in lower for key in (
            b"authentication", b"credentials", b"permission denied", b"username", b"access denied", b"password")):
        return GitError("GitHub 授权不可用，请检查 Windows Git 登录及仓库写入权限")
    if b"couldn't find remote ref" in lower:
        return GitError("请先在 GitHub 仓库创建 dev 分支")
    if any(key in lower for key in (b"rejected", b"non-fast-forward", b"protected branch")):
        return GitError("远端分支已变化或受保护，已停止推送")
    if remote and (code in (408, 429, 500, 502, 503, 504) or any(key in lower for key in (
            b"timed out", b"could not resolve", b"connection", b"recv failure", b"send failure",
            b"failed to connect", b"remote end hung up", b"unexpected disconnect", b"early eof",
            b"network is unreachable", b"stream was not closed cleanly", b"empty reply from server"))):
        return Transient("GitHub 连接中断，将核对远端进度")
    return GitError("Git 操作未完成，请检查分支、访问权限和磁盘空间")


async def command(cwd, *args, data=None, remote=False, index=None, timeout=50):
    """Never send stderr to the UI. Git diagnostics can contain credentials."""
    env = _environment()
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    if args[:2] == ("credential", "fill"):
        if (Path(cwd) / ".git").exists():
            raise GitError("凭据查询目录异常，请检查任务副本")
        env["GIT_CEILING_DIRECTORIES"] = str(Path(cwd).parent)
    try:
        proc = await asyncio.create_subprocess_exec(
            _git(), "-c", "credential.interactive=never", "-c", "http.followRedirects=false",
            "-c", "http.sslVerify=true", "-c", "core.hooksPath=/dev/null",
            "-c", "core.fsmonitor=false", "-c", "protocol.file.allow=never",
            "-c", "submodule.recurse=false", "-c", "commit.gpgSign=false", *args,
            stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=cwd, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            async with asyncio.timeout(timeout):
                result, reason = await proc.communicate(data)
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
    except TimeoutError:
        raise Transient("Git 等待超时，请重试并核对远端状态") from None
    except OSError:
        raise GitError("无法启动 Git 或访问任务目录") from None
    if proc.returncode:
        raise _git_failure(reason, remote)
    try:
        return result.decode("utf-8").rstrip("\r\n")
    except UnicodeError:
        raise GitError("Git 返回的文件名或数据编码无法识别") from None


class GitHub:
    def __init__(self, owner_repo, directory):
        if not valid_name(owner_repo):
            raise GitError("GitHub 仓库名称无效")
        self.name = owner_repo
        self.directory = directory
        self.url = "https://github.com/" + owner_repo + ".git"

    async def check_route(self, cwd):
        # An absolute https:// URL can still be redirected by a global
        # insteadOf or pushInsteadOf rule. Check both directions. The sentinel
        # makes a missing match distinguishable from a failed config read.
        entries = await command(
            cwd, "-c", "url.https://agentx.invalid/.insteadOf=agentx-test:",
            "config", "--null", "--get-regexp", r"^url\..*\.(insteadof|pushinsteadof)$")
        for entry in entries.rstrip("\0").split("\0"):
            _, sep, prefix = entry.partition("\n")
            if not sep or self.url.startswith(prefix):
                raise GitError("Git 地址重写会改变目标，请核对 Windows Git 配置")

    async def _credential(self):
        # Resolve through the host account only, outside every working tree.
        # Neither tokens nor the response are written to the task database.
        fields = await command(self.directory, "credential", "fill",
                               data=f"url={self.url}\n\n".encode(), timeout=15)
        values = dict(line.split("=", 1) for line in fields.splitlines() if "=" in line)
        password = values.get("password", "")
        if (values.get("protocol") != "https" or values.get("host") != "github.com"
                or not re.fullmatch(r"[!-~]{1,1024}", password)):
            raise GitError("GitHub 登录不可用，请检查 Windows Git 凭据")
        return password

    async def request(self, method, path, **kwargs):
        token = await self._credential()
        headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                   "User-Agent": "AgentX-Windows", "X-GitHub-Api-Version": "2022-11-28"}
        url = f"https://api.github.com/repos/{self.name}/pulls{path}"
        try:
            proxy = await asyncio.to_thread(_proxy, "api.github.com")
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25),
                                             cookie_jar=aiohttp.DummyCookieJar()) as client:
                async with client.request(method, url, allow_redirects=False,
                                          headers=headers, proxy=proxy, **kwargs) as response:
                    if response.status == 403 and (response.headers.get("X-RateLimit-Remaining") == "0"
                                                   or response.headers.get("Retry-After")):
                        raise Transient("GitHub 请求暂时受限，稍后核对进度")
                    if response.status in (401, 403, 404):
                        raise GitError("GitHub 无法访问该 PR，请检查仓库、PR 权限及分支保护")
                    if response.status in (408, 429) or response.status >= 500:
                        raise Transient("GitHub 暂时不可用，稍后重试")
                    if response.status == 422 and method == "POST":
                        raise _CheckPull("GitHub 拒绝创建 PR，请检查分支和仓库策略")
                    if response.status not in (200, 201):
                        raise GitError("GitHub 拒绝操作，请检查 PR 冲突、审核要求及 CI 结果")
                    return await response.json()
        except _ProxyError:
            raise GitError("Windows 代理配置不可用，请核对 GitHub 网络设置") from None
        except (aiohttp.ClientError, OSError, ValueError):
            raise Transient("GitHub 未返回确认，将重新核对 PR 状态") from None

    def check(self, item, state):
        try:
            number = item["number"]
            head, base = item["head"], item["base"]
            if (type(number) is int and number > 0 and number == state.get("pr", number)
                    and head["repo"]["full_name"].casefold() == self.name.casefold()
                    and base["repo"]["full_name"].casefold() == self.name.casefold()
                    and head["ref"] == state["branch"] and head["sha"] == state["commit"]
                    and base["ref"] == "dev"):
                return number
        except (KeyError, AttributeError, TypeError):
            pass
        raise GitError("PR 的仓库、分支或提交已变化，未执行合并")

    async def pull(self, state):
        if number := state.get("pr"):
            item = await self.request("GET", f"/{number}")
        else:
            async def lookup():
                matches = await self.request("GET", "", params={
                    "head": self.name.split("/")[0] + ":" + state["branch"], "state": "all"})
                if not isinstance(matches, list) or len(matches) > 1:
                    raise GitError("无法唯一确认任务的 PR")
                return matches[0] if matches else None

            item = await lookup()
            if item is None:
                try:
                    item = await self.request("POST", "", json={
                        "title": state["title"], "head": state["branch"], "base": "dev",
                        "body": "AgentX 自动交付。变更与检查结果见本分支提交记录，合并由用户决定。"})
                except _CheckPull:
                    # A stale lookup following a lost acknowledgement can race
                    # with a successful create. Only adopt the exact same PR.
                    item = await lookup()
                    if item is None:
                        raise
                if not isinstance(item, dict) or not item.get("number"):
                    raise Transient("未收到创建 PR 的回执，将先核对远端进度")
        number = self.check(item, state)
        if item.get("state") != "open" or item["base"].get("sha") != state["base"]:
            raise GitError("PR 已关闭或 dev 已更新，请核对后重新拟案")
        return number

    async def merge(self, state):
        item = await self.request("GET", f"/{state['pr']}")
        number = self.check(item, state)
        if item.get("merged") is True:
            sha = item.get("merge_commit_sha")
        else:
            if (item.get("state") != "open" or item.get("draft") or item.get("mergeable") is False
                    or item["base"].get("sha") != state["base"]):
                raise GitError("PR 已关闭、存在冲突或 dev 已更新，已停止合并")
            if "mergeable" in item and item["mergeable"] is None:
                raise Transient("GitHub 正在计算 PR 合并状态")
            result = await self.request("PUT", f"/{number}/merge",
                                        json={"sha": state["commit"], "merge_method": "merge"})
            if not isinstance(result, dict) or "merged" not in result:
                raise Transient("未收到合并回执，将先核对 PR 状态")
            if result["merged"] is not True:
                raise GitError("GitHub 尚未确认合并")
            sha = result.get("sha")
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            raise Transient("缺少合并提交记录，将先核对 PR 状态")
        return sha
