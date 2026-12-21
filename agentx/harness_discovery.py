"""Read CLI capabilities without running a model or exporting account data."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import tomllib
from urllib.parse import urlsplit


NAMES = {"codex": "Codex", "claude": "Claude Code", "agy": "Antigravity"}
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:\[\]-]{0,159}")
_EFFORT = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")


def valid_model(value) -> bool:
    return (
        isinstance(value, str)
        and bool(_MODEL.fullmatch(value))
        and ".." not in value and "//" not in value
        and not value.lower().startswith(("sk-", "github_pat_", "ghp_", "aiza"))
    )


def valid_effort(value) -> bool:
    return isinstance(value, str) and bool(_EFFORT.fullmatch(value))


def _home(env: str, fallback: str) -> Path:
    path = Path(os.environ.get(env, ""))
    return path if path.is_absolute() else Path.home() / fallback


def codex_home() -> Path:
    return _home("CODEX_HOME", ".codex")


def claude_settings() -> Path:
    return _home("CLAUDE_CONFIG_DIR", ".claude") / "settings.json"


def agy_settings() -> Path:
    return Path.home() / ".gemini/antigravity-cli/settings.json"


def executable(harness: str) -> Path | None:
    """Resolve native binaries, never launch an npm .cmd shim through cmd.exe."""
    if harness not in NAMES:
        return None
    local = _home("LOCALAPPDATA", "AppData/Local")
    roaming = _home("APPDATA", "AppData/Roaming")
    directories = [Path(s.strip('"')) for s in os.get_exec_path()]
    directories.extend([Path.home() / ".local/bin", local / "agy/bin", roaming / "npm"])
    machine = platform.machine().lower()
    arm = machine in ("arm64", "aarch64")
    arch, target = ("arm64", "aarch64") if arm else ("x64", "x86_64")
    for directory in dict.fromkeys(directories):
        if not directory.is_absolute() or directory == Path.cwd():
            continue
        # Skip network shares and relative PATH entries in a background service.
        if os.name == "nt" and str(directory).startswith("\\\\"):
            continue
        candidates = [directory / (harness + (".exe" if os.name == "nt" else ""))]
        if os.name == "nt" and (directory / f"{harness}.cmd").is_file():
            npm = directory / "node_modules"
            if harness == "claude":
                candidates.append(npm / "@anthropic-ai/claude-code/bin/claude.exe")
            if harness == "codex":
                package = npm / "@openai/codex"
                platform_package = f"@openai/codex-win32-{arch}"
                for base in (package / "node_modules" / platform_package, npm / platform_package, package):
                    for subdir in ("bin", "codex"):
                        candidates.append(base / f"vendor/{target}-pc-windows-msvc/{subdir}/codex.exe")
        for candidate in candidates:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
    return None


def read_settings(path: Path) -> dict:
    try:
        if path.stat().st_size > 8 * 1024 * 1024:
            return {}
        raw = path.read_text(encoding="utf-8-sig")
        data = tomllib.loads(raw) if path.suffix == ".toml" else json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _probe(exe: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            [str(exe), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, cwd=Path.home(), timeout=12,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        # Only the liveness probe can signal an unresponsive executable.
        # A missing capability, permission or login remains a hard failure.
        if args == ("--version",):
            raise
        return ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _ordered(levels) -> list[str]:
    choices = {level for level in levels if valid_effort(level)}
    return [level for level in _LEVELS if level in choices] + sorted(choices.difference(_LEVELS))


def _codex(exe: Path) -> tuple:
    settings = read_settings(codex_home() / "config.toml")
    catalog = read_settings(codex_home() / "models_cache.json")
    models = {}
    for item in catalog.get("models") or []:
        if not isinstance(item, dict) or item.get("visibility") == "hide":
            continue
        if valid_model(slug := item.get("slug")):
            models[slug] = _ordered(
                entry.get("effort") for entry in item.get("supported_reasoning_levels") or []
                if isinstance(entry, dict)
            )
    if valid_model(custom := settings.get("model")) and custom not in models:
        models[custom] = _ordered([settings.get("model_reasoning_effort")])
    status = _probe(exe, "login", "status").lower()
    auth, reason = "本机账号", ""
    if settings.get("model_provider") not in (None, "", "openai"):
        auth = "自定义服务"
    elif "chatgpt" in status:
        auth = "ChatGPT 账号"
    elif "api key" in status or os.environ.get("CODEX_API_KEY"):
        auth = "API 密钥"
    elif "not logged in" in status:
        auth, reason = "未登录", "请先在电脑上登录 Codex"
    help_text = _probe(exe, "exec", "--help")
    if not all(s in help_text for s in ("--sandbox", "read-only", "workspace-write", "--json", "--no-subagents")):
        reason = "无法确认沙箱能力，请检查 Codex 版本"
    return models, auth, reason, []


def _claude(exe: Path) -> tuple:
    settings = read_settings(claude_settings())
    env = settings.get("env") if isinstance(settings.get("env"), dict) else {}
    help_text = _probe(exe, "--help")
    model_ids = [settings.get("model")]
    for source in (env, os.environ):
        model_ids.extend(v for k, v in source.items() if k.startswith("ANTHROPIC_") and k.endswith("_MODEL"))
    overrides = settings.get("modelOverrides")
    if isinstance(overrides, dict):
        model_ids.extend(overrides.values())
    base = os.environ.get("ANTHROPIC_BASE_URL", env.get("ANTHROPIC_BASE_URL"))
    try:
        hostname = urlsplit(base).hostname if isinstance(base, str) else None
    except ValueError:
        hostname = None
    if not hostname or hostname == "api.anthropic.com":
        # Claude supports model aliases but has no noninteractive model list.
        model_ids.extend(re.findall(r"'([a-z0-9-]+)'", help_text.partition("--model <")[2].split("--", 1)[0]))
    if isinstance(settings.get("availableModels"), list):
        model_ids = settings["availableModels"]
    section = help_text.partition("--effort ")[2].split("--", 1)[0]
    levels = _ordered(re.findall(r"\b[a-z]+\b", section)) if section else []
    levels = [s for s in levels if s in _LEVELS]
    models = {v: levels for v in model_ids if valid_model(v)}
    try:
        status = json.loads(_probe(exe, "auth", "status"))
    except (ValueError, RecursionError):
        status = {}
    if not isinstance(status, dict):
        status = {}
    auth, reason = "本机账号", ""
    if hostname == "api.deepseek.com":
        auth = "DeepSeek API"
    elif hostname and hostname != "api.anthropic.com":
        auth = "自定义 API"
    elif status.get("authMethod") in ("api_key", "api_key_helper", "third_party"):
        auth = "API 服务"
    elif status.get("authMethod") in ("oauth_token", "claude.ai"):
        auth = "Claude 账号"
    elif status.get("loggedIn") is False:
        auth, reason = "未登录", "请先在电脑上登录 Claude Code"
    if not all(s in help_text for s in ("--restricted", "--tools", "--strict-mcp-config", "--permission-prompts")):
        reason = "无法确认受限模式，请检查 Claude Code 版本"
    return models, auth, reason, levels


def agy_variant(slug: str) -> tuple[str, str]:
    base, _, tier = slug.rpartition("-")
    return (base, tier) if tier in _LEVELS and base else (slug, "")


def _agy(exe: Path) -> tuple:
    help_text = _probe(exe, "--help")
    raw = _probe(exe, "models")
    groups = {}
    for line in raw.splitlines():
        slug, sep, _ = line.strip().partition("\t")
        if not sep or not valid_model(slug):
            continue
        # agy rejects e.g. --model gemini-4-neon-high --effort low. Present
        # the family once when --effort exists, otherwise retain pinned variants.
        base, tier = agy_variant(slug) if "--effort" in help_text else (slug, "")
        groups.setdefault(base, []).append(tier)
    models = {slug: _ordered(tiers) for slug, tiers in groups.items()}
    auth, reason = ("Google 账号" if models else "本机账号"), ""
    if read_settings(agy_settings()).get("modelProvider") == "gemini":
        auth = "Gemini API"
        if not os.environ.get("GEMINI_API_KEY"):
            reason = "请检查电脑上的 Gemini API 配置"
    if not models and re.search("authentication required|not logged in|please log in", raw, re.I):
        auth, reason = "未登录", "请先在电脑上登录 Antigravity"
    required = ("--settings", "--mode", "--input-format", "--no-server", "--sandbox", "--disable-slash-commands")
    if not all(s in help_text for s in required):
        reason = "无法确认权限控制，请检查 agy 版本"
    return models, auth, reason, []


def _inspect(harness: str) -> dict | None:
    exe = executable(harness)
    if exe is None:
        return None
    timed_out = False
    try:
        version = re.search(r"\b\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?", _probe(exe, "--version"))
    except subprocess.TimeoutExpired:
        timed_out, version = True, None
    try:
        probe = {"codex": _codex, "claude": _claude, "agy": _agy}[harness]
        models, auth, reason, levels = probe(exe)
    except (OSError, TypeError, ValueError):
        models, auth, reason, levels = {}, "本机账号", "无法读取本机配置", []
    unresponsive = timed_out and not reason
    if not version and not reason:
        reason = "命令行未响应，请稍后刷新" if timed_out else "无法识别命令行版本，请检查安装"
    return {
        "id": harness, "name": NAMES[harness], "version": version[0] if version else "",
        "models": [{"id": key, "efforts": value} for key, value in models.items()],
        "efforts": levels or _ordered(level for values in models.values() for level in values),
        "auth": auth, "canRun": not reason, "reason": reason, "unresponsive": unresponsive,
    }


def discover() -> list[dict]:
    """Blocking startup/refresh probe. Call in a worker, outside the server event loop."""
    with ThreadPoolExecutor(max_workers=len(NAMES), thread_name_prefix="harness") as pool:
        return [entry for entry in pool.map(_inspect, NAMES) if entry]
