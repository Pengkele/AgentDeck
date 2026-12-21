"""Only provider outages may move a duty to another member."""

import asyncio
import json
import ssl

import pytest

from agentx import harness
from agentx.availability import Unavailable, network_failure, provider_kind


def events(*payloads):
    return b"\n".join(json.dumps(obj).encode() for obj in payloads)


def failed(tool, detail, **fields):
    if tool == "codex":
        return {"type": "turn.failed", "error": detail, **fields}
    if tool == "claude":
        return {"type": "result", "subtype": "success", "is_error": True, "error": detail, **fields}
    return {"event": "result", "result": {"status": "ERROR", "error": detail, **fields}}


def test_only_fixed_error_messages_are_public():
    exc = Unavailable("quota", tokens=9)
    assert isinstance(exc, RuntimeError)
    assert vars(exc) == {"tokens": 9, "kind": "quota"}
    assert exc.args == ("账号额度不足或调用频率受限",)
    assert Unavailable("connection").tokens is None
    for value in (True, -1, 1.5, "secret", 2**63):
        assert Unavailable("quota", tokens=value).tokens is None
    with pytest.raises(ValueError) as caught:
        Unavailable("secret")
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("tool,detail,usage,expected,kind", [
    ("codex", {"message": "exceeded retry limit, last status: 429 Too Many Requests. Try again later."},
     {"input_tokens": 20, "cached_input_tokens": 10, "output_tokens": 9}, 29, "quota"),
    ("codex", {"message": "unexpected status 503 Service Unavailable: busy, url: http://local/secret"},
     None, None, "connection"),
    ("codex", {"code": "insufficient_quota"}, {}, None, "quota"),
    ("codex", {"codex_error_info": "usageLimitExceeded"}, {"total_tokens": True}, None, "quota"),
    ("claude", {"type": "overloaded_error", "message": "secret"},
     {"input_tokens": 4, "cache_creation_input_tokens": 7, "cache_read_input_tokens": 5, "output_tokens": 2},
     18, "connection"),
    ("agy", {"error": {"status": "RESOURCE_EXHAUSTED", "code": 429}}, {"total_tokens": 3}, 3, "quota"),
    ("agy", "rpc error: code = Unavailable desc = service down", {"total_tokens": 0}, 0, "connection"),
    ("agy", {"status": "UNAVAILABLE"}, {"total_tokens": -5}, None, "connection"),
    ("agy", "网络连接中断", {"total_tokens": "secret"}, None, "connection"),
])
@pytest.mark.parametrize("code", [0, 1])
def test_structured_cli_failure_preserves_trusted_usage(tool, detail, usage, expected, kind, code):
    event = failed(tool, detail, usage=usage)
    with pytest.raises(Unavailable) as caught:
        harness._parse(tool, events(event), b"secret", code)
    assert (caught.value.kind, caught.value.tokens) == (kind, expected)
    assert "secret" not in repr(caught.value)


@pytest.mark.parametrize("status,kind", [
    (402, "quota"), (429, "quota"), (408, "connection"), (500, "connection"),
    (502, "connection"), (503, "connection"), (504, "connection"), (529, "connection"),
])
def test_claude_reports_api_errors_with_subtype_success(status, kind):
    # Observed with Claude Code 2.1.353 and a synthetic local 429 provider.
    event = dict(type="result", subtype="success", is_error=True, num_turns=1,
                 api_error_status=status, terminal_reason="api_error",
                 api_error_type="rate_limit_error" if status == 429 else "api_error",
                 result="API Error: Request rejected (secret)", usage={"input_tokens": 5})
    with pytest.raises(Unavailable) as caught:
        harness._parse("claude", events(event), b"", 1)
    assert (caught.value.kind, caught.value.tokens) == (kind, 5)


@pytest.mark.parametrize("message", [
    "HTTP 429", "429 Too Many Requests", "API Error: Request rejected (429) · Too many requests",
    'API Error: 429 {"type":"rate_limit_error"}',
    "insufficient_quota", "RATE_LIMIT_EXCEEDED", "Rate limit reached for model",
    "You exceeded your current quota, please check your plan and billing details.",
    "You've hit your usage limit. Try again later.", "You've hit your limit · resets tomorrow",
    "Your credit balance is too low to access the API", "Insufficient Balance",
    "Quota exceeded for metric", "rpc error: code = ResourceExhausted desc = unavailable",
    "账户余额不足", "额度已耗尽", "API 配额已用完", "请求过于频繁", "调用频率受限", "触发限流", "用量已达到上限",
])
def test_quota_diagnostics_on_nonzero_exit(message):
    with pytest.raises(Unavailable) as caught:
        harness._parse("claude", b"", message.encode(), 1)
    assert caught.value.kind == "quota"


@pytest.mark.parametrize("message", [
    "API Error: Connection error.", "ECONNREFUSED", "read ECONNRESET", "connect ETIMEDOUT",
    "Error: HTTP 503", "502 Bad Gateway", "Service temporarily unavailable",
    "Error sending request for url (https://local/secret)", "Network unreachable",
    "stream disconnected before completion: lost connection", "Connection reset by peer",
    "Request timed out.", "APITimeoutError", "DNS resolution failed",
    "服务暂时不可用", "网络中断", "连接超时", "网络连接失败", "上游服务过载", "请求超时",
])
def test_provider_connection_or_api_timeout_on_nonzero_exit(message):
    with pytest.raises(Unavailable) as caught:
        harness._parse("agy", b"", message.encode(), 1)
    assert caught.value.kind == "connection"


@pytest.mark.parametrize("message", [
    "401 Unauthorized: quota", "403 forbidden: 429 Too many requests", "API key invalid, quota",
    "certificate verify failed: connection reset", "Connection error: SSL certificate expired",
    "Request timed out: TLS handshake failed", "Permission denied: HTTP 503",
    "Sandbox failure: connection reset", "Rate limit exceeded: invalid API key",
    "您没有权限。余额不足", "接口错误：请求参数无效", "认证失败，额度不足",
    "Invalid model: rate_limit_error", "Error: Invalid argument: connection refused",
    "Tool failed: HTTP 429", "HTTP 400: too many requests", "Test run failed with 429 failures",
    "429 failed tests", "Request id: 429", "Tool output:\n429 Too Many Requests",
    "prompt: 429 Too Many Requests", "Bearer quota_exceeded", "D:/secret/429",
    "https://example.com/429", "API_KEY=ECONNRESET", "任务超时", "canceled",
    "timeout", "请求失败", "工具超时", "command timed out", "max turns reached",
])
def test_non_provider_diagnostics_never_request_handoff(message):
    with pytest.raises(RuntimeError) as caught:
        harness._parse("codex", b"", message.encode(), 1)
    assert not isinstance(caught.value, Unavailable)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("tool,event", [
    ("claude", failed("claude", None, result="Rate limit exceeded", usage={"input_tokens": 429})),
    ("claude", failed("claude", None, result="API Error: 429 Too Many Requests")),
    ("claude", failed("claude", None, api_error_status=401, api_error_type="rate_limit_error")),
    ("claude", failed("claude", None, api_error_status=429, permission_denials=["secret"])),
    ("claude", failed("claude", None, api_error_status=429, subtype="error_max_turns")),
    ("claude", failed("claude", None, api_error_status=503, terminal_reason="cancelled")),
    ("codex", failed("codex", {"message": "HTTP 429", "code": "authentication_error"})),
    ("codex", failed("codex", {"message": "connection refused", "code": "permission_denied"})),
    ("codex", failed("codex", {"request_id": 429, "details": "quota exceeded"})),
    ("codex", {"type": "item.completed", "item": {"type": "agent_message", "text": "Connection error"}}),
    ("codex", {"type": "item.completed", "item": {"type": "command_execution", "output": "HTTP 429"}}),
    ("agy", failed("agy", None, response="HTTP 429: secret")),
    ("agy", failed("agy", "HTTP 503", status="CANCELED")),
    ("agy", failed("agy", "HTTP 429", status="WAITING")),
    ("agy", {"event": "step_update", "step_update": {"state": "ERROR", "tool_info": {"code": 429}}}),
])
def test_never_use_untrusted_fields_or_override_nonretryable_failures(tool, event):
    with pytest.raises(RuntimeError) as caught:
        harness._parse(tool, events(event), b"", 1)
    assert not isinstance(caught.value, Unavailable)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("detail", [
    {"code": 429, "message": "Too many requests\nInvalid API key"},
    {"code": "rate_limit_error", "message": "HTTP 401"},
    {"code": "invalid_credentials", "message": "HTTP 503"},
    {"code": 503, "message": "User aborted request"},
    {"type": "rate_limit_error", "message": "error: HTTP 403 Forbidden"},
    {"message": "Unexpected failure\nConnection reset"},
])
def test_conflicting_error_metadata_is_not_reassigned(detail):
    assert provider_kind(detail, {}) is None


@pytest.mark.parametrize("message", ["HTTP 401", "HTTP 403", "invalid credentials", "Authorization denied"])
def test_local_connection_error_does_not_override_authentication(message):
    assert not network_failure(ConnectionError(message))
    with pytest.raises(RuntimeError) as caught:
        harness._parse("codex", events(failed("codex", "HTTP 429")), message.encode(), 1)
    assert not isinstance(caught.value, Unavailable)


@pytest.mark.parametrize("stream", [
    b"invalid result", b"[]", events({"type": "item.completed", "item": {"type": "command_execution"}}),
    events({"type": "error", "message": "connection reset"}, {"type": "item.started"}),
])
def test_unstructured_stderr_cannot_reclassify_a_tool_or_invalid_reply(stream):
    with pytest.raises(RuntimeError) as caught:
        harness._parse("codex", stream, b"HTTP 429", 1)
    assert not isinstance(caught.value, Unavailable)


def test_stderr_after_headers_and_sdk_terminal_errors():
    with pytest.raises(Unavailable) as caught:
        harness._parse("codex", events({"type": "thread.started"}), b"HTTP 429", 1)
    assert caught.value.kind == "quota"
    with pytest.raises(Unavailable) as caught:
        harness._parse("claude", events({"type": "error", "error": {"type": "overloaded_error"}}), b"", 1)
    assert caught.value.kind == "connection"
    with pytest.raises(Unavailable) as caught:
        harness._parse("claude", events(failed(
            "claude", None, terminal_reason="api_error", result="API Error: Connection error.",
        )), b"", 1)
    assert caught.value.kind == "connection"


def test_completed_replies_and_intermediate_reconnect_are_not_diagnostics():
    body = "API Error: 429 Too Many Requests"
    stream = events(
        {"type": "error", "message": "connection refused"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": body}},
        {"type": "turn.completed", "usage": {"input_tokens": 429}},
    )
    assert harness._parse("codex", stream, b"HTTP 503", 0) == {"text": body, "tokens": 429}
    with pytest.raises(RuntimeError) as caught:
        harness._parse("codex", stream, b"HTTP 503", 1)
    assert not isinstance(caught.value, Unavailable)
    for code in (-9, 130, 143, 3221225786):
        with pytest.raises(RuntimeError) as caught:
            harness._parse("codex", events(failed("codex", "HTTP 429")), b"HTTP 503", code)
        assert not isinstance(caught.value, Unavailable)


@pytest.mark.parametrize("error,expected", [
    (ConnectionResetError("secret"), Unavailable),
    (ConnectionError("offline"), Unavailable),
    (ConnectionError("certificate rejected"), RuntimeError),
    (BrokenPipeError("local stdin"), RuntimeError),
    (ssl.SSLCertVerificationError("secret"), RuntimeError),
    (PermissionError("secret"), RuntimeError),
    (TimeoutError("secret"), TimeoutError),
    (asyncio.CancelledError(), asyncio.CancelledError),
])
async def test_connection_errors_are_distinct_from_local_or_global_limits(monkeypatch, error, expected):
    monkeypatch.setattr(harness, "_command", lambda *_: ["fixture"])

    async def invoke(*_):
        raise error

    monkeypatch.setattr(harness, "_invoke", invoke)
    with pytest.raises(expected) as caught:
        await harness.run(role="executor", binding={"harness": "codex"}, cwd=".", prompt="test", timeout=5)
    assert type(caught.value) is expected
    assert "secret" not in str(caught.value)
