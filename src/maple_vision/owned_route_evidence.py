"""Immutable producer identity and sealed inventory for owned live routes.

The manifest covers bytes emitted by ``OwnedLiveRouteExecution`` only.  A UI
may later add presentation files below ``derived/``; those files are outside
the sealed execution and cannot change its attempt identity or result.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath
from typing import Any

from .catalog import canonical_json, strict_json
from .local_files import read_regular

MAX_MANIFEST_BYTES = 4 << 20
MAX_FILE_BYTES = 64 << 20
MAX_TOTAL_BYTES = 512 << 20
MAX_FILES = 4096

_ATTEMPT_ID = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_FRAME = re.compile(r"frames/[0-9]{6}\.png")
_TERMINAL_STATUSES = {"completed", "taken_over", "failed", "stopped"}
_REQUIRED_FILES = {
    "attempt.json",
    "initial-state.json",
    "runtime-config.json",
    "map-pack.json",
    "class-package.json",
    "input-bindings.json",
    "input-binding-confirmation.json",
    "trace.jsonl",
    "final.png",
    "final-state.json",
    "preview.gif",
    "summary.json",
    "player-review.json",
}

PRODUCER = {
    "kind": "owned_live_route_execution",
    "scope": "project_owned_live_synthetic_route",
    "surface": "project_owned_window_or_headless_test",
    "real_client_result": False,
}
_DERIVED_NAMESPACE = {"path": "derived", "part_of_sealed_execution": False}
_ZERO_OPERATIONS = {
    "simulator_runs": 0,
    "replays": 0,
    "reinference_runs": 0,
    "model_calls": 0,
    "game_inputs": 0,
}


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _strict_equal(actual: object, expected: object) -> bool:
    try:
        return canonical_json(actual) == canonical_json(expected)
    except ValueError:
        return False


def _attempt_id(value: object) -> str:
    if not isinstance(value, str) or _ATTEMPT_ID.fullmatch(value) is None:
        raise ValueError("invalid owned live route attempt identity")
    return value


def _relative(value: object) -> str:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 240:
        raise ValueError("invalid owned live route evidence path")
    if "\\" in value or value != PurePosixPath(value).as_posix():
        raise ValueError("invalid owned live route evidence path")
    path = PurePosixPath(value)
    if path.is_absolute() or "." in path.parts or ".." in path.parts:
        raise ValueError("invalid owned live route evidence path")
    return value


def _strict_object(raw: bytes, label: str) -> dict[str, Any]:
    try:
        value = strict_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"owned live route {label} is not strict UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ValueError(f"owned live route {label} must be an object")
    return value


def _file(root: Path, relative: str, limit: int = MAX_FILE_BYTES) -> bytes:
    path = root / relative
    if path.parent.is_symlink() or path.resolve().parent != path.parent.resolve():
        raise ValueError("owned live route evidence path crosses a linked directory")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("owned live route evidence path escapes its execution")
    return read_regular(path, limit, "owned live route evidence")


def write_attempt_identity(root: Path, attempt_id: str) -> None:
    """Persist the stable identity before the first route decision."""

    attempt_id = _attempt_id(attempt_id)
    value = {
        "schema_version": 1,
        "kind": "owned_live_route_attempt",
        "attempt_id": attempt_id,
        "producer": PRODUCER,
        "attempt_denominator_contribution": 1,
    }
    (root / "attempt.json").write_text(canonical_json(value) + "\n", encoding="utf-8")


def seal_owned_live_route(root: Path, attempt_id: str, status: str) -> dict[str, Any]:
    """Create a complete inventory of the immutable execution namespace."""

    attempt_id = _attempt_id(attempt_id)
    if status not in _TERMINAL_STATUSES:
        raise ValueError("owned live route evidence requires a terminal status")
    if (root / "evidence-manifest.json").exists():
        raise FileExistsError("owned live route evidence is already sealed")
    if (root / "derived").exists():
        raise ValueError("derived presentation files cannot precede execution sealing")

    paths: list[Path] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise ValueError(f"owned live route evidence cannot contain a symlink: {relative}")
        if path.is_dir():
            if relative != "frames":
                raise ValueError(
                    f"owned live route evidence has an undeclared directory: {relative}"
                )
            continue
        paths.append(path)
    if len(paths) > MAX_FILES:
        raise ValueError("owned live route evidence has too many files")

    inventory: list[dict[str, Any]] = []
    total = 0
    for path in paths:
        relative = _relative(path.relative_to(root).as_posix())
        raw = _file(root, relative)
        total += len(raw)
        if total > MAX_TOTAL_BYTES:
            raise ValueError("owned live route evidence exceeds its total byte limit")
        inventory.append({"path": relative, "sha256": _sha(raw), "bytes": len(raw)})

    names = {item["path"] for item in inventory}
    if not _REQUIRED_FILES <= names or any(
        name not in _REQUIRED_FILES and _FRAME.fullmatch(name) is None for name in names
    ):
        raise ValueError("owned live route execution inventory is incomplete or malformed")

    payload: dict[str, Any] = {
        "schema_version": 1,
        "kind": "owned_live_route_evidence_manifest",
        "attempt_id": attempt_id,
        "producer": PRODUCER,
        "status": status,
        "files": inventory,
        "file_count": len(inventory),
        "total_bytes": total,
        "derived_namespace": _DERIVED_NAMESPACE,
        "operations_performed_by_sealing": _ZERO_OPERATIONS,
    }
    payload["integrity"] = {
        "algorithm": "sha256",
        "manifest_sha256": _sha(canonical_json(payload).encode("utf-8")),
    }
    (root / "evidence-manifest.json").write_text(canonical_json(payload) + "\n", encoding="utf-8")
    return payload


def verify_owned_live_route_evidence(root: Path) -> dict[str, Any]:
    """Passively verify producer identity, exact inventory, and saved bytes."""

    root = Path(root).absolute()
    if root.is_symlink() or not root.is_dir():
        raise ValueError("owned live route evidence root must be a real local directory")
    root = root.resolve()
    manifest_raw = read_regular(
        root / "evidence-manifest.json", MAX_MANIFEST_BYTES, "owned route manifest"
    )
    manifest = _strict_object(manifest_raw, "manifest")
    integrity = manifest.get("integrity")
    payload = {key: value for key, value in manifest.items() if key != "integrity"}
    if (
        type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != 1
        or manifest.get("kind") != "owned_live_route_evidence_manifest"
        or not _strict_equal(manifest.get("producer"), PRODUCER)
        or manifest.get("status") not in _TERMINAL_STATUSES
        or not isinstance(integrity, dict)
        or integrity.get("algorithm") != "sha256"
        or not isinstance(integrity.get("manifest_sha256"), str)
        or _DIGEST.fullmatch(integrity["manifest_sha256"]) is None
        or _sha(canonical_json(payload).encode("utf-8")) != integrity["manifest_sha256"]
        or not _strict_equal(manifest.get("operations_performed_by_sealing"), _ZERO_OPERATIONS)
    ):
        raise ValueError("invalid owned live route evidence manifest")
    attempt_id = _attempt_id(manifest.get("attempt_id"))
    inventory = manifest.get("files")
    if not isinstance(inventory, list) or not inventory or len(inventory) > MAX_FILES:
        raise ValueError("invalid owned live route evidence inventory")

    declared: set[str] = set()
    total = 0
    for item in inventory:
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "bytes"}:
            raise ValueError("invalid owned live route evidence file entry")
        relative = _relative(item["path"])
        digest = item["sha256"]
        size = item["bytes"]
        if (
            relative in declared
            or not isinstance(digest, str)
            or _DIGEST.fullmatch(digest) is None
            or type(size) is not int
            or size < 0
        ):
            raise ValueError("invalid owned live route evidence file entry")
        raw = _file(root, relative)
        if (_sha(raw), len(raw)) != (digest, size):
            raise ValueError("owned live route sealed file changed")
        declared.add(relative)
        total += len(raw)
        if total > MAX_TOTAL_BYTES:
            raise ValueError("owned live route evidence exceeds its total byte limit")

    if not _REQUIRED_FILES <= declared or any(
        name not in _REQUIRED_FILES and _FRAME.fullmatch(name) is None for name in declared
    ):
        raise ValueError("owned live route execution inventory is incomplete or malformed")

    actual: set[str] = set()
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        if relative == "derived":
            if path.is_symlink() or not path.is_dir():
                raise ValueError("owned live route derived namespace must be a real directory")
            continue
        if relative.startswith("derived/"):
            if path.is_symlink():
                raise ValueError("owned live route derived namespace contains a symlink")
            continue
        if path.is_symlink():
            raise ValueError("owned live route evidence contains a symlink")
        if path.is_file() and relative != "evidence-manifest.json":
            actual.add(relative)
        elif path.is_dir() and relative != "frames":
            raise ValueError("owned live route evidence contains an undeclared directory")
    if actual != declared:
        raise ValueError("owned live route evidence contains missing or undeclared sealed files")
    if (
        type(manifest.get("file_count")) is not int
        or manifest["file_count"] != len(declared)
        or type(manifest.get("total_bytes")) is not int
        or manifest["total_bytes"] != total
        or not _strict_equal(manifest.get("derived_namespace"), _DERIVED_NAMESPACE)
    ):
        raise ValueError("owned live route evidence inventory totals changed")

    attempt = _strict_object(_file(root, "attempt.json"), "attempt identity")
    summary = _strict_object(_file(root, "summary.json"), "summary")
    review = _strict_object(_file(root, "player-review.json"), "player review")
    if (
        set(attempt)
        != {
            "schema_version",
            "kind",
            "attempt_id",
            "producer",
            "attempt_denominator_contribution",
        }
        or type(attempt.get("schema_version")) is not int
        or attempt["schema_version"] != 1
        or attempt.get("kind") != "owned_live_route_attempt"
        or type(attempt.get("attempt_denominator_contribution")) is not int
        or attempt["attempt_denominator_contribution"] != 1
        or attempt.get("attempt_id") != attempt_id
        or not _strict_equal(attempt.get("producer"), PRODUCER)
        or type(summary.get("schema_version")) is not int
        or summary["schema_version"] != 2
        or summary.get("scope") != "project_owned_live_closed_loop_execution"
        or summary.get("attempt_id") != attempt_id
        or not _strict_equal(summary.get("producer"), PRODUCER)
        or summary.get("status") != manifest["status"]
        or type(review.get("schema_version")) is not int
        or review["schema_version"] != 3
        or review.get("scope") != "project_owned_live_synthetic_route"
        or review.get("attempt_id") != attempt_id
        or not _strict_equal(review.get("producer"), PRODUCER)
        or review.get("execution") != summary
        or review.get("status") != manifest["status"]
        or review.get("evidence_manifest") != "evidence-manifest.json"
    ):
        raise ValueError("owned live route evidence identities disagree")
    return {
        "verified": True,
        "attempt_id": attempt_id,
        "producer": PRODUCER,
        "status": manifest["status"],
        "manifest_sha256": integrity["manifest_sha256"],
        "manifest_file_sha256": _sha(manifest_raw),
        "files": len(declared),
        "total_bytes": total,
        "attempt_denominator_contribution": 1,
    }
