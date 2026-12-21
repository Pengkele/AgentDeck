"""Synthetic protocol fragments from an isolated local agy 1.6.1 fixture."""

import asyncio
import json

import pytest

from agentx import agy_retry, availability


def retry(n, problem):
    return (f"I1221 21:11:12.123456    1046 machine_generate.go:599] Run: attempt {n} "
            f"failed ({problem}), retrying in 6.438s\r\n").encode()


def event(n, step="error_message", **extra):
    data = {"step_type": step, "step_index": n, "state": "DONE", **extra}
    return json.dumps({"event": "step_update", "step_update": data}).encode() + b"\n"


QUOTA = "Error 429, Message: Limited, Status: RESOURCE_EXHAUSTED, Details: []"
OFFLINE = "Error 503, Message: Unavailable, Status: UNAVAILABLE, Details: []"
SOCKET = ('doRequest: error sending request: Post "https://api.invalid": dial tcp 127.0.0.1:443: '
          'connectex: No connection could be made because the target machine actively refused it.')


@pytest.mark.parametrize(("message", "expected"), [
    (QUOTA, "quota"), (OFFLINE, "connection"), (SOCKET, "connection")
])
async def test_requires_two_distinct_error_steps_and_correlated_provider_retries(message, expected):
    monitor = agy_retry.Monitor()
    for c in retry(1, message):
        monitor.feed(bytes([c]))
    monitor.feed(b'{"event":"init"}\n' + event(0, "user_input") + event(1), events=True)
    assert not monitor.trigger.done()
    monitor.feed(retry(2, message))
    monitor.feed(event(1), events=True)  # Duplicate update for the same step.
    assert not monitor.trigger.done()
    for c in event(2):
        monitor.feed(bytes([c]), events=True)
    assert monitor.trigger.result() == expected
    monitor.feed(retry(3, message))  # No second notification.


@pytest.mark.parametrize("problem", [
    "Error 429, Message: certificate error, Status: RESOURCE_EXHAUSTED, Details: []",
    "Error 403, Message: Permission denied, Status: PERMISSION_DENIED, Details: []",
    "Error 401, Message: Login failed, Status: UNAUTHENTICATED, Details: []",
    "Error 400, Message: request issue, Status: INVALID_ARGUMENT, Details: []",
    "doRequest: error sending request: Post \"https://api.invalid\": TLS handshake failed",
    "429 quota in user prompt", "tool failed with 503", "not a diagnostic", "secret" * 8000,
])
async def test_ambiguous_auth_tool_or_truncated_messages_do_not_switch(problem):
    monitor = agy_retry.Monitor()
    monitor.feed(event(1) + event(2), events=True)
    monitor.feed(retry(1, problem) + retry(2, problem))
    assert not monitor.trigger.done()
    assert monitor._tails == [b"", b""]


async def test_disjoint_tool_output_and_stale_retry_records_are_not_evidence():
    monitor = agy_retry.Monitor()
    monitor.feed(event(1) + event(2), events=True)
    monitor.feed(retry(1, QUOTA) + retry(2, QUOTA), events=True)
    monitor.feed(event(3, "tool_result", tool_info={"code": 429}), events=True)
    monitor.feed(retry(1, QUOTA) + retry(2, QUOTA))
    assert not monitor.trigger.done()
    monitor.feed(event(4), events=True)
    monitor.feed(event(5, "completed"), events=True)
    monitor.feed(event(6) + event(7), events=True)
    assert not monitor.trigger.done()
    monitor.feed(retry(1, QUOTA) + retry(2, OFFLINE))
    assert not monitor.trigger.done()


async def test_monitor_keeps_partial_lines_bounded_and_ignores_truncated_prefix():
    monitor = agy_retry.Monitor()
    monitor.feed(event(1) + event(2), events=True)
    monitor.feed(b"ignored" * 5000)
    assert monitor._tails[0] is None
    monitor.feed(retry(1, QUOTA))
    monitor.feed(retry(2, QUOTA))
    assert not monitor.trigger.done()
    monitor.feed(retry(3, QUOTA))
    assert monitor.trigger.result() == "quota"


async def test_task_scope_does_not_arm_a_different_project():
    async def worker(value):
        with availability.has_peer.set(value):
            await asyncio.sleep(0)
            return availability.has_peer.get()
    assert await asyncio.gather(worker(True), worker(False)) == [True, False]
    assert not availability.has_peer.get()


async def test_no_diagnostic_pipe_if_cli_does_not_offer_it(monkeypatch):
    monkeypatch.setattr(agy_retry, "_probe", lambda *_: "--other")
    args = ["agy", "--sandbox"]
    async with agy_retry.observe(args) as monitor:
        assert monitor is None
    assert args == ["agy", "--sandbox"]
