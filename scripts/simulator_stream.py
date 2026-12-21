"""Optional two-network test with an iOS simulator and a temporary Python peer.

Run python -m scripts.simulator_stream --live on a test machine. Enter only
the printed synthetic UUID in the manual iOS workflow. It is public test data:
never use this fixture as a real listener, credential or pairing mechanism.
"""

import argparse
import asyncio
import base64
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from agentx import stream


class SimulatorPeer(stream.Stream):
    """No local HTTP, application service, console, pairing or workspace."""

    def __init__(self, directory, fixture):
        self.identifier = fixture
        self.calls = []
        self.done = asyncio.Event()
        stub = hashlib.sha256(("AgentX/simulator-only/v1/" + fixture).encode()).digest()
        token = base64.urlsafe_b64encode(stub).rstrip(b"=").decode()
        super().__init__(directory, fixture, stream.seed(token, fixture), 1, "00" * 32)

    async def _forward(self, token, method, path, body):
        # The only mutation allowed by this public test fixture is an in-memory
        # counter. Never call the superclass method, even on an unknown path.
        if method == "GET" and path == "/v1/state" and not body and self.calls in ([], ["read", "approve"]):
            self.calls.append("read")
            state = dict(
                deviceId=self.identifier, name="Synthetic " + str(len(self.calls)),
                protocolVersion=1, version="2.1.4", updatedAt=int(time.time()),
                harnesses=[], projects=[], tasks=[], usage=[],
                remote=dict(enabled=False, status="disabled", streamEnabled=True, streamStatus="online"),
            )
            print("Synthetic state", len(self.calls), flush=True)
            return 200, json.dumps(state).encode()
        if (method == "POST" and path == f"/v1/tasks/{self.identifier}/decision"
                and self.calls == ["read"] and json.loads(body) == {"action": "approve", "revision": 1}):
            self.calls.append("approve")
            print("One synthetic decision", flush=True)
            return 200, b'{"ok":true}'
        return 400, b'{}'

    async def _deliver(self, client, item, capacity, event=None):
        await super()._deliver(client, item, capacity, event)
        if self.calls == ["read", "approve", "read"] and self.status == "online":
            self.done.set()


async def run(directory):
    fixture = str(uuid4())
    server = SimulatorPeer(directory, fixture)
    print("Synthetic workflow input:", fixture, flush=True)
    worker = asyncio.create_task(server.run())
    try:
        async with asyncio.timeout(1800):
            await server.done.wait()
        print("Simulator status, one decision and updated status verified.", flush=True)
    finally:
        server.stop()
        await worker


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", action="store_true", help="Permit a synthetic mobile test over ppng.io")
    if parser.parse_args().live:
        try:
            with TemporaryDirectory() as tmp:
                asyncio.run(run(Path(tmp)))
        except Exception as error:
            raise SystemExit("Test did not complete: " + type(error).__name__) from None
    else:
        parser.print_help()
