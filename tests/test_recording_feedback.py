"""Authored normalized recording contracts; no actual MP4 decoding or model runs."""

from __future__ import annotations

import copy
import hashlib
import io
import json
from fractions import Fraction
from pathlib import Path

import pytest
from PIL import Image

from maple_vision import feedback_bundle, recordings
from maple_vision.catalog import canonical_json
from maple_vision.recording_feedback import (
    RecordingFeedbackConflict,
    capture_recording_projection,
    recording_catalog_entry,
    validate_recording_projection_metadata,
)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def authored_recording(
    parent: Path,
    *,
    pts: tuple[int, ...] | None = None,
    source_start_frame: int = 0,
    video_clock: tuple[int, int] = (1, 1000),
    count: int = 4,
    nominal_mp4: bool = False,
    fps: float = 20.0,
    size: tuple[int, int] = (3, 2),
) -> tuple[Path, dict]:
    """Author the existing normalized contract directly, without any video.

    An MP4-kind fixture states only a hypothetical saved decoder contract. Its
    explicit self-authored provenance never claims a real video was decoded.
    This helper is reusable by browser and installed-package engineering tests.
    """
    root = parent / "authored-recording"
    (root / "frames").mkdir(parents=True)
    mp4 = pts is not None or nominal_mp4
    count = len(pts) if pts is not None else count
    frames = []
    for sequence in range(count):
        image = Image.new("RGB", size, (sequence % 256, 21, 37))
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        raw = stream.getvalue()
        (root / f"frames/{sequence:06d}.png").write_bytes(raw)
        timestamp = (
            round((pts[sequence] - pts[0]) * Fraction(*video_clock) * 1000)
            if pts is not None
            else round(sequence * 1000 / fps)
        )
        row = {
            "sequence": sequence,
            "timestamp_ms": timestamp,
            "file": f"frames/{sequence:06d}.png",
            "sha256": _sha(raw),
            "rgb_sha256": _sha(image.tobytes()),
            "source_name": (
                f"video-frame-{source_start_frame + sequence:06d}"
                if mp4
                else f"authored-source-{source_start_frame + sequence:06d}.png"
            ),
            "source_sha256": None if mp4 else _sha(raw),
            "width": size[0],
            "height": size[1],
        }
        if pts is not None:
            row["pts"] = pts[sequence]
        frames.append(row)
    manifest = {
        "schema_version": 3 if source_start_frame else (2 if pts is not None else 1),
        "kind": "offline_recording",
        "scope": "user_supplied_recording",
        "source_kind": "mp4" if mp4 else "png_directory",
        "source_uri": "urn:self:authored-recording-feedback-fixture-private-marker",
        "permission": "self_authored",
        "license": "CC0-1.0 authored-private-license-marker",
        "source_name": "authored-private-name-marker.mp4" if mp4 else "authored-private-inputs",
        "source_sha256": (
            _sha(b"authored normalized MP4 fixture; no video was decoded")
            if mp4
            else _sha(
                canonical_json(
                    [
                        {"name": item["source_name"], "sha256": item["source_sha256"]}
                        for item in frames
                    ]
                ).encode("utf-8")
            )
        ),
        "source_hash_basis": "mp4_file" if mp4 else "selected_png_inputs",
        "fps": None if pts is not None else fps,
        "timebase": (
            "video_presentation_ticks"
            if pts is not None
            else "nominal_fps_video_metadata"
            if nominal_mp4
            else "nominal_fps_user"
        ),
        "frame_count": count,
        "width": size[0],
        "height": size[1],
        "max_frames": count,
        "total_source_frames": None if mp4 else source_start_frame + count,
        "truncated": False,
        "completion_reason": "decoder_stopped" if mp4 else "directory_complete",
        "frames": frames,
    }
    if source_start_frame:
        manifest["source_start_frame"] = source_start_frame
    if pts is not None:
        manifest["video_clock"] = {
            "stream_index": 0,
            "numerator": video_clock[0],
            "denominator": video_clock[1],
        }
    manifest["session_id"] = _sha(canonical_json(manifest).encode("utf-8"))
    (root / "manifest.json").write_text(canonical_json(manifest) + "\n", encoding="utf-8")
    return root, manifest


def _capture(root: Path, manifest: dict, start: int = 1, count: int = 2):
    return capture_recording_projection(
        root, session_id=manifest["session_id"], start_sequence=start, frame_count=count
    )


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"nominal_mp4": True},
        {"pts": (100, 101, 105, 110)},
        {"source_start_frame": 17},
        {"source_start_frame": 17, "pts": (-100, -99, -95, -90)},
    ],
)
def test_saved_schema_variants_preserve_exact_selected_png_and_manifest_identity(tmp_path, options):
    root, manifest = authored_recording(tmp_path, **options)
    result = _capture(root, manifest)
    metadata = result.metadata
    assert metadata["session_id"] == manifest["session_id"]
    assert metadata["source_manifest_schema_version"] == manifest["schema_version"]
    raw_manifest = (root / "manifest.json").read_bytes()
    assert (metadata["source_manifest_sha256"], metadata["source_manifest_bytes"]) == (
        _sha(raw_manifest),
        len(raw_manifest),
    )
    assert metadata["selected_range"] == {"start": 1, "end_exclusive": 3}
    assert (metadata["omitted_before"], metadata["omitted_after"]) == (1, 1)
    assert set(result.files) == {"frame-000001.png", "frame-000002.png"}
    for row in metadata["frames"]:
        sequence = row["sequence"]
        assert result.files[row["file"]] == (root / f"frames/{sequence:06d}.png").read_bytes()
        assert row["timestamp_ms"] == str(manifest["frames"][sequence]["timestamp_ms"])
        assert row["source_frame_index"] == str(manifest.get("source_start_frame", 0) + sequence)
    assert metadata["is_execution_attempt"] is False
    assert metadata["claims_action_success"] is False
    assert metadata["ready_for_user_acceptance"] is False
    assert all(
        value == 0 and type(value) is int for value in metadata["operations_performed"].values()
    )
    assert validate_recording_projection_metadata(metadata) == metadata
    assert _capture(root, manifest) == result


@pytest.mark.parametrize("base", [-(2**60), 2**53 + 17])
def test_exact_pts_keep_submillisecond_distinctions_and_original_session_origin(tmp_path, base):
    root, manifest = authored_recording(
        tmp_path,
        pts=(base, base + 1, base + 2, base + 1001),
        source_start_frame=2**53,
        video_clock=(1, 1_000_000),
    )
    result = _capture(root, manifest)
    timing = result.metadata["timing"]
    assert timing["accuracy"] == "source_pts"
    assert timing["session_origin"] == {
        "sequence": 0,
        "source_frame_index": str(2**53),
        "timestamp_ms": "0",
        "pts": str(base),
    }
    assert [row["pts"] for row in result.metadata["frames"]] == [str(base + 1), str(base + 2)]
    assert [row["timestamp_ms"] for row in result.metadata["frames"]] == ["0", "0"]
    assert [row["source_frame_index"] for row in result.metadata["frames"]] == [
        str(2**53 + 1),
        str(2**53 + 2),
    ]


def test_timestamp_above_javascript_integer_range_remains_exact_decimal_text(tmp_path):
    root, manifest = authored_recording(
        tmp_path, pts=(-(2**63), 2**63 - 1), video_clock=(2**31 - 1, 1)
    )
    result = _capture(root, manifest, 1, 1)
    expected = str((2**64 - 1) * (2**31 - 1) * 1000)
    assert result.metadata["frames"][0]["timestamp_ms"] == expected


def test_catalog_and_projection_do_not_export_source_free_text_or_original_manifest(tmp_path):
    root, manifest = authored_recording(tmp_path)
    catalog = recording_catalog_entry(root, session_id=manifest["session_id"])
    result = _capture(root, manifest)
    encoded = canonical_json({"catalog": catalog, "metadata": result.metadata})
    for private in (manifest["source_uri"], manifest["source_name"], manifest["license"]):
        assert private not in encoded
    assert catalog["label"] == "录像 " + manifest["session_id"][:12]
    assert catalog["timing"]["accuracy"] == "nominal_fps_only"
    assert catalog["timing"]["video_clock"] is None
    assert all(row["pts"] is None for row in result.metadata["frames"])
    assert "manifest.json" not in result.files


def test_passive_capture_never_runs_import_video_observation_or_replay(tmp_path, monkeypatch):
    root, manifest = authored_recording(tmp_path, pts=(1, 2, 3, 4))

    def forbidden(*args, **kwargs):
        raise AssertionError("passive recording projection attempted runtime work")

    for name in (
        "import_recording",
        "_presentation_frames",
        "_video_frames",
        "observe_recording",
        "iter_recording",
    ):
        monkeypatch.setattr(recordings, name, forbidden)
    validated = recordings._validated_manifest
    calls = []

    def counted(path):
        calls.append(path)
        return validated(path)

    monkeypatch.setattr(recordings, "_validated_manifest", counted)
    assert _capture(root, manifest).metadata["selected_frame_count"] == 2
    assert calls == [root]


@pytest.mark.parametrize(
    ("start", "count"),
    [
        (-1, 1),
        (True, 1),
        (0, 0),
        (0, True),
        (0, 17),
        (3, 2),
        (4, 1),
        (10000, 1),
    ],
)
def test_invalid_or_missing_frame_ranges_never_truncate_or_substitute(tmp_path, start, count):
    root, manifest = authored_recording(tmp_path)
    with pytest.raises(ValueError):
        _capture(root, manifest, start, count)


def test_sixteen_exact_frames_are_allowed_but_no_automatic_sampling(tmp_path):
    root, manifest = authored_recording(tmp_path, count=18)
    result = _capture(root, manifest, 1, 16)
    assert [row["sequence"] for row in result.metadata["frames"]] == list(range(1, 17))
    assert len(result.files) == 16


@pytest.mark.parametrize("change", ["manifest", "selected_png", "missing", "linked_frame"])
def test_changed_or_unavailable_registered_inputs_are_rejected(tmp_path, change):
    root, manifest = authored_recording(tmp_path)
    path = root / ("manifest.json" if change == "manifest" else "frames/000001.png")
    if change == "manifest":
        changed = json.loads(path.read_bytes())
        changed["source_name"] = "changed-source"
        path.write_text(canonical_json(changed), encoding="utf-8")
    elif change == "selected_png":
        path.write_bytes(path.read_bytes() + b" ")
    elif change == "missing":
        path.unlink()
    else:
        target = tmp_path / "outside.png"
        target.write_bytes(path.read_bytes())
        path.unlink()
        try:
            path.symlink_to(target)
        except OSError:
            pytest.skip("symlink creation unavailable")
    with pytest.raises(ValueError):
        _capture(root, manifest)


@pytest.mark.parametrize("change", ["manifest", "selected_png"])
def test_actual_reads_after_contract_validation_remain_bound_to_validated_bytes(
    tmp_path, monkeypatch, change
):
    root, manifest = authored_recording(tmp_path)
    validate = recordings._validated_manifest

    def changed_after_validation(path):
        result = validate(path)
        target = root / ("manifest.json" if change == "manifest" else "frames/000001.png")
        target.write_bytes(target.read_bytes() + b" ")
        return result

    monkeypatch.setattr(recordings, "_validated_manifest", changed_after_validation)
    with pytest.raises(RecordingFeedbackConflict):
        _capture(root, manifest)


def test_same_length_selected_png_replacement_after_verification_is_rejected(tmp_path, monkeypatch):
    root, manifest = authored_recording(tmp_path)
    validate = recordings._validated_manifest

    def changed_after_validation(path):
        result = validate(path)
        target = root / "frames/000001.png"
        original = target.read_bytes()
        target.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        assert target.stat().st_size == len(original)
        return result

    monkeypatch.setattr(recordings, "_validated_manifest", changed_after_validation)
    with pytest.raises(RecordingFeedbackConflict, match="PNG differs"):
        _capture(root, manifest)


def test_only_the_validated_raw_manifest_identity_can_be_captured(tmp_path, monkeypatch):
    root, manifest = authored_recording(tmp_path)
    original = (root / "manifest.json").read_bytes()
    validate = recordings._validated_manifest

    def another_valid_manifest_then_restore(path):
        other = json.loads(original)
        other["source_name"] = "another-authored-source"
        other["session_id"] = _sha(
            canonical_json(
                {key: value for key, value in other.items() if key != "session_id"}
            ).encode("utf-8")
        )
        (root / "manifest.json").write_text(canonical_json(other), encoding="utf-8")
        result = validate(path)
        (root / "manifest.json").write_bytes(original)
        return result

    monkeypatch.setattr(recordings, "_validated_manifest", another_valid_manifest_then_restore)
    with pytest.raises(RecordingFeedbackConflict):
        _capture(root, manifest)


def test_wrong_registered_session_identity_is_never_rebound(tmp_path):
    root, _ = authored_recording(tmp_path)
    with pytest.raises(RecordingFeedbackConflict):
        capture_recording_projection(root, session_id="0" * 64, start_sequence=0, frame_count=1)


def test_metadata_preserves_original_png_source_window_upper_bound(tmp_path):
    # A PNG source has a known total_source_frames <= 2**53. Its registered
    # window can end exactly at that count, but cannot extend one frame beyond.
    root, manifest = authored_recording(tmp_path, source_start_frame=2**53 - 4)
    captured = _capture(root, manifest)
    assert validate_recording_projection_metadata(captured.metadata) == captured.metadata

    changed_manifest = copy.deepcopy(manifest)
    changed_manifest["source_start_frame"] += 1
    changed_manifest["total_source_frames"] += 1
    changed_manifest["session_id"] = _sha(
        canonical_json(
            {key: value for key, value in changed_manifest.items() if key != "session_id"}
        ).encode("utf-8")
    )
    raw = (canonical_json(changed_manifest) + "\n").encode("utf-8")
    (root / "manifest.json").write_bytes(raw)
    with pytest.raises(ValueError, match="total_source_frames"):
        recordings._validated_manifest(root)

    metadata = copy.deepcopy(captured.metadata)
    metadata["session_id"] = changed_manifest["session_id"]
    metadata["source_manifest_sha256"] = _sha(raw)
    metadata["source_manifest_bytes"] = len(raw)
    metadata["source_start_frame"] = str(changed_manifest["source_start_frame"])
    metadata["timing"]["session_origin"]["source_frame_index"] = metadata["source_start_frame"]
    for frame in metadata["frames"]:
        frame["source_frame_index"] = str(
            changed_manifest["source_start_frame"] + frame["sequence"]
        )
    metadata["capture_sha256"] = _sha(
        canonical_json(
            {key: value for key, value in metadata.items() if key != "capture_sha256"}
        ).encode("utf-8")
    )
    with pytest.raises(ValueError, match="PNG source window"):
        validate_recording_projection_metadata(metadata)


@pytest.mark.parametrize(
    ("constant", "value"),
    [
        ("MAX_TOTAL_IMAGE_PIXELS", 11),
        ("MAX_IMAGE_PIXELS", 5),
        ("MAX_IMAGE_SIDE", 2),
        ("MAX_FILE_BYTES", 32),
        ("MAX_TOTAL_BYTES", 100),
    ],
)
def test_capture_uses_actual_feedback_budgets(tmp_path, monkeypatch, constant, value):
    root, manifest = authored_recording(tmp_path)
    monkeypatch.setattr(feedback_bundle, constant, value)
    with pytest.raises(ValueError):
        _capture(root, manifest)


def test_returned_metadata_is_independent_and_frozen_copy_survives_source_removal(tmp_path):
    root, manifest = authored_recording(tmp_path)
    first = _capture(root, manifest)
    second = _capture(root, manifest)
    first.metadata["timing"]["session_origin"]["source_frame_index"] = "99"
    assert second.metadata["timing"]["session_origin"]["source_frame_index"] == "0"
    original_files = dict(second.files)
    root.rename(tmp_path / "source-unavailable")
    assert validate_recording_projection_metadata(second.metadata) == second.metadata
    assert second.files == original_files


@pytest.mark.parametrize(
    "field",
    [
        "numeric_pts",
        "leading_zero_pts",
        "origin",
        "timestamp",
        "scope",
        "source_uri",
        "pts_reuses_origin",
    ],
)
def test_metadata_rejects_malformed_timing_and_private_fields_even_after_rehash(tmp_path, field):
    root, manifest = authored_recording(tmp_path, pts=(100, 101, 102, 103))
    changed = copy.deepcopy(_capture(root, manifest).metadata)
    if field == "numeric_pts":
        changed["frames"][0]["pts"] = 101
    elif field == "leading_zero_pts":
        changed["frames"][0]["pts"] = "0101"
    elif field == "origin":
        changed["timing"]["session_origin"]["sequence"] = 1
    elif field == "timestamp":
        changed["frames"][0]["timestamp_ms"] = "999"
    elif field == "pts_reuses_origin":
        changed["frames"][0]["pts"] = changed["timing"]["session_origin"]["pts"]
        changed["frames"][0]["timestamp_ms"] = "0"
    elif field == "scope":
        changed["is_execution_attempt"] = 0
    else:
        changed["source_uri"] = "private original provenance must not be exported"
    changed["capture_sha256"] = _sha(
        canonical_json(
            {key: value for key, value in changed.items() if key != "capture_sha256"}
        ).encode("utf-8")
    )
    with pytest.raises(ValueError):
        validate_recording_projection_metadata(changed)
