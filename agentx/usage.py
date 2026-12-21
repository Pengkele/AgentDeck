"""Read-only usage probes. Never start an agent turn or export a raw response."""

from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import subprocess
import threading
import time

from .discovery import _dict, _json, _list, _local, _root, _rows, _stamp, _state_db, _tail
from .harness_discovery import executable, valid_model


_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_TIMEOUT = 14


def _number(n: object, maximum: float = 1e12) -> bool:
    return type(n) in (int, float) and 0 <= n <= maximum and math.isfinite(n)


def _window(minutes) -> str:
    if not _number(minutes) or not minutes:
        return "订阅额度"
    if minutes == 10080:
        return "每周"
    if minutes % 1440 == 0:
        return f"{minutes // 1440:g} 天"
    if minutes % 60 == 0:
        return f"{minutes // 60:g} 小时"
    return f"{minutes:g} 分钟"


def _row(harness, label, detail, *, percent=None, resets=None, tokens=None, cost=None):
    return {"harness": harness, "label": label, "detail": detail,
            "usedPercent": percent, "resetsAt": resets, "tokens": tokens, "cost": cost}


def _codex_rpc(exe: Path) -> dict:
    """Use the Codex app-server stdio protocol, limited to account/rateLimits/read."""
    with subprocess.Popen(
        [str(exe), "app-server", "--listen", "stdio://"], cwd=Path.home(),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=_HIDDEN,
    ) as proc:
        def send(method, **fields):
            proc.stdin.write(json.dumps({"method": method, **fields}).encode() + b"\n")
            proc.stdin.flush()

        timer = threading.Timer(_TIMEOUT, proc.kill)
        timer.start()
        try:
            send("initialize", id=0, params={
                "clientInfo": {"name": "AgentX", "title": "AgentX", "version": "1.0.0"},
            })
            while line := proc.stdout.readline(1024**2):
                message = _dict(_json(line))
                if message.get("id") == 0:
                    if "error" in message:
                        break
                    send("initialized", params={})
                    send("account/rateLimits/read", id=1)
                elif message.get("id") == 1:
                    return _dict(message.get("result"))
            return {}
        finally:
            try:
                proc.stdin.close()
                proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
            timer.cancel()


def _codex_rates(result: dict, now: int, *, local=False) -> list[dict]:
    windows = []
    buckets = _dict(result.get("rateLimitsByLimitId")) or {"codex": result.get("rateLimits")}
    for index, (key, data) in enumerate(buckets.items(), start=1):
        label = "ChatGPT" if key == "codex" else f"额度组 {index}"
        for kind in ("primary", "secondary"):
            item = _dict(_dict(data).get(kind))
            percent = item.get("usedPercent", item.get("used_percent"))
            reset = _stamp(item.get("resetsAt", item.get("resets_at")))
            if not _number(percent, 100) or (reset and reset <= now) or (local and not reset):
                continue
            minutes = item.get("windowDurationMins", item.get("window_minutes"))
            windows.append(_row("codex", _window(minutes), label if not local else "本机记录",
                                percent=percent, resets=reset or None))
    return windows


def _codex_local(root: Path, now: int) -> list[dict]:
    db = _state_db(root)
    if not db:
        return []
    recent = _rows(db, "SELECT rollout_path,tokens_used,model FROM threads "
                       "WHERE archived=0 ORDER BY updated_at DESC LIMIT 6")
    for raw, _, _ in recent:
        if not isinstance(raw, str):
            continue
        path = Path(raw.removeprefix("\\\\?\\"))
        if not path.is_relative_to(root / "sessions") or not _local(path.parent):
            continue
        for line in reversed(_tail(path, 512 * 1024)):
            if b'"rate_limits"' not in line:
                continue
            record = _dict(_json(line))
            if record.get("type") != "event_msg" or not 0 <= now - _stamp(record.get("timestamp")) < 3600:
                continue
            payload = _dict(record.get("payload"))
            rates = _dict(payload.get("rate_limits"))
            if payload.get("type") == "token_count" and rates.get("limit_id") in (None, "codex"):
                if rows := _codex_rates({"rateLimits": rates}, now, local=True):
                    return rows
    # API keys do not expose account limits. Only report a scoped local count.
    for _, tokens, model in recent:
        if type(tokens) is int and 0 < tokens < 2**63:
            detail = model if valid_model(model) else "本机记录"
            return [_row("codex", "最近会话", detail, tokens=tokens)]
    return []


def _codex(home: Path) -> list[dict]:
    now = int(time.time())
    try:
        if exe := executable("codex"):
            if rows := _codex_rates(_codex_rpc(exe), now):
                return rows
    except (OSError, subprocess.SubprocessError):
        pass
    root = _root(home, "codex")
    return _codex_local(root, now) if root else []


def _agy_rates(result: dict, now: int) -> list[dict]:
    command = _dict(result.get("command"))
    groups = _list(_dict(command.get("data")).get("groups"))
    rows = []
    for index, entry in enumerate(groups, start=1):
        group = _dict(entry)
        name = str(group.get("name")).casefold()
        if "gemini" in name:
            label = "Gemini"
        elif "claude" in name and "gpt" in name:
            label = "Claude / GPT"
        else:
            label = f"额度组 {index}"
        for item in _list(group.get("buckets")):
            bucket = _dict(item)
            remaining = bucket.get("remaining_fraction")
            reset = _stamp(bucket.get("reset_time"))
            if not _number(remaining, 1) or (reset and reset <= now):
                continue
            window = {"weekly": "每周", "daily": "每日", "5h": "5 小时"}.get(
                str(bucket.get("window")), "订阅额度"
            )
            rows.append(_row("agy", window, label, percent=round((1 - remaining) * 100, 2),
                             resets=reset or None))
    return rows


def _agy() -> list[dict]:
    if not (exe := executable("agy")):
        return []
    try:
        proc = subprocess.run(
            [str(exe), "usage", "--json"], cwd=Path.home(), timeout=_TIMEOUT,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=_HIDDEN, check=True,
        )
        return _agy_rates(_dict(_json(proc.stdout)), int(time.time()))
    except (OSError, subprocess.SubprocessError):
        return []


def _claude_usage(record: dict) -> dict | None:
    # One CLI cost-state is a cumulative session snapshot. Summing successive
    # snapshots, or adding thinking tokens to output tokens, double-counts usage.
    if record.get("type") == "cost-state":
        models = _dict(record.get("modelUsage"))
        fields = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
        cost = record.get("totalCostUSD") if record.get("hasUnknownModelCost") is False else None
        label = "最近会话"
    elif record.get("type") == "assistant":
        message = _dict(record.get("message"))
        models = {str(message.get("model", "")): message.get("usage")}
        fields = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        cost, label = None, "最近请求"
    else:
        return None

    counts = [_dict(info).get(field, 0) for info in models.values() for field in fields]
    if any(type(n) is not int or n < 0 for n in counts) or not 0 < sum(counts) < 2**63:
        return None
    details = ["含缓存"]
    if len(models) == 1 and valid_model(model := next(iter(models))):
        details.insert(0, model)
    elif len(models) > 1:
        details.insert(0, f"{len(models)} 个模型")
    if _number(cost):
        details.append("估算")
    else:
        cost = None
    return _row("claude", label, " · ".join(details), tokens=sum(counts), cost=cost)


def _claude(home: Path) -> list[dict]:
    root = _root(home, "claude")
    if not root or not (projects := _local(root / "projects")):
        return []
    # Iterate only known Claude session files. Prefer the last complete summary
    # in the newest session, falling back to one measured API request.
    files = []
    for directory in projects.glob("*"):
        if _local(directory):
            for path in directory.glob("*.jsonl"):
                try:
                    files.append((path.lstat().st_mtime_ns, path))
                except OSError:
                    continue
    for _, path in sorted(files, reverse=True)[:12]:
        request = None
        for raw in reversed(_tail(path, 1024**2)):
            if b'"cost-state"' not in raw and (request or b'"usage"' not in raw):
                continue
            if row := _claude_usage(_dict(_json(raw))):
                if row["label"] == "最近会话":
                    return [row]
                request = request or row
        if request:
            return [request]
    return []


_lock = threading.Lock()
_expires = 0.0
_cached: list[dict] = []


def discover() -> list[dict]:
    """Collect account limits in parallel. Coalesce simultaneous phone polls."""
    global _expires, _cached
    with _lock:
        if time.monotonic() >= _expires:
            home = Path.home()
            with ThreadPoolExecutor(max_workers=3) as pool:
                jobs = [pool.submit(_codex, home), pool.submit(_claude, home), pool.submit(_agy)]
                _cached = [row for job in jobs for row in job.result()]
            _expires = time.monotonic() + 60
        return [row.copy() for row in _cached if not row["resetsAt"] or row["resetsAt"] > time.time()]
