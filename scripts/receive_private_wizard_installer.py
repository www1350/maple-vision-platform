"""Fetch and verify the original hosted installer for the interactive Windows wizard gate."""

import argparse
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

if __package__:
    from . import prepare_private_carrier_materials as source
    from . import private_installer_material as material
    from . import private_player_carrier as carrier
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import prepare_private_carrier_materials as source
    import private_installer_material as material
    import private_player_carrier as carrier

ARTIFACT = {
    "repository_id": 1469916625,
    "run_id": 48467174510,
    "id": 16365095746,
    "name": "offline-installer-engineering-attempt-1",
    "head_sha": "ff03c18e750d13047977f6c795261981f0c8d9b2",
    "bytes": 100208431,
    "sha256": "36725bd0de8d7ad819f2de3b4a6be6539171383c4595b6c3a809a3b263dd11a2",
}
EXE = {
    "filename": "MapleVision-Offline-Setup.exe",
    "bytes": 99942607,
    "sha256": "48fff0fb0c9fe6d62e27ba4db8de9b7a20408b827488fe2c0245cc6d7150ce1e",
}


def extract(archive: Path, output: Path) -> dict:
    raw = carrier.read(archive, ARTIFACT["bytes"])
    carrier.require(
        len(raw) == ARTIFACT["bytes"] and hashlib.sha256(raw).hexdigest() == ARTIFACT["sha256"],
        "installer source archive identity differs",
    )
    lock_raw, lock = material.read_lock()
    with zipfile.ZipFile(io.BytesIO(raw)) as original:
        installer = original.read(EXE["filename"])
        build = carrier.json_object(original.read("installer-build.json"))
        native = json.loads(original.read("native-first-install.json").decode("utf-8-sig"))
    carrier.require(
        len(installer) == EXE["bytes"] and hashlib.sha256(installer).hexdigest() == EXE["sha256"],
        "original installer executable identity differs",
    )
    identity = lock["carrier"]
    carrier.require(
        all(build["installer"][key] == value for key, value in EXE.items())
        and build["approved_source_artifact"] == lock["artifact"]
        and build["material_lock_sha256"] == hashlib.sha256(lock_raw).hexdigest()
        and build["carrier_zip_sha256"] == identity["zip_sha256"]
        and build["carrier_manifest_sha256"] == identity["manifest_sha256"]
        and build["files"] == identity["members"]
        and build["expanded_bytes"] == identity["expanded_bytes"]
        and build["carrier_zip_bytes"] == identity["zip_bytes"],
        "installer build does not bind the approved offline carrier",
    )
    carrier.require(
        native["passed"] is True
        and native["same_closed_profile_reopened"] is True
        and native["shortcut_execution_verified"] is True
        and native["installer_source"] == ARTIFACT["head_sha"]
        and native["installer_sha256"] == EXE["sha256"]
        and native["carrier_manifest_sha256"] == identity["manifest_sha256"]
        and native["verified_carrier_files"] == identity["members"],
        "install and second-open Windows receipt does not bind the executable",
    )
    carrier.write_new(output / EXE["filename"], installer)
    return {
        "artifact": ARTIFACT,
        "installer": EXE,
        "carrier": identity,
        "material_lock_sha256": build["material_lock_sha256"],
    }


def receive(output: Path) -> None:
    output = carrier.plain(output, missing=True)
    output.mkdir()
    metadata = source.api_bytes(f"actions/artifacts/{ARTIFACT['id']}")
    material.verify_artifact({"artifact": ARTIFACT}, carrier.json_object(metadata))
    run = carrier.json_object(source.api_bytes(f"actions/runs/{ARTIFACT['run_id']}"))
    carrier.require(
        run["id"] == ARTIFACT["run_id"]
        and run["repository"]["id"] == ARTIFACT["repository_id"]
        and run["head_sha"] == ARTIFACT["head_sha"]
        and run["run_attempt"] == 1
        and run["path"] == ".github/workflows/private-outer-installer.yml"
        and run["event"] == "push"
        and run["status"] == "completed"
        and run["conclusion"] == "success",
        "expected the successful original Windows installer workflow",
    )
    archive = output / "original-actions.zip"
    source.download(ARTIFACT, archive)
    receipt = extract(archive, output)
    receipt["workflow"] = {
        key: run[key]
        for key in ("id", "head_sha", "run_attempt", "path", "event", "status", "conclusion")
    }
    carrier.write_new(output / "wizard-source.json", carrier.canonical(receipt))
    carrier.write_new(output / "github-artifact.json", metadata)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    try:
        receive(parser.parse_args().output)
    except Exception as error:
        raise SystemExit(source.error_summary(error)) from None
