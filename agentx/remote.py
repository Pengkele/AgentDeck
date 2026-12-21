"""Bind an explicitly provisioned outbound relay to exactly one paired phone."""
from __future__ import annotations

import asyncio
import base64
import logging
from pathlib import Path
import re
import secrets
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import network, relay, stream, vault
from .identity import Identity

# Provisioning is optional and belongs to the current Windows account only.
# A public build contains neither a Site credential nor a paired device key.
SITE_CREDENTIAL = "AgentX/Sites/agentx-bridge-7f9cb3.nutmeg-poppy-5938.chatgpt.site"
_ACCESS = re.compile(r"[A-Za-z0-9_-]{43}")


def provisioned_access() -> str:
    value = vault.read(SITE_CREDENTIAL) or b""
    access = value.decode("ascii", errors="replace")
    return access if _ACCESS.fullmatch(access) else ""


def roaming_code(owner: Identity, access: str, version: int) -> str:
    """A short-lived setup envelope for an *existing* phone, never a new pairing."""
    if version not in (1, 2) or not _ACCESS.fullmatch(access) or not owner.paired:
        raise ValueError("无法生成外网恢复码")
    device = owner.device_id.lower()
    header = f"agentx-roam:1:{device}:"
    aad = (header + owner.fingerprint.lower()).encode("ascii")
    key = owner.relay_key(device.encode("ascii"), b"setup")
    nonce = secrets.token_bytes(12)
    expires = int(time.time()) + 600
    message = bytes([version]) + expires.to_bytes(8, "big") + access.encode("ascii")
    box = nonce + AESGCM(key).encrypt(nonce, message, aad)
    return header + base64.urlsafe_b64encode(box).decode("ascii").rstrip("=")


class Remote:
    def __init__(self, directory: Path, identity: Identity):
        self.directory = directory
        self.owner = identity
        self.target = "AgentX/Relay/v1/" + identity.device_id
        self.opt_out_target = "AgentX/RelayOptOut/v1/" + identity.device_id
        # An opt-in for exactly this pairing, independent of Sites access.
        # Never infer permission from a successful or failed site request.
        self.stream_target = "AgentX/Stream/v1/" + identity.device_id
        self.worker: relay.Relay | None = None
        self.stream: stream.Stream | None = None
        self._access = ""
        self._version = None
        self._disabled = False
        self._restore_error = ""
        self.tasks = set()
        self.lock = asyncio.Lock()
        self.closing = False

    def state(self):
        try:
            provisioned = self.owner.paired and bool(provisioned_access())
        except OSError:
            provisioned = False
        return dict(enabled=self.worker is not None, provisioned=provisioned,
                    autoDisabled=self._disabled, transportVersion=self._version,
                    streamEnabled=self.stream is not None,
                    streamStatus=self.stream.status if self.stream else "disabled",
                    lastError=getattr(self.worker, "last_error", "") or self._restore_error or None,
                    status=self.worker.status if self.worker else "disabled")

    def recovery(self):
        if not self.worker or not self.owner.paired or self._disabled or self.closing:
            return ""
        return roaming_code(self.owner, self._access, self._version)

    def _start(self, access, seed, *, roaming=False):
        worker = relay.Relay(self.directory, self.owner.device_id, seed, access,
                             network.PORT, self.owner.fingerprint, roaming=roaming)
        self._detach()
        self._access, self._version = access, 2 if roaming else 1
        self._disabled = False
        self._restore_error = ""
        self.worker = worker
        self._supervise("worker", worker)

    def _supervise(self, slot, worker):
        async def supervise():
            while getattr(self, slot) is worker:
                try:
                    await worker.run()
                except Exception as exc:
                    logging.warning("Relay interrupted (%s)", type(exc).__name__)
                if getattr(self, slot) is worker:
                    await asyncio.sleep(5)

        task = asyncio.create_task(supervise())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _start_stream(self):
        if self.stream is None:
            device = self.owner.device_id.lower()
            digest = self.owner.relay_key(device.encode("ascii"), b"stream/v1")
            self.stream = stream.Stream(self.directory, device, digest, network.PORT, self.owner.fingerprint)
            self._supervise("stream", self.stream)

    def _stop_stream(self):
        if self.stream is not None:
            self.stream.stop()
            self.stream = None

    async def configure_stream(self, auth: str, enabled: bool):
        """Only a paired, pinned, direct connection may grant or remove consent."""
        async with self.lock:
            if self.closing or not self.owner.authorized(auth):
                raise ValueError("配对已更改，请重新连接")
            if type(enabled) is not bool:
                raise ValueError("请检查备用中继设置")
            if enabled:
                binding = self.owner.pairing_id.encode()
                if self._disabled or vault.read(self.opt_out_target) == binding:
                    raise ValueError("电脑已关闭远程连接，请先重新开启外网。")
                vault.write(self.stream_target, binding)
                self._start_stream()
            else:
                vault.delete(self.stream_target)
                self._stop_stream()
            return {"enabled": enabled}

    def restore(self):
        if not self.owner.paired or self.closing or self.lock.locked():
            return
        try:
            binding = self.owner.pairing_id.encode()
            self._disabled = vault.read(self.opt_out_target) == binding
            self._restore_error = ""
            if self._disabled:
                self._detach()
                self._stop_stream()
                return
            try:
                if vault.read(self.stream_target) == binding:
                    self._start_stream()
                else:
                    self._stop_stream()
            except (ValueError, OSError):
                logging.warning("Cannot restore optional secondary relay")
            if self.worker:
                return
            saved = vault.read(self.target)
            if saved and saved[:64] == binding:
                if len(saved) != 64 + 32 + 43:
                    raise ValueError
                access = saved[96:].decode("ascii")
                if not _ACCESS.fullmatch(access):
                    raise ValueError
                self._start(access, saved[64:96])
                return
            # Older installations may be paired yet have never completed the
            # phone-side PUT. Only a specifically provisioned account opts in.
            access = provisioned_access()
            if access:
                seed = self.owner.relay_key(access.encode("ascii"), b"roaming")
                self._start(access, seed, roaming=True)
        except (ValueError, OSError):
            self._restore_error = "无法读取电脑的中继配置"
            logging.warning("Cannot restore relay credential")

    def _detach(self):
        self._access, self._version = "", None
        if self.worker is not None:
            self.worker.stop()
            self.worker = None

    def reset(self):
        # Called after an actual token rotation. A leftover record cannot be
        # reused by another owner even if Credential Manager is unavailable.
        self._detach()
        self._stop_stream()
        self._disabled = False
        self._restore_error = ""
        for key in (self.target, self.opt_out_target, self.stream_target):
            try:
                vault.delete(key)
            except OSError:
                logging.warning("Cannot remove previous relay credential")

    async def configure(self, auth: str, access: str):
        async with self.lock:
            if self.closing or not self.owner.authorized(auth):
                raise ValueError("配对已更改，请重新连接")
            if not access:
                vault.write(self.opt_out_target, self.owner.pairing_id.encode())
                self._disabled = True
                self._detach()
                self._stop_stream()
                vault.delete(self.stream_target)
                vault.delete(self.target)
                return {"enabled": False}
            automatic = access == "automatic"
            if automatic:
                access = provisioned_access()
            if not _ACCESS.fullmatch(access) or access == auth[7:]:
                raise ValueError("请检查专用中继接入码")
            # A momentary WAN outage must not strand a LAN-paired phone when
            # it leaves the building. A provisioned credential can be handed
            # over on the pinned channel, then verified by the phone. Always
            # preflight a manually supplied value or a replacement credential.
            if not automatic or (self._access and self._access != access):
                await relay.check_access(access)
            # A new phone may have paired during the HTTPS check.
            if self.closing or not self.owner.authorized(auth):
                raise ValueError("配对已更改，请重新连接")
            seed = relay.seed(auth[7:])
            vault.write(self.target, self.owner.pairing_id.encode() + seed + access.encode())
            if self._disabled or vault.read(self.opt_out_target):
                vault.delete(self.opt_out_target)
            self._start(access, seed)
            return {"enabled": True, "access": access}

    async def shutdown(self, _app):
        self.closing = True
        self._detach()
        self._stop_stream()
        if self.tasks:
            # Let an in-flight revoke or upgrade send its encrypted receipt.
            done, pending = await asyncio.wait(self.tasks.copy(), timeout=8)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
