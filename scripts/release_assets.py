"""Stage a GitHub Release or verify a download against the project's pinned key."""

import argparse
import hashlib
from pathlib import Path
import re
import shutil

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from agentx import __version__, updates
from scripts.package_release import bundle
from scripts.sign_release import ROOT, load_key


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(directory: Path, *, all_required=False) -> list[str]:
    listing = (directory / "SHA256SUMS").read_bytes()
    signature = (directory / "SHA256SUMS.sig").read_bytes()
    signer = Ed25519PublicKey.from_public_bytes(bytes.fromhex(updates.PUBLIC_KEY))
    signer.verify(signature, listing)
    checked = []
    for line in listing.decode("ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9_.-]+)", line)
        if not match:
            raise ValueError("Invalid signed file list")
        expected, name = match.groups()
        path = directory / name
        if not all_required and not path.exists():
            continue
        if path.is_symlink() or not path.is_file() or digest(path) != expected:
            raise ValueError(f"Download missing or changed: {name}")
        checked.append(name)
    if not checked:
        raise ValueError("No matching artifacts in this directory")
    return checked


def stage():
    dist = ROOT / "dist"
    directory = dist / f"release-v{__version__}"
    if directory.exists():
        raise FileExistsError("Release directory already exists. Do not overwrite a published release.")
    if updates.verify_manifest((dist / updates.MANIFEST).read_bytes())["version"] != __version__:
        raise ValueError("Build and sign the current Windows version first")
    files = bundle(dist)
    signer = load_key()
    if signer.public_key().public_bytes_raw().hex() != updates.PUBLIC_KEY:
        raise ValueError("The signing key does not match the embedded trust anchor")
    directory.mkdir()
    for source in files:
        shutil.copyfile(source, directory / source.name)
    public_key = signer.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    (directory / "AgentX-Release.pub").write_bytes(public_key)
    listing = "".join(f"{digest(path)}  {path.name}\n" for path in sorted(directory.iterdir()))
    raw = listing.encode("ascii")
    (directory / "SHA256SUMS").write_bytes(raw)
    (directory / "SHA256SUMS.sig").write_bytes(signer.sign(raw))
    verify(directory, all_required=True)
    print(directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path, metavar="DOWNLOADS")
    options = parser.parse_args()
    if options.verify:
        for asset in verify(options.verify):
            print("OK", asset)
    else:
        stage()
