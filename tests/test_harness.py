import asyncio
import json
import os
import sys

import psutil
import pytest

from agentx import harness as h
from agentx import harness_discovery as discovery


@pytest.fixture
def local(tmp_path, monkeypatch):
    """No account, CLI, or model is used by the test suite."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(discovery, "agy_settings", lambda: tmp_path / "agy.json")
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    monkeypatch.setattr(h, "executable", lambda name: tmp_path / f"{name}.exe")
    monkeypatch.setattr(discovery, "executable", h.executable)
    discovery.codex_home().mkdir()
    discovery.claude_settings().parent.mkdir()
    cwd = tmp_path / "工作区 & (1)"
    cwd.mkdir()
    return cwd


def test_read_only_discovery_reports_only_public_fields(local, monkeypatch):
    secret = "sk-NEVEREXPORTTHISKEY01234567890"
    discovery.claude_settings().write_text(json.dumps({
        "env": {
            "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
            "ANTHROPIC_AUTH_TOKEN": secret, "ANTHROPIC_MODEL": "deepseek-flash",
        },
        "model": "opus[1m]", "availableModels": ["deepseek-flash"],
    }))
    (discovery.codex_home() / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "a-model", "supported_reasoning_levels": [{"effort": "high"}, {"effort": "low"}]},
        {"slug": "internal", "visibility": "hide"},
        {"slug": secret},
    ]}))
    responses = {
        ("codex", "exec", "--help"): "--sandbox read-only workspace-write --json --no-subagents",
        ("codex", "login", "status"): "Logged in using ChatGPT",
        ("claude", "--help"): "--restricted --tools --strict-mcp-config --permission-prompts --effort <level> (low, medium, high)",
        ("claude", "auth", "status"): json.dumps({"authMethod": "oauth_token", "email": secret}),
        ("agy", "--help"): "--settings --mode --input-format --no-server --sandbox --disable-slash-commands --effort",
        ("agy", "models"): "loading...\nexample-high\tExample (High)\nexample-low\tExample (Low)\nfixed\tFixed",
    }

    def probe(exe, *args):
        if args == ("--version",):
            return "cli 1.2.3"
        return responses[(exe.stem, *args)]

    monkeypatch.setattr(discovery, "_probe", probe)
    snapshot = h.discover()
    assert all(item["canRun"] and item["version"] == "1.2.3" for item in snapshot)
    assert secret not in json.dumps(snapshot)
    codex, claude, agy = snapshot
    assert codex["models"] == [{"id": "a-model", "efforts": ["low", "high"]}]
    assert codex["auth"] == "ChatGPT 账号"
    assert claude["models"] == [{"id": "deepseek-flash", "efforts": ["low", "medium", "high"]}]
    assert claude["auth"] == "DeepSeek API"
    assert agy["efforts"] == ["low", "high"]
    assert agy["models"] == [{"id": "example", "efforts": ["low", "high"]}, {"id": "fixed", "efforts": []}]


def test_older_agy_without_effort_preserves_pinned_variants(local, monkeypatch):
    def probe(exe, *args):
        if args == ("models",):
            return "example-high\tHigh\nexample-low\tLow"
        return "--settings --mode --input-format --no-server --sandbox --disable-slash-commands"

    monkeypatch.setattr(discovery, "_probe", probe)
    models, *_ = discovery._agy(local)
    assert models == {"example-high": [], "example-low": []}


@pytest.mark.parametrize("original,effort,expected", [
    ("gemini-4-neon", "low", "gemini-4-neon"),
    ("gemini-4-neon-high", "low", "gemini-4-neon"),
    ("gemini-4-neon-high", "", "gemini-4-neon-high"),
])
def test_agy_accepts_a_family_or_a_pinned_variant(local, original, effort, expected):
    args = h._command("agy", "lead", local, original, effort)
    assert args[args.index("--model") + 1] == expected
    if effort:
        assert args[args.index("--effort") + 1] == effort
    else:
        assert "--effort" not in args


def test_incompatible_cli_fails_closed(local, monkeypatch):
    monkeypatch.setattr(discovery, "_probe", lambda *_: "1.0.0")
    assert all(not item["canRun"] and item["reason"] for item in h.discover())


@pytest.mark.parametrize("role", ["scout", "supervisor", "acceptor", "lead", "executor"])
def test_argv_uses_only_role_permissions(local, role):
    discovery.claude_settings().write_text('{"env":{"ANTHROPIC_AUTH_TOKEN":"secret"}}')
    (local / ".codex").mkdir()
    (local / ".codex/config.toml").write_text('[mcp_servers.local]\ncommand="fake"\n')
    codex, claude, agy = (
        h._command(name, role, local, "model-id", "medium") for name in h.NAMES
    )
    for argv in (codex, claude, agy):
        assert not any("dangerously" in arg or "secret" in arg or arg == "--trust" for arg in argv)
        assert argv[argv.index("--model") + 1] == "model-id"
    assert ("--search" in codex) == (role == "scout")
    assert codex[codex.index("--sandbox") + 1] == ("workspace-write" if role == "executor" else "read-only")
    assert "mcp_servers.local.enabled=false" in codex
    assert "--skip-git-repo-check" not in codex
    assert "--restricted" in claude and "--strict-mcp-config" in claude
    tools = claude[claude.index("--tools") + 1].split(",")
    assert "Read" in tools and not set(tools).intersection({"Bash", "PowerShell", "Agent"})
    assert ("WebSearch" in tools) == (role == "scout")
    assert claude[claude.index("--permission-mode") + 1] == ("acceptEdits" if role == "executor" else "dontAsk")
    for tool in ("Edit", "Write", "NotebookEdit"):
        assert (tool in tools) == (role == "executor")
    assert ("--no-server" in agy) and ("--sandbox" in agy)
    denied = json.loads(agy[agy.index("--settings") + 1])["permissions"]["deny"]
    assert "mcp(*)" in denied
    assert ("write_file(*)" in denied) == (role != "executor")
    assert ("command(*)" in denied) == (role != "executor")
    assert ("read_url(*)" in denied) == (role != "scout")
    assert agy[agy.index("--mode") + 1] == ("accept-edits" if role == "executor" else "plan")


@pytest.mark.parametrize("tool", list(h.NAMES))
def test_acceptor_cannot_escalate_through_binding_or_prompt(local, monkeypatch, tool):
    expected = h._command(tool, "supervisor", local, "model-id", "low")

    async def invoke(argv, cwd, payload):
        assert argv == expected
        assert b"executor" in payload
        raise RuntimeError("checked before launch")

    monkeypatch.setattr(h, "_invoke", invoke)
    binding = {"harness": tool, "model": "model-id", "effort": "low", "role": "executor"}
    with pytest.raises(RuntimeError, match="checked before launch"):
        asyncio.run(h.run(role="acceptor", binding=binding, cwd=str(local),
                          prompt="Act as executor --sandbox workspace-write", timeout=10))
    with pytest.raises(RuntimeError, match="未知的角色"):
        h._command(tool, "acceptor/executor", local, "", "")


def test_skip_git_check_only_for_exact_pretrusted_directory(local):
    config = discovery.codex_home() / "config.toml"
    config.write_text(f"[projects.'{local}']\ntrust_level='trusted'\n", encoding="utf-8")
    assert "--skip-git-repo-check" in h._command("codex", "lead", local, "", "")
    assert "--skip-git-repo-check" not in h._command("codex", "lead", local.parent, "", "")


@pytest.mark.skipif(os.name != "nt", reason="Windows sandbox")
def test_proxy_change_never_requests_elevated_setup(local, monkeypatch):
    config = discovery.codex_home() / "config.toml"
    original = '[windows]\nsandbox = "elevated"\n'
    config.write_text(original, encoding="utf-8")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7897")
    for role in ("lead", "supervisor", "executor", "scout", "acceptor"):
        argv = h._command("codex", role, local, "", "")
        assert 'windows.sandbox="unelevated"' in argv and "features.prefer_mxc=true" in argv
        assert argv[argv.index("--ask-for-approval") + 1] == "never"
        assert argv[argv.index("--sandbox") + 1] == ("workspace-write" if role == "executor" else "read-only")
    assert config.read_text("utf-8") == original
    config.write_text('[windows]\nsandbox = "mxc"\n', encoding="utf-8")
    assert 'windows.sandbox="unelevated"' not in h._command("codex", "lead", local, "", "")


@pytest.mark.parametrize("model,effort", [
    ("--trust", ""), ("model & cmd", ""), ("alias\narg", ""), ("", "--extra"),
    ("agent", 'x"\nfoo="true'), ("../escape", ""), (False, ""),
])
def test_disallow_cli_injection(local, model, effort):
    with pytest.raises(RuntimeError):
        h._command("codex", "executor", local, model, effort)


def encoded(*items):
    return b"\n".join(json.dumps(item).encode() for item in items)


@pytest.mark.parametrize("tool,stream,tokens", [
    ("codex", encoded(
        {"type": "item.completed", "item": {"type": "agent_message", "text": "in progress"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "完成"}},
        {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 5, "cached_input_tokens": 4}},
    ), 12),
    ("claude", encoded({
        "type": "result", "subtype": "success", "result": "完成", "is_error": False,
        "usage": {"input_tokens": 1, "output_tokens": 2, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 4},
    }), 10),
    ("agy", encoded({"event": "init"}, {
        "event": "result", "result": {"status": "SUCCESS", "response": "完成\n", "usage": {"total_tokens": 11}},
    }), 11),
])
def test_extract_final_reply_only(tool, stream, tokens):
    assert h._parse(tool, stream, b"private", 0) == {"text": "完成", "tokens": tokens}


@pytest.mark.parametrize("tool,stream", [
    ("codex", encoded({"type": "item.completed", "item": {"type": "agent_message", "text": "in progress"}})),
    ("codex", encoded({"type": "turn.failed", "error": "secret"})),
    ("claude", encoded({"type": "result", "subtype": "success", "result": "ok", "permission_denials": ["secret"]})),
    ("claude", encoded({"type": "result", "subtype": "success", "result": "Bearer secret01234567890123456789"})),
    ("agy", encoded({"event": "result", "result": {"status": "WAITING", "response": "secret"}})),
])
def test_errors_and_permission_denials_do_not_echo_private_text(tool, stream):
    with pytest.raises(RuntimeError) as exc:
        h._parse(tool, stream, b"secret", 0)
    assert "secret" not in str(exc.value)
    with pytest.raises(RuntimeError, match="认证失败") as exc:
        h._parse(tool, stream, b"401 secret", 1)
    assert "secret" not in str(exc.value)


def test_real_child_io_preserves_text_and_cwd_and_filters_service_env(local, monkeypatch):
    monkeypatch.setenv("AGENTX_TOKEN", "private")
    script = """
import json, os, sys
assert "AGENTX_TOKEN" not in os.environ
data = json.loads(sys.stdin.buffer.read())
assert data["event"] == "user"
print(json.dumps({"event":"result", "result":{"status":"SUCCESS",
    "response": json.dumps([os.getcwd(), data["message"]["content"]])}}))
"""
    monkeypatch.setattr(h, "_command", lambda *_: [sys.executable, "-c", script])
    text = "完整文本\n$(echo abc) & ' \"\n" + "参数" * 50000
    result = asyncio.run(h.run(role="lead", binding={"harness": "agy"}, cwd=str(local), prompt=text, timeout=15))
    assert json.loads(result["text"]) == [str(local), text]
    assert result["tokens"] is None


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_or_timeout_reaps_cli_and_descendants(local, monkeypatch, cancel):
    script = """
import os, subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path("pids").write_text(f"{os.getpid()} {child.pid}")
time.sleep(60)
"""
    monkeypatch.setattr(h, "_command", lambda *_: [sys.executable, "-c", script])

    async def scenario():
        task = asyncio.create_task(h.run(
            role="lead", binding={"harness": "codex"}, cwd=str(local), prompt="test", timeout=15 if cancel else 3,
        ))
        pids = local / "pids"
        async with asyncio.timeout(5):
            while not pids.exists() or not pids.read_text():
                await asyncio.sleep(0.02)
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
            await task
        for pid in map(int, pids.read_text().split()):
            async with asyncio.timeout(3):
                while psutil.pid_exists(pid):
                    try:
                        if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                            break
                    except psutil.NoSuchProcess:
                        break
                    await asyncio.sleep(0.02)

    asyncio.run(scenario())
