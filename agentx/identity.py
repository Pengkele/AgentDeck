"""A persistent per-PC TLS identity and short, physical pairing ceremony."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import time
from datetime import datetime, timedelta, timezone
from tempfile import NamedTemporaryFile
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import PROTOCOL


def _atomic(path: Path, value: bytes):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _generate(pem: Path):
    key = ec.generate_private_key(ec.SECP256R1())
    device = str(uuid4())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, device)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(f"{device}.local")]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    _atomic(pem, cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ))


class Identity:
    """One owner phone per PC. Re-pairing replaces a lost phone's token."""

    def __init__(self, directory: Path, show_pair, clock=time.monotonic):
        directory.mkdir(parents=True, exist_ok=True)
        pem = directory / "identity.pem"
        if not pem.exists():
            _generate(pem)
        cert = x509.load_pem_x509_certificate(pem.read_bytes())
        self.device_id = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)[0].value
        self.name = socket.gethostname()[:64] or "Windows"
        self.fingerprint = cert.fingerprint(hashes.SHA256()).hex()
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_2
        self.tls.load_cert_chain(pem)
        self._file = directory / "phone.sha256"
        self._digest = self._file.read_bytes() if self._file.is_file() else None
        self._show = show_pair
        self._clock = clock
        self._code = ""
        self._until = 0.0

    @property
    def paired(self):
        return self._digest is not None

    @property
    def pairing_id(self):
        """An opaque local handle for credentials bound to this exact pairing."""
        if self._digest is not None:
            return hashlib.sha256(b"AgentX/owner/v1/" + self._digest).hexdigest()
        return None

    def relay_key(self, salt: bytes, purpose: bytes) -> bytes:
        """Derive a purpose-bound key without keeping the phone's bearer token."""
        if self._digest is None or len(self._digest) != 32:
            raise ValueError("需要先配对手机")
        return HKDF(hashes.SHA256(), 32, salt, b"AgentX/relay/v2/" + purpose).derive(self._digest)

    @property
    def active(self):
        return bool(self._code and self._clock() < self._until)

    def display(self, urls: list[str], *, roaming: str = ""):
        self._code = secrets.token_urlsafe(32)
        self._until = self._clock() + 600
        payload = dict(version=PROTOCOL, deviceId=self.device_id, name=self.name,
                       urls=urls, fingerprint=self.fingerprint, code=self._code)
        if roaming and self.paired:
            payload["roaming"] = roaming
        self._show(json.dumps(payload, separators=(",", ":"), ensure_ascii=False))

    def expire(self, force=False):
        if self._code and (force or not self.active):
            self._code = ""
            self._show("")

    def pair(self, code):
        if (not self.active or not isinstance(code, str) or not code.isascii()
                or not secrets.compare_digest(self._code, code)):
            return None
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).digest()
        _atomic(self._file, digest)
        self._digest = digest
        self.expire(force=True)
        return token

    def authorized(self, header: str) -> bool:
        if not self.paired or not header.startswith("Bearer "):
            return False
        supplied = hashlib.sha256(header[7:].encode()).digest()
        return secrets.compare_digest(self._digest, supplied)

    def revoke(self):
        self._file.unlink(missing_ok=True)
        self._digest = None
        self.expire(force=True)
