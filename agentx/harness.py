"""The only bridge from workflow roles to local command-line agents.

The service supplies a registered working directory and the engine chooses the
role. A phone can select a model, never an executable, command line or policy.
"""

import asyncio
from contextlib import suppress
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess

from .availability import Unavailable, blocked, has_peer, network_failure, provider_kind, stderr_kind
from .harness_discovery import (
    NAMES, agy_variant, claude_settings, codex_home, discover, executable,
    read_settings, valid_effort, valid_model,
)

if os.name == "nt":
    from .harness_windows import CREATE_SUSPENDED, Job


__all__ = ["discover", "executable", "run"]


def _codex_args(cwd: Path, role: str) -> list[str]:
    args = ["--no-daemon", "--ask-for-approval", "never"]
    if role == "scout":
        args.append("--search")
    args += [
        "exec", "--json", "--ephemeral", "--no-subagents", "--sandbox",
        "workspace-write" if role == "executor" else "read-only",
    ]
    # The shell sandbox alone cannot restrict MCP servers or plugin commands.
    for feature in ("apps", "computer_use", "plugins", "multi_agent_v2", "skill_mcp_dependency_install"):
        args += ["--disable", feature]
    config = read_settings(codex_home() / "config.toml")
    if os.name == "nt":
        # The elevated legacy sandbox re-runs administrator setup whenever a
        # proxy port changes. Prefer MXC and request a restricted-token fallback
        # for this process only. Preserve a user's explicit MXC-only selection.
        windows = config.get("windows")
        if not isinstance(windows, dict) or windows.get("sandbox") != "mxc":
            args += ["-c", 'windows.sandbox="unelevated"', "-c", "features.prefer_mxc=true"]
    sources = [config]
    for directory in (*reversed(cwd.parents), cwd):
        sources.append(read_settings(directory / ".codex/config.toml"))
    servers = set()
    for source in sources:
        if isinstance(entries := source.get("mcp_servers"), dict):
            servers.update(entries)
    for server in sorted(servers):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", server):
            raise RuntimeError("无法隔离本机 MCP 配置，已停止执行")
        args += ["-c", f"mcp_servers.{server}.enabled=false"]
    # Never persist trust or grant it merely because a project appeared in history.
    projects = config.get("projects")
    if isinstance(projects, dict):
        for path, entry in projects.items():
            if (Path(path.removeprefix("\\\\?\\")) == cwd
                    and isinstance(entry, dict) and entry.get("trust_level") == "trusted"):
                args.append("--skip-git-repo-check")
                break
    return args


def _claude_args(role: str) -> list[str]:
    tools = ["Read", "Glob", "Grep"]
    if role == "scout":
        tools += ["WebSearch"]
    if role == "executor":
        tools += ["Edit", "Write", "NotebookEdit"]
    args = [
        "--print", "--output-format", "json", "--no-session-persistence",
        "--restricted", "--strict-mcp-config", "--disable-slash-commands",
        "--no-chrome", "--tools", ",".join(tools),
        "--permission-prompts", "none", "--permission-mode",
        "acceptEdits" if role == "executor" else "dontAsk",
    ]
    # Restricted mode ignores user/project settings. Pass only the current
    # user's settings path to keep their configured API, never credentials in argv.
    settings = claude_settings()
    if settings.is_file():
        args += ["--settings", str(settings)]
    return args


def _agy_args(role: str) -> list[str]:
    # Plan mode is guidance. Enforce read-only phases with deny rules as well.
    args = [
        "--no-server", "--sandbox", "--disable-slash-commands",
        "--input-format", "stream-json", "--output-format", "stream-json",
        "--mode", "accept-edits" if role == "executor" else "plan",
    ]
    deny = ["mcp(*)", "execute_url(*)"]
    if role != "executor":
        deny += ["command(*)", "write_file(*)"]
    if role != "scout":
        deny.append("read_url(*)")
    settings = {"allowNonWorkspaceAccess": False, "permissions": {"deny": deny}}
    return args + ["--settings", json.dumps(settings, separators=(",", ":"))]


def _command(harness: str, role: str, cwd: Path, model: str, effort: str) -> list[str]:
    if harness not in NAMES or role not in ("lead", "supervisor", "acceptor", "scout", "executor", "interpreter"):
        raise RuntimeError("未知的角色或命令行工具")
    if (model != "" and not valid_model(model)) or (effort != "" and not valid_effort(effort)):
        raise RuntimeError("模型或思考强度格式不正确")
    if not cwd.is_absolute() or not cwd.is_dir():
        raise RuntimeError("项目目录不可用，请重新扫描")
    exe = executable(harness)
    if exe is None:
        raise RuntimeError(f"找不到 {NAMES[harness]}，请检查电脑上的安装")
    args = [str(exe)]
    if harness == "codex":
        args += _codex_args(cwd, role)
    elif harness == "claude":
        args += _claude_args(role)
    else:
        args += _agy_args(role)
        if effort and model:
            # An explicitly chosen effort also overrides a legacy pinned slug.
            model = agy_variant(model)[0]
    if model:
        args += ["--model", model]
    if effort:
        if harness == "codex":
            args += ["-c", f'model_reasoning_effort="{effort}"']
        else:
            args += ["--effort", effort]
    if harness == "codex":
        args.append("-")
    return args


def _input(harness: str, prompt: str) -> bytes:
    if not prompt.strip():
        raise RuntimeError("空指令，已停止执行")
    if harness == "agy":
        # agy reads one complete user event per line, not a positional prompt.
        prompt = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False)
    return (prompt + "\n").encode("utf-8")


async def _feed(pipe, payload: bytes):
    try:
        pipe.write(payload)
        await pipe.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass  # A CLI may reject its arguments before reading stdin.
    finally:
        pipe.close()


async def _tail(pipe, limit: int, monitor=None) -> bytes:
    """Drain even very large tool traces, retaining bounded final events only."""
    buf = bytearray()
    while chunk := await pipe.read(65536):
        if monitor is not None:
            monitor.feed(chunk, events=True)
        buf.extend(chunk)
        if len(buf) > 2 * limit:
            del buf[:-limit]
    return bytes(buf[-limit:])


async def _invoke(argv: list[str], cwd: str, payload: bytes, monitor=None) -> tuple[int, bytes, bytes]:
    options = {}
    if os.name == "nt":
        options["creationflags"] = CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    launch = asyncio.create_task(asyncio.create_subprocess_exec(
        *argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env={k: v for k, v in os.environ.items() if not k.upper().startswith("AGENTX_")},
        **options,
    ))
    proc = job = pipes = None
    try:
        # Let creation finish even if cancelled halfway through starting Windows.
        try:
            proc = await asyncio.shield(launch)
        except asyncio.CancelledError:
            with suppress(OSError):
                proc = await launch
            raise
        if os.name == "nt":
            if monitor is not None:
                monitor.pid = proc.pid
            job = Job(proc.pid)
        pipes = asyncio.gather(
            proc.wait(), _tail(proc.stdout, 4 << 20, monitor), _tail(proc.stderr, 32768),
            _feed(proc.stdin, payload),
        )
        if monitor is not None:
            await asyncio.wait((pipes, monitor.trigger), return_when=asyncio.FIRST_COMPLETED)
            if not pipes.done() and proc.returncode is None and monitor.trigger.done():
                # The finally block closes the job and drains the old process
                # before the coordinator is allowed to select another member.
                raise Unavailable(monitor.trigger.result())
        code, stdout, stderr, _ = await asyncio.shield(pipes)
        return code, stdout, stderr
    finally:
        if job is not None:
            job.close()  # Also closes outstanding tools when the CLI itself exits.
        if proc is not None:
            with suppress(ProcessLookupError):
                if os.name != "nt":
                    os.killpg(proc.pid, signal.SIGKILL)
                elif proc.returncode is None and job is None:
                    proc.kill()
            if pipes is None:
                await proc.wait()
            else:
                await asyncio.gather(pipes, return_exceptions=True)


def _error(raw: bytes) -> RuntimeError:
    """Do not forward stderr, model errors, local paths or account information."""
    data = raw.lower()
    if b"not inside a trusted directory" in data or b"skip-git-repo-check" in data:
        return RuntimeError("该目录未被 Codex 信任，请先在电脑确认项目或选择其他执行工具")
    if any(s in data for s in (b"unauthorized", b"not logged in", b"authentication", b"invalid api key", b"401")):
        return RuntimeError("本机登录或 API 认证失败")
    if any(s in data for s in (b"permission", b"sandbox", b"denied", b"forbidden")):
        return RuntimeError("工具权限受限，未获准完成操作")
    if b"model" in data or b"effort" in data:
        return RuntimeError("模型或思考强度不可用，请检查本机配置")
    return RuntimeError("命令行调用失败，请检查本机登录、版本和网络")


def _tokens(harness: str, usage) -> int | None:
    if not isinstance(usage, dict):
        return None
    keys = ["input_tokens", "output_tokens"]
    if harness == "claude":
        keys += ["cache_creation_input_tokens", "cache_read_input_tokens"]
    if "total_tokens" in usage:
        keys = ["total_tokens"]
    values = [usage[key] for key in keys if key in usage]
    if not values or not all(type(value) is int and 0 <= value < 2**54 for value in values):
        return None
    return sum(values)


def _failure(harness: str, envelope: dict, detail, stderr: bytes) -> RuntimeError:
    kind = provider_kind(detail, envelope)
    if kind and not blocked(stderr.decode("utf-8", "replace")):
        return Unavailable(kind, tokens=_tokens(harness, envelope.get("usage")))
    # This fallback can only produce a non-retryable, sanitized message.
    if isinstance(detail, dict):
        detail = detail.get("message")
    message = detail.encode("utf-8", "replace") if isinstance(detail, str) else b""
    return _error(stderr + b"\n" + message)


def _parse(harness: str, stdout: bytes, stderr: bytes, code: int) -> dict:
    if code < 0 or code >= 128:
        # Killed processes, Ctrl+C and native crashes can leave stale errors.
        raise _error(stderr)
    text = usage = None
    diagnostic = None
    completed = False
    only_headers = True
    for line in stdout.splitlines():
        if not line.strip():
            continue
        diagnostic = None
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            only_headers = False
            continue
        if not isinstance(event, dict):
            only_headers = False
            continue
        tag = event.get("event" if harness == "agy" else "type")
        if tag not in ("thread.started", "turn.started", "init"):
            only_headers = False
        if tag == "error":
            # An intermediate reconnect event can precede a successful turn.
            diagnostic = event
        if harness == "codex":
            kind, item = event.get("type"), event.get("item")
            if kind == "turn.failed":
                raise _failure(harness, event, event.get("error", event.get("message")), stderr)
            if kind == "item.completed" and isinstance(item, dict) and item.get("type") == "agent_message":
                text = item.get("text")
            if kind == "turn.completed":
                completed, usage = True, event.get("usage")
        elif harness == "claude" and event.get("type") == "result":
            if event.get("permission_denials"):
                if code and stderr:
                    raise _error(stderr)
                raise RuntimeError("Claude Code 拒绝了所需工具，未获准完成操作")
            if event.get("is_error") or event.get("subtype") != "success":
                if (event.get("is_error") is not True or event.get("safety_stops")
                        or event.get("subtype") not in (None, "success", "error_during_execution")
                        or event.get("terminal_reason") not in (None, "api_error")):
                    raise _error(stderr)
                detail = event.get("error")
                if detail is None and event.get("terminal_reason") == "api_error":
                    # Only an SDK-marked API failure may contain a diagnostic here.
                    value = event.get("result")
                    if isinstance(value, str) and value.startswith("API Error:"):
                        detail = value
                raise _failure(harness, event, detail, stderr)
            completed, text, usage = True, event.get("result"), event.get("usage")
        elif harness == "agy" and event.get("event") == "result":
            result = event.get("result")
            if isinstance(result, dict) and result.get("status") == "ERROR":
                raise _failure(harness, result, result.get("error"), stderr)
            if not isinstance(result, dict) or result.get("status") != "SUCCESS":
                raise _error(stderr)
            completed, text, usage = True, result.get("response"), result.get("usage")
    if code:
        if not completed:
            if diagnostic:
                raise _failure(harness, diagnostic, diagnostic.get("error", diagnostic), stderr)
            # Do not mistake stderr adjacent to malformed replies or tool output
            # for a provider-level failure. Structured failures are handled above.
            if only_headers and (kind := stderr_kind(stderr)):
                raise Unavailable(kind)
        raise _error(stderr)
    if not completed or not isinstance(text, str) or not text.strip():
        raise RuntimeError("未收到完整的代理回复")
    if re.search(r"(?:sk-[a-zA-Z0-9_-]{18,}|gh[pousr]_[a-zA-Z0-9]{20,}|Bearer\s+[a-zA-Z0-9_.-]{20,})", text):
        raise RuntimeError("回复可能包含凭据，已阻止保存")
    return {"text": text.strip(), "tokens": _tokens(harness, usage)}


async def run(*, role: str, binding: dict, cwd: str, prompt: str, timeout: float) -> dict:
    """Run a single workflow turn. No interactive approval or automatic retry."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise TimeoutError("本轮工作时长已用完")
    harness = binding.get("harness")
    try:
        async with asyncio.timeout(timeout):
            argv = await asyncio.to_thread(
                _command, harness, role, Path(cwd), binding.get("model", ""), binding.get("effort", ""),
            )
            try:
                payload = _input(harness, prompt)
                if os.name == "nt" and harness == "agy" and has_peer.get():
                    from .agy_retry import observe
                    async with observe(argv) as monitor:
                        code, out, err = await _invoke(argv, cwd, payload, monitor)
                else:
                    code, out, err = await _invoke(argv, cwd, payload)
            except ConnectionError as error:
                if network_failure(error):
                    raise Unavailable("connection") from None
                raise RuntimeError("本机命令行通信失败") from None
            return _parse(harness, out, err, code)
    except TimeoutError:
        raise TimeoutError("代理运行超时，已停止相关进程") from None
    except (OSError, UnicodeError):
        raise RuntimeError("无法启动本机命令行工具，请检查安装和目录权限") from None
