import hashlib

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts import release_assets as assets


@pytest.fixture
def release(monkeypatch, tmp_path):
    private = Ed25519PrivateKey.generate()
    monkeypatch.setattr(assets.updates, "PUBLIC_KEY", private.public_key().public_bytes_raw().hex())
    raw = b"fixture"
    checksum = hashlib.sha256(raw).hexdigest()
    listing = f"{checksum}  AgentX.zip\n{checksum}  AgentX.ipa\n".encode()
    (tmp_path / "SHA256SUMS").write_bytes(listing)
    (tmp_path / "SHA256SUMS.sig").write_bytes(private.sign(listing))
    (tmp_path / "AgentX.zip").write_bytes(raw)
    return tmp_path


def test_partial_download_and_complete_publication(release):
    assert assets.verify(release) == ["AgentX.zip"]
    with pytest.raises(ValueError):
        assets.verify(release, all_required=True)
    (release / "AgentX.ipa").write_bytes(b"fixture")
    assert assets.verify(release, all_required=True) == ["AgentX.zip", "AgentX.ipa"]


def test_modified_installer_is_rejected(release):
    (release / "AgentX.zip").write_bytes(b"changed")
    with pytest.raises(ValueError):
        assets.verify(release)


def test_modified_listing_is_rejected(release):
    (release / "SHA256SUMS").write_bytes(b"")
    with pytest.raises(InvalidSignature):
        assets.verify(release)


def test_no_matching_files_is_not_success(release):
    (release / "AgentX.zip").rename(release / "other.zip")
    with pytest.raises(ValueError):
        assets.verify(release)
