"""Prepare optional, local-only Sideloadly packages for an already opted-in pairing.

No enrollment key, phone token, computer identifier or Sites credential is copied
to the phone. This tool never uploads output or installs it. Run with --help.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import os
from pathlib import Path, PurePosixPath
import plistlib
import secrets
import shutil
import stat
import subprocess
import tempfile
import time
import zipfile


_APP = "Payload/AgentX.app/"
_RECEIPT = "AgentXStreamConsent.bin"
_SIGNER = "4763d9e8a66a01a5cff91ad77071ec8a7032f2ebd103ba78fccddab397bb5dea"


def issue(owner, credentials) -> bytes:
    """Generate a confirmation usable only with the original Keychain pairing."""
    if not owner.paired:
        raise ValueError("Pair an iPhone first")
    binding = owner.pairing_id.encode("ascii")
    if (credentials.read("AgentX/Stream/v1/" + owner.device_id) != binding
            or credentials.read("AgentX/RelayOptOut/v1/" + owner.device_id) == binding):
        raise ValueError("This pairing has not opted in to the backup relay")
    salt = secrets.token_bytes(32)
    header = b"\x01" + int(time.time()).to_bytes(8, "big") + salt
    key = owner.relay_key(salt, b"stream-consent/v1")
    data = f"AgentX/consent/ppng.io/v1/{owner.device_id.lower()}/{owner.fingerprint.lower()}"
    return header + hmac.digest(key, header + data.encode("ascii"), "sha256")


def _check_source(archive):
    seen = set()
    for entry in archive.infolist():
        name = entry.filename
        normalized = PurePosixPath(name).as_posix()
        if (normalized != name.rstrip("/") or normalized.casefold() in seen
                or ".." in PurePosixPath(name).parts or ":" in name or "\\" in name
                or (name != "Payload/" and not name.startswith(_APP))
                or stat.S_ISLNK(entry.external_attr >> 16)
                or name.lower().endswith("/" + _RECEIPT.lower())):
            raise ValueError("Unexpected package member")
        seen.add(normalized.casefold())
    if archive.testzip() is not None:
        raise ValueError("Corrupt input package")


def _archive_updated(source, output, proof, replacements):
    with zipfile.ZipFile(output, "x") as target:
        for original in source.infolist():
            if original.filename not in replacements:
                target.writestr(original, source.read(original))
        for name, body in replacements.items():
            entry = source.getinfo(name)
            target.writestr(entry, body)
        entry = zipfile.ZipInfo(_APP + _RECEIPT)
        entry.create_system = 3
        entry.external_attr = 0o100644 << 16
        target.writestr(entry, proof)


def _local_copy(source: Path, output: Path, proof: bytes, signer: Path, group: Path, *, widgets: bool):
    """Copy original entries and file modes. Preserve the signed nested extension."""
    if len(proof) != 73 or proof[0] != 1:
        raise ValueError("Invalid confirmation")
    replacements = {}
    with zipfile.ZipFile(source) as original:
        _check_source(original)
        old = set(original.namelist())
        if (_APP + "PlugIns/AgentXWidget.appex/Info.plist" in old) != widgets:
            raise ValueError("Unexpected widget variant")
        if widgets:
            with tempfile.TemporaryDirectory(dir=output.parent) as work:
                root = Path(work)
                original.extractall(root)
                app = root / _APP
                (app / _RECEIPT).write_bytes(proof)
                shutil.copyfile(group, root / "group.plist")
                # No Apple identity, environment configuration or signing keys.
                # Sideloadly performs the final, device-specific signing.
                env = {k: v for k, v in os.environ.items()
                       if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "PATH", "HOME")}
                subprocess.run([str(signer.resolve()), "-C", "/dev/null", "sign", "--shallow",
                                "-e", "group.plist", "Payload/AgentX.app"],
                               cwd=root, env=env, timeout=90, check=True, capture_output=True)
                for name in ("AgentX", "_CodeSignature/CodeResources"):
                    replacements[_APP + name] = (app / name).read_bytes()
                resources = plistlib.loads(replacements[_APP + "_CodeSignature/CodeResources"])
                if resources["files2"][_RECEIPT]["hash2"] != hashlib.sha256(proof).digest():
                    raise ValueError("Missing signed confirmation")
        elif _APP + "_CodeSignature/CodeResources" in old:
            raise ValueError("Expected an unsigned Sideloadly package")
        _archive_updated(original, output, proof, replacements)
    with zipfile.ZipFile(output) as local, zipfile.ZipFile(source) as public:
        if (local.testzip() is not None or set(local.namelist()) != old | {_APP + _RECEIPT}
                or local.read(_APP + _RECEIPT) != proof):
            raise ValueError("Invalid local copy")
        for name in old:
            if name not in replacements and local.read(name) != public.read(name):
                raise ValueError("Original file changed")
            if local.getinfo(name).external_attr != public.getinfo(name).external_attr:
                raise ValueError("Unexpected file mode")


def _owner():
    from agentx.identity import Identity
    data = Path(os.environ["LOCALAPPDATA"]) / "AgentX/data"
    if not all((data / name).is_file() for name in ("identity.pem", "phone.sha256")):
        raise ValueError("Existing Windows pairing required")
    return Identity(data, lambda _: None)


def prepare(release: Path, output: Path, signer: Path):
    from agentx import __version__, vault
    from scripts.package_release import verify_ipa
    from scripts.release_assets import digest, verify

    if os.name != "nt" or digest(signer) != _SIGNER:
        raise ValueError("Use the verified x64 Windows rcodesign 0.29.0 executable")
    if output.resolve().is_relative_to(release.resolve()):
        raise ValueError("Keep local copies outside the public release")
    names = verify(release, all_required=True)
    owner = _owner()
    proof = issue(owner, vault)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        work = Path(tmp)
        copies = []
        for variant in ("Widgets", "Sideloadly"):
            src = release / f"AgentX-{__version__}-{variant}.ipa"
            dest = output / f"AgentX-{__version__}-Auto-{variant}.ipa"
            if dest.exists() or src.name not in names:
                raise ValueError("Check the release version and choose an empty destination")
            widgets = variant == "Widgets"
            if verify_ipa(src, widgets=widgets)[0] != __version__:
                raise ValueError("Unexpected version")
            # Use the App Group from the signed distribution, never a supplied
            # entitlements file or a manually selected nested extension.
            group = work / "AppGroup.entitlements"
            if widgets:
                bundle = release / f"AgentX-{__version__}.zip"
                if bundle.name not in names:
                    raise ValueError("Missing signed archive")
                with zipfile.ZipFile(bundle) as z:
                    group.write_bytes(z.read("iPhone/AppGroup.entitlements"))
            _local_copy(src, work / dest.name, proof, signer, group, widgets=widgets)
            copies.append(dest)
        latest = _owner()
        if latest.pairing_id != owner.pairing_id or latest.fingerprint != owner.fingerprint:
            raise ValueError("Pairing changed")
        # Recheck authorization after the two local packages have been built.
        issue(latest, vault)
        for dest in copies:
            # On Windows rename fails if another file appeared in the meantime.
            (work / dest.name).rename(dest)
            print(dest.name, digest(dest))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path, help="Verified, complete GitHub Release directory")
    parser.add_argument("--rcodesign", type=Path, required=True, help="Windows x64 rcodesign 0.29.0")
    parser.add_argument("--output", type=Path, default=Path.home() / "Downloads")
    args = parser.parse_args()
    prepare(args.release, args.output, args.rcodesign)


if __name__ == "__main__":
    main()
