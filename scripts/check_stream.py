"""Opt-in test of the public Piping transport with a temporary PC and phone.

Run python -m scripts.check_stream --live to send encrypted synthetic traffic
to https://ppng.io. No real pairing, project, model or Sites credential is used.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import asynccontextmanager
import hashlib
import hmac
import json
from pathlib import Path
import re
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4


_PIPE = re.compile(r"https://ppng\.io/[a-f0-9]{64}")


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class _Phone:
    """Independent wire client. It has no PC address or direct transport."""

    def __init__(self, client, device, token, proxy):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from agentx import relay

        self.client, self.device, self.token, self.proxy = client, device, token, proxy
        self.digest = HKDF(hashes.SHA256(), 32, device.lower().encode("ascii"),
                           b"AgentX/relay/v2/stream/v1").derive(hashlib.sha256(token.encode()).digest())
        self.codec = relay._Codec(device, self.digest)
        self.sent = []

    def _url(self, route):
        message = ("AgentX/stream/v1/" + route).encode("ascii")
        return "https://ppng.io/" + hmac.new(self.digest, message, "sha256").hexdigest()

    async def _post(self, data, timestamp):
        from agentx import relay
        url = self._url(f"inbox/{timestamp // 600}")
        async with self.client.post(
            url, data=data, headers={"Content-Type": "application/octet-stream"},
            proxy=self.proxy, allow_redirects=False, timeout=12,
        ) as response:
            assert response.status == 200
            assert response.headers.get("Content-Encoding", "identity").lower() == "identity"
            # Consume the completion acknowledgement before opening the reply pipe.
            ack = await relay._read(response, 16 * 1024)
            assert ack.decode("utf-8")

    async def call(self, method, path, body=None, *, replay=False):
        from agentx import relay
        started = time.monotonic()
        ident = str(uuid4())
        timestamp = int(time.time())
        payload = dict(method=method, path="/v1/" + path, token=self.token, expires=timestamp + 45,
                       body=base64.b64encode(_json(body) if body is not None else b"").decode("ascii"))
        wire = _json(dict(id=ident, box=self.codec.seal("request", ident, _json(payload))))
        self.sent.append((method, payload["path"]))
        print(method, path.split("/")[-1], end=" ", flush=True)
        await self._post(wire, timestamp)
        async with self.client.get(
            self._url("reply/" + ident), headers={"Accept": "application/octet-stream"},
            proxy=self.proxy, allow_redirects=False,
        ) as response:
            assert response.status == 200 and response.content_type == "application/octet-stream"
            assert response.headers.get("Content-Encoding", "identity").lower() == "identity"
            envelope = json.loads(await relay._read(response, 12 * 1024**2 + 128))
        assert envelope.keys() == {"box"}
        answer = json.loads(self.codec.open("response", ident, envelope["box"]))
        assert answer["status"] == 200
        result = json.loads(base64.b64decode(answer["body"], validate=True))
        if path == "state":
            assert result["deviceId"] == self.device
        elif method != "GET":
            assert result == {"ok": True}
        if replay:
            # A consumed ID must be dropped before dispatch, with no second reply.
            await self._post(wire, timestamp)
        print(round(time.monotonic() - started, 2), "s", flush=True)
        return result


async def _check(root: Path, direct: bool):
    import aiohttp
    from aiohttp import web
    from agentx import discovery, network, relay, remote, service
    from agentx.availability import Unavailable

    memory, events, received, forbidden = {}, [], [], []
    vault = SimpleNamespace(read=memory.get, write=memory.__setitem__, delete=lambda key: memory.pop(key, None))
    project = root / "sample"
    project.mkdir()
    pid = discovery.project_id(project)
    attempts, steps = [], []
    resume, finished = asyncio.Event(), asyncio.Event()

    async def simulated_cli(*, prompt, role, binding, **_):
        step = prompt.splitlines()[0].split()[-1]
        steps.append((step, role))
        if step == "execute":
            data = json.loads(prompt.splitlines()[-1])
            duty = data["number"]
            actor = data.get("handoff", {}).get("acting", duty)
            attempts.append((duty, actor, binding["harness"]))
            if actor == 1:
                raise Unavailable("quota", tokens=7)
            await asyncio.wait_for(resume.wait(), timeout=180)
        if step == "report":
            finished.set()
        replies = {
            "draft": dict(outline="sample", workers=["first", "second"], checks=["verification"]),
            "review": dict(action="approve", text="ok"),
            "execute": dict(action="done", text="ok"),
            "verify": dict(results=["PASS 1 sample"]),
            "interpret": dict(headline="示例任务", tradeoff="只修改测试文件", risk="仅验证本机示例"),
            "report": dict(text="finished"),
        }
        return dict(text=json.dumps(replies[step]), tokens=52)

    @web.middleware
    async def record(request, handler):
        received.append((request.method, request.path))
        return await handler(request)

    request = aiohttp.ClientSession._request
    phone_client = None

    @asynccontextmanager
    async def computer():
        svc = service.Service(root / "data", events.append, simulated_cli)
        svc.identity.name = "Sample PC"
        svc.tools = {tool: dict(id=tool, name=tool, canRun=True, efforts=[], models=[], version="",
                                reason="", auth="") for tool in ("codex", "claude")}
        svc.projects = {pid: dict(id=pid, path=str(project), name="sample", harnesses=list(svc.tools), updatedAt=1)}
        app = svc.application()
        app.middlewares.insert(0, record)
        server = web.AppRunner(app, access_log=None)
        await server.setup()
        try:
            await web.TCPSite(server, "127.0.0.1", 0, ssl_context=svc.identity.tls).start()
            port = server.addresses[0][1]
            loopback = f"https://127.0.0.1:{port}/v1/"

            async def guarded(client, method, url, **kwargs):
                # Deny all Sites traffic (including chatgpt.site), other PCs and
                # redirects even if a worker catches the resulting exception.
                local = client is not phone_client and str(url).startswith(loopback)
                proxy = kwargs.get("proxy")
                if (kwargs.get("allow_redirects") is not False or not (local or _PIPE.fullmatch(str(url)))
                        or proxy and urlsplit(str(proxy)).username is not None):
                    forbidden.append(method)
                    raise RuntimeError("Unexpected transport")
                return await request(client, method, url, **kwargs)

            with patch.object(network, "PORT", port), patch.object(aiohttp.ClientSession, "_request", guarded):
                try:
                    await svc.engine.start()
                    svc.remote.restore()
                    yield svc, loopback
                finally:
                    await server.cleanup()
        finally:
            await svc.engine.stop()

    async def check_mobile(_client, _context, params):
        assert _PIPE.fullmatch(str(params.url)) and params.method in {"POST", "GET"}
        assert params.headers["Accept-Encoding"] == "identity"
        assert not any(h in params.headers for h in ("Cookie", "Authorization", "OAI-Sites-Authorization"))

    trace = aiohttp.TraceConfig()
    trace.on_request_start.append(check_mobile)
    with patch.object(remote, "vault", vault):
        assert not remote.provisioned_access()
        # Simulate an old pairing. Reopen its stored identity before granting
        # consent and again afterwards, each time on a fresh ephemeral port.
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(), trust_env=False,
                                         timeout=aiohttp.ClientTimeout(total=8)) as local:
            async with computer() as (svc, url):
                svc.identity.display([])
                qr = json.loads(events[-1])
                pin = aiohttp.Fingerprint(bytes.fromhex(qr["fingerprint"]))
                async with local.post(url + "pair", json={"code": qr["code"]}, ssl=pin,
                                      allow_redirects=False) as response:
                    assert response.status == 200
                    pair = await response.json()
                assert pair["deviceId"] == qr["deviceId"]
            async with computer() as (svc, url):
                assert svc.identity.paired and svc.remote.stream is None and svc.remote.worker is None
                async with local.put(url + "stream", json={"enabled": True}, ssl=pin, allow_redirects=False,
                                     headers={"Authorization": "Bearer " + pair["token"]}) as response:
                    assert response.status == 200 and await response.json() == {"enabled": True}
                assert svc.remote.stream is not None
        assert received == [("POST", "/v1/pair"), ("PUT", "/v1/stream")]
        received.clear()
        print("Paired and opted in over pinned loopback. Restarting.", flush=True)
        async with computer() as (svc, _):
            assert svc.remote.stream is not None and svc.remote.worker is None
            proxy = None if direct else await asyncio.to_thread(relay._proxy, "ppng.io")
            async with aiohttp.ClientSession(
                cookie_jar=aiohttp.DummyCookieJar(), trust_env=False, auto_decompress=False,
                headers={"Accept-Encoding": "identity", "Cache-Control": "no-store"}, trace_configs=[trace],
                timeout=aiohttp.ClientTimeout(total=16),
            ) as phone_client:
                phone = _Phone(phone_client, pair["deviceId"], pair["token"], proxy)
                call = phone.call
                state = await call("GET", "state")
                assert not state["tasks"] and state["remote"]["streamEnabled"] and not state["remote"]["provisioned"]
                assert not state["remote"]["enabled"]
                member = dict(harness="codex", model="", effort="")
                config = dict(lead=member, coLeads=[member], supervisors=[member], scout=member,
                              additionalScouts=[member], acceptors=[member], minutes=15,
                              executors=[member, dict(member, harness="claude")], schedule=dict(unit="off", every=1))
                await call("PUT", f"projects/{pid}/config", config)
                await call("POST", f"projects/{pid}/tasks", {"goal": "临时测试"}, replay=True)
                state = await call("GET", "state")
                assert state["projects"][0]["config"] == config
                task, = state["tasks"]
                assert task["phase"] == "awaiting_plan" and task["goal"] == "临时测试" and not attempts
                base = f"tasks/{task['id']}/"
                team = await call("GET", base + "team")
                names = {(m["role"], m["number"]): m["nickname"] for m in team["members"]}
                assert len(set(names.values())) == len(names) == 9
                await call("POST", base + "decision", dict(action="approve", revision=task["revision"]))
                active = (await call("GET", "state"))["tasks"][0]["activity"]
                live = await call("GET", base + "team")
                worker, = [m for m in live["members"] if m["state"] == "working"]
                assert active["assignedNumber"] == 1 and active["number"] == worker["number"] == 2
                assert active["nickname"] == worker["nickname"] == names["executor", 2]
                assert "first" in worker["detail"] and names["executor", 1] in worker["detail"]
                resume.set()
                await asyncio.wait_for(finished.wait(), timeout=10)
                state = await call("GET", "state")
                task, = state["tasks"]
                assert task["phase"] == "awaiting_result" and "同岗位接替" in task["report"]
                assert attempts == [(1, 1, "codex"), (1, 2, "claude"), (2, 2, "claude")]
                assert len(steps) == 11 and ("verify", "supervisor") in steps and ("verify", "acceptor") in steps
                usage = {row["harness"]: row["tokens"] for row in state["usage"]}
                assert usage == {"codex": 8 * 52 + 7, "claude": 2 * 52} and task["tokens"] == sum(usage.values())
                assert all(t["nickname"] == names[t["role"], t["number"]] for t in task["tokenBreakdown"])
                await call("POST", base + "decision", dict(action="accept", revision=task["revision"]))
                final = await call("GET", base + "team")
                assert final["phase"] == "completed"
                members = {(m["role"], m["number"]): m for m in final["members"]}
                assert names == {key: m["nickname"] for key, m in members.items()}
                assert sum(m.get("tokens", 0) for m in members.values()) == task["tokens"]
                assert members["acceptor", 1]["passedChecks"] == 1
                assert members["executor", 1]["tokens"] == 7 and members["executor", 2]["tokens"] == 104
                await call("DELETE", "pair")
                assert not svc.identity.paired and svc.remote.stream is None and not memory
        assert not forbidden and received == phone.sent
        print("Passed.", len(received), "operations via ppng.io only; replay ignored.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", action="store_true", help="Allow a live HTTPS test via ppng.io")
    parser.add_argument("--mobile-direct", action="store_true", help="Omit explicit proxies on the phone side only")
    options = parser.parse_args()
    if not options.live:
        print("Offline. No connections opened.")
        parser.print_help()
        return
    if not __debug__:
        raise SystemExit("Validation requires Python assertions")
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(_check(Path(folder), options.mobile_direct))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Never print a path, proxy URI, envelope, credential or raw exception.
        raise SystemExit("Stream check failed: " + type(error).__name__) from None
