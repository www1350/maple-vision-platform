"""Standard-library integrity checks shared by the extracted preview helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath

MAX_PAYLOAD_BYTES = 256 * 1024 * 1024
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{index}" for prefix in ("COM", "LPT") for index in range(1, 10)
}
VERSION_MANAGER_CONTRACT = {
    "schema_version": 1,
    "entrypoint": "Manage-Versions.cmd",
    "scope": "managed_project_owned_preview",
    "manager_runtime": "base_python_3.12_tk",
    "data_strategy": "separate_workspace_generations",
}
VERSION_MAINTENANCE_CONTRACT = {
    "schema_version": 1,
    "entrypoint": "Manage-Versions.cmd",
    "operation": "remove_installed_environment_preserve_data",
    "ownership": "installation_time_file_inventory",
    "reinstall": "new_environment_from_original_package",
}
LEGACY_PREVIEW_IMPORT_CONTRACT = {
    "schema_version": 1,
    "entrypoint": "Manage-Versions.cmd",
    "operation": "explicit_legacy_preview_data_copy",
    "source_lease": "existing_owner_database_shared_lock",
    "target": "new_workspace_generation",
    "source_normal_snapshot": False,
    "tasks_automatically_started": False,
}
PRIVATE_INSTALLATION_CONTRACT = {
    "schema_version": 1,
    "mode": "explicit_private_runtime_offline",
    "runtime_candidate": "private-cpython-3.12.16-windows-amd64-v1",
    "dependency_materials_schema": 1,
    "automatic_network_fallback": False,
}
_PRIVATE_INSTALLATION_HELPERS = {"manager_dependencies.py", "manager_private_installation.py"}
_LEGACY_IMPORT_HELPERS = {"manager_legacy.py"}
_MAINTENANCE_HELPERS = {"manager_programs.py"}
_MANAGER_HELPERS = {
    "Manage-Versions.cmd",
    "manage.py",
    "manager_ui.py",
    "manager_storage.py",
    "manager_runtime.py",
    "version_manager.py",
    "managed_server.py",
}


def relative_path(value: object) -> str:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError("Bundle paths must be portable relative paths")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or str(path) != value
        or any(
            part in {".", ".."}
            or part.endswith((".", " "))
            or part.split(".", 1)[0].upper() in _RESERVED
            or any(ord(char) < 32 for char in part)
            for part in path.parts
        )
    ):
        raise ValueError("Bundle paths must be portable relative paths")
    return value


def regular_file(root: Path, relative: str) -> Path:
    path = root / relative_path(relative)
    for parent in (root, *path.relative_to(root).parents):
        candidate = parent if parent == root else root / parent
        if candidate.is_symlink() or getattr(candidate, "is_junction", lambda: False)():
            raise ValueError("Bundle files must not cross links or junctions")
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing regular bundle file: {relative}")
    return path


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path, *, maximum: int = 4 * 1024 * 1024) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("Expected a bounded regular JSON file")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    value = json.loads(path.read_bytes(), object_pairs_hook=unique, parse_constant=invalid)
    if not isinstance(value, dict):
        raise ValueError("JSON must contain an object")
    return value


def verify_bundle(root: Path) -> dict:
    """Verify internal hashes; the manifest is not a publisher signature."""
    root = root.absolute()
    manifest = read_json(regular_file(root, "manifest.json"))
    if (
        type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != 1
        or manifest.get("kind") != "maple_player_preview"
        or manifest.get("scope") != "project_owned_synthetic_practice"
        or manifest.get("target_platform") != "Windows"
        or manifest.get("real_client_execution") is not False
        or manifest.get("prerequisites")
        != {
            "python": "3.12",
            "python_bits": 64,
            "tk_required": True,
            "dependency_install_requires_network": True,
        }
    ):
        raise ValueError("Unsupported preview manifest or scope")
    records = manifest.get("files")
    if not isinstance(records, list) or not 1 <= len(records) <= 128:
        raise ValueError("Invalid preview file inventory")
    names = set()
    total = 0
    for item in records:
        if not isinstance(item, dict) or set(item) != {"path", "bytes", "sha256"}:
            raise ValueError("Invalid preview file record")
        name = relative_path(item["path"])
        if name == "manifest.json" or name.casefold() in names:
            raise ValueError("Duplicate or self-referential preview file")
        names.add(name.casefold())
        if (
            type(item["bytes"]) is not int
            or not 0 <= item["bytes"] <= MAX_PAYLOAD_BYTES
            or not isinstance(item["sha256"], str)
            or _SHA.fullmatch(item["sha256"]) is None
        ):
            raise ValueError("Invalid preview file size or hash")
        total += item["bytes"]
        if total > MAX_PAYLOAD_BYTES:
            raise ValueError("Preview payload exceeds the byte budget")
        path = regular_file(root, name)
        if path.stat().st_size != item["bytes"] or file_hash(path) != item["sha256"]:
            raise ValueError(f"Preview file changed: {name}")
    package = manifest.get("package")
    if (
        not isinstance(package, dict)
        or set(package) != {"name", "version", "wheel", "wheel_sha256"}
        or package["name"] != "maple-vision-platform"
        or not isinstance(package["version"], str)
        or not isinstance(package["wheel"], str)
        or package["wheel"].casefold() not in names
    ):
        raise ValueError("Invalid preview package identity")
    wheel = regular_file(root, package["wheel"])
    if wheel.suffix != ".whl" or file_hash(wheel) != package["wheel_sha256"]:
        raise ValueError("Preview wheel identity differs")
    required = {
        "install.py",
        "start.py",
        "preview_common.py",
        "Install-Maple.cmd",
        "Start-Workbench.cmd",
        "Start-Practice.cmd",
        "README.txt",
        "requirements-player.txt",
        "requirements-runtime.txt",
        "requirements-workbench.txt",
        "acceptance/wheel-smoke.json",
    }
    if not {name.casefold() for name in required} <= names:
        raise ValueError("Preview is missing an installer, launcher or acceptance input")
    manager_names = {name.casefold() for name in _MANAGER_HELPERS}
    maintenance_names = {name.casefold() for name in _MAINTENANCE_HELPERS}
    legacy_names = {name.casefold() for name in _LEGACY_IMPORT_HELPERS}
    private_names = {name.casefold() for name in _PRIVATE_INSTALLATION_HELPERS}
    if (
        package["version"] in {"0.14.0", "0.15.0", "0.16.0"}
        or "version_manager" in manifest
        or "version_maintenance" in manifest
        or "legacy_preview_import" in manifest
        or names & (manager_names | maintenance_names | legacy_names)
    ):
        manager = manifest.get("version_manager")
        if (
            not isinstance(manager, dict)
            or type(manager.get("schema_version")) is not int
            or manager != VERSION_MANAGER_CONTRACT
            or not manager_names <= names
        ):
            raise ValueError("Unsupported or incomplete version manager contract and helpers")
    if (
        package["version"] in {"0.15.0", "0.16.0"}
        or "version_maintenance" in manifest
        or "legacy_preview_import" in manifest
        or names & (maintenance_names | legacy_names)
    ):
        maintenance = manifest.get("version_maintenance")
        if (
            not isinstance(maintenance, dict)
            or type(maintenance.get("schema_version")) is not int
            or maintenance != VERSION_MAINTENANCE_CONTRACT
            or not maintenance_names <= names
        ):
            raise ValueError("Unsupported or incomplete version maintenance contract and helper")
    if (
        package["version"] == "0.16.0"
        or "legacy_preview_import" in manifest
        or names & legacy_names
    ):
        legacy = manifest.get("legacy_preview_import")
        if (
            not isinstance(legacy, dict)
            or type(legacy.get("schema_version")) is not int
            or legacy != LEGACY_PREVIEW_IMPORT_CONTRACT
            or legacy.get("source_normal_snapshot") is not False
            or legacy.get("tasks_automatically_started") is not False
            or not legacy_names <= names
        ):
            raise ValueError("Unsupported or incomplete legacy preview import contract and helper")
    if "private_offline_installation" in manifest or names & private_names:
        private = manifest.get("private_offline_installation")
        if (
            not isinstance(private, dict)
            or type(private.get("schema_version")) is not int
            or type(private.get("dependency_materials_schema")) is not int
            or private != PRIVATE_INSTALLATION_CONTRACT
            or private.get("automatic_network_fallback") is not False
            or not private_names <= names
            or not manager_names <= names
        ):
            raise ValueError("Unsupported or incomplete private offline installation contract")
    source = manifest.get("source_checkout")
    if (
        not isinstance(source, dict)
        or set(source) != {"commit", "tree", "tracked_dirty"}
        or source["tracked_dirty"] is not False
        or any(
            not isinstance(source[key], str)
            or re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", source[key]) is None
            for key in ("commit", "tree")
        )
    ):
        raise ValueError("Invalid preview source identity")
    return manifest


def clean_environment() -> dict[str, str]:
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONUTF8"] = "1"
    environment["ORT_DISABLE_TELEMETRY"] = "1"
    return environment
