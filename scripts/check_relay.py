"""Opt-in HTTPS smoke test for a provisioned Windows account.

Run with python -m scripts.check_relay. The simulated mobile client can only
contact the private relay. No existing pairing, project, CLI or task is used.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import aiohttp
from aiohttp import web
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from agentx import discovery, network, relay, remote, service
from agentx.availability import Unavailable


def recover(code, token, fingerprint):
    marker, version, device, encoded = code.split(":")
    assert marker == "agentx-roam" and version == "1"
    box = base64.urlsafe_b64decode(encoded + "=")
    digest = hashlib.sha256(token.encode("ascii")).digest()
    key = HKDF(hashes.SHA256(), 32, device.encode(), b"AgentX/relay/v2/setup").derive(digest)
    aad = (code[:-len(encoded)] + fingerprint).encode()
    payload = AESGCM(key).decrypt(box[:12], box[12:], aad)
    assert len(payload) == 52 and payload[0] == 2 and int.from_bytes(payload[1:9], "big") > time.time()
    seed = HKDF(hashes.SHA256(), 32, payload[9:], b"AgentX/relay/v2/roaming").derive(digest)
    return payload[9:].decode("ascii"), relay._Codec(device, seed)


async def run_check(root: Path, *, direct=False, handoff=False):
    events, resume, requests = [], asyncio.Event(), []
    attempts = []

    async def simulated_cli(*, prompt, **_):
        step = prompt.splitlines()[0].split()[-1]
        if step == "execute":
            data = json.loads(prompt.splitlines()[-1])
            duty = data["number"]
            attempts.append((duty, data.get("handoff", {}).get("acting", duty)))
            if handoff and len(attempts) == 1:
                raise Unavailable("quota")
        if step == "execute" and not resume.is_set():
            await asyncio.wait_for(resume.wait(), timeout=100)
        replies = {
            "draft": dict(outline="sample", workers=["first", "second"], checks=["verification"]),
            "review": dict(action="approve", text="ok"),
            "execute": dict(action="done", text="ok"),
            "verify": dict(results=["PASS 1 sample"]),
            "interpret": dict(headline="示例任务", tradeoff="只修改测试文件", risk="仅验证本机示例"),
            "report": dict(text="finished")
        }
        return dict(text=json.dumps(replies[step]), tokens=52)

    path = root / "sample"
    path.mkdir()
    pid = discovery.project_id(path)
    svc = service.Service(root / "data", events.append, simulated_cli)
    svc.tools = {"codex": dict(id="codex", name="Codex", canRun=True, efforts=[], models=[],
                               version="", reason="", auth="")}
    svc.projects = {pid: dict(id=pid, path=str(path), name="sample", harnesses=["codex"], updatedAt=1)}
    owner = svc.identity
    server = web.AppRunner(svc.application(), access_log=None)
    await server.setup()
    await web.TCPSite(server, "127.0.0.1", 0, ssl_context=owner.tls).start()
    # Simulate the pre-upgrade pairing before the phone has a network session.
    owner.display([])
    token = owner.pair(json.loads(events[-1])["code"])
    await svc.engine.start()

    def restart():
        svc.remote._detach()
        with patch.object(network, "PORT", server.addresses[0][1]):
            svc.remote.restore()
        assert svc.remote.state()["transportVersion"] == 2

    async def wan_only(_client, _context, params):
        url = params.url
        if url.host != relay._SITE_HOST or url.scheme != "https" or url.port != 443:
            raise RuntimeError("Mobile request left the selected relay")
        requests.append(url.path)

    trace = aiohttp.TraceConfig()
    trace.on_request_start.append(wan_only)
    try:
        restart()
        access, codec = recover(svc.remote.recovery(), token, owner.fingerprint)
        async with aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(), trust_env=False, trace_configs=[trace],
            timeout=aiohttp.ClientTimeout(total=20)
        ) as client:

            async def mobile(path, data):
                if not direct:
                    return await relay._post(client, access, path, data)
                # No explicit proxy, cookies, redirection or environment proxy.
                # The OS and the network can still provide a VPN or transparent routing.
                assert path in {"send", "result"}
                async with client.post(
                    f"https://{relay._SITE_HOST}/v1/{path}", json=data, proxy=None,
                    headers={"OAI-Sites-Authorization": "Bearer " + access}, allow_redirects=False,
                ) as response:
                    assert response.status == 200
                    return await response.json()

            async def call(method, endpoint, body=None):
                start = time.monotonic()
                ident = str(uuid4())
                payload = dict(token=token, method=method, path="/v1/" + endpoint,
                               body=base64.b64encode(json.dumps(body).encode() if body else b"").decode(),
                               expires=int(time.time()) + 45)
                box = codec.seal("request", ident, json.dumps(payload).encode())
                key = {"route": codec.route, "id": ident}
                ack = await mobile("send", {**key, "box": box})
                assert ack == {"ok": True}
                async with asyncio.timeout(35):
                    while True:
                        await asyncio.sleep(0.85)
                        result = await mobile("result", key)
                        if result:
                            reply = json.loads(codec.open("response", ident, result["box"]))
                            assert reply["status"] == 200
                            print(method, endpoint.split("/")[-1], round(time.monotonic() - start, 2), "s", flush=True)
                            return json.loads(base64.b64decode(reply["body"]))

            state = await call("GET", "state")
            assert state["deviceId"] == owner.device_id and state["remote"]["status"] == "online"
            restart()
            member = dict(harness="codex", model="", effort="")
            config = dict(lead=member, coLeads=[member], supervisors=[member], scout=member,
                          additionalScouts=[member], executors=[member, member], acceptors=[member],
                          minutes=15, schedule=dict(unit="off", every=1))
            await call("PUT", f"projects/{pid}/config", config)
            await call("POST", f"projects/{pid}/tasks", {"goal": "sample"})
            task = (await call("GET", "state"))["tasks"][0]
            assert task["phase"] == "awaiting_plan"
            base = f"tasks/{task['id']}/"
            team = await call("GET", base + "team")
            names = {(m["role"], m["number"]): m["nickname"] for m in team["members"]}
            assert len(set(names.values())) == len(names) == 9
            await call("POST", base + "decision", dict(action="approve", revision=task["revision"]))
            active = (await call("GET", "state"))["tasks"][0]["activity"]
            live = await call("GET", base + "team")
            worker, = [m for m in live["members"] if m["state"] == "working"]
            actor = 2 if handoff else 1
            assert worker["role"] == "executor" and worker["number"] == actor and "first" in worker["detail"]
            assert active["nickname"] == worker["nickname"] == names["executor", actor]
            if handoff:
                assert active["assignedNumber"] == 1 and names["executor", 1] in worker["detail"]
            resume.set()
            await asyncio.sleep(0.5)
            task = (await call("GET", "state"))["tasks"][0]
            assert task["phase"] == "awaiting_result" and task["tokens"] == 52 * 10
            if handoff:
                assert attempts == [(1, 1), (1, 2), (2, 2)] and "同岗位接替" in task["report"]
            assert all(t["nickname"] == names[t["role"], t["number"]] for t in task["tokenBreakdown"])
            await call("POST", base + "decision", dict(action="accept", revision=task["revision"]))
            final = await call("GET", base + "team")
            assert final["phase"] == "completed"
            assert names == {(m["role"], m["number"]): m["nickname"] for m in final["members"]}
            assert sum(m.get("tokens", 0) for m in final["members"]) == task["tokens"]
            assert next(m for m in final["members"] if m["role"] == "acceptor")["passedChecks"] == 1
            await call("DELETE", "pair")
            assert not owner.paired
            print("Passed. Mobile HTTPS requests via the private relay only:", len(requests))
    finally:
        resume.set()
        await server.cleanup()
        await svc.engine.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mobile-direct", action="store_true", help="Omit application proxies on the phone side only")
    parser.add_argument("--handoff", action="store_true", help="Simulate a provider quota failure after approval")
    options = parser.parse_args()
    if not __debug__:
        raise SystemExit("Validation requires Python assertions")
    access = remote.provisioned_access()
    if not access:
        raise SystemExit("No private site provisioned for this Windows account")
    # The test cannot read, clear or save any actual pairing or opt-out record.
    memory = {remote.SITE_CREDENTIAL: access.encode()}
    vault = SimpleNamespace(read=memory.get, write=memory.__setitem__, delete=lambda k: memory.pop(k, None))
    with patch.object(remote, "vault", vault), tempfile.TemporaryDirectory() as folder:
        asyncio.run(run_check(Path(folder), direct=options.mobile_direct, handoff=options.handoff))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Do not echo credential-bearing proxy URIs or envelope data.
        raise SystemExit("Relay check failed: " + type(error).__name__) from None
