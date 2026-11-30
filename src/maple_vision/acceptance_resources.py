"""Installed acceptance plan and observed local context, never release approval."""

from __future__ import annotations

import hashlib
import importlib.metadata
import io
import platform
import re
import stat
import zipfile
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import Any

from .catalog import canonical_json, strict_json
from .local_files import publish_new, read_regular

MAX_PLAN_BYTES = 256 * 1024
MAX_PACKAGE_BYTES = 64 * 1024 * 1024
MAX_PACKAGE_FILE_BYTES = 4 * 1024 * 1024
MAX_PACKAGE_FILES = 2048
MAX_BUNDLE_BYTES = 256 * 1024 * 1024
MAX_CONTEXT_BYTES = 2 * 1024 * 1024
_NAME = "maple-vision-platform"
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(label + " must be an object")
    return value


def _directory(path: Path) -> Path:
    path = path.absolute()
    for parent in (path, *path.parents):
        if parent.is_symlink() or parent.is_junction():
            raise ValueError("acceptance context cannot traverse links or junctions")
        if parent.exists() and not parent.is_dir():
            raise ValueError("acceptance context parent is not a directory")
    return path


def _relative(value: object) -> str:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError("context file requires a portable relative path")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(
            part in {".", ".."}
            or part.endswith((".", " "))
            or part.split(".", 1)[0].upper() in _RESERVED
            or any(ord(char) < 32 for char in part)
            for part in path.parts
        )
    ):
        raise ValueError("context file requires a portable relative path")
    return value


def _read(root: Path, relative: str, maximum: int) -> bytes:
    path = root / _relative(relative)
    _directory(path.parent)
    return read_regular(path, maximum, "acceptance context file")


def _package_root() -> Path:
    return _directory(Path(__file__).absolute().parent)


def _package_inventory() -> dict[str, dict[str, Any]]:
    root = _package_root()
    inventory: dict[str, dict[str, Any]] = {}
    total = 0
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.is_symlink() or path.is_junction():
            raise ValueError("installed package contains a link or junction")
        if path.is_dir():
            continue
        if "__pycache__" in relative.parts:
            cached = re.fullmatch(r"(.+)\.cpython-[0-9]+(?:\.opt-[0-9]+)?\.pyc", path.name)
            source = path.parent.parent / (cached[1] + ".py") if cached else None
            if (
                path.parent.name != "__pycache__"
                or not path.is_file()
                or source is None
                or not source.is_file()
                or source.is_symlink()
            ):
                raise ValueError("installed package contains an unexpected bytecode cache file")
            continue
        if not (
            path.suffix == ".py"
            or relative.as_posix() == "py.typed"
            or relative.parts[0] == "resources"
        ):
            raise ValueError("installed package contains an unrecognized file")
        raw = _read(root, relative.as_posix(), MAX_PACKAGE_FILE_BYTES)
        total += len(raw)
        if len(inventory) >= MAX_PACKAGE_FILES or total > MAX_PACKAGE_BYTES:
            raise ValueError("installed package exceeds the identity budget")
        inventory[relative.as_posix()] = {"bytes": len(raw), "sha256": _sha(raw)}
    if (
        "__init__.py" not in inventory
        or "resources/acceptance/user-acceptance-v1.json" not in inventory
    ):
        raise ValueError("installed package is missing its acceptance plan or entrypoint")
    return inventory


def materialize_packaged_plan(root: Path) -> Path:
    """Publish the installed plan once under its content identity, without a checkout."""
    raw = _read(_package_root(), "resources/acceptance/user-acceptance-v1.json", MAX_PLAN_BYTES)
    plan = _object(strict_json(raw.decode("utf-8")), "packaged acceptance plan")
    if plan.get("kind") != "user_acceptance_plan" or plan.get("plan_id") != "user-acceptance-v1":
        raise ValueError("unsupported packaged acceptance plan")
    directory = _directory(root / "plans")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (_sha(raw) + ".json")
    try:
        publish_new(target, raw, MAX_PLAN_BYTES, "packaged acceptance plan")
    except FileExistsError:
        if read_regular(target, MAX_PLAN_BYTES, "packaged acceptance plan") != raw:
            raise ValueError("materialized acceptance plan differs from its identity") from None
    return target


def _wheel_matches_installation(
    raw: bytes, version: str, inventory: dict[str, dict[str, Any]]
) -> None:
    prefix = f"maple_vision_platform-{version}.dist-info/"
    metadata_names = {
        prefix + name
        for name in ("METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD")
    }
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        if (
            not 1 <= len(members) <= MAX_PACKAGE_FILES
            or sum(x.file_size for x in members) > MAX_PACKAGE_BYTES
        ):
            raise ValueError("installed wheel exceeds the identity budget")
        names = [_relative(item.filename) for item in members]
        if len({name.casefold() for name in names}) != len(names) or any(
            item.is_dir() or item.flag_bits & 1 or stat.S_ISLNK(item.external_attr >> 16)
            for item in members
        ):
            raise ValueError("invalid installed wheel inventory")
        expected = {"maple_vision/" + name for name in inventory} | metadata_names
        if set(names) != expected:
            raise ValueError("installed wheel and current package inventories differ")
        for name, identity in inventory.items():
            content = archive.read("maple_vision/" + name)
            if len(content) != identity["bytes"] or _sha(content) != identity["sha256"]:
                raise ValueError("installed package differs from the recorded wheel")
        metadata = BytesParser().parsebytes(archive.read(prefix + "METADATA"))
        if metadata.get("Name") != _NAME or metadata.get("Version") != version:
            raise ValueError("installed wheel metadata differs from its package identity")


def _installed_bundle(
    root: Path, inventory: dict[str, dict[str, Any]], version: str | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Check local byte correspondence, not publisher identity or release qualification."""
    root = _directory(root)
    manifest_raw = _read(root, "manifest.json", MAX_CONTEXT_BYTES)
    installed_raw = _read(root, "installation.json", MAX_CONTEXT_BYTES)
    manifest = _object(strict_json(manifest_raw.decode("utf-8")), "bundle manifest")
    installation = _object(strict_json(installed_raw.decode("utf-8")), "installation receipt")
    if (
        type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != 1
        or manifest.get("kind") != "maple_player_preview"
        or manifest.get("scope") != "project_owned_synthetic_practice"
        or manifest.get("target_platform") != "Windows"
        or manifest.get("real_client_execution") is not False
    ):
        raise ValueError("unsupported installed bundle scope")
    package = _object(manifest.get("package"), "bundle package")
    source = _object(manifest.get("source_checkout"), "bundle source")
    if (
        set(package) != {"name", "version", "wheel", "wheel_sha256"}
        or package["name"] != _NAME
        or not isinstance(package["version"], str)
        or re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", package["version"]) is None
        or package["version"] != version
        or not isinstance(package["wheel_sha256"], str)
        or _SHA.fullmatch(package["wheel_sha256"]) is None
        or set(source) != {"commit", "tree", "tracked_dirty"}
        or source["tracked_dirty"] is not False
        or any(
            not isinstance(source[key], str) or re.fullmatch(r"[0-9a-f]{40}", source[key]) is None
            for key in ("commit", "tree")
        )
        or type(installation.get("schema_version")) is not int
        or installation["schema_version"] != 1
        or installation.get("installed") is not True
        or installation.get("scope") != manifest["scope"]
        or installation.get("package") != package
        or installation.get("source_checkout") != source
    ):
        raise ValueError("installed package, source or receipt identity differs")
    wheel_name = _relative(package["wheel"])
    if wheel_name != f"wheel/maple_vision_platform-{version}-py3-none-any.whl":
        raise ValueError("unsupported recorded wheel path")
    records = manifest.get("files")
    if not isinstance(records, list) or not 1 <= len(records) <= 128:
        raise ValueError("invalid bundle file inventory")
    captured: dict[str, bytes] = {}
    folded: set[str] = set()
    total = 0
    for value in records:
        record = _object(value, "bundle file")
        if set(record) != {"path", "bytes", "sha256"}:
            raise ValueError("invalid bundle file fields")
        name = _relative(record["path"])
        if name.casefold() in folded or name in {"manifest.json", "installation.json"}:
            raise ValueError("duplicate or self-referential bundle file")
        folded.add(name.casefold())
        if type(record["bytes"]) is not int or not 0 <= record["bytes"] <= MAX_BUNDLE_BYTES:
            raise ValueError("invalid bundle file size")
        total += record["bytes"]
        if total > MAX_BUNDLE_BYTES:
            raise ValueError("bundle exceeds the identity budget")
        content = _read(root, name, min(record["bytes"], MAX_PACKAGE_BYTES))
        if len(content) != record["bytes"] or _sha(content) != record["sha256"]:
            raise ValueError("installed bundle file changed")
        captured[name] = content
    if wheel_name not in captured or _sha(captured[wheel_name]) != package["wheel_sha256"]:
        raise ValueError("recorded wheel is missing or changed")
    try:
        _wheel_matches_installation(captured[wheel_name], package["version"], inventory)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise ValueError("recorded installed wheel is invalid") from exc
    if (
        _read(root, "manifest.json", MAX_CONTEXT_BYTES) != manifest_raw
        or _read(root, "installation.json", MAX_CONTEXT_BYTES) != installed_raw
        or _package_inventory() != inventory
        or any(
            _read(root, name, min(len(raw), MAX_PACKAGE_BYTES)) != raw
            for name, raw in captured.items()
        )
    ):
        raise ValueError("installed context changed while being captured")
    identity = {
        "name": PurePosixPath(wheel_name).name,
        "sha256": _sha(captured[wheel_name]),
        "bytes": len(captured[wheel_name]),
    }
    observed = {
        "scope": manifest["scope"],
        "manifest_sha256": _sha(manifest_raw),
        "installation_sha256": _sha(installed_raw),
        "source_checkout": source,
        "source_identity_origin": "local_manifest_claim_with_package_bytes_bound",
        "wheel": identity,
        "installed_files_match_wheel": True,
        "file_inventory_scope": "source_and_resources_excluding_generated_bytecode_cache",
        "publisher_authentication": "not_established",
        "release_qualification": "not_established",
        "real_client_execution": False,
    }
    return observed, identity


def observed_binding(plan: dict[str, Any], *, bundle_root: Path | None = None) -> dict[str, Any]:
    """Observe stable local facts; missing release, support, window and keys stay unknown."""
    release = _object(
        strict_json(canonical_json(plan["release_configuration"])), "release configuration"
    )
    # Intended plan identities are not observations of this installation.
    # Only a checked local bundle may fill the two fields below.
    release["source_commit"] = None
    release["package_identity"] = None
    inventory = _package_inventory()
    try:
        version: str | None = importlib.metadata.version(_NAME)
    except importlib.metadata.PackageNotFoundError:
        version = None
    environment: dict[str, Any] = {
        "observation_scope": "local_runtime_only",
        "os": {
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
        },
        "python": {
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
        },
        "package": {
            "name": _NAME,
            "version": version,
            "fingerprint_sha256": _sha(canonical_json(inventory).encode("utf-8")),
            "file_count": len(inventory),
            "bytes": sum(row["bytes"] for row in inventory.values()),
        },
        "installation": None,
    }
    if bundle_root is not None:
        observed, identity = _installed_bundle(bundle_root, inventory, version)
        environment["installation"] = observed
        release["source_commit"] = observed["source_checkout"]["commit"]
        release["package_identity"] = identity
    # An engineering bundle is not an identified, qualified final release.
    release["release_id"] = None
    return {
        "release_configuration": release,
        "environment": environment,
        "support_combination": None,
        "window_identity": None,
        "key_profile": None,
    }
