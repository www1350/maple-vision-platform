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
    "run_id": 48396665071,
    "id": 16332776325,
    "name": "offline-installer-engineering-attempt-1",
    "head_sha": "f3edd6a3f9c49ba2bd663a0c4697af54da122d5c",
    "bytes": 100084357,
    "sha256": "d817ad39a25f994a6a4a1dfda8d52918bdfcebc8013e7b3991175c35761406d6",
}
EXE = {
    "filename": "MapleVision-Offline-Setup.exe",
    "bytes": 99815091,
    "sha256": "6e4810eb0a5c790dd8ee475a6fb8708dd5460f097bab36d823432e35bb7b76d7",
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
