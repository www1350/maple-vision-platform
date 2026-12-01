"""Authored manifest checks; no installation or native execution is claimed."""

import hashlib
import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPERS = {
    "Manage-Versions.cmd",
    "manage.py",
    "manager_ui.py",
    "manager_storage.py",
    "manager_runtime.py",
    "version_manager.py",
    "managed_server.py",
}
CONTRACT = {
    "schema_version": 1,
    "entrypoint": "Manage-Versions.cmd",
    "scope": "managed_project_owned_preview",
    "manager_runtime": "base_python_3.12_tk",
    "data_strategy": "separate_workspace_generations",
}


def common():
    spec = importlib.util.spec_from_file_location(
        "authored_manager_bundle_common", ROOT / "scripts/player_preview/preview_common.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def legacy_bundle(tmp_path):
    archive_path = ROOT / "tests/fixtures/releases/MapleVision-0.13.0-A.zip"
    assert hashlib.sha256(archive_path.read_bytes()).hexdigest() == (
        "6b7ffbc59af9410f1207221fa6493f5a8ae3444182ddce2b063cf6bc1c0e4ea4"
    )
    with zipfile.ZipFile(archive_path) as archive:
        archive.extractall(tmp_path)
    return tmp_path


def write_manifest(root, manifest):
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def authored_manager_bundle(root):
    manifest = json.loads((root / "manifest.json").read_bytes())
    manifest["version_manager"] = dict(CONTRACT)
    for name in sorted(HELPERS):
        raw = b"# Authored helper placeholder, never executed or installed.\n"
        (root / name).write_bytes(raw)
        manifest["files"].append(
            {"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        )
    write_manifest(root, manifest)
    return manifest


def test_original_a_remains_readable_without_advertising_new_manager(legacy_bundle):
    manifest = common().verify_bundle(legacy_bundle)
    assert manifest["package"]["version"] == "0.13.0"
    assert "version_manager" not in manifest


@pytest.mark.parametrize("version", ["0.13.0", "0.14.0"])
def test_complete_authored_manager_inventory_is_accepted(legacy_bundle, version):
    expected = authored_manager_bundle(legacy_bundle)
    expected["package"]["version"] = version
    write_manifest(legacy_bundle, expected)
    assert common().verify_bundle(legacy_bundle) == expected


@pytest.mark.parametrize("version", ["0.14.0", "0.15.0"])
def test_declared_new_release_cannot_drop_the_entire_manager_contract(legacy_bundle, version):
    manifest = json.loads((legacy_bundle / "manifest.json").read_bytes())
    # A malformed metadata claim, not an alternate version or an installed B.
    manifest["package"]["version"] = version
    write_manifest(legacy_bundle, manifest)
    with pytest.raises(ValueError, match="manager"):
        common().verify_bundle(legacy_bundle)


@pytest.mark.parametrize("missing", sorted(HELPERS))
def test_advertised_manager_rejects_omitted_file_even_with_rewritten_inventory(
    legacy_bundle, missing
):
    manifest = authored_manager_bundle(legacy_bundle)
    manifest["files"] = [item for item in manifest["files"] if item["path"] != missing]
    (legacy_bundle / missing).unlink()
    write_manifest(legacy_bundle, manifest)
    with pytest.raises(ValueError, match="manager"):
        common().verify_bundle(legacy_bundle)


@pytest.mark.parametrize("mutation", ["missing_contract", "boolean_schema", "wrong_entrypoint"])
def test_manager_files_require_explicit_supported_contract(legacy_bundle, mutation):
    manifest = authored_manager_bundle(legacy_bundle)
    if mutation == "missing_contract":
        del manifest["version_manager"]
    elif mutation == "boolean_schema":
        manifest["version_manager"]["schema_version"] = True
    else:
        manifest["version_manager"]["entrypoint"] = "start.py"
    write_manifest(legacy_bundle, manifest)
    with pytest.raises(ValueError, match="manager"):
        common().verify_bundle(legacy_bundle)


MAINTENANCE_CONTRACT = {
    "schema_version": 1,
    "entrypoint": "Manage-Versions.cmd",
    "operation": "remove_installed_environment_preserve_data",
    "ownership": "installation_time_file_inventory",
    "reinstall": "new_environment_from_original_package",
}


def authored_maintenance_bundle(root):
    manifest = authored_manager_bundle(root)
    manifest["package"]["version"] = "0.15.0"
    manifest["version_maintenance"] = dict(MAINTENANCE_CONTRACT)
    raw = b"# Authored maintenance placeholder, never executed or installed.\n"
    (root / "manager_programs.py").write_bytes(raw)
    manifest["files"].append(
        {
            "path": "manager_programs.py",
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    )
    write_manifest(root, manifest)
    return manifest


def test_complete_authored_maintenance_inventory_is_accepted(legacy_bundle):
    expected = authored_maintenance_bundle(legacy_bundle)
    assert common().verify_bundle(legacy_bundle) == expected


@pytest.mark.parametrize(
    "mutation",
    ["missing_contract", "missing_helper", "boolean_schema", "wrong_operation", "entire_contract"],
)
def test_maintenance_contract_cannot_be_omitted_or_rewritten(legacy_bundle, mutation):
    manifest = authored_maintenance_bundle(legacy_bundle)
    if mutation in {"missing_contract", "entire_contract"}:
        del manifest["version_maintenance"]
    elif mutation == "boolean_schema":
        manifest["version_maintenance"]["schema_version"] = True
    elif mutation == "wrong_operation":
        manifest["version_maintenance"]["operation"] = "delete_data"
    if mutation in {"missing_helper", "entire_contract"}:
        manifest["files"] = [
            item for item in manifest["files"] if item["path"] != "manager_programs.py"
        ]
        (legacy_bundle / "manager_programs.py").unlink()
    write_manifest(legacy_bundle, manifest)
    with pytest.raises(ValueError, match="maintenance"):
        common().verify_bundle(legacy_bundle)


def authored_private_bundle(root):
    manifest = authored_maintenance_bundle(root)
    manifest["private_offline_installation"] = dict(common().PRIVATE_INSTALLATION_CONTRACT)
    for name in sorted(common()._PRIVATE_INSTALLATION_HELPERS):
        raw = b"# Authored private helper placeholder, never imported.\n"
        (root / name).write_bytes(raw)
        manifest["files"].append(
            {"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        )
    write_manifest(root, manifest)
    return manifest


def test_optional_private_mode_has_complete_explicit_contract_and_helpers(legacy_bundle):
    expected = authored_private_bundle(legacy_bundle)
    assert common().verify_bundle(legacy_bundle) == expected


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_contract",
        "missing_dependency_helper",
        "missing_runtime_helper",
        "boolean_schema",
        "boolean_dependency_schema",
        "network_fallback",
    ],
)
def test_private_mode_contract_cannot_be_partial_or_weakened(legacy_bundle, mutation):
    manifest = authored_private_bundle(legacy_bundle)
    if mutation == "missing_contract":
        del manifest["private_offline_installation"]
    elif mutation.startswith("missing_"):
        name = (
            "manager_dependencies.py"
            if mutation == "missing_dependency_helper"
            else "manager_private_installation.py"
        )
        manifest["files"] = [item for item in manifest["files"] if item["path"] != name]
    elif mutation == "boolean_schema":
        manifest["private_offline_installation"]["schema_version"] = True
    elif mutation == "boolean_dependency_schema":
        manifest["private_offline_installation"]["dependency_materials_schema"] = True
    else:
        manifest["private_offline_installation"]["automatic_network_fallback"] = True
    write_manifest(legacy_bundle, manifest)
    with pytest.raises(ValueError, match="private offline"):
        common().verify_bundle(legacy_bundle)
