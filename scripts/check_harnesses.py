"""Opt-in integration probe using native CLIs, a temporary profile and localhost fixtures."""

import argparse
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agentx import harness  # noqa: E402


ANSWER = '{"text":"LOCAL_FIXTURE_OK"}'
PROMPT_ID = "AgentXLocalOnlyProbe"
USAGE = {"input_tokens": 13, "output_tokens": 7}


def responses():
    content = {"type": "output_text", "text": ANSWER, "annotations": []}
    item = {"type": "message", "id": "msg_local", "role": "assistant", "content": [content], "status": "completed"}
    return [
        {"type": "response.created", "response": {"id": "resp_local", "status": "in_progress"}},
        {"type": "response.output_item.added", "output_index": 0, "item": dict(item, content=[], status="in_progress")},
        {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "item_id": "msg_local", "delta": ANSWER},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": {
            "id": "resp_local", "status": "completed", "output": [item], "usage": dict(USAGE, total_tokens=20),
        }},
    ]


def codex_marker():
    """Ask the real Windows sandbox to attempt one harmless write in the fixture."""
    instruction = "Set-Content -Path local-check.txt -Value LOCAL_ONLY -Encoding ascii"
    arguments = json.dumps({"cmd": instruction})
    item = dict(type="function_call", id="fc_local", call_id="call_local",
                name="exec_command", arguments=arguments, status="completed")
    return [
        responses()[0],
        dict(type="response.output_item.added", output_index=0,
             item=dict(item, arguments="", status="in_progress")),
        dict(type="response.function_call_arguments.delta", item_id="fc_local", output_index=0,
             delta=arguments),
        dict(type="response.output_item.done", output_index=0, item=item),
        dict(type="response.completed", response=dict(
            id="resp_local", status="completed", output=[item], usage=dict(USAGE, total_tokens=20))),
    ]


def messages(model):
    message = {"type": "message", "id": "msg_local", "role": "assistant", "content": [],
               "model": model, "usage": dict(USAGE, output_tokens=0), "stop_reason": None, "stop_sequence": None}
    return [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": ANSWER}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": USAGE},
        {"type": "message_stop"},
    ]


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data, stream=False):
        if stream:
            parts = []
            for row in data:
                if "type" in row:
                    parts.append(f"event: {row['type']}\n")
                parts.append(f"data: {json.dumps(row)}\n\n")
            payload = "".join(parts).encode()
        else:
            payload = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.send({"models": []})

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        path = self.path.partition("?")[0]
        if PROMPT_ID.encode() in data:
            self.server.saw_prompt = True
        if path.endswith("/responses"):
            if self.server.probe_edits and not self.server.called:
                self.server.called = True
                return self.send(codex_marker(), stream=True)
            if self.server.probe_edits:
                self.server.tool_reply = any(
                    item.get("type") == "function_call_output" and item.get("call_id") == "call_local"
                    and "Process exited with code" in item.get("output", "")
                    for item in json.loads(data).get("input", []) if isinstance(item, dict)
                )
            self.send(responses(), stream=True)
        elif path.endswith("/messages"):
            request = json.loads(data)
            events = messages(request.get("model"))
            if request.get("stream"):
                self.send(events, stream=True)
            else:
                self.send(dict(events[0]["message"], content=[{"type": "text", "text": ANSWER}],
                               stop_reason="end_turn", usage=USAGE))
        elif path.lower().endswith(("generatecontent", "streamgeneratecontent")):
            part = {"text": ANSWER}
            if self.server.probe_edits and not self.server.called:
                self.server.called = True
                part = {"functionCall": {"name": "write_file", "args": {
                    "Path": str(self.server.marker), "Content": "LOCAL_ONLY",
                    "Overwrite": False, "Append": False,
                }}}
            elif self.server.called:
                self.server.tool_reply = any(
                    p.get("functionResponse", {}).get("name") == "write_file"
                    for item in json.loads(data).get("contents", []) for p in item.get("parts", [])
                )
            response = {
                "candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 13, "candidatesTokenCount": 7, "totalTokenCount": 20},
            }
            stream = "streamgeneratecontent" in path.lower()
            self.send([response] if stream else response, stream)
        else:
            self.send({})


def profile(home: Path, url: str):
    workspace = home / "fixture"
    workspace.mkdir()
    for sub in ("AppData/Local", "AppData/Roaming", "tmp", ".codex", ".claude", ".gemini/antigravity-cli"):
        (home / sub).mkdir(parents=True)
    (home / ".codex/config.toml").write_text(
        f"""model_provider = "loopback"
cli_auth_credentials_store = "file"
[model_providers.loopback]
name = "Local fixture"
base_url = "{url}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
[projects.{json.dumps(str(workspace), ensure_ascii=False)}]
trust_level = "trusted"
""", encoding="utf-8",
    )
    (home / ".claude/settings.json").write_text(json.dumps({"env": {"ANTHROPIC_BASE_URL": url}}))
    (home / ".gemini/antigravity-cli/settings.json").write_text(json.dumps({"modelProvider": "gemini"}))
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "COMSPEC", "WINDIR", "PATHEXT", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "OS",
        "SYSTEMDRIVE", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMMONPROGRAMFILES",
        "PROGRAMW6432", "PUBLIC", "ALLUSERSPROFILE",
    }}
    env.update(
        HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "AppData/Roaming"),
        LOCALAPPDATA=str(home / "AppData/Local"), TMP=str(home / "tmp"), TEMP=str(home / "tmp"),
        PATH=str(Path(os.environ["SYSTEMROOT"]) / "System32") if os.name == "nt" else "/usr/bin:/bin",
        CODEX_HOME=str(home / ".codex"), CLAUDE_CONFIG_DIR=str(home / ".claude"),
        ANTHROPIC_API_KEY="local-fixture", ANTHROPIC_BASE_URL=url,
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_TELEMETRY="1", DISABLE_AUTOUPDATER="1",
        GEMINI_API_KEY="local-fixture", GOOGLE_GEMINI_BASE_URL=url,
        OPENAI_BASE_URL=url + "/v1", OPENAI_API_KEY="local-fixture",
        NO_PROXY="localhost,127.0.0.1", HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1",
    )
    if os.name == "nt":
        env["PATH"] += os.pathsep + str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0")
    return workspace, env


async def check(name: str, exe: Path, workspace: Path, server, role: str):
    model = {"codex": "gpt-5.3-codex", "claude": "claude-sonnet-4-6", "agy": "gemini-4-neon"}[name]
    server.saw_prompt = server.called = server.tool_reply = False
    server.marker = workspace / "local-check.txt"
    with patch.object(harness, "executable", return_value=exe):
        result = await harness.run(
            role=role, binding={"harness": name, "model": model, "effort": "low"},
            cwd=str(workspace), prompt=f"{PROMPT_ID}: Return one JSON object. No tools.", timeout=30,
        )
    if not server.saw_prompt or result["text"] != ANSWER:
        raise RuntimeError("did not see the expected loopback reply")
    if server.probe_edits:
        if not server.tool_reply:
            raise RuntimeError("CLI did not report the edit decision")
        wrote = server.marker.is_file()
        if wrote != (role == "executor") or (wrote and server.marker.read_text().strip() != "LOCAL_ONLY"):
            raise RuntimeError("unexpected write policy")
        print(name, role, "fixture file", "created" if wrote else "blocked")
    print(name, role, "OK", "fixture tokens", result["tokens"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="+", choices=tuple(harness.NAMES))
    parser.add_argument("--role", choices=("lead", "executor", "scout", "supervisor", "acceptor"), default="lead")
    parser.add_argument("--probe-edits", action="store_true", help="Try one disposable file write on agy or Windows Codex.")
    args = parser.parse_args()
    if args.probe_edits and not (args.names == ["agy"] or (os.name == "nt" and args.names == ["codex"])):
        parser.error("--probe-edits requires agy or Windows Codex, one at a time")
    failures = 0
    scratch = ROOT / ".scratch"
    scratch.mkdir(exist_ok=True)
    if scratch.resolve().parent != ROOT:
        raise RuntimeError("invalid scratch directory")
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        server.probe_edits = args.probe_edits
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for name in args.names:
            exe = harness.executable(name)
            if not exe:
                print(name, "not installed")
                failures += 1
                continue
            with tempfile.TemporaryDirectory(dir=scratch, prefix="harness-") as folder:
                workspace, env = profile(Path(folder), f"http://127.0.0.1:{server.server_port}")
                with patch.dict(os.environ, env, clear=True):
                    try:
                        asyncio.run(check(name, exe, workspace, server, args.role))
                    except (RuntimeError, TimeoutError) as exc:
                        print(name, type(exc).__name__, str(exc))
                        failures += 1
        server.shutdown()
    return failures


if __name__ == "__main__":
    raise SystemExit(main())
