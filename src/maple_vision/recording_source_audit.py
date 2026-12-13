"""Recheck one frozen recording window against a local MP4, without inference."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

# A separate engineering bound: the importer decodes from frame zero.
MAX_DECODE_PREFIX = 10_000


def _copy_verified(source: Path, target: Path, expected: str, limit: int) -> None:
    """Decode a private copy of exactly the registered bytes, not a mutable path."""
    from .recording_holdout import _descriptor_identity, _video_flags, _video_snapshot

    before = _video_snapshot(source)
    if before[2] > limit:
        raise ValueError("source exceeds the copy limit")
    digest = hashlib.sha256()
    with os.fdopen(os.open(source, _video_flags()), "rb") as stream:
        if _descriptor_identity(stream.fileno()) != before:
            raise ValueError("source changed before copying")
        remaining = before[2]
        with target.open("xb") as copied:
            while remaining:
                block = stream.read(min(remaining, 1024 * 1024))
                if not block:
                    raise ValueError("source truncated while copying")
                if remaining == before[2] and block[4:8] != b"ftyp":
                    raise ValueError("invalid MP4 header")
                copied.write(block)
                digest.update(block)
                remaining -= len(block)
            if stream.read(1) or _descriptor_identity(stream.fileno()) != before:
                raise ValueError("source changed while copying")
    if _video_snapshot(source) != before or digest.hexdigest() != expected:
        raise ValueError("source SHA-256 mismatch or file changed")


def _compare(original: dict[str, Any], decoded: dict[str, Any]) -> None:
    """Both inputs must first pass the normal recording manifest validator."""
    fields = ("source_sha256", "source_kind", "width", "height", "frame_count", "timebase", "fps")
    if any(original[key] != decoded[key] for key in fields) or any(
        original.get(key) != decoded.get(key) for key in ("source_start_frame", "video_clock")
    ):
        raise ValueError("decoded source, window or clock differs from frozen manifest")
    for left, right in zip(original["frames"], decoded["frames"], strict=True):
        if any(left[key] != right[key] for key in ("sequence", "timestamp_ms", "rgb_sha256")) or (
            left.get("pts") != right.get("pts")
        ):
            raise ValueError(f"decoded frame differs at window sequence {left['sequence']}")


def audit_recording_source(
    recording: Path, source: Path, *, manifest_sha256: str
) -> dict[str, Any]:
    """Verify selected pixels and timing only; do not score or claim independence."""
    from .catalog import canonical_json, strict_json
    from .local_files import read_regular
    from .recordings import MAX_VIDEO_BYTES, _validated_manifest, import_recording

    path = recording / "manifest.json"
    raw = read_regular(path, 16 * 1024 * 1024, "recording manifest")
    if hashlib.sha256(raw).hexdigest() != manifest_sha256:
        raise ValueError("unexpected frozen manifest SHA-256")
    original = _validated_manifest(recording)
    if canonical_json(strict_json(raw.decode("utf-8"))) != canonical_json(original):
        raise ValueError("recording manifest changed before source audit")
    if original["source_kind"] != "mp4":
        raise ValueError("source audit requires an imported MP4 window")
    start = original.get("source_start_frame", 0)
    count = original["frame_count"]
    if start + count > MAX_DECODE_PREFIX:
        raise ValueError("source audit exceeds the decode prefix limit")
    exact = original["timebase"] == "video_presentation_ticks"
    override = original["fps"] if original["timebase"] == "nominal_fps_user" else None
    with TemporaryDirectory(prefix="maple-source-audit-") as directory:
        private = Path(directory) / "source.mp4"
        _copy_verified(source, private, original["source_sha256"], MAX_VIDEO_BYTES)
        output = Path(directory) / "decoded"
        import_recording(
            private,
            output,
            source_uri=original["source_uri"],
            permission=original["permission"],
            license=original["license"],
            fps=override,
            presentation_time=exact,
            start_frame=start,
            max_frames=count,
        )
        _compare(original, _validated_manifest(output))
        if (
            _validated_manifest(recording) != original
            or read_regular(path, 16 * 1024 * 1024, "recording manifest") != raw
        ):
            raise ValueError("recording changed during source audit")
    return {
        "schema_version": 1,
        "kind": "recording_source_audit",
        "manifest_file_sha256": manifest_sha256,
        "source_sha256": original["source_sha256"],
        "session_id": original["session_id"],
        "source_start_frame": start,
        "frames_compared": count,
        "timebase": original["timebase"],
        "video_pixels_compared_to_import": True,
        "presentation_ticks_compared": exact,
        "independent_holdout_claimed": False,
        "new_model_calls": 0,
        "action_execution": "none",
        "ready_for_user_acceptance": False,
    }


def main() -> None:
    from .catalog import canonical_json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args()
    try:
        report = audit_recording_source(
            args.recording, args.source, manifest_sha256=args.manifest_sha256
        )
    except OSError:
        parser.error("unable to read local source or create private temporary files")
    except ValueError as error:
        parser.error(str(error))
    print(canonical_json(report))


if __name__ == "__main__":
    main()
