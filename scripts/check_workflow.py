"""Opt-in, Windows-only mixed-CLI integration test. Uses loopback model fixtures.

Run from the repository root with "python -m scripts.check_workflow". The real
local executables are required. Only a temporary workspace may be modified.
"""

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from aiohttp import ClientSession, Fingerprint, web

from agentx import discovery, harness, service
from scripts import check_harnesses as fixture


MODELS = {"codex": "gpt-5.3-codex", "claude": "claude-sonnet-4-6", "agy": "gemini-4-neon"}
ANSWERS = {
    "draft": dict(outline="Only write the approved temporary fixture.",
                  workers=["Create local-check.txt"], checks=["File contains LOCAL_ONLY"]),
    "review": dict(action="approve", text="Fixture scope verified."),
    "execute": dict(action="done", text="Fixture written."),
    "verify": dict(results=["PASS 1 local-check.txt verified by fixture"]),
    "interpret": dict(headline="示例任务", tradeoff="只修改测试文件", risk="仅验证本机示例"),
    "report": dict(text="Done."),
}


def member(name):
    return dict(harness=name, model=MODELS[name], effort="low")


async def exercise(host, base, qr, project_id, marker, stages):
    async with ClientSession(base_url=base) as client:
        async def request(method, path, body=None):
            pin = Fingerprint(bytes.fromhex(qr["fingerprint"]))
            async with client.request(method, "/v1/" + path, ssl=pin, json=body) as response:
                result = await response.json()
                if response.status != 200:
                    raise RuntimeError(response.status, result.get("error"))
                return result

        async def until(phase):
            async with asyncio.timeout(120):
                while True:
                    task = (await request("GET", "state"))["tasks"][0]
                    if task["phase"] == "failed":
                        raise RuntimeError(task["report"])
                    if task["phase"] == phase:
                        return task
                    await asyncio.sleep(.25)

        auth = await request("POST", "pair", dict(code=qr["code"], clientName="iPhone-fixture"))
        client.headers["Authorization"] = "Bearer " + auth["token"]
        team = dict(lead=member("codex"), supervisors=[member("claude")],
                    executors=[member("agy")], scout=member("codex"), minutes=3,
                    schedule=dict(unit="off", every=1))
        url = "projects/" + project_id
        await request("PUT", url + "/config", team)
        await request("POST", url + "/tasks", dict(goal="Write the fixture only after approval."))
        plan = await until("awaiting_plan")
        assert stages == ["draft", "review", "interpret"] and not marker.exists()
        await host.engine.stop()
        await host.engine.start()
        assert (await until("awaiting_plan"))["revision"] == plan["revision"]
        target = "tasks/" + plan["id"] + "/decision"
        await request("POST", target, dict(action="approve", revision=plan["revision"]))
        final = await until("awaiting_result")
        assert marker.read_text().strip() == "LOCAL_ONLY"
        await request("POST", target, dict(action="accept", revision=final["revision"]))
        await until("completed")
        assert stages == ["draft", "review", "interpret", "execute", "verify", "report", "interpret"]
        assert final["brief"]["stage"] == "result"
        assert {item["harness"] for item in host.engine.usage()} == MODELS.keys()
        print("Approved, verified and accepted. Local fixture only.")


async def run(home, work, binaries, server):
    stages = []

    async def dispatch(**kwargs):
        name = kwargs["binding"]["harness"]
        step = kwargs["prompt"].splitlines()[0].split()[-1]
        print(step, name, kwargs["role"])
        stages.append(step)
        if Path(kwargs["cwd"]) != work:
            raise RuntimeError("Unexpected workspace")
        # Each phase is serial. Set the loopback response for this specific call.
        server.saw_prompt = False
        server.probe_edits = step == "execute"
        if step in ("draft", "review"):
            assert not server.marker.exists()
        if step in ("verify", "report"):
            assert server.tool_reply and server.marker.read_text().strip() == "LOCAL_ONLY"
        with (patch.object(harness, "executable", return_value=binaries[name]),
              patch.object(fixture, "ANSWER", json.dumps(ANSWERS[step])),
              patch.object(fixture, "PROMPT_ID", step)):
            reply = await harness.run(**kwargs)
        assert server.saw_prompt and reply["tokens"] >= 20
        return reply

    window = []
    host = service.Service(home / "state", window.append, dispatch)
    host.tools = {
        name: dict(id=name, name=name, version="1", auth="", efforts=["low"], canRun=True,
                   reason="", models=[dict(id=model, efforts=["low"])])
        for name, model in MODELS.items()
    }
    pid = discovery.project_id(work)
    host.projects = {pid: dict(id=pid, path=str(work), name="fixture", harnesses=list(MODELS), updatedAt=1)}
    await host.engine.start()
    runner = web.AppRunner(host.application(), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0, ssl_context=host.identity.tls).start()
        url = "https://127.0.0.1:" + str(runner.addresses[0][1])
        host.identity.display([url])
        await exercise(host, url, json.loads(window[-1]), pid, server.marker, stages)
    finally:
        await runner.cleanup()
        await host.engine.stop()


def main():
    if not __debug__:
        raise RuntimeError("Checks must run with assertions enabled")
    binaries = {name: harness.executable(name) for name in MODELS}
    if not all(binaries.values()):
        raise RuntimeError("Install the three supported CLIs before running this check")
    # Use a Git worktree so that Codex can enforce its normal trust checks.
    with (TemporaryDirectory(prefix="agentx-flow-", dir=fixture.ROOT) as folder,
          fixture.ThreadingHTTPServer(("127.0.0.1", 0), fixture.Fixture) as server):
        home = Path(folder)
        workspace, env = fixture.profile(home, "http://127.0.0.1:" + str(server.server_port))
        server.marker = workspace / "local-check.txt"
        server.called = server.tool_reply = False
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            with patch.dict(os.environ, env, clear=True):
                asyncio.run(run(home, workspace, binaries, server))
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
