import hashlib
import io
import json
import zipfile

import pytest

from scripts import receive_private_wizard_installer as wizard


def wire(monkeypatch, fault):
    exe = b"authored wizard executable"
    ident = dict(wizard.EXE, bytes=len(exe), sha256=hashlib.sha256(exe).hexdigest())
    monkeypatch.setattr(wizard, "EXE", ident)
    lock_raw, lock = wizard.material.read_lock()
    carrier = lock["carrier"]
    native = {
        "passed": True,
        "same_closed_profile_reopened": fault != "no_reopen",
        "shortcut_execution_verified": True,
        "installer_source": wizard.ARTIFACT["head_sha"],
        "installer_sha256": ident["sha256"],
        "carrier_manifest_sha256": carrier["manifest_sha256"],
        "verified_carrier_files": carrier["members"],
    }
    build = {
        "installer": ident,
        "approved_source_artifact": lock["artifact"],
        "material_lock_sha256": hashlib.sha256(lock_raw).hexdigest(),
        "carrier_zip_sha256": carrier["zip_sha256"],
        "carrier_manifest_sha256": "bad" if fault == "old_carrier" else carrier["manifest_sha256"],
        "files": carrier["members"],
        "expanded_bytes": carrier["expanded_bytes"],
        "carrier_zip_bytes": carrier["zip_bytes"],
    }
    dest = io.BytesIO()
    with zipfile.ZipFile(dest, "w") as archive:
        archive.writestr(ident["filename"], b"changed" if fault == "bad_exe" else exe)
        archive.writestr("installer-build.json", json.dumps(build))
        archive.writestr("native-first-install.json", json.dumps(native))
    raw = dest.getvalue()
    artifact = dict(wizard.ARTIFACT, bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(wizard, "ARTIFACT", artifact)
    run = {
        "id": artifact["run_id"],
        "head_sha": artifact["head_sha"],
        "repository_id": artifact["repository_id"],
        "head_repository_id": artifact["repository_id"],
        "repository": {"id": artifact["repository_id"]},
        "run_attempt": 1,
        "path": ".github/workflows/private-outer-installer.yml",
        "event": "push",
        "status": "completed",
        "conclusion": "failure" if fault == "failed_ci" else "success",
    }
    metadata = {
        "id": artifact["id"],
        "name": artifact["name"],
        "expired": False,
        "size_in_bytes": len(raw),
        "digest": "sha256:" + artifact["sha256"],
        "workflow_run": run.copy(),
    }
    if fault == "wrong_repository":
        metadata["workflow_run"]["repository_id"] += 1
    monkeypatch.setattr(
        wizard.source,
        "api_bytes",
        lambda path: json.dumps(metadata if "artifacts/" in path else run).encode(),
    )
    monkeypatch.setattr(
        wizard.source,
        "download",
        lambda _, path: path.write_bytes(raw[:-1] + b"?" if fault == "bad_archive" else raw),
    )
    return exe


@pytest.mark.parametrize(
    "fault", ["wrong_repository", "failed_ci", "bad_archive", "bad_exe", "no_reopen", "old_carrier"]
)
def test_mismatched_original_source_cannot_publish_an_exe(tmp_path, monkeypatch, fault):
    wire(monkeypatch, fault)
    output = tmp_path / "new"
    with pytest.raises(ValueError):
        wizard.receive(output)
    assert not (output / wizard.EXE["filename"]).exists()


def test_source_receipt_matches_exact_written_exe_and_never_reuses_an_output(tmp_path, monkeypatch):
    expected = wire(monkeypatch, None)
    output = tmp_path / "verified"
    wizard.receive(output)
    assert (output / wizard.EXE["filename"]).read_bytes() == expected
    receipt = json.loads((output / "wizard-source.json").read_bytes())
    assert receipt["artifact"] == wizard.ARTIFACT and receipt["installer"] == wizard.EXE
    assert receipt["workflow"]["conclusion"] == "success"
    with pytest.raises(FileExistsError):
        wizard.receive(output)
