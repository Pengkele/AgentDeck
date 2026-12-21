"""Bind an opt-in, outbound relay to exactly one paired phone."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import re

from . import network, relay, vault
from .identity import Identity

# Provisioning is optional and belongs to the current Windows account only.
# A public build contains neither a Site credential nor a paired device key.
SITE_CREDENTIAL = "AgentX/Sites/agentx-bridge-7f9cb3.nutmeg-poppy-5938.chatgpt.site"
_ACCESS = re.compile(r"[A-Za-z0-9_-]{43}")


def provisioned_access() -> str:
    value = vault.read(SITE_CREDENTIAL) or b""
    access = value.decode("ascii", errors="replace")
    return access if _ACCESS.fullmatch(access) else ""


class Remote:
    def __init__(self, directory: Path, identity: Identity):
        self.directory = directory
        self.owner = identity
        self.target = "AgentX/Relay/v1/" + identity.device_id
        self.worker: relay.Relay | None = None
        self.tasks = set()
        self.lock = asyncio.Lock()
        self.closing = False

    def state(self):
        try:
            provisioned = self.owner.paired and bool(provisioned_access())
        except OSError:
            provisioned = False
        return dict(enabled=self.worker is not None, provisioned=provisioned,
                    status=self.worker.status if self.worker else "disabled")

    def _start(self, access, seed):
        self._detach()
        worker = relay.Relay(self.directory, self.owner.device_id, seed, access,
                             network.PORT, self.owner.fingerprint)
        self.worker = worker

        async def supervise():
            while self.worker is worker:
                try:
                    await worker.run()
                except Exception as exc:
                    logging.warning("Relay interrupted (%s)", type(exc).__name__)
                if self.worker is worker:
                    await asyncio.sleep(5)

        task = asyncio.create_task(supervise())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def restore(self):
        if not self.owner.paired or self.closing:
            return
        try:
            saved = vault.read(self.target)
            if saved and len(saved) == 64 + 32 + 43:
                access = saved[96:].decode("ascii")
                if saved[:64] == self.owner.pairing_id.encode() and _ACCESS.fullmatch(access):
                    self._start(access, saved[64:96])
        except (ValueError, OSError):
            logging.warning("Cannot restore relay credential")

    def _detach(self):
        if self.worker is not None:
            self.worker.stop()
            self.worker = None

    def reset(self):
        # Called after an actual token rotation. A leftover record cannot be
        # reused by another owner even if Credential Manager is unavailable.
        self._detach()
        try:
            vault.delete(self.target)
        except OSError:
            logging.warning("Cannot remove previous relay credential")

    async def configure(self, auth: str, access: str):
        async with self.lock:
            if self.closing or not self.owner.authorized(auth):
                raise ValueError("配对已更改，请重新连接")
            if not access:
                vault.delete(self.target)
                self._detach()
                return {"enabled": False}
            if access == "automatic":
                access = provisioned_access()
            if not _ACCESS.fullmatch(access) or access == auth[7:]:
                raise ValueError("请检查专用中继接入码")
            await relay.check_access(access)
            # A new phone may have paired during the HTTPS check.
            if self.closing or not self.owner.authorized(auth):
                raise ValueError("配对已更改，请重新连接")
            seed = relay.seed(auth[7:])
            vault.write(self.target, self.owner.pairing_id.encode() + seed + access.encode())
            self._start(access, seed)
            return {"enabled": True, "access": access}

    async def shutdown(self, _app):
        self.closing = True
        self._detach()
        if self.tasks:
            # Let an in-flight revoke or upgrade send its encrypted receipt.
            done, pending = await asyncio.wait(self.tasks.copy(), timeout=8)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
