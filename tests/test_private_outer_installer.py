import hashlib
import json
from pathlib import Path

import pytest
from test_private_player_carrier import authored as authored

from scripts import build_private_carrier_installer as installer


def test_unapproved_zip_is_rejected_before_writing(tmp_path):
    target = tmp_path / "never-created"
    with pytest.raises(ValueError, match="批准版本"):
        installer.unpack(b"not the approved outer ZIP", target)
    assert not target.exists()


def authored_zip(authored):
    info = authored.report["zip"]
    raw = Path(info["path"]).read_bytes()
    return raw, {
        "zip_sha256": hashlib.sha256(raw).hexdigest(),
        "manifest_sha256": authored.digest,
        "members": info["members"],
        "expanded_bytes": info["expanded_bytes"],
        "zip_bytes": len(raw),
    }


def test_unpack_and_repeated_build_preserve_existing_files(authored, tmp_path):
    raw, approval = authored_zip(authored)
    target = tmp_path / "payload"
    installer.unpack(raw, target, approval)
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
        installer.unpack(raw, target, approval)
    assert existing.read_bytes() == b"keep user files"
    with pytest.raises(FileExistsError):
        installer.build(Path(authored.report["zip"]["path"]), target, tmp_path / "unused-compiler")
    assert existing.read_bytes() == b"keep user files"


@pytest.mark.parametrize(
    "field", ["zip_sha256", "manifest_sha256", "zip_bytes", "members", "expanded_bytes"]
)
def test_individually_drifted_carrier_fields_are_rejected(authored, tmp_path, field):
    raw, approval = authored_zip(authored)
    approval[field] = ("f" * 64) if field.endswith("sha256") else approval[field] + 1
    with pytest.raises(ValueError):
        installer.unpack(raw, tmp_path / "unqualified", approval)


def test_committed_lock_must_match_acquisition_before_output_is_created(tmp_path):
    with pytest.raises(ValueError, match="材料锁"):
        installer.build(
            tmp_path / "old.zip",
            tmp_path / "missing-output",
            tmp_path / "unused",
            expected_lock_sha256="f" * 64,
        )
    assert not (tmp_path / "missing-output").exists()


def test_remote_identity_is_bound_to_the_approved_run_and_repository():
    _, lock = installer.material.read_lock()
    artifact = lock["artifact"]
    run = {
        "id": artifact["run_id"],
        "head_sha": artifact["head_sha"],
        "repository_id": artifact["repository_id"],
        "head_repository_id": artifact["repository_id"],
    }
    received = {
        "id": artifact["id"],
        "name": artifact["name"],
        "size_in_bytes": artifact["bytes"],
        "digest": "sha256:" + artifact["sha256"],
        "expired": False,
        "workflow_run": run,
    }
    installer.material.verify_artifact(lock, received)
    for key, replacement in [
        ("id", artifact["id"] + 1),
        ("name", artifact["name"] + "-other"),
        ("digest", "sha256:" + "0" * 64),
        ("expired", True),
        ("size_in_bytes", True),
        ("workflow_run", {**run, "id": run["id"] + 1}),
        ("workflow_run", {**run, "repository_id": run["repository_id"] + 1}),
        ("workflow_run", {**run, "head_repository_id": run["repository_id"] + 1}),
        ("workflow_run", {**run, "head_sha": "f" * 40}),
    ]:
        with pytest.raises(ValueError):
            installer.material.verify_artifact(lock, {**received, key: replacement})


def test_material_lock_rejects_duplicate_keys_and_non_exact_integer_limits(tmp_path, monkeypatch):
    raw, lock = installer.material.read_lock()
    file = tmp_path / "material-v1.json"
    monkeypatch.setattr(installer.material, "LOCK", file)
    file.write_bytes(
        raw.replace(b'"schema_version": 1', b'"schema_version": 1, "schema_version": 1')
    )
    with pytest.raises(ValueError):
        installer.material.read_lock()
    for value in (True, -1, 0, 2.5, installer.carrier.MAX_FILES + 1):
        changed = {**lock, "carrier": {**lock["carrier"], "members": value}}
        file.write_text(json.dumps(changed), encoding="utf-8")
        with pytest.raises(ValueError):
            installer.material.read_lock()
