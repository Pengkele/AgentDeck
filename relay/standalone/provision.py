"""Optional commissioning on the owner's Windows computer, before a private build."""
import argparse
import hashlib
import os
from pathlib import Path
import secrets

from .export_clients import scope_for, validate


def provision(vault, hostname, destination):
    # Generate a separate random value. Never import or reuse a Sites credential.
    code = secrets.token_urlsafe(32).encode("ascii")
    digest = hashlib.sha256(code).hexdigest()
    validate(hostname, digest, "1.0.0")
    target = "AgentX/Private/" + scope_for(hostname, digest)
    if vault.read(target) is not None:
        raise RuntimeError("Already provisioned")
    # Only the digest needs to be transferred to the server and build hosts.
    with Path(destination).open("x", encoding="ascii") as output:
        output.write(digest + "\n")
    try:
        vault.write(target, code)
        if vault.read(target) != code:
            raise RuntimeError("Unable to confirm private credential")
    except Exception as error:
        raise RuntimeError("Provisioning failed. Discard the new digest file.") from error


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hostname")
    parser.add_argument("digest_file", type=Path)
    args = parser.parse_args()
    if os.name != "nt":
        raise SystemExit("Run on the owner's Windows computer")
    from agentx import vault
    provision(vault, args.hostname, args.digest_file)
    print("New private credential stored in Windows Credential Manager. Only the digest was exported.")
