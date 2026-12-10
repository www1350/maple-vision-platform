"""Passive, immutable registration and bounded projection of saved Workbench runs.

This module never invokes the simulator, a model, replay, or reinference.  It
only reads bytes already sealed by a schema-2 ``offline-run-bundle`` manifest.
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
from .offline_stop import MAX_STOP_BYTES, STOP_CONTROL_FILE, STOP_REQUEST_FILE, load_stop_evidence

MAX_MANIFEST_BYTES = 1 << 20
MAX_SUMMARY_BYTES = 4 << 20
MAX_TRACE_BYTES = 64 << 20
MAX_RUN_FILE_BYTES = 64 << 20
MAX_RUN_BYTES = 512 << 20
MAX_RUN_FILES = 4096
MAX_TRACE_ROWS = 2501
MAX_PROJECTION_ROWS = 64
MAX_PROJECTION_FRAMES = 16

_DIGEST = re.compile(r"[0-9a-f]{64}")
_IDENTIFIER = re.compile(r"[0-9a-f]{32}")
_FRAME = re.compile(r"frames/([0-9]{6})\.png")


class SavedRunEvidenceConflict(ValueError):
    """Saved bytes no longer match their immutable registration."""


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _strict_equal(actual: object, expected: object) -> bool:
    try:
        return canonical_json(actual) == canonical_json(expected)
    except ValueError:
        return False


def _identifier(value: object) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("invalid saved run attempt identity")
    return value


def _relative(value: object) -> str:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 240:
        raise ValueError("invalid saved run evidence path")
    if "\\" in value or value != PurePosixPath(value).as_posix():
        raise ValueError("invalid saved run evidence path")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "." in path.parts:
        raise ValueError("invalid saved run evidence path")
    return value


def _strict_object(raw: bytes, label: str) -> dict[str, Any]:
    try:
        value = strict_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"saved run {label} is not strict UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ValueError(f"saved run {label} must be an object")
    return value


def _run_file(root: Path, relative: str, limit: int = MAX_RUN_FILE_BYTES) -> bytes:
    path = root / relative
    if path.parent.resolve() != path.parent or not path.resolve().is_relative_to(root):
        raise ValueError("saved run evidence path escapes its run")
    return read_regular(path, limit, "saved run evidence")


@dataclass(frozen=True)
class CapturedRunEvidence:
    receipt: dict[str, Any]
    receipt_json: str


def capture_saved_run(
    run_root: Path,
    attempt_id: str,
    submission_context: dict[str, Any] | None,
) -> CapturedRunEvidence:
    """Validate and describe one already-written run without executing it."""

    attempt_id = _identifier(attempt_id)
    root = Path(run_root).absolute()
    if root.is_symlink() or not root.is_dir() or root.resolve() != root:
        raise ValueError("saved run root must be a real local directory")
    manifest_raw = read_regular(root / "manifest.json", MAX_MANIFEST_BYTES, "run manifest")
    manifest = _strict_object(manifest_raw, "manifest")
    if manifest.get("schema_version") != 2 or manifest.get("kind") != "offline-run-bundle":
        raise ValueError("saved run registration requires a schema-2 offline run bundle")
    files = manifest.get("files")
    required = {
        "initial-state.json",
        "final-state.json",
        "summary.json",
        "trace.jsonl",
        "final.png",
    }
    if not isinstance(files, dict) or not required <= set(files) or len(files) > MAX_RUN_FILES:
        raise ValueError("saved run manifest has an invalid file inventory")

    inventory = []
    total = len(manifest_raw)
    frame_sequences = []
    captured: dict[str, bytes] = {}
    for name, digest in sorted(files.items()):
        relative = _relative(name)
        if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
            raise ValueError("saved run manifest has an invalid digest")
        limit = MAX_TRACE_BYTES if relative == "trace.jsonl" else MAX_RUN_FILE_BYTES
        if relative in {STOP_REQUEST_FILE, STOP_CONTROL_FILE}:
            limit = MAX_STOP_BYTES
        raw = _run_file(root, relative, limit)
        if _sha(raw) != digest:
            raise SavedRunEvidenceConflict("saved run file differs from its source manifest")
        total += len(raw)
        if total > MAX_RUN_BYTES:
            raise ValueError("saved run evidence exceeds its total byte limit")
        captured[relative] = raw
        inventory.append({"path": relative, "sha256": digest, "bytes": len(raw)})
        match = _FRAME.fullmatch(relative)
        if match is not None:
            frame_sequences.append(int(match.group(1)))

    summary = _strict_object(captured["summary.json"], "summary")
    trace_raw = captured["trace.jsonl"]
    lines = trace_raw.splitlines()
    if len(lines) > MAX_TRACE_ROWS or any(not line for line in lines):
        raise ValueError("saved run trace exceeds its row limit or contains blank rows")
    for line in lines:
        _strict_object(line, "trace row")
    load_stop_evidence(root, manifest, summary, attempt_id=attempt_id, captured=captured)
    if read_regular(root / "manifest.json", MAX_MANIFEST_BYTES, "run manifest") != manifest_raw:
        raise SavedRunEvidenceConflict("saved run manifest changed during registration")
    if frame_sequences != sorted(set(frame_sequences)):
        raise ValueError("saved run frame inventory is not unique and ordered")
    if any(sequence % 8 for sequence in frame_sequences):
        raise ValueError("saved Workbench screenshots do not match the fixed interval of 8")
    context = deepcopy(submission_context) if isinstance(submission_context, dict) else None
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "kind": "saved_workbench_run_evidence_registration",
        "attempt_id": attempt_id,
        "source_job_id": attempt_id,
        "producer": {
            "kind": "workbench_offline_run",
            "scope": "project_owned_synthetic_fixture",
            "real_client_result": False,
        },
        "source_manifest": {
            "schema_version": 2,
            "sha256": _sha(manifest_raw),
            "bytes": len(manifest_raw),
        },
        "files": inventory,
        "total_registered_bytes": total,
        "trace": {
            "rows": len(lines),
            "saved_bytes": len(trace_raw),
            "projection_limit": MAX_PROJECTION_ROWS,
        },
        "screenshots": {
            "saved_interval": 8,
            "available_sequences": frame_sequences,
            "missing_frame_policy": "unavailable_without_substitution_or_replay",
            "final_png_available": True,
        },
        "result": {
            "status": summary.get("status")
            if isinstance(summary.get("status"), str)
            else "unknown",
            "reason": summary.get("reason") if isinstance(summary.get("reason"), str) else None,
        },
        "submission_context": context,
        "historical_context_policy": (
            "captured_at_submission" if context is not None else "unknown_not_backfilled"
        ),
        "attempt_denominator_contribution": 1,
        "operations_performed": {
            "simulator_runs": 0,
            "replays": 0,
            "reinference_runs": 0,
            "model_calls": 0,
            "game_inputs": 0,
        },
    }
    receipt_json = canonical_json(receipt)
    receipt["registration_sha256"] = _sha(receipt_json.encode("utf-8"))
    return CapturedRunEvidence(receipt, canonical_json(receipt))


def validate_registration(run_root: Path, receipt: dict[str, Any]) -> None:
    """Confirm that the registered manifest and all inventoried bytes still match."""

    attempt_id = _identifier(receipt.get("attempt_id"))
    context = receipt.get("submission_context")
    captured = capture_saved_run(
        run_root, attempt_id, context if isinstance(context, dict) else None
    )
    if not _strict_equal(captured.receipt, receipt):
        raise SavedRunEvidenceConflict("saved run registration differs from current bytes")


def project_saved_run(
    run_root: Path,
    receipt: dict[str, Any],
    *,
    trace_offset: int = 0,
    trace_limit: int = 16,
    frame_sequences: list[int] | tuple[int, ...] = (),
) -> dict[str, Any]:
    """Return a bounded projection from registered bytes only."""

    if type(trace_offset) is not int or trace_offset < 0:
        raise ValueError("trace offset must be a nonnegative integer")
    if type(trace_limit) is not int or not 1 <= trace_limit <= MAX_PROJECTION_ROWS:
        raise ValueError("trace projection limit is out of range")
    if (
        not isinstance(frame_sequences, (list, tuple))
        or len(frame_sequences) > MAX_PROJECTION_FRAMES
    ):
        raise ValueError("too many requested screenshot sequences")
    if any(type(value) is not int or value < 0 or value > 999999 for value in frame_sequences):
        raise ValueError("invalid requested screenshot sequence")
    if len(set(frame_sequences)) != len(frame_sequences):
        raise ValueError("duplicate requested screenshot sequence")
    root = Path(run_root).absolute()
    validate_registration(root, receipt)
    # Validation precedes this read, so verify these exact bytes before
    # interpreting them as the trace named by the registered receipt.
    trace_raw = _run_file(root, "trace.jsonl", MAX_TRACE_BYTES)
    trace_entry = next(row for row in receipt["files"] if row["path"] == "trace.jsonl")
    if (_sha(trace_raw), len(trace_raw)) != (trace_entry["sha256"], trace_entry["bytes"]):
        raise SavedRunEvidenceConflict("saved run trace differs from its registration")
    trace = trace_raw.splitlines()
    selected = trace[trace_offset : trace_offset + trace_limit]
    available = set(receipt["screenshots"]["available_sequences"])
    frames = []
    for sequence in frame_sequences:
        path = f"frames/{sequence:06d}.png"
        if sequence not in available:
            frames.append({"sequence": sequence, "available": False, "reason": "not_saved"})
            continue
        raw = _run_file(root, path)
        registered = next(row for row in receipt["files"] if row["path"] == path)
        if (_sha(raw), len(raw)) != (registered["sha256"], registered["bytes"]):
            raise SavedRunEvidenceConflict("saved screenshot differs from its registration")
        frames.append(
            {
                "sequence": sequence,
                "available": True,
                "sha256": registered["sha256"],
                "bytes": registered["bytes"],
            }
        )
    total = len(trace)
    return {
        "schema_version": 1,
        "kind": "saved_workbench_run_projection",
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


def read_saved_frame(run_root: Path, receipt: dict[str, Any], sequence: int) -> bytes | None:
    """Read one exact saved screenshot; never substitute an adjacent frame."""

    if type(sequence) is not int or not 0 <= sequence <= 999999:
        raise ValueError("invalid requested screenshot sequence")
    root = Path(run_root).absolute()
    validate_registration(root, receipt)
    if sequence not in receipt["screenshots"]["available_sequences"]:
        return None
    path = f"frames/{sequence:06d}.png"
    entry = next(row for row in receipt["files"] if row["path"] == path)
    raw = _run_file(root, path)
    if (_sha(raw), len(raw)) != (entry["sha256"], entry["bytes"]):
        raise SavedRunEvidenceConflict("saved screenshot differs from its registration")
    return raw


def read_saved_source(run_root: Path, receipt: dict[str, Any], name: str) -> bytes:
    """Read one exact registered source document without producing new evidence."""

    if name not in {"manifest.json", "summary.json"}:
        raise ValueError("unsupported saved run source document")
    root = Path(run_root).absolute()
    validate_registration(root, receipt)
    if name == "manifest.json":
        raw = read_regular(root / name, MAX_MANIFEST_BYTES, "run manifest")
        expected = receipt["source_manifest"]
    else:
        entry = next(row for row in receipt["files"] if row["path"] == name)
        raw = _run_file(root, name, MAX_SUMMARY_BYTES)
        expected = entry
    if (_sha(raw), len(raw)) != (expected["sha256"], expected["bytes"]):
        raise SavedRunEvidenceConflict("saved run source document differs from its registration")
    return raw


def collect_saved_projection_assets(
    run_root: Path,
    receipt: dict[str, Any],
    *,
    trace_offset: int = 0,
    trace_limit: int = 16,
    frame_sequences: list[int] | tuple[int, ...] = (),
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Validate once, then collect only exact registered bytes used by D08."""

    projection = project_saved_run(
        run_root,
        receipt,
        trace_offset=trace_offset,
        trace_limit=trace_limit,
        frame_sequences=frame_sequences,
    )
    root = Path(run_root).absolute()
    manifest_raw = read_regular(root / "manifest.json", MAX_MANIFEST_BYTES, "run manifest")
    summary_raw = _run_file(root, "summary.json", MAX_SUMMARY_BYTES)
    summary_entry = next(row for row in receipt["files"] if row["path"] == "summary.json")
    if (_sha(manifest_raw), len(manifest_raw)) != (
        receipt["source_manifest"]["sha256"],
        receipt["source_manifest"]["bytes"],
    ) or (_sha(summary_raw), len(summary_raw)) != (
        summary_entry["sha256"],
        summary_entry["bytes"],
    ):
        raise SavedRunEvidenceConflict("saved run source document differs from its registration")
    assets = {
        "source-manifest.json": manifest_raw,
        "summary.json": summary_raw,
    }
    for frame in projection["screenshots"]:
        if not frame["available"]:
            continue
        sequence = frame["sequence"]
        raw = _run_file(root, f"frames/{sequence:06d}.png")
        if (_sha(raw), len(raw)) != (frame["sha256"], frame["bytes"]):
            raise SavedRunEvidenceConflict("saved screenshot differs from its registration")
        assets[f"frame-{sequence:06d}.png"] = raw
    return projection, assets
