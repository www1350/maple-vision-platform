"""Immutable producer identity and sealed inventory for owned live routes.

The manifest covers bytes emitted by ``OwnedLiveRouteExecution`` only.  A UI
may later add presentation files below ``derived/``; those files are outside
the sealed execution and cannot change its attempt identity or result.
"""

from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .catalog import canonical_json, strict_json
from .local_files import read_regular

MAX_MANIFEST_BYTES = 4 << 20
MAX_FILE_BYTES = 64 << 20
MAX_TOTAL_BYTES = 512 << 20
MAX_FILES = 4096
MAX_TRACE_BYTES = 64 << 20
MAX_PROJECTION_ROWS = 64
MAX_PROJECTION_FRAMES = 16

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


class OwnedRouteEvidenceConflict(ValueError):
    """Saved route bytes no longer match their immutable registration."""


@dataclass(frozen=True)
class CapturedOwnedRouteEvidence:
    receipt: dict[str, Any]
    receipt_json: str
    files: dict[str, bytes]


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
        "producer": deepcopy(PRODUCER),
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
        "producer": deepcopy(PRODUCER),
        "status": status,
        "files": inventory,
        "file_count": len(inventory),
        "total_bytes": total,
        "derived_namespace": deepcopy(_DERIVED_NAMESPACE),
        "operations_performed_by_sealing": deepcopy(_ZERO_OPERATIONS),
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
        or not _strict_equal(review.get("execution"), summary)
        or review.get("status") != manifest["status"]
        or review.get("evidence_manifest") != "evidence-manifest.json"
    ):
        raise ValueError("owned live route evidence identities disagree")
    return {
        "verified": True,
        "attempt_id": attempt_id,
        "producer": deepcopy(PRODUCER),
        "status": manifest["status"],
        "manifest_sha256": integrity["manifest_sha256"],
        "manifest_file_sha256": _sha(manifest_raw),
        "files": len(declared),
        "total_bytes": total,
        "attempt_denominator_contribution": 1,
    }


def capture_owned_route(root: Path) -> CapturedOwnedRouteEvidence:
    """Capture exact sealed route bytes without replay, inference, or input."""

    root = Path(root).absolute()
    verified = verify_owned_live_route_evidence(root)
    manifest_raw = read_regular(
        root / "evidence-manifest.json", MAX_MANIFEST_BYTES, "owned route manifest"
    )
    manifest = _strict_object(manifest_raw, "manifest")
    inventory: list[dict[str, Any]] = []
    captured: dict[str, bytes] = {"evidence-manifest.json": manifest_raw}
    frame_sequences: list[int] = []
    total = len(manifest_raw)
    for row in manifest["files"]:
        relative = _relative(row["path"])
        limit = MAX_TRACE_BYTES if relative == "trace.jsonl" else MAX_FILE_BYTES
        raw = _file(root.resolve(), relative, limit)
        if (_sha(raw), len(raw)) != (row["sha256"], row["bytes"]):
            raise OwnedRouteEvidenceConflict("owned route file changed during registration")
        captured[relative] = raw
        inventory.append(dict(row))
        total += len(raw)
        if total > MAX_TOTAL_BYTES + MAX_MANIFEST_BYTES:
            raise ValueError("owned route registration exceeds its total byte limit")
        if _FRAME.fullmatch(relative) is not None:
            frame_sequences.append(int(PurePosixPath(relative).stem))

    trace_raw = captured["trace.jsonl"]
    trace_lines = trace_raw.splitlines()
    if any(not line for line in trace_lines):
        raise ValueError("owned route trace contains blank rows")
    for line in trace_lines:
        _strict_object(line, "trace row")
    summary = _strict_object(captured["summary.json"], "summary")
    if not _strict_equal(verify_owned_live_route_evidence(root), verified):
        raise OwnedRouteEvidenceConflict("owned route changed during registration")
    if (
        read_regular(root / "evidence-manifest.json", MAX_MANIFEST_BYTES, "owned route manifest")
        != manifest_raw
    ):
        raise OwnedRouteEvidenceConflict("owned route manifest changed during registration")

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "kind": "owned_live_route_evidence_registration",
        "attempt_id": verified["attempt_id"],
        "producer": deepcopy(verified["producer"]),
        "source_manifest": {
            "schema_version": 1,
            "sha256": verified["manifest_file_sha256"],
            "integrity_sha256": verified["manifest_sha256"],
            "bytes": len(manifest_raw),
        },
        "files": inventory,
        "total_registered_bytes": total,
        "trace": {
            "rows": len(trace_lines),
            "saved_bytes": len(trace_raw),
            "projection_limit": MAX_PROJECTION_ROWS,
        },
        "screenshots": {
            "saved_interval": None,
            "available_sequences": sorted(frame_sequences),
            "capture_policy": "exact_owned_route_inventory",
            "missing_frame_policy": "unavailable_without_substitution_or_replay",
            "final_png_available": True,
        },
        "result": {
            "status": verified["status"],
            "reason": summary.get("reason") if isinstance(summary.get("reason"), str) else None,
        },
        "execution_context": None,
        "historical_context_policy": "unknown_not_backfilled",
        "attempt_denominator_contribution": 1,
        "operations_performed": deepcopy(_ZERO_OPERATIONS),
    }
    registration_raw = canonical_json(receipt)
    receipt["registration_sha256"] = _sha(registration_raw.encode("utf-8"))
    return CapturedOwnedRouteEvidence(receipt, canonical_json(receipt), captured)


def validate_owned_route_registration(root: Path, receipt: dict[str, Any]) -> None:
    """Revalidate an imported route against its immutable registration."""

    captured = capture_owned_route(root)
    if not _strict_equal(captured.receipt, receipt):
        raise OwnedRouteEvidenceConflict("owned route registration differs from current bytes")


def project_owned_route(
    root: Path,
    receipt: dict[str, Any],
    *,
    trace_offset: int = 0,
    trace_limit: int = 16,
    frame_sequences: list[int] | tuple[int, ...] = (),
) -> dict[str, Any]:
    """Return a bounded view of exact imported owned-route bytes only."""

    if type(trace_offset) is not int or trace_offset < 0:
        raise ValueError("trace offset must be a nonnegative integer")
    if type(trace_limit) is not int or not 1 <= trace_limit <= MAX_PROJECTION_ROWS:
        raise ValueError("trace projection limit is out of range")
    if (
        not isinstance(frame_sequences, (list, tuple))
        or len(frame_sequences) > MAX_PROJECTION_FRAMES
    ):
        raise ValueError("too many requested screenshot sequences")
    if any(type(value) is not int or not 0 <= value <= 999999 for value in frame_sequences):
        raise ValueError("invalid requested screenshot sequence")
    if len(set(frame_sequences)) != len(frame_sequences):
        raise ValueError("duplicate requested screenshot sequence")
    root = Path(root).absolute()
    validate_owned_route_registration(root, receipt)
    # Registration validation precedes this read, so bind these exact bytes
    # again before interpreting them as the registered trace.
    trace_raw = _file(root.resolve(), "trace.jsonl", MAX_TRACE_BYTES)
    trace_entry = next(row for row in receipt["files"] if row["path"] == "trace.jsonl")
    if (_sha(trace_raw), len(trace_raw)) != (trace_entry["sha256"], trace_entry["bytes"]):
        raise OwnedRouteEvidenceConflict("owned route trace differs from registration")
    trace = trace_raw.splitlines()
    selected = trace[trace_offset : trace_offset + trace_limit]
    available = set(receipt["screenshots"]["available_sequences"])
    frames = []
    for sequence in frame_sequences:
        relative = f"frames/{sequence:06d}.png"
        if sequence not in available:
            frames.append({"sequence": sequence, "available": False, "reason": "not_saved"})
            continue
        entry = next(row for row in receipt["files"] if row["path"] == relative)
        raw = _file(root.resolve(), relative)
        if (_sha(raw), len(raw)) != (entry["sha256"], entry["bytes"]):
            raise OwnedRouteEvidenceConflict("owned route screenshot differs from registration")
        frames.append(
            {
                "sequence": sequence,
                "available": True,
                "sha256": entry["sha256"],
                "bytes": entry["bytes"],
            }
        )
    total = len(trace)
    return {
        "schema_version": 1,
        "kind": "owned_live_route_projection",
        "attempt_id": receipt["attempt_id"],
        "registration_sha256": receipt["registration_sha256"],
        "producer": deepcopy(receipt["producer"]),
        "source_manifest": deepcopy(receipt["source_manifest"]),
        "result": deepcopy(receipt["result"]),
        "trace": {
            "requested": {"offset": trace_offset, "limit": trace_limit},
            "available_range": {"start": 0, "end_exclusive": total},
            "returned_range": {
                "start": trace_offset,
                "end_exclusive": trace_offset + len(selected),
            },
            "omitted_before": min(trace_offset, total),
            "omitted_after": max(0, total - trace_offset - len(selected)),
            "rows": [strict_json(line.decode("utf-8")) for line in selected],
        },
        "screenshots": frames,
        "scope": "read_only_saved_bytes_no_replay_or_reinference",
    }


def collect_owned_route_projection_assets(
    root: Path,
    receipt: dict[str, Any],
    *,
    trace_offset: int = 0,
    trace_limit: int = 16,
    frame_sequences: list[int] | tuple[int, ...] = (),
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Collect only registered route bytes selected for a D08 projection."""

    projection = project_owned_route(
        root,
        receipt,
        trace_offset=trace_offset,
        trace_limit=trace_limit,
        frame_sequences=frame_sequences,
    )
    root = Path(root).absolute().resolve()
    manifest_raw = read_regular(
        root / "evidence-manifest.json", MAX_MANIFEST_BYTES, "owned route manifest"
    )
    summary_raw = _file(root, "summary.json")
    summary_entry = next(row for row in receipt["files"] if row["path"] == "summary.json")
    if (_sha(manifest_raw), len(manifest_raw)) != (
        receipt["source_manifest"]["sha256"],
        receipt["source_manifest"]["bytes"],
    ) or (_sha(summary_raw), len(summary_raw)) != (
        summary_entry["sha256"],
        summary_entry["bytes"],
    ):
        raise OwnedRouteEvidenceConflict("owned route source documents changed")
    assets = {"source-manifest.json": manifest_raw, "summary.json": summary_raw}
    for frame in projection["screenshots"]:
        if not frame["available"]:
            continue
        sequence = frame["sequence"]
        raw = _file(root, f"frames/{sequence:06d}.png")
        if (_sha(raw), len(raw)) != (frame["sha256"], frame["bytes"]):
            raise OwnedRouteEvidenceConflict("owned route screenshot differs from registration")
        assets[f"frame-{sequence:06d}.png"] = raw
    return projection, assets
