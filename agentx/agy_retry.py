"""Observe agy's own provider retries, without persisting its diagnostic stream."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import secrets

from .availability import blocked, provider_kind
from .harness_discovery import _probe


# The step stream alone cannot distinguish exhausted credits from a permission
# failure. Require matching retry messages from the CLI itself as well.
_RETRY = re.compile(
    r"^I\d{4} \d{2}:\d{2}:\d{2}\.\d+ +\d+ machine_generate\.go:\d+\] "
    r"Run: attempt ([1-9]\d{0,3}) failed \((.+)\), retrying in [\d.]+(?:ms|s|m[\d.]*s)$"
)
_HTTP = re.compile(r"Error (\d{3}), Message: .*?, Status: ([A-Z_]+), Details: .*")
_CONNECT = re.compile(
    r'^doRequest: error sending request: Post "https?://[^"]+": '
    r'(?:dial tcp .*?(?:refused|timeout|unreachable|no such host)|'
    r'.*?(?:connection reset by peer|i/o timeout|connection timed out))', re.I
)
_MAX_LINE = 16384


def _read_retry(line):
    match = _RETRY.fullmatch(line)
    if not match:
        return None
    attempt, error = int(match[1]), match[2]
    if blocked(error):
        return attempt, None
    if http := _HTTP.fullmatch(error):
        return attempt, provider_kind({"code": int(http[1]), "status": http[2]}, {})
    if _CONNECT.match(error):
        return attempt, "connection"
    return attempt, None


class Monitor:
    def __init__(self):
        self.pid = None
        self.transport = None
        self.trigger = asyncio.get_running_loop().create_future()
        self._tails = [b"", b""]
        self._last_error = None
        self._confirmations = 0
        self._attempt = 0
        self._kind = None
        self._repeats = 0

    def feed(self, chunk, *, events=False):
        if self.trigger.done():
            return
        parts = chunk.split(b"\n")
        tail = self._tails[events]
        for part in parts[:-1]:
            if tail is not None and len(tail) + len(part) <= _MAX_LINE:
                line = (tail + part).rstrip(b"\r")
                if events:
                    self._event(line)
                else:
                    self._diagnostic(line)
            elif events:
                self._reset()
            tail = b""
        end = parts[-1]
        self._tails[events] = (tail + end if tail is not None and len(tail) + len(end) <= _MAX_LINE
                               else None)
        if self._confirmations >= 2 and self._repeats >= 2 and self._kind:
            self.trigger.set_result(self._kind)

    def _reset(self):
        self._last_error, self._confirmations = None, 0
        self._attempt, self._kind, self._repeats = 0, None, 0

    def _event(self, line):
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            self._reset()
            return
        step = event.get("step_update") if isinstance(event, dict) and event.get("event") == "step_update" else None
        if not isinstance(step, dict):
            if isinstance(event, dict) and event.get("event") == "init":
                return
            self._reset()
            return
        if step.get("step_type") == "user_input":
            return
        index = step.get("step_index")
        if (step.get("step_type") != "error_message" or step.get("state") != "DONE" or
                type(index) is not int or index < 0 or step.get("tool_info")):
            self._reset()
            return
        if self._last_error != index:
            self._last_error = index
            self._confirmations += 1

    def _diagnostic(self, line):
        if b"machine_generate.go:" not in line:
            return
        retry = _read_retry(line.decode("utf8", "replace"))
        if retry:
            n, kind = retry
            self._repeats = self._repeats + 1 if n == self._attempt + 1 and self._kind == kind else 1
            self._attempt, self._kind = n, kind


class _Diagnostics(asyncio.Protocol):
    def __init__(self, monitor):
        self.monitor = monitor
        self.verified = False

    def connection_made(self, transport):
        from .harness_windows import client_pid
        pipe = transport.get_extra_info("pipe")
        if (not pipe or not self.monitor.pid or self.monitor.transport is not None
                or client_pid(pipe.fileno()) != self.monitor.pid):
            transport.close()
            return
        self.verified = True
        self.monitor.transport = transport

    def data_received(self, data):
        if self.verified:
            self.monitor.feed(data)


@asynccontextmanager
async def observe(argv):
    """Optional, per-process, inbound-only diagnostics. Never change global settings."""
    loop = asyncio.get_running_loop()
    start = getattr(loop, "start_serving_pipe", None)
    if (os.name != "nt" or start is None or
            "--log-file" not in await asyncio.to_thread(_probe, Path(argv[0]), "--help")):
        yield None
        return
    monitor = Monitor()
    address = r"\\.\pipe\AgentX-" + secrets.token_hex(24)
    try:
        servers = await start(lambda: _Diagnostics(monitor), address)
    except (OSError, NotImplementedError):
        yield None
        return
    try:
        argv.extend(["--log-file", address])
        yield monitor
    finally:
        for server in servers:
            server.close()
        if monitor.transport:
            monitor.transport.close()
        monitor.trigger.cancel()
        monitor._tails.clear()
