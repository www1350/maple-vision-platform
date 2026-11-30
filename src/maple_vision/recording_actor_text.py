"""Line-aware OCR on immutable saved caption candidates, with explicit replay.

The historical detector, tracker and actor selectors are never executed here.
Their saved raw observations are input evidence, not verified character names.
The new OCR calls are counted independently and do not authorize game actions.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .actor_text_evidence import (
    ActorTextEvidenceExtractor,
    ActorTextFrameContext,
    actor_text_observation_sha256,
)
from .catalog import canonical_json, strict_json
from .local_files import publish_new, read_regular
from .recording_actor_continuity import _observation
from .recording_movement_evaluation import (
    MAX_MANIFEST_BYTES,
    _destination,
    _frame_identity,
    _manifest_snapshot,
)
from .recording_tracking import (
    MAX_REPORT_BYTES,
    MAX_TRACK_BYTES,
    MAX_TRACK_LINE_BYTES,
    _source_identity,
)
from .recordings import _load_frame, _validated_manifest

ACTOR_TEXT_REPLAY_VERSION = "saved-candidate-line-ocr-v1"
MAX_TEXT_REPORT_BYTES = 64 * 1024 * 1024
MAX_SELECTED_FRAMES = 128


def _bytes(value: object) -> bytes:
    return canonical_json(value).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _same(actual: object, expected: object, label: str) -> None:
    if _bytes(actual) != _bytes(expected):
        raise ValueError("actor text evidence differs: " + label)


def _document(raw: bytes, label: str) -> dict[str, Any]:
    value = strict_json(raw.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError(label + " must be a JSON object")
    return value


@dataclass(frozen=True)
class _Inputs:
    recording: Path
    replay: Path
    manifest: dict[str, Any]
    manifest_raw: bytes
    report: dict[str, Any]
    report_raw: bytes
    tracks_raw: bytes
    rows: tuple[dict[str, Any], ...]

    def unchanged(self) -> None:
        for path, raw, limit in (
            (self.recording / "manifest.json", self.manifest_raw, MAX_MANIFEST_BYTES),
            (self.replay / "report.json", self.report_raw, MAX_REPORT_BYTES),
            (self.replay / "tracks.jsonl", self.tracks_raw, MAX_TRACK_BYTES),
        ):
            if read_regular(path, limit, "actor text input") != raw:
                raise ValueError("actor text input changed during processing")
        _same(_validated_manifest(self.recording), self.manifest, "complete source pixels")


def _inputs(recording: Path, replay: Path) -> _Inputs:
    manifest, manifest_raw = _manifest_snapshot(recording)
    report_raw = read_regular(replay / "report.json", MAX_REPORT_BYTES, "saved tracking report")
    tracks_raw = read_regular(replay / "tracks.jsonl", MAX_TRACK_BYTES, "saved tracking rows")
    report = _document(report_raw, "saved tracking report")
    if (
        type(report.get("schema_version")) is not int
        or report["schema_version"] != 1
        or report.get("kind") != "recording_tracking_replay"
        or report.get("retain_detection_hypotheses") is not True
    ):
        raise ValueError("actor text requires saved detector-only raw observations")
    _same(report.get("source"), _source_identity(manifest), "recording source")
    _same(report.get("source_sha256"), manifest["source_sha256"], "source hash")
    _same(report.get("session_id"), manifest["session_id"], "session identity")
    _same(report.get("frames_processed"), manifest["frame_count"], "frame count")
    _same(report.get("tracks_sha256"), _sha(tracks_raw), "tracking rows hash")
    _same(report.get("files", {}).get("tracks.jsonl"), _sha(tracks_raw), "tracking file hash")
    window_id = report.get("tracking_window_id")
    if not isinstance(window_id, str) or not window_id or len(window_id) > 128:
        raise ValueError("invalid saved tracking window identity")
    lines = tracks_raw.splitlines()
    if len(lines) != manifest["frame_count"] or any(
        not line or len(line) > MAX_TRACK_LINE_BYTES for line in lines
    ):
        raise ValueError("saved actor text inputs exceed the row count or line budget")
    rows = tuple(_document(line, "saved tracking row") for line in lines)
    for row, item in zip(rows, manifest["frames"], strict=True):
        identity = _frame_identity(manifest, item)
        for key, expected in identity.items():
            _same(row.get("frame_rgb_sha256" if key == "rgb_sha256" else key), expected, key)
        for key, expected in {
            "schema_version": 1,
            "session_id": manifest["session_id"],
            "source_sha256": manifest["source_sha256"],
            "tracking_window_id": window_id,
            "frame_sha256": item["sha256"],
            "source_start_frame": manifest.get("source_start_frame", 0),
            "source_name": item["source_name"],
            "source_frame_sha256": item["source_sha256"],
            "timebase": manifest["timebase"],
            "video_clock": manifest.get("video_clock"),
        }.items():
            _same(row.get(key), expected, "saved row " + key)
        belief = row.get("belief")
        if not isinstance(belief, dict):
            raise ValueError("saved row lacks its raw observation")
        observation = _observation(belief.get("observation"))
        _same(observation.sequence, identity["source_sequence"], "observation sequence")
        _same(observation.timestamp_ms, identity["timestamp_ms"], "observation time")
        _same(observation.source_id, "recording-window:" + window_id, "observation source")
    return _Inputs(recording, replay, manifest, manifest_raw, report, report_raw, tracks_raw, rows)


def _sequences(value: object, manifest: dict[str, Any]) -> tuple[int, ...]:
    first = manifest.get("source_start_frame", 0)
    if (
        not isinstance(value, (list, tuple))
        or not 1 <= len(value) <= MAX_SELECTED_FRAMES
        or any(type(item) is not int for item in value)
        or list(value) != sorted(set(value))
        or any(not first <= item < first + manifest["frame_count"] for item in value)
    ):
        raise ValueError("select 1..128 unique increasing source frames from this recording")
    return tuple(value)


def _collect(
    recording: Path,
    replay: Path,
    extractor: ActorTextEvidenceExtractor,
    source_sequences: object,
    *,
    snapshot: _Inputs | None = None,
) -> dict[str, Any]:
    inputs = snapshot if snapshot is not None else _inputs(recording, replay)
    inputs.unchanged()
    manifest = inputs.manifest
    sequences = _sequences(source_sequences, manifest)
    runtime = extractor.identity_metadata
    predictions = []
    total_bytes = 0
    ocr_calls = metadata_calls = processed_pixels = 0
    for sequence in sequences:
        local = sequence - manifest.get("source_start_frame", 0)
        item, row = manifest["frames"][local], inputs.rows[local]
        observation = _observation(row["belief"]["observation"])
        frame = replace(_load_frame(recording, item), sequence=sequence)
        context = ActorTextFrameContext(
            source_id=observation.source_id,
            source_sha256=manifest["source_sha256"],
            manifest_sha256=_sha(inputs.manifest_raw),
            source_sequence=sequence,
            timestamp_ms=frame.timestamp_ms,
            frame_width=frame.width,
            frame_height=frame.height,
            frame_rgb_sha256=_sha(frame.pixels),
            observation_sha256=actor_text_observation_sha256(observation),
        )
        evidence = extractor.extract(frame, observation, source_context=context)
        prediction = {**_frame_identity(manifest, item), "evidence": evidence}
        total_bytes += len(_bytes(prediction))
        if total_bytes > MAX_TEXT_REPORT_BYTES - 1024 * 1024:
            raise ValueError("actor text report exceeds its aggregate byte budget")
        predictions.append(prediction)
        for key in ("ocr_calls", "metadata_calls", "processed_pixels"):
            if type(evidence.get(key)) is not int or evidence[key] < 0:
                raise ValueError("invalid actor text execution counter: " + key)
        ocr_calls += evidence["ocr_calls"]
        metadata_calls += evidence["metadata_calls"]
        processed_pixels += evidence["processed_pixels"]
    inputs.unchanged()
    _same(extractor.identity_metadata, runtime, "extractor identity changed")
    return {
        "schema_version": 1,
        "kind": "recording_actor_text_evidence",
        "algorithm_version": ACTOR_TEXT_REPLAY_VERSION,
        "source": _source_identity(manifest),
        "manifest_raw_sha256": _sha(inputs.manifest_raw),
        "saved_tracking": {
            "report_sha256": _sha(inputs.report_raw),
            "tracks_sha256": _sha(inputs.tracks_raw),
            "tracking_window_id": inputs.report["tracking_window_id"],
        },
        "saved_detector_metadata": inputs.report.get("detector_metadata"),
        "source_sequences": list(sequences),
        "frames_processed": len(predictions),
        "runtime": runtime,
        "frames": predictions,
        "execution": {
            "ocr_calls": ocr_calls,
            "metadata_calls": metadata_calls,
            "processed_pixels": processed_pixels,
            "detector_reinference": False,
            "historical_state_updates": 0,
            "historical_selector_updates": 0,
            "reference_labels_read": False,
        },
        "scope": "saved_raw_caption_candidates_with_unverified_line_ocr",
        "nickname_roles_inferred": False,
        "owner_identity_verified": False,
        "read_only": True,
        "actionable": False,
        "action_execution": "none",
        "model_promoted": False,
        "ready_for_user_acceptance": False,
    }


def analyze_recording_actor_text(
    recording: Path,
    replay: Path,
    output: Path,
    *,
    extractor: ActorTextEvidenceExtractor,
    source_sequences: tuple[int, ...] | list[int],
) -> dict[str, Any]:
    """Perform explicitly requested OCR and publish a new, source-bound report."""
    recording, replay, output = Path(recording), Path(replay), Path(output)
    _destination(output, recording, replay)
    result = _collect(recording, replay, extractor, source_sequences)
    raw = _bytes(result) + b"\n"
    if len(raw) > MAX_TEXT_REPORT_BYTES:
        raise ValueError("actor text report exceeds its byte budget")
    publish_new(output, raw, MAX_TEXT_REPORT_BYTES, "actor text report")
    return result


def verify_recording_actor_text(
    recording: Path,
    replay: Path,
    report: Path,
    *,
    extractor: ActorTextEvidenceExtractor,
) -> dict[str, Any]:
    """Explicitly rerun OCR; this is not a passive report viewer or a new sample."""
    report = Path(report)
    raw = read_regular(report, MAX_TEXT_REPORT_BYTES, "actor text report")
    saved = _document(raw, "actor text report")
    if (
        type(saved.get("schema_version")) is not int
        or saved["schema_version"] != 1
        or saved.get("kind") != "recording_actor_text_evidence"
        or saved.get("algorithm_version") != ACTOR_TEXT_REPLAY_VERSION
    ):
        raise ValueError("unsupported actor text report schema")
    _same(saved.get("runtime"), extractor.identity_metadata, "requested OCR runtime")
    # Reject a report belonging to another legal source before any OCR call.
    current = _inputs(Path(recording), Path(replay))
    _same(saved.get("source"), _source_identity(current.manifest), "report source")
    _same(saved.get("manifest_raw_sha256"), _sha(current.manifest_raw), "raw manifest")
    _same(
        saved.get("saved_tracking"),
        {
            "report_sha256": _sha(current.report_raw),
            "tracks_sha256": _sha(current.tracks_raw),
            "tracking_window_id": current.report["tracking_window_id"],
        },
        "report tracking input",
    )
    actual = _collect(
        Path(recording),
        Path(replay),
        extractor,
        saved.get("source_sequences"),
        snapshot=current,
    )
    _same(actual, saved, "full OCR recomputation")
    current.unchanged()
    if read_regular(report, MAX_TEXT_REPORT_BYTES, "actor text report") != raw:
        raise ValueError("actor text report changed during verification")
    return actual
