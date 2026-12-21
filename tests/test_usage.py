"""Exercise synthetic meter responses. Tests never contact providers."""

from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import subprocess

from agentx import usage


def test_codex_app_server_only_requests_limits(monkeypatch):
    class Session:
        stdin = BytesIO()
        stdout = BytesIO(
            b'{"id":0,"result":{}}\n{"method":"heartbeat"}\n'
            b'{"id":1,"result":{"rateLimits":{"primary":{"usedPercent":18}}}}\n'
        )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def wait(self, **kwargs):
            pass

        def kill(self):
            raise AssertionError("unexpected timeout")

    sent = []
    session = Session()
    session.stdin.close = lambda: sent.extend(json.loads(raw) for raw in session.stdin.getvalue().splitlines())
    args = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: args.extend(cmd) or session)
    assert usage._codex_rpc(Path("codex.exe"))["rateLimits"]["primary"]["usedPercent"] == 18
    assert args == ["codex.exe", "app-server", "--listen", "stdio://"]
    assert [s["method"] for s in sent] == ["initialize", "initialized", "account/rateLimits/read"]


def test_codex_filters_stale_and_does_not_duplicate_legacy_bucket():
    bucket = {
        "primary": {"usedPercent": 27.5, "windowDurationMins": 300, "resetsAt": 2000},
        "secondary": {"usedPercent": 11, "windowDurationMins": 10080, "resetsAt": 1000},
    }
    data = {
        "accountId": "SENSITIVE", "rateLimitsByLimitId": {"codex": bucket}, "rateLimits": bucket,
    }
    rows = usage._codex_rates(data, 1000)
    assert rows == [{"harness": "codex", "label": "5 小时", "usedPercent": 27.5,
                     "resetsAt": 2000, "tokens": None, "cost": None, "detail": "ChatGPT"}]


def test_codex_recent_local_limit_and_fallback_tokens(tmp_path):
    session = tmp_path / "sessions/a.jsonl"
    session.parent.mkdir()
    session.write_text(json.dumps({
        "type": "event_msg", "timestamp": "2025-01-01T00:00:00Z", "payload": {
            "type": "token_count", "rate_limits": {"primary": {
                "used_percent": 20, "window_minutes": 10080, "resets_at": 1735780000,
            }},
        },
    }), encoding="utf-8")
    with closing(sqlite3.connect(tmp_path / "state_5.sqlite")) as db:
        db.execute("CREATE TABLE threads(rollout_path,tokens_used,model,archived,updated_at)")
        db.execute("INSERT INTO threads VALUES(?,?,?,?,?)", (str(session), 40, "example", 0, 0))
        db.commit()
    rows = usage._codex_local(tmp_path, 1735689601)
    assert rows[0]["label"] == "每周"
    assert rows[0]["usedPercent"] == 20
    assert rows[0]["detail"] == "本机记录"
    stale = usage._codex_local(tmp_path, 1735693201)
    assert stale[0]["tokens"] == 40 and stale[0]["usedPercent"] is None


def test_agy_usage_is_fraction_remaining_and_separate_groups():
    data = {"command": {"data": {"groups": [
        {"name": "Gemini Models", "description": "SENSITIVE", "buckets": [
            {"window": "5h", "remaining_fraction": 0.33, "reset_time": "2025-01-01T00:00:00Z"},
            {"window": "weekly", "remaining_fraction": 1},
            {"window": "5h", "remaining_fraction": 0.9, "reset_time": "2020-01-01T00:00:00Z"},
        ]},
        {"name": "Claude and GPT models", "buckets": [
            {"window": "weekly", "remaining_fraction": 0},
            {"window": "5h", "remaining_fraction": -0.2},
        ]},
    ]}}}
    rows = usage._agy_rates(data, 1700000000)
    assert [(r["detail"], r["label"], r["usedPercent"], r["resetsAt"]) for r in rows] == [
        ("Gemini", "5 小时", 67.0, 1735689600),
        ("Gemini", "每周", 0.0, None),
        ("Claude / GPT", "每周", 100.0, None),
    ]
    assert "SENSITIVE" not in json.dumps(rows)


def test_claude_snapshot_does_not_double_count_or_report_unknown_cost(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    file = tmp_path / ".claude/projects/a/test.jsonl"
    file.parent.mkdir(parents=True)
    snapshot = {
        "type": "cost-state", "modelUsage": {"api-alias": {
            "inputTokens": 20, "outputTokens": 8, "thinkingTokens": 3,
            "cacheReadInputTokens": 15, "cacheCreationInputTokens": 1,
            "cacheCreationEphemeral5mInputTokens": 1,
        }}, "totalCostUSD": 0.055, "hasUnknownModelCost": True,
    }
    file.write_text((json.dumps(snapshot) + "\n") * 2 + "{", encoding="utf-8")
    row, = usage._claude(tmp_path)
    assert row["tokens"] == 44 and row["cost"] is None
    snapshot["hasUnknownModelCost"] = False
    assert usage._claude_usage(snapshot)["cost"] == 0.055


def test_claude_latest_request_does_not_echo_content_or_secrets(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    file = tmp_path / ".claude/projects/a/test.jsonl"
    file.parent.mkdir(parents=True)
    record = {"type": "assistant", "message": {
        "model": "sk-SENSITIVE", "content": "SENSITIVE",
        "usage": {"input_tokens": 120, "output_tokens": 64},
    }}
    file.write_text((json.dumps(record) + "\n") * 3, encoding="utf-8")
    row, = usage._claude(tmp_path)
    assert row["label"] == "最近请求"
    assert row["tokens"] == 184 and row["cost"] is None
    assert "SENSITIVE" not in json.dumps(row)


def test_malformed_readings_are_not_fabricated():
    assert not usage._codex_rates({"rateLimits": {"primary": {"usedPercent": "76%"}}}, 0)
    assert not usage._agy_rates({"command": {"data": {"groups": [1, None, {
        "buckets": [None, {"remaining_fraction": float("nan")}, {"remaining_fraction": True}],
    }]}}}, 0)
    assert usage._claude_usage({"type": "cost-state", "modelUsage": {"a": []}}) is None
    assert usage._claude_usage({"type": "assistant", "message": {
        "usage": {"input_tokens": -1, "output_tokens": 15},
    }}) is None


def test_failed_provider_does_not_hide_others_or_trigger_repeated_probes(monkeypatch, tmp_path):
    monkeypatch.setattr(usage, "_expires", 0)
    monkeypatch.setattr(usage, "_cached", [])
    monkeypatch.setattr(usage.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(usage, "executable", lambda name: tmp_path / name)
    monkeypatch.setattr(usage, "_codex_rpc", lambda exe: {
        "rateLimits": {"primary": {"usedPercent": 10, "windowDurationMins": 300}},
    })
    calls = []

    def fail(cmd, **kwargs):
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(subprocess, "run", fail)
    rows = usage.discover()
    rows[0]["usedPercent"] = 0
    assert usage.discover()[0]["usedPercent"] == 10
    assert calls == [[str(tmp_path / "agy"), "usage", "--json"]]
