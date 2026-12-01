"""Passive, bounded feedback captures of already normalized recording PNGs.

The original recording contract is validated without decoding its source video.
Only exact selected PNG bytes and a privacy-bounded timing/identity projection
leave this module.  A recording segment is never an execution attempt.
"""

from __future__ import annotations

import hashlib
import re
import stat
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import recordings
from .catalog import canonical_json, strict_json

MAX_RECORDING_PROJECTION_FRAMES = 16
# The existing recordings._validated_manifest contract uses this bound.
MAX_RECORDING_MANIFEST_BYTES = 16 * 1024 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")
_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)")
_MAX_TIMESTAMP_MS = (2**64 - 1) * (2**31 - 1) * 1000
_OPERATIONS = {
    "video_decodes": 0,
    "model_calls": 0,
    "observation_runs": 0,
    "replays": 0,
    "game_inputs": 0,
}
_FALSE_FLAGS = {
    "is_execution_attempt": False,
    "claims_action_success": False,
    "ready_for_user_acceptance": False,
}


class RecordingFeedbackConflict(ValueError):
    """A registered recording no longer has the expected saved identity/bytes."""


@dataclass(frozen=True)
class CapturedRecordingProjection:
    metadata: dict[str, Any]
    files: dict[str, bytes]


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _digest(value: object, label: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise ValueError(f"invalid recording projection {label}")
    return value


def _integer(value: object, label: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"invalid recording projection {label}")
    return value


def _decimal(value: object, label: str, low: int, high: int) -> int:
    if (
        not isinstance(value, str)
        or len(value) > 40
        or _DECIMAL.fullmatch(value) is None
        or str(int(value)) != value
    ):
        raise ValueError(f"recording projection {label} must be canonical decimal text")
    result = int(value)
    if not low <= result <= high:
        raise ValueError(f"invalid recording projection {label}")
    return result


def _object(value: object, keys: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError(f"invalid recording projection {label}")
    return value


def _read(path: Path, limit: int) -> bytes:
    # Function-local dependency permits feedback context validation to import
    # this module without a feedback_bundle <-> recording_feedback cycle.
    from .feedback_bundle import _read as read_feedback_file

    try:
        return read_feedback_file(path, limit)
    except (OSError, ValueError) as exc:
        raise RecordingFeedbackConflict("saved recording file is unavailable or changed") from exc


def _verified_manifest(recording: Path, session_id: str) -> tuple[Path, dict[str, Any], bytes]:
    """Bind one existing-contract validation to one captured raw manifest."""
    from .feedback_bundle import _directories, _not_link

    _digest(session_id, "session identity")
    root = Path(recording).absolute()
    if root.resolve() != root or not root.is_dir():
        raise ValueError("recording must be a real normalized local directory")
    raw = _read(root / "manifest.json", MAX_RECORDING_MANIFEST_BYTES)
    try:
        captured = strict_json(raw.decode("utf-8"))
        if not isinstance(captured, dict):
            raise ValueError("recording manifest must be an object")
        count = _integer(captured.get("frame_count"), "session frame count", 1, 10000)
        frame_root = root / "frames"
        _directories(frame_root)
        expected_names = {f"{sequence:06d}.png" for sequence in range(count)}
        found = set()
        for path in frame_root.iterdir():
            info = path.lstat()
            if (
                not _not_link(info)
                or not stat.S_ISREG(info.st_mode)
                or path.name not in expected_names
            ):
                raise ValueError("recording frame inventory contains an undeclared or linked entry")
            found.add(path.name)
            if len(found) > count:
                raise ValueError("recording frame inventory exceeds its declared count")
        if found != expected_names:
            raise ValueError("recording frame inventory is incomplete")
        verified = recordings._validated_manifest(root)
        if canonical_json(verified) != canonical_json(captured):
            raise RecordingFeedbackConflict("recording manifest changed during validation")
        if captured.get("session_id") != session_id:
            raise RecordingFeedbackConflict(
                "recording session differs from its registered identity"
            )
    except (OSError, UnicodeError, ValueError) as exc:
        raise RecordingFeedbackConflict(
            "saved recording failed its manifest/frame contract"
        ) from exc
    if _read(root / "manifest.json", MAX_RECORDING_MANIFEST_BYTES) != raw:
        raise RecordingFeedbackConflict("recording manifest bytes changed during validation")
    return root, captured, raw


def _session_information(manifest: dict[str, Any], raw: bytes) -> dict[str, Any]:
    source_start = manifest.get("source_start_frame", 0)
    exact = manifest["timebase"] == "video_presentation_ticks"
    first = manifest["frames"][0]
    return {
        "session_id": manifest["session_id"],
        "source_manifest_schema_version": manifest["schema_version"],
        "source_manifest_sha256": _sha(raw),
        "source_manifest_bytes": len(raw),
        "source_kind": manifest["source_kind"],
        "frame_count": manifest["frame_count"],
        "source_start_frame": str(source_start),
        "timing": {
            "accuracy": "source_pts" if exact else "nominal_fps_only",
            "timebase": manifest["timebase"],
            "fps": manifest["fps"],
            "video_clock": deepcopy(manifest["video_clock"]) if exact else None,
            "session_origin": {
                "sequence": 0,
                "source_frame_index": str(source_start),
                "timestamp_ms": str(first["timestamp_ms"]),
                "pts": str(first["pts"]) if exact else None,
            },
        },
    }


def recording_catalog_entry(recording: Path, *, session_id: str) -> dict[str, Any]:
    """Return a verified, safe catalog entry with no original source free text."""
    _, manifest, raw = _verified_manifest(recording, session_id)
    return {
        **_session_information(manifest, raw),
        "label": "录像 " + session_id[:12],
        "width": manifest["width"],
        "height": manifest["height"],
        **deepcopy(_FALSE_FLAGS),
    }


def _timing_contract(
    metadata: dict[str, Any], version: int, source_start: int
) -> tuple[dict[str, Any], Fraction | None, int | None, float | None]:
    timing = _object(
        metadata["timing"],
        {"accuracy", "timebase", "fps", "video_clock", "session_origin"},
        "timing",
    )
    origin = _object(
        timing["session_origin"],
        {"sequence", "source_frame_index", "timestamp_ms", "pts"},
        "session timing origin",
    )
    _integer(origin["sequence"], "origin sequence", 0, 0)
    if _decimal(origin["source_frame_index"], "origin source index", 0, 2**53) != source_start:
        raise ValueError("recording projection source origin differs from its session")
    _decimal(origin["timestamp_ms"], "origin timestamp", 0, 0)
    exact = timing["timebase"] == "video_presentation_ticks"
    if version == 1 and exact or version == 2 and not exact:
        raise ValueError("recording projection schema and timing differ")
    if exact:
        if (
            metadata["source_kind"] != "mp4"
            or timing["accuracy"] != "source_pts"
            or timing["fps"] is not None
        ):
            raise ValueError("recording projection presentation timing is inconsistent")
        spec = _object(
            timing["video_clock"], {"stream_index", "numerator", "denominator"}, "video clock"
        )
        _integer(spec["stream_index"], "video stream index", 0, 2**31 - 1)
        clock = Fraction(
            _integer(spec["numerator"], "clock numerator", 1, 2**31 - 1),
            _integer(spec["denominator"], "clock denominator", 1, 2**31 - 1),
        )
        first_pts = _decimal(origin["pts"], "origin PTS", -(2**63), 2**63 - 1)
        return timing, clock, first_pts, None
    if (
        timing["accuracy"] != "nominal_fps_only"
        or timing["timebase"] not in {"nominal_fps_user", "nominal_fps_video_metadata"}
        or timing["video_clock"] is not None
        or origin["pts"] is not None
        or metadata["source_kind"] == "png_directory"
        and timing["timebase"] != "nominal_fps_user"
    ):
        raise ValueError("recording projection nominal timing is inconsistent")
    return timing, None, None, recordings._fps(timing["fps"])


def validate_recording_projection_metadata(value: object) -> dict[str, Any]:
    """Validate frozen metadata without consulting or re-running the original.

    This checks the self-contained timing and byte references, not an external
    attestation of the original manifest. Callers retain the captured identity
    and independently verify the saved PNG bytes named by each frame.
    """
    from . import feedback_bundle as feedback

    metadata = _object(
        value,
        {
            "schema_version",
            "kind",
            "scope",
            "session_id",
            "source_manifest_schema_version",
            "source_manifest_sha256",
            "source_manifest_bytes",
            "source_kind",
            "frame_count",
            "source_start_frame",
            "selected_range",
            "selected_frame_count",
            "omitted_before",
            "omitted_after",
            "timing",
            "frames",
            "total_frame_bytes",
            "total_frame_pixels",
            "capture_sha256",
            "is_execution_attempt",
            "claims_action_success",
            "ready_for_user_acceptance",
            "operations_performed",
        },
        "metadata fields",
    )
    _integer(metadata["schema_version"], "schema version", 1, 1)
    if (
        metadata["kind"] != "saved_recording_frame_projection"
        or metadata["scope"] != "selected_saved_recording_frames"
        or metadata["source_kind"] not in {"mp4", "png_directory"}
        or any(metadata[key] is not False for key in _FALSE_FLAGS)
        or canonical_json(metadata["operations_performed"]) != canonical_json(_OPERATIONS)
    ):
        raise ValueError("recording projection scope or operation claims are invalid")
    _digest(metadata["session_id"], "session identity")
    _digest(metadata["source_manifest_sha256"], "source manifest digest")
    _integer(
        metadata["source_manifest_bytes"], "source manifest bytes", 1, MAX_RECORDING_MANIFEST_BYTES
    )
    version = _integer(metadata["source_manifest_schema_version"], "source schema", 1, 3)
    count = _integer(metadata["frame_count"], "session frame count", 1, 10000)
    source_start = _decimal(metadata["source_start_frame"], "source start", 0, 2**53)
    if (version == 3) != (source_start > 0):
        raise ValueError("recording projection source window differs from its schema")
    if metadata["source_kind"] == "png_directory" and source_start + count > 2**53:
        raise ValueError("recording projection PNG source window exceeds the original frame bound")
    selected = _integer(
        metadata["selected_frame_count"],
        "selected frame count",
        1,
        min(MAX_RECORDING_PROJECTION_FRAMES, feedback.MAX_SELECTED - 1, feedback.MAX_SOURCES - 1),
    )
    selection = _object(metadata["selected_range"], {"start", "end_exclusive"}, "selected range")
    start = _integer(selection["start"], "start sequence", 0, count - 1)
    end = _integer(selection["end_exclusive"], "end sequence", 1, count)
    if end - start != selected:
        raise ValueError("recording projection must preserve one continuous exact range")
    if (
        _integer(metadata["omitted_before"], "omitted before", 0, count) != start
        or _integer(metadata["omitted_after"], "omitted after", 0, count) != count - end
    ):
        raise ValueError("recording projection omitted counts differ from its range")
    _, clock, first_pts, rate = _timing_contract(metadata, version, source_start)
    frames = metadata["frames"]
    if not isinstance(frames, list) or len(frames) != selected:
        raise ValueError("recording projection frame count differs from its selection")
    total_bytes = total_pixels = 0
    dimensions = None
    previous_pts = None
    for sequence, frame in enumerate(frames, start=start):
        item = _object(
            frame,
            {
                "sequence",
                "source_frame_index",
                "timestamp_ms",
                "pts",
                "file",
                "sha256",
                "rgb_sha256",
                "bytes",
                "width",
                "height",
            },
            "frame",
        )
        if (
            _integer(item["sequence"], "frame sequence", 0, 9999) != sequence
            or item["file"] != f"frame-{sequence:06d}.png"
            or _decimal(item["source_frame_index"], "source frame index", 0, 2**53 + 9999)
            != source_start + sequence
        ):
            raise ValueError("recording projection frame mapping is inconsistent")
        timestamp = _decimal(item["timestamp_ms"], "frame timestamp", 0, _MAX_TIMESTAMP_MS)
        if clock is not None:
            assert first_pts is not None
            pts = _decimal(item["pts"], "frame PTS", -(2**63), 2**63 - 1)
            if (
                pts < first_pts
                or (sequence == 0 and pts != first_pts)
                or (sequence > 0 and pts <= first_pts)
                or (previous_pts is not None and pts <= previous_pts)
                or timestamp != round((pts - first_pts) * clock * 1000)
            ):
                raise ValueError("recording projection PTS differs from the original session clock")
            previous_pts = pts
        else:
            assert rate is not None
            if item["pts"] is not None or timestamp != recordings._timestamp(sequence, rate):
                raise ValueError("recording projection nominal timing is inconsistent")
        _digest(item["sha256"], "frame digest")
        _digest(item["rgb_sha256"], "frame RGB digest")
        size = _integer(
            item["bytes"],
            "frame bytes",
            1,
            min(recordings.MAX_FRAME_BYTES, feedback.MAX_FILE_BYTES),
        )
        width = _integer(item["width"], "frame width", 1, min(8192, feedback.MAX_IMAGE_SIDE))
        height = _integer(item["height"], "frame height", 1, min(8192, feedback.MAX_IMAGE_SIDE))
        if width * height > min(recordings.MAX_FRAME_PIXELS, feedback.MAX_IMAGE_PIXELS):
            raise ValueError("recording projection frame exceeds its pixel limit")
        if dimensions is not None and dimensions != (width, height):
            raise ValueError("recording projection dimensions differ within one session")
        dimensions = (width, height)
        total_bytes += size
        total_pixels += width * height
    if (
        _integer(metadata["total_frame_bytes"], "total bytes", 1, feedback.MAX_TOTAL_BYTES)
        != total_bytes
        or _integer(
            metadata["total_frame_pixels"],
            "total pixels",
            1,
            min(recordings.MAX_TOTAL_PIXELS, feedback.MAX_TOTAL_IMAGE_PIXELS),
        )
        != total_pixels
    ):
        raise ValueError("recording projection totals differ from its frames")
    identity = {key: item for key, item in metadata.items() if key != "capture_sha256"}
    if _digest(metadata["capture_sha256"], "capture digest") != _sha(
        canonical_json(identity).encode("utf-8")
    ):
        raise ValueError("recording projection capture digest differs from its metadata")
    metadata_bytes = len((canonical_json(metadata) + "\n").encode("utf-8"))
    if (
        metadata_bytes > feedback.MAX_TEXT_BYTES
        or total_bytes + metadata_bytes > feedback.MAX_TOTAL_BYTES
    ):
        raise ValueError("recording projection exceeds feedback byte limits")
    return deepcopy(metadata)


def capture_recording_projection(
    recording: Path, *, session_id: str, start_sequence: int, frame_count: int
) -> CapturedRecordingProjection:
    """Capture 1..16 exact consecutive saved frames; never decode source video."""
    from . import feedback_bundle as feedback

    start = _integer(start_sequence, "start sequence", 0, 9999)
    selected = _integer(
        frame_count,
        "selected frame count",
        1,
        min(MAX_RECORDING_PROJECTION_FRAMES, feedback.MAX_SELECTED - 1, feedback.MAX_SOURCES - 1),
    )
    root, manifest, manifest_raw = _verified_manifest(recording, session_id)
    end = start + selected
    if end > manifest["frame_count"]:
        raise ValueError("recording projection range exceeds the saved session")
    if manifest["width"] * manifest["height"] * selected > min(
        recordings.MAX_TOTAL_PIXELS, feedback.MAX_TOTAL_IMAGE_PIXELS
    ):
        raise ValueError("recording projection exceeds the feedback total pixel limit")
    files = {}
    frames = []
    source_start = manifest.get("source_start_frame", 0)
    exact = manifest["timebase"] == "video_presentation_ticks"
    total_bytes = total_pixels = 0
    for item in manifest["frames"][start:end]:
        raw = _read(root / item["file"], min(recordings.MAX_FRAME_BYTES, feedback.MAX_FILE_BYTES))
        if _sha(raw) != item["sha256"]:
            raise RecordingFeedbackConflict("selected recording PNG differs from its manifest")
        width, height, pixels = recordings._png(raw)
        if (width, height) != (item["width"], item["height"]) or _sha(pixels) != item["rgb_sha256"]:
            raise RecordingFeedbackConflict(
                "selected recording RGB or dimensions differ from its manifest"
            )
        name = f"frame-{item['sequence']:06d}.png"
        files[name] = raw
        total_bytes += len(raw)
        total_pixels += width * height
        if total_bytes > feedback.MAX_TOTAL_BYTES:
            raise ValueError("recording projection exceeds the feedback total byte limit")
        frames.append(
            {
                "sequence": item["sequence"],
                "source_frame_index": str(source_start + item["sequence"]),
                "timestamp_ms": str(item["timestamp_ms"]),
                "pts": str(item["pts"]) if exact else None,
                "file": name,
                "sha256": _sha(raw),
                "rgb_sha256": _sha(pixels),
                "bytes": len(raw),
                "width": width,
                "height": height,
            }
        )
    if _read(root / "manifest.json", MAX_RECORDING_MANIFEST_BYTES) != manifest_raw:
        raise RecordingFeedbackConflict("recording manifest bytes changed during frame capture")
    metadata = {
        "schema_version": 1,
        "kind": "saved_recording_frame_projection",
        "scope": "selected_saved_recording_frames",
        **_session_information(manifest, manifest_raw),
        "selected_range": {"start": start, "end_exclusive": end},
        "selected_frame_count": selected,
        "omitted_before": start,
        "omitted_after": manifest["frame_count"] - end,
        "frames": frames,
        "total_frame_bytes": total_bytes,
        "total_frame_pixels": total_pixels,
        **deepcopy(_FALSE_FLAGS),
        "operations_performed": deepcopy(_OPERATIONS),
    }
    metadata["capture_sha256"] = _sha(canonical_json(metadata).encode("utf-8"))
    return CapturedRecordingProjection(validate_recording_projection_metadata(metadata), files)
