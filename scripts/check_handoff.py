"""Run python -m scripts.check_handoff on Windows with all three CLIs installed.

Exercise real Claude Code and optional agy failures and automatic takeover through the
phone API. Model endpoints, account data, TLS identity and workspace are local
throwaways. Never connect to an installed AgentX service or a model provider.
"""

import argparse
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import ClientSession, Fingerprint, web

from agentx import discovery, harness, remote, service
from agentx.availability import Unavailable
from scripts import check_harnesses as fixture
from scripts.check_workflow import ANSWERS, MODELS, member


GOAL = "LocalHandoffProbe: complete both fixture assignments after approval."
FILES = ("original.txt", "scheduled.txt")
ASSIGNMENTS = [f"Create {name} containing LOCAL_ONLY" for name in FILES]
RESPONSES = {
    **ANSWERS,
    "draft": dict(outline="Write only the two fixture files.",
                  workers=ASSIGNMENTS, checks=[f"{name} contains LOCAL_ONLY" for name in FILES]),
    "verify": dict(results=[f"PASS {i} {name} contains LOCAL_ONLY" for i, name in enumerate(FILES, 1)]),
    "report": dict(text="Both fixture files verified."),
}


class FailureFixture(fixture.Fixture):
    """HTTP rejections from disposable local Messages and Gemini endpoints."""

    def do_POST(self):
        path = self.path.partition("?")[0]
        gemini = self.server.inject_agy and path.lower().endswith("generatecontent")
        if not gemini and not path.endswith("/messages"):
            return super().do_POST()
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.saw_prompt |= fixture.PROMPT_ID.encode() in data
        if gemini:
            self.server.retries += 1
            status = "RESOURCE_EXHAUSTED" if self.server.status == 429 else "UNAVAILABLE"
            problem = dict(code=self.server.status, status=status, message="Local test " + status)
        else:
            self.server.rejections += 1
            problem = ({"type": "rate_limit_error", "message": "Rate limit exceeded for local fixture."}
                       if self.server.status == 429 else
                       {"type": "overloaded_error", "message": "Service unavailable for local fixture."})
        response = json.dumps({
            "type": "error", "request_id": "req_local",
            "error": problem,
        }).encode()
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.send_header("X-Should-Retry", "false")
        self.send_header("Retry-After", "0")
        self.end_headers()
        self.wfile.write(response)


async def exercise(home, work, binaries, server):
    files = [work / name for name in FILES]
    calls, failures = [], []
    tokens = Counter()

    async def dispatch(**kwargs):
        name = kwargs["binding"]["harness"]
        role = kwargs["role"]
        assert Path(kwargs["cwd"]) == work
        lines = kwargs["prompt"].splitlines()
        step = lines[0].split()[-1]
        payload = json.loads(lines[-1])
        number = payload["number"]
        acting = payload.get("handoff", {}).get("acting", number)
        calls.append((step, role, number, acting, name))
        server.inject_agy = server.agy_lead and name == "agy" and step == "draft"
        print(f"{step} {role} {number} -> {acting} ({name})", flush=True)
        server.saw_prompt = server.called = server.tool_reply = False
        server.probe_edits = step == "execute"
        if step == "execute":
            assert payload["approved"]["workers"] == ASSIGNMENTS
            assert payload["direction"] == ASSIGNMENTS[number - 1]
            assert payload["instructions"] == ASSIGNMENTS[number - 1]
            if acting != number:
                assert payload["handoff"] == {"assigned": 1, "acting": 2, "cause": server.cause}
            server.marker = files[number - 1]
            assert not server.marker.exists()
            if number == 2:
                assert files[0].read_text().strip() == "LOCAL_ONLY"
        if step in ("verify", "report"):
            assert all(path.read_text().strip() == "LOCAL_ONLY" for path in files)
            assert [(item["worker"], item.get("acting")) for item in payload["work"]] == [(1, 2), (2, None)]
        with (patch.object(harness, "executable", return_value=binaries[name]),
              patch.object(fixture, "ANSWER", json.dumps(RESPONSES[step])),
              patch.object(fixture, "PROMPT_ID", "LocalHandoffProbe")):
            try:
                result = await harness.run(**kwargs)
            except Unavailable as exc:
                if name == "agy":
                    assert calls[-1] == ("draft", "lead", 1, 1, "agy") and server.retries == 2
                else:
                    assert calls[-1] == ("execute", "executor", 1, 1, "claude") and server.rejections == 1
                assert server.saw_prompt and exc.kind == server.cause
                assert not any(path.exists() for path in files)
                failures.append(exc.kind)
                tokens[name] += exc.tokens or 0
                raise
        assert server.saw_prompt and result["tokens"] >= 20
        if step == "execute":
            assert server.tool_reply and server.marker.read_text().strip() == "LOCAL_ONLY"
        tokens[name] += result["tokens"]
        return result

    window = []
    host = service.Service(home / "state", window.append, dispatch)
    host.tools = {
        name: dict(id=name, name=name, version="fixture", auth="", efforts=["low"], canRun=True,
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
        code = json.loads(window[-1])
        pin = Fingerprint(bytes.fromhex(code["fingerprint"]))
        async with ClientSession(base_url=url, trust_env=False) as phone:
            async def request(method, path, body=None, expected=200):
                async with phone.request(method, "/v1/" + path, json=body, ssl=pin,
                                         allow_redirects=False) as response:
                    assert response.status == expected, (path, response.status)
                    return await response.json()

            async def until(phase):
                async with asyncio.timeout(150):
                    while True:
                        task, = (await request("GET", "state"))["tasks"]
                        if task["phase"] == "failed":
                            raise RuntimeError(task["report"])
                        if task["phase"] == phase:
                            return task
                        await asyncio.sleep(.1)

            auth = await request("POST", "pair", dict(code=code["code"], clientName="iPhone-fixture"))
            phone.headers["Authorization"] = "Bearer " + auth["token"]
            workers = [dict(member(name), instructions=task)
                       for name, task in zip(("claude", "agy"), ASSIGNMENTS, strict=True)]
            team = dict(lead=member("codex"), interpreter=member("codex"), supervisors=[member("codex")],
                        executors=workers, acceptors=[member("agy")],
                        scout=member("codex"), minutes=3, schedule=dict(unit="off", every=1))
            if server.agy_lead:
                team.update(lead=member("agy"), coLeads=[member("codex")])
            await request("PUT", f"projects/{pid}/config", team)
            await request("POST", f"projects/{pid}/tasks", dict(goal=GOAL))
            plan = await until("awaiting_plan")
            assert all(item in plan["plan"] for item in ASSIGNMENTS)
            assert len(calls) == (5 if server.agy_lead else 3)
            assert not server.rejections and not any(p.exists() for p in files)
            target = f"tasks/{plan['id']}"
            approval = dict(action="approve", revision=plan["revision"])
            await request("POST", target + "/decision", approval)
            await request("POST", target + "/decision", approval, expected=409)
            final = await until("awaiting_result")
            assert final["id"] == plan["id"] and final["plan"] == plan["plan"] and final["round"] == 1
            assert final["report"].startswith("验收通过") and all(name in final["report"] for name in FILES)
            label = "额度" if server.status == 429 else "连接失败"
            assert "同岗位接替" in final["report"] and label in final["report"]
            assert failures == [server.cause] * (2 if server.agy_lead else 1) and server.rejections == 1
            chief = 2 if server.agy_lead else 1
            drafts = ([("draft", "lead", 1, 1, "agy"), ("draft", "lead", 1, 2, "codex"),
                       ("review", "lead", 2, 2, "codex")] if server.agy_lead else [("draft", "lead", 1, 1, "codex")])
            assert calls == drafts + [
                ("review", "supervisor", 1, 1, "codex"), ("interpret", "interpreter", 1, 1, "codex"),
                ("execute", "executor", 1, 1, "claude"), ("execute", "executor", 1, 2, "agy"),
                ("execute", "executor", 2, 2, "agy"), ("verify", "supervisor", 1, 1, "codex"),
                ("verify", "acceptor", 1, 1, "agy"), ("report", "lead", 1, chief, "codex"),
                ("interpret", "interpreter", 1, 1, "codex"),
            ]
            # The decision and the replacement ledger must survive a restart,
            # without rerunning either already completed assignment.
            await host.engine.stop()
            await host.engine.start()
            assert await until("awaiting_result") == final
            detail = await request("GET", target + "/team")
            members = {(m["role"], m["number"]): m for m in detail["members"]}
            original, backup = members["executor", 1], members["executor", 2]
            assert original["state"] == "skipped" and backup["nickname"] in original["detail"]
            assert backup["state"] == "done" and original["nickname"] in backup["detail"]
            assert backup["calls"] == 2 and members["lead", chief]["calls"] == (3 if server.agy_lead else 2)
            assert members["acceptor", 1]["passedChecks"] == members["supervisor", 1]["passedChecks"] == 2
            acting, = [row for row in final["tokenBreakdown"]
                       if row["role"] == "executor" and row["harness"] == "agy"]
            assert acting["number"] == 2 and acting["calls"] == 2 and acting["tokens"] == backup["tokens"]
            assert final["tokens"] == sum(tokens.values())
            usage = (await request("GET", "state"))["usage"]
            assert Counter({u["harness"]: u["tokens"] for u in usage}) == tokens
            await request("POST", target + "/decision", dict(action="accept", revision=final["revision"]))
            assert (await until("completed"))["report"] == final["report"]
            print(f"Accepted. One Claude {server.status}, two agy assignments, {final['tokens']} fixture tokens.")
    finally:
        await runner.cleanup()
        await host.engine.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", type=int, choices=[429, 503], default=429)
    parser.add_argument("--agy-lead", action="store_true", help="Also simulate two agy provider failures before approval")
    args = parser.parse_args()
    if not __debug__ or os.name != "nt":
        raise RuntimeError("Run this check on Windows with assertions enabled")
    binaries = {name: harness.executable(name) for name in MODELS}
    if not all(binaries.values()):
        raise RuntimeError("This test requires Codex, Claude Code and agy")
    store = {}
    vault = SimpleNamespace(read=store.get, write=store.__setitem__, delete=lambda key: store.pop(key, None))
    with (TemporaryDirectory(prefix="agentx-handoff-") as folder,
          fixture.ThreadingHTTPServer(("127.0.0.1", 0), FailureFixture) as server):
        server.status = args.status
        server.cause = "quota" if args.status == 429 else "connection"
        server.agy_lead, server.inject_agy, server.retries = args.agy_lead, False, 0
        home = Path(folder).resolve()
        work, env = fixture.profile(home, f"http://127.0.0.1:{server.server_port}")
        env.update(CLAUDE_CODE_MAX_RETRIES="0", ANTHROPIC_MAX_RETRIES="0",
                   GIT_CEILING_DIRECTORIES=str(home), GIT_CONFIG_NOSYSTEM="1")
        read = harness.read_settings

        def local_settings(path):
            return read(path) if path.resolve().is_relative_to(home) else {}

        server.rejections = 0
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with (patch.dict(os.environ, env, clear=True), patch.object(remote, "vault", vault),
                  patch.object(harness, "read_settings", local_settings)):
                asyncio.run(exercise(home, work, binaries, server))
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
