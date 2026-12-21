"""Assemble the signed Windows host and verified Mac artifacts for local installation."""

import hashlib
import plistlib
from pathlib import Path
import re
from zipfile import ZipFile, ZIP_STORED, ZIP_DEFLATED

from agentx import updates
from scripts.sign_release import verify_exe


ROOT = Path(__file__).resolve().parents[1]
IOS_ID = "com.pengkele.agentdeck.native"


def _device_plist(data: bytes) -> dict:
    """Reject simulator-only endpoints even if a CI override leaked into Release."""
    info = plistlib.loads(data)
    exceptions = info.get("NSAppTransportSecurity", {}).get("NSExceptionDomains", {})
    if ("AgentXTLSFixture" in info or "AgentXStreamFixture" in info
            or "127.0.0.1" in exceptions):
        raise ValueError("Simulator settings in device package")
    return info


def verify_ipa(path: Path, *, widgets: bool) -> tuple[str, str]:
    with ZipFile(path) as ipa:
        if ipa.testzip() is not None:
            raise ValueError("Corrupt IPA")
        base = "Payload/AgentX.app/"
        names = set(ipa.namelist())
        if any(item.rsplit("/", 1)[-1].lower() == "agentxstreamconsent.bin" for item in names):
            raise ValueError("Local pairing consent must not be distributed")
        info = _device_plist(ipa.read(base + "Info.plist"))
        pair = info["CFBundleShortVersionString"], info["CFBundleVersion"]
        if (info["CFBundleIdentifier"] != IOS_ID or info["DTPlatformName"] != "iphoneos"
                or info["UIDeviceFamily"] != [1]
                or info["CFBundleExecutable"] != "AgentX"
                or not re.fullmatch(r"\d+\.\d+\.\d+", pair[0]) or int(pair[1]) < 10
                or base + "Assets.car" not in names or not ipa.getinfo(base + "AgentX").file_size):
            raise ValueError("Unexpected iPhone build")
        extensions = [n for n in names if ".appex/Info.plist" in n]
        if len(extensions) != int(widgets):
            raise ValueError("Unexpected app extensions")
        if widgets:
            ext = _device_plist(ipa.read(extensions[0]))
            if (ext["CFBundleIdentifier"] != IOS_ID + ".Dashboard" or ext["UIDeviceFamily"] != [1] or
                    (ext["CFBundleShortVersionString"], ext["CFBundleVersion"]) != pair):
                raise ValueError("Incompatible Widget extension")
        return pair


def bundle(directory: Path):
    manifest = directory / updates.MANIFEST
    payload = updates.verify_manifest(manifest.read_bytes())
    host = directory / payload["file"]
    blob = host.read_bytes()
    if len(blob) != payload["size"] or hashlib.sha256(blob).hexdigest() != payload["sha256"]:
        raise ValueError("Signed host does not match executable")
    verify_exe(blob, payload["version"])
    ios = directory / "ios"
    hashes = dict(line.split()[::-1] for line in (ios / "SHA256SUMS").read_text().splitlines() if line)
    installers = []
    versions = set()
    for variant in ("Sideloadly", "Widgets"):
        path, = ios.glob("AgentX-*-" + variant + ".ipa")
        if hashes.get(path.name) != hashlib.sha256(path.read_bytes()).hexdigest():
            raise ValueError("iPhone package digest mismatch")
        versions.add(verify_ipa(path, widgets=variant == "Widgets"))
        installers.append(path)
    if len(versions) != 1:
        raise ValueError("Different iPhone versions")
    mobile, build = versions.pop()
    pc = payload["version"]
    print(f"Windows {pc}, iOS {mobile} ({build})")
    # The GitHub Release tag follows the Windows updater. The IPA filenames
    # retain their own version even if only the desktop release has changed.
    archive = directory / f"AgentX-{pc}.zip"
    with ZipFile(archive, "w") as target:
        target.write(host, host.name, ZIP_STORED)
        target.write(manifest, manifest.name)
        for path in installers + [ios / "SHA256SUMS", ios / "AppGroup.entitlements"]:
            target.write(path, "iPhone/" + path.name)
        target.write(ROOT / "docs" / "start.txt", "开始使用.txt", ZIP_DEFLATED)
        for doc in sorted((ROOT / "docs").glob("*.md")):
            target.write(doc, "docs/" + doc.name, ZIP_DEFLATED)
        for image in sorted((ROOT / "docs" / "preview").glob("*.png")):
            target.write(image, "docs/preview/" + image.name, ZIP_STORED)
        target.write(ROOT / "LICENSE", "LICENSE", ZIP_DEFLATED)
    with ZipFile(archive) as target:
        if target.testzip():
            raise ValueError("Bundle verification failed")
    print(archive)
    print(hashlib.sha256(archive.read_bytes()).hexdigest())
    return archive, host, manifest, *installers


if __name__ == "__main__":
    bundle(ROOT / "dist")
