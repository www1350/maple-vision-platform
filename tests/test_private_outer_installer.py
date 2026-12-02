import hashlib
from pathlib import Path

import pytest
from test_private_player_carrier import authored as authored

from scripts import build_private_carrier_installer as installer


def test_unapproved_zip_is_rejected_before_writing(tmp_path):
    target = tmp_path / "never-created"
    with pytest.raises(ValueError, match="批准版本"):
        installer.unpack(b"not the approved outer ZIP", target)
    assert not target.exists()


def test_unpack_and_repeated_build_preserve_existing_files(authored, tmp_path, monkeypatch):
    info = authored.report["zip"]
    raw = Path(info["path"]).read_bytes()
    monkeypatch.setattr(installer, "ZIP_SHA256", hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(installer, "MANIFEST_SHA256", authored.digest)
    monkeypatch.setattr(installer, "MEMBERS", info["members"])
    monkeypatch.setattr(installer, "EXPANDED_BYTES", info["expanded_bytes"])
    target = tmp_path / "payload"
    installer.unpack(raw, target)
    expected = {
        path.relative_to(authored.carrier): path.read_bytes()
        for path in authored.carrier.rglob("*")
        if path.is_file()
    }
    assert {
        path.relative_to(target): path.read_bytes() for path in target.rglob("*") if path.is_file()
    } == expected
    existing = target / "keep.txt"
    existing.write_bytes(b"keep user files")
    with pytest.raises(FileExistsError):
        installer.unpack(raw, target)
    assert existing.read_bytes() == b"keep user files"
    with pytest.raises(FileExistsError):
        installer.build(Path(info["path"]), target, tmp_path / "unused-compiler")
    assert existing.read_bytes() == b"keep user files"
