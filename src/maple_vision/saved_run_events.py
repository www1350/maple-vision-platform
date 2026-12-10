"""Read-only action and terminal views of an immutable ordinary offline run.

No producer, model, replay, or input adapter is called here.  Event positions
refer to saved action boundaries; observation sequence numbers stay separate.
"""

from __future__ import annotations

import hashlib
import io
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from .offline_stop import STOP_CONTROL_FILE, STOP_REQUEST_FILE, load_stop_evidence
from .saved_run_evidence import (
    MAX_MANIFEST_BYTES,
    MAX_RUN_FILE_BYTES,
    MAX_SUMMARY_BYTES,
    MAX_TRACE_BYTES,
    SavedRunEvidenceConflict,
    _run_file,
    _strict_object,
    validate_registration,
)

MAX_EVENT_PAGE = 32
MAX_EVENT_ROW_BYTES = 1 << 20
EVENT_CATEGORIES = frozenset({"all", "attack", "navigation", "other", "terminal"})
_EVENT = re.compile(r"action-([0-9]{6})")
_SHA = re.compile(r"[0-9a-f]{64}")
_SCOPE = "read_only_saved_bytes_no_replay_or_reinference"


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _object(value: object) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _string(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _integer(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _terminal(summary: dict[str, Any]) -> dict[str, Any]:
    perception = _object(summary.get("perception_evidence")) or {}
    return _object(perception.get("terminal")) or {}


@dataclass(frozen=True)
class _Run:
    root: Path
    receipt: dict[str, Any]
    manifest: dict[str, Any]
    summary: dict[str, Any]
    rows: list[dict[str, Any]]
    row_bytes: list[bytes]
    inventory: dict[str, dict[str, Any]]

    def read(self, name: str, limit: int = MAX_RUN_FILE_BYTES) -> bytes:
        item = self.inventory[name]
        raw = _run_file(self.root, name, limit)
        if len(raw) != item["bytes"] or _sha(raw) != item["sha256"]:
            raise SavedRunEvidenceConflict("saved event source differs from its registration")
        return raw

    def header(self, kind: str) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "kind": kind,
            "read_only": True,
            "scope": _SCOPE,
            "attempt_id": self.receipt["attempt_id"],
            "registration_sha256": self.receipt["registration_sha256"],
            "producer": deepcopy(self.receipt["producer"]),
            "source_manifest": deepcopy(self.receipt["source_manifest"]),
            "trace_sha256": self.inventory["trace.jsonl"]["sha256"],
            "summary_sha256": self.inventory["summary.json"]["sha256"],
            "operations_performed": {
                "simulator_runs": 0,
                "model_calls": 0,
                "replays": 0,
                "reinference_runs": 0,
                "game_inputs": 0,
                "attempts_created": 0,
            },
        }


def _load(root: Path, receipt: dict[str, Any], expected: str | None = None) -> _Run:
    if expected is not None and (
        not isinstance(expected, str)
        or _SHA.fullmatch(expected) is None
        or expected != receipt.get("registration_sha256")
    ):
        raise SavedRunEvidenceConflict("selected saved event registration differs")
    root = Path(root).absolute()
    validate_registration(root, receipt)
    if receipt["producer"] != {
        "kind": "workbench_offline_run",
        "scope": "project_owned_synthetic_fixture",
        "real_client_result": False,
    }:
        raise ValueError("event viewing requires an ordinary saved offline run")
    inventory = {item["path"]: item for item in receipt["files"]}
    placeholder = _Run(root, receipt, {}, {}, [], [], inventory)
    trace_raw = placeholder.read("trace.jsonl", MAX_TRACE_BYTES)
    lines = trace_raw.splitlines()
    if any(len(line) > MAX_EVENT_ROW_BYTES for line in lines):
        raise ValueError("saved event row exceeds its display bound")
    rows = [_strict_object(line, "event trace row") for line in lines]
    for index, row in enumerate(rows):
        if type(row.get("sequence")) is not int or row["sequence"] != index:
            raise ValueError("saved event action boundary differs from its original row position")
    summary = _strict_object(placeholder.read("summary.json", MAX_SUMMARY_BYTES), "event summary")
    if type(summary.get("steps")) is not int or summary["steps"] != len(rows):
        raise ValueError("saved event terminal boundary differs from the original trace")
    manifest_raw = _run_file(root, "manifest.json", MAX_MANIFEST_BYTES)
    source = receipt["source_manifest"]
    if len(manifest_raw) != source["bytes"] or _sha(manifest_raw) != source["sha256"]:
        raise SavedRunEvidenceConflict("saved event source manifest changed")
    manifest = _strict_object(manifest_raw, "event manifest")
    return _Run(root, receipt, manifest, summary, rows, lines, inventory)


def _category(kind: str | None) -> str:
    if kind in {"attack", "jump_attack", "cast"}:
        return "attack"
    if kind in {"move", "jump", "climb", "portal"}:
        return "navigation"
    return "other"


def _entry(run: _Run, position: int | None) -> dict[str, Any]:
    row = None if position is None else run.rows[position]
    observation = (
        _object(
            _terminal(run.summary).get("observation") if row is None else row.get("observation")
        )
        or {}
    )
    decision = {} if row is None else _object(row.get("decision")) or {}
    action = _object(decision.get("action")) or {}
    execution = {} if row is None else _object(row.get("execution")) or {}
    accepted = execution.get("accepted")
    kind = _string(action.get("kind"))
    return {
        "event_id": "terminal" if position is None else f"action-{position:06d}",
        "event_type": "terminal" if row is None else "action",
        "sequence": len(run.rows) if row is None else position,
        "category": "terminal" if row is None else _category(kind),
        "action_kind": kind,
        "reason": _string(run.summary.get("reason") if row is None else decision.get("reason")),
        "visual_effect": None if row is None else _string(row.get("visual_effect")),
        "execution_accepted": accepted if type(accepted) is bool else None,
        "observation_sequence": _integer(observation.get("sequence")),
        "observation_timestamp_ms": _integer(observation.get("timestamp_ms")),
        "trace_row_sha256": None if position is None else _sha(run.row_bytes[position]),
    }


def project_event_catalog(
    root: Path,
    receipt: dict[str, Any],
    *,
    offset: int = 0,
    limit: int = 16,
    category: str = "all",
) -> dict[str, Any]:
    if type(offset) is not int or not 0 <= offset <= 2502:
        raise ValueError("saved event offset is out of range")
    if type(limit) is not int or not 1 <= limit <= MAX_EVENT_PAGE:
        raise ValueError("saved event limit is out of range")
    if not isinstance(category, str) or category not in EVENT_CATEGORIES:
        raise ValueError("unknown saved event category")
    run = _load(root, receipt)
    entries = [_entry(run, index) for index in range(len(run.rows))] + [_entry(run, None)]
    matching = [item for item in entries if category == "all" or item["category"] == category]
    page = matching[offset : offset + limit]
    return {
        **run.header("saved_offline_run_event_catalog"),
        "trace_rows": len(run.rows),
        "event_count": len(entries),
        "page": {
            "offset": offset,
            "limit": limit,
            "category": category,
            "matching_events": len(matching),
            "returned": len(page),
            "has_previous": offset > 0,
            "has_next": offset + len(page) < len(matching),
        },
        "events": page,
    }


def _position(run: _Run, event_id: str) -> int | None:
    if event_id == "terminal":
        return None
    match = _EVENT.fullmatch(event_id) if isinstance(event_id, str) else None
    if match is None or int(match[1]) >= len(run.rows):
        raise KeyError(event_id)
    return int(match[1])


def _frame(run: _Run, boundary: int, rgb_expected: object, *, final: bool) -> dict[str, Any]:
    name = "final.png" if final else f"frames/{boundary:06d}.png"
    if name not in run.inventory:
        return {"available": False, "reason": "not_saved"}
    raw = run.read(name)
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != "PNG" or not 0 < image.width * image.height <= 4_194_304:
                raise ValueError("saved event image is outside the PNG pixel bound")
            rgb = image.convert("RGB").tobytes()
    except (OSError, SyntaxError) as exc:
        raise ValueError("saved event image is not a readable PNG") from exc
    rgb_sha = _sha(rgb)
    if not final and (
        not isinstance(rgb_expected, str)
        or _SHA.fullmatch(rgb_expected) is None
        or rgb_sha != rgb_expected
    ):
        raise SavedRunEvidenceConflict(
            "saved event PNG pixels differ from the original trace frame"
        )
    return {
        "available": True,
        "reason": None,
        "path": name,
        "bytes": len(raw),
        "sha256": _sha(raw),
        "rgb_sha256": rgb_sha,
        "trace_pixels_matched": None if final else True,
    }


def _side(run: _Run, boundary: int, *, final: bool) -> dict[str, Any]:
    row = None if final else run.rows[boundary]
    observation = _object(
        _terminal(run.summary).get("observation") if row is None else row.get("observation")
    )
    return {
        "boundary_sequence": boundary,
        "observation": deepcopy(observation),
        "observation_source": "summary_terminal" if final else "trace_row",
        "frame": _frame(
            run, boundary, None if row is None else row.get("frame_sha256"), final=final
        ),
    }


def project_event_detail(
    root: Path, receipt: dict[str, Any], event_id: str, registration_sha256: str
) -> dict[str, Any]:
    run = _load(root, receipt, registration_sha256)
    position = _position(run, event_id)
    row = None if position is None else run.rows[position]
    if row is None:
        before = {
            "boundary_sequence": None,
            "observation": None,
            "observation_source": None,
            "frame": {"available": False, "reason": "no_additional_action"},
        }
        after = _side(run, len(run.rows), final=True)
    else:
        assert position is not None
        before = _side(run, position, final=False)
        after = _side(run, position + 1, final=position + 1 == len(run.rows))
    terminal = _terminal(run.summary)
    runtime = _object(run.summary.get("runtime_evidence")) or {}
    runtime_terminal = _object(runtime.get("terminal"))
    stop = None
    if row is None:
        evidence = load_stop_evidence(
            run.root, run.manifest, run.summary, attempt_id=run.receipt["attempt_id"]
        )
        if evidence is not None:
            stop = {
                "request": evidence.request,
                "control": evidence.control,
                "request_sha256": _sha(run.read(STOP_REQUEST_FILE)),
                "control_sha256": _sha(run.read(STOP_CONTROL_FILE)),
            }
    return {
        **run.header("saved_offline_run_event_detail"),
        "event": _entry(run, position),
        "before": before,
        "after": after,
        "decision": deepcopy(terminal.get("decision") if row is None else row.get("decision")),
        "guard": deepcopy(terminal.get("guard") if row is None else row.get("guard")),
        "execution": None if row is None else deepcopy(row.get("execution")),
        "runtime": deepcopy(runtime_terminal if row is None else row.get("runtime")),
        "terminal": {
            "status": run.summary.get("status"),
            "reason": run.summary.get("reason"),
            "steps": len(run.rows),
            "simulated_seconds": run.summary.get("simulated_seconds"),
            "perception": deepcopy(terminal),
            "runtime": deepcopy(runtime_terminal),
        }
        if row is None
        else None,
        "stop_evidence": stop,
        "previous_action_event_id": f"action-{len(run.rows) - 1:06d}"
        if row is None and run.rows
        else None,
        "raw_trace_row": deepcopy(row),
    }


def read_event_frame(
    root: Path, receipt: dict[str, Any], event_id: str, side: str, registration_sha256: str
) -> bytes:
    if side not in {"before", "after"}:
        raise KeyError(side)
    detail = project_event_detail(root, receipt, event_id, registration_sha256)
    frame = detail[side]["frame"]
    if not frame["available"]:
        raise KeyError(side)
    raw = _run_file(Path(root).absolute(), frame["path"])
    if len(raw) != frame["bytes"] or _sha(raw) != frame["sha256"]:
        raise SavedRunEvidenceConflict("saved event PNG changed after its detail was checked")
    return raw
