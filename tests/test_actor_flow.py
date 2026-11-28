"""Independent authored-pixel checks for causal original-seed actor flow.

The motion oracle is the integer translation used to paint an authored figure.
No real recording, reviewed game label, or detector prediction defines it.
"""

import copy
import hashlib
import subprocess
import sys
from dataclasses import replace

import cv2
import numpy as np
import pytest
from PIL import Image

from maple_vision.actor_flow import (
    ActorFlowConfig,
    ActorFlowDetector,
    build_recording_actor_flow,
    create_recording_actor_flow,
)
from maple_vision.catalog import canonical_json
from maple_vision.evaluation import _detector_metadata
from maple_vision.recording_tracking import track_recording, verify_recording_tracking
from maple_vision.recordings import import_recording, iter_recording
from maple_vision.scene import ImageFrame

ACTOR_SIZE = (32, 40)
ANCHOR_POINT = (32, 35)


def _sprite():
    # Four-pixel cells give visible spatial corners rather than single-pixel
    # impulses; all three channels carry the same authored luminance texture.
    cells = np.random.default_rng(318).integers(45, 230, (10, 8), dtype=np.uint8)
    gray = np.repeat(np.repeat(cells, 4, axis=0), 4, axis=1)
    return np.repeat(gray[:, :, None], 3, axis=2)


def _box(point):
    x, y = point
    width, height = ACTOR_SIZE
    return (x, y, x + width, y + height)


def _image(*, target=ANCHOR_POINT, other=None, phase=0, partial=False, size=(224, 160)):
    height, width = size[1], size[0]
    y, x = np.indices((height, width))
    background = (18 + ((x * 3 + y * 5 + phase * 7) % 9)).astype(np.uint8)
    pixels = np.repeat(background[:, :, None], 3, axis=2)
    for point in (other, target):
        if point is None:
            continue
        left, top, right, bottom = _box(point)
        pixels[top:bottom, left:right] = _sprite()
    if partial and target is not None:
        left, top, right, bottom = _box(target)
        # Only an 8x8 island of the original figure remains visible. New
        # corners on this occluder must not replenish the original seed IDs.
        pixels[top:bottom, left:right] = (21, 21, 21)
        pixels[top + 16 : top + 24, left + 12 : left + 20] = _sprite()[16:24, 12:20]
    return pixels


def _recording(root, images, *, anchor=0, source_start=0, point=ANCHOR_POINT, config=None):
    source = root / "input"
    source.mkdir(parents=True)
    for index, pixels in enumerate([images[0]] * source_start + images):
        Image.fromarray(pixels).save(source / f"{index:04d}.png")
    recording = root / "recording"
    import_recording(
        source,
        recording,
        source_uri="urn:authored:independent-original-seed-flow",
        permission="self_authored",
        license="CC0",
        fps=20,
        start_frame=source_start,
        max_frames=len(images),
    )
    specification = root / "flow.json"
    document = create_recording_actor_flow(
        recording,
        specification,
        source_sequence=source_start + anchor,
        actor_bbox=_box(point),
        reviewer="independent authored-pixel reviewer",
        subject="original textured figure",
        config=config,
    )
    return recording, specification, document


def _frame(pixels, sequence, timestamp_ms=None):
    height, width, _ = pixels.shape
    return ImageFrame(
        sequence,
        sequence * 50 if timestamp_ms is None else timestamp_ms,
        width,
        height,
        pixels.tobytes(),
    )


def test_tracks_authored_xy_motion_through_background_change_and_distant_identical_figure(tmp_path):
    positions = [(32, 35), (34, 36), (36, 37), (38, 38), (36, 37), (34, 36), (32, 35)]
    images = [
        _image(target=point, other=(150 - index * 2, 60), phase=index)
        for index, point in enumerate(positions)
    ]
    recording, specification, _ = _recording(tmp_path, images)
    detector = ActorFlowDetector(recording, specification)
    identity = copy.deepcopy(detector.identity_metadata)
    for frame, point in zip(iter_recording(recording), positions, strict=True):
        found = detector.detect(frame)
        assert len(found) == 1
        assert found[0].class_id == "player"
        assert found[0].bbox == pytest.approx(_box(point), abs=0.75)
        assert 0.5 <= found[0].confidence <= 1
        assert detector.identity_metadata == identity
    assert detector.diagnostic_state["status"] == "tracking"
    assert detector.diagnostic_state["first_failure"] is None


@pytest.mark.parametrize("partial", [False, True])
def test_lost_original_features_never_replenish_or_recover_on_reappearance(tmp_path, partial):
    images = [
        _image(),
        _image(target=ANCHOR_POINT if partial else None, other=(150, 60), partial=partial),
        _image(),
    ]
    recording, specification, _ = _recording(tmp_path, images)
    detector = ActorFlowDetector(recording, specification)
    frames = list(iter_recording(recording))
    assert len(detector.detect(frames[0])) == 1
    assert detector.detect(frames[1]) == ()
    failed = copy.deepcopy(detector.diagnostic_state["first_failure"])
    assert failed["sequence"] == 1
    assert failed["source_sequence"] == 1
    assert detector.diagnostic_state["status"] == "invalidated"
    assert detector.detect(frames[2]) == ()
    # Replaying the old calibration cannot silently reset this stateful object.
    assert detector.detect(frames[0]) == ()
    assert detector.diagnostic_state["first_failure"] == failed


@pytest.mark.parametrize("fault", ["skip", "duplicate", "backward", "large_time_gap", "same_time"])
def test_discontinuous_frame_identity_permanently_invalidates_flow(tmp_path, fault):
    recording, specification, _ = _recording(tmp_path, [_image(), _image(), _image()])
    detector = ActorFlowDetector(recording, specification)
    frames = list(iter_recording(recording))
    assert detector.detect(frames[0])
    assert detector.detect(frames[1])
    probes = {
        "skip": replace(frames[2], sequence=3),
        "duplicate": frames[1],
        "backward": frames[0],
        "large_time_gap": replace(frames[2], timestamp_ms=200),
        "same_time": replace(frames[2], timestamp_ms=50),
    }
    assert detector.detect(probes[fault]) == ()
    first_failure = copy.deepcopy(detector.diagnostic_state["first_failure"])
    assert first_failure is not None
    assert detector.detect(frames[2]) == ()
    assert detector.diagnostic_state["first_failure"] == first_failure


def test_future_anchor_is_not_used_early_and_failure_cannot_rewind_to_waiting(tmp_path):
    recording, specification, document = _recording(
        tmp_path, [_image(), _image(), _image(), _image(target=None)], anchor=2, source_start=13
    )
    assert document["anchor"]["sequence"] == 2
    assert document["anchor"]["source_sequence"] == 15
    detector = ActorFlowDetector(recording, specification)
    frames = list(iter_recording(recording))
    assert detector.detect(frames[0]) == ()
    assert detector.detect(frames[1]) == ()
    assert detector.diagnostic_state["status"] == "waiting"
    assert detector.detect(frames[2])[0].bbox == _box(ANCHOR_POINT)
    assert detector.detect(frames[3]) == ()
    first_failure = copy.deepcopy(detector.diagnostic_state["first_failure"])
    assert first_failure["source_sequence"] == 16
    for frame in frames[:3]:
        assert detector.detect(frame) == ()
    assert detector.diagnostic_state["first_failure"] == first_failure


@pytest.mark.parametrize("fault", ["pixels", "timestamp", "dimensions"])
def test_wrong_anchor_or_frame_dimensions_raise_and_leave_terminal_state(tmp_path, fault):
    recording, specification, _ = _recording(tmp_path, [_image(), _image()])
    detector = ActorFlowDetector(recording, specification)
    frame = next(iter_recording(recording))
    if fault == "pixels":
        altered = replace(frame, pixels=_image(target=(33, 35)).tobytes())
    elif fault == "timestamp":
        altered = replace(frame, timestamp_ms=1)
    else:
        altered = _frame(_image(size=(225, 160)), sequence=0)
    with pytest.raises(ValueError):
        detector.detect(altered)
    assert detector.diagnostic_state["status"] == "invalidated"
    assert detector.detect(frame) == ()


def test_textureless_or_spatially_tiny_feature_evidence_does_not_emit_an_actor(tmp_path):
    plain = np.full((160, 224, 3), 50, dtype=np.uint8)
    isolated = plain.copy()
    isolated[50:58, 44:52] = _sprite()[16:24, 12:20]
    for name, pixels in (("plain", plain), ("tiny", isolated)):
        recording, specification, _ = _recording(tmp_path / name, [pixels])
        detector = ActorFlowDetector(recording, specification)
        assert detector.detect(next(iter_recording(recording))) == ()
        assert detector.diagnostic_state["status"] == "invalidated"


def test_large_jump_cannot_relabel_a_distant_copy_as_current_target(tmp_path):
    recording, specification, _ = _recording(
        tmp_path, [_image(), _image(target=(130, 35)), _image()]
    )
    detector = ActorFlowDetector(recording, specification)
    frames = list(iter_recording(recording))
    assert detector.detect(frames[0])
    assert detector.detect(frames[1]) == ()
    assert detector.detect(frames[2]) == ()


def test_source_and_seed_bindings_are_checked_not_accepted_as_prediction_tables(tmp_path):
    recording, specification, document = _recording(tmp_path, [_image()])
    changed_documents = []
    for field, value in (
        ("seed_count", document["seed_count"] + 1),
        ("seed_points_sha256", "0" * 64),
    ):
        changed_documents.append({**document, field: value})
    changed_documents.append({**document, "predictions": [{"sequence": 1, "bbox": [1, 2, 3, 4]}]})
    changed_source = copy.deepcopy(document)
    changed_source["source"]["session_id"] = "0" * 64
    changed_documents.append(changed_source)
    changed_anchor = copy.deepcopy(document)
    changed_anchor["anchor"]["source_sequence"] += 1
    changed_documents.append(changed_anchor)
    for changed in changed_documents:
        specification.write_text(canonical_json(changed))
        with pytest.raises(ValueError):
            ActorFlowDetector(recording, specification)
    specification.write_text(canonical_json(document))
    frame_path = recording / "frames/000000.png"
    with Image.open(frame_path) as image:
        pixels = image.copy()
    pixels.putpixel((0, 0), (250, 3, 7))
    pixels.save(frame_path)
    with pytest.raises(ValueError):
        ActorFlowDetector(recording, specification)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_features": True},
        {"max_features": 129},
        {"quality_level": float("nan")},
        {"min_distance": False},
        {"window_size": 0},
        {"min_retained_fraction": 1.1},
        {"max_forward_backward_error": float("inf")},
        {"max_patch_error": -1},
        {"max_translation_residual": 0},
        {"min_spread_fraction": -0.1},
        {"max_frame_gap_ms": 0},
    ],
)
def test_configuration_rejects_invalid_types_ranges_and_nonfinite_values(kwargs):
    with pytest.raises(ValueError):
        ActorFlowConfig(**kwargs)


def test_configuration_roundtrip_is_strict_and_immutable():
    config = ActorFlowConfig()
    assert ActorFlowConfig.from_dict(config.to_dict()) == config
    for mutation in ({"schema_version": True}, {"unknown_option": 1}):
        with pytest.raises(ValueError):
            ActorFlowConfig.from_dict({**config.to_dict(), **mutation})
    with pytest.raises((AttributeError, TypeError)):
        config.max_patch_error = 30


def test_invalid_source_boxes_and_resource_limit_fail_before_tracking(tmp_path):
    recording, _, _ = _recording(tmp_path / "normal", [_image()])
    arguments = {
        "source_sequence": 0,
        "actor_bbox": _box(ANCHOR_POINT),
        "reviewer": "authored",
        "subject": "target",
    }
    for change in (
        {"source_sequence": True},
        {"source_sequence": 99},
        {"actor_bbox": (True, 35, 64, 75)},
        {"actor_bbox": (64, 35, 32, 75)},
        {"actor_bbox": (-1, 35, 64, 75)},
    ):
        with pytest.raises(ValueError):
            build_recording_actor_flow(recording, **{**arguments, **change})
    with pytest.raises(ValueError, match="pixel limit"):
        _recording(tmp_path / "large", [_image(size=(1600, 1300))])


def test_output_never_overwrites_or_enters_the_source_recording(tmp_path):
    recording, specification, _ = _recording(tmp_path, [_image()])
    before = specification.read_bytes()
    arguments = {
        "source_sequence": 0,
        "actor_bbox": _box(ANCHOR_POINT),
        "reviewer": "authored",
        "subject": "target",
    }
    with pytest.raises((ValueError, FileExistsError)):
        create_recording_actor_flow(recording, specification, **arguments)
    assert specification.read_bytes() == before
    with pytest.raises(ValueError):
        create_recording_actor_flow(recording, recording / "flow.json", **arguments)
    assert not (recording / "flow.json").exists()


def test_diagnostic_and_identity_snapshots_are_detached_and_do_not_redefine_model_scope(tmp_path):
    recording, specification, _ = _recording(tmp_path, [_image(), _image(target=None)])
    detector = ActorFlowDetector(recording, specification)
    identity = copy.deepcopy(detector.identity_metadata)
    mutable_identity = detector.identity_metadata
    mutable_identity["specification"]["config"]["max_patch_error"] = 100
    mutable_identity["specification"]["source"]["session_id"] = "0" * 64
    assert detector.identity_metadata == identity
    for frame in iter_recording(recording):
        detector.detect(frame)
    diagnostic = copy.deepcopy(detector.diagnostic_state)
    mutable_diagnostic = detector.diagnostic_state
    mutable_diagnostic["status"] = "tracking"
    mutable_diagnostic["first_failure"]["reason"] = "edited by caller"
    assert detector.diagnostic_state == diagnostic
    assert detector.identity_metadata == identity
    metadata = _detector_metadata(detector, include_runtime=True)
    assert metadata["flow_identity_bound"] is True
    assert metadata["flow_identity"] == identity
    assert metadata["score_is_calibrated_probability"] is False


def test_opencv_process_settings_remain_unchanged(tmp_path):
    settings = (cv2.getNumThreads(), cv2.useOptimized(), cv2.ocl.useOpenCL())
    recording, specification, _ = _recording(tmp_path, [_image(), _image(target=(34, 36))])
    detector = ActorFlowDetector(recording, specification)
    for frame in iter_recording(recording):
        detector.detect(frame)
    assert (cv2.getNumThreads(), cv2.useOptimized(), cv2.ocl.useOpenCL()) == settings


def test_invalid_lk_rows_are_ignored_and_confidence_remains_the_original_seed_fraction(
    tmp_path, monkeypatch
):
    recording, specification, document = _recording(tmp_path, [_image(), _image(target=(34, 36))])
    detector = ActorFlowDetector(recording, specification)
    frames = list(iter_recording(recording))
    assert detector.detect(frames[0])
    calls = []

    def authored_correspondences(*args, **kwargs):
        points = np.asarray(args[2] if len(args) > 2 else kwargs["prevPts"], dtype=np.float32)
        calls.append(len(points))
        offset = np.array([2, 1], dtype=np.float32)
        if len(calls) == 1:
            moved = points + offset
            status = (np.arange(len(points)) % 3 != 0).astype(np.uint8).reshape(-1, 1)
            errors = np.zeros((len(points), 1), dtype=np.float32)
            # OpenCV leaves errors undefined when status is zero. Those rows
            # must not invalidate otherwise usable, spatially spread evidence.
            errors[status == 0] = np.nan
            moved[status[:, 0] == 0] = np.nan
            return moved, status, errors
        return (
            points - offset,
            np.ones((len(points), 1), dtype=np.uint8),
            np.zeros((len(points), 1), dtype=np.float32),
        )

    monkeypatch.setattr(cv2, "calcOpticalFlowPyrLK", authored_correspondences)
    found = detector.detect(frames[1])
    seed_count = document["seed_count"]
    retained = int(np.count_nonzero(np.arange(seed_count) % 3 != 0))
    assert len(found) == 1
    assert found[0].bbox == pytest.approx(_box((34, 36)), abs=1e-6)
    assert found[0].confidence == pytest.approx(retained / seed_count)
    assert 0.5 <= found[0].confidence < 0.7


def test_even_pre_anchor_consumption_is_not_fresh_and_cannot_start_a_tracking_output(tmp_path):
    recording, specification, _ = _recording(tmp_path, [_image(), _image()], anchor=1)
    detector = ActorFlowDetector(recording, specification)
    assert detector.is_fresh is True
    _ = detector.identity_metadata, detector.diagnostic_state
    assert detector.is_fresh is True
    assert detector.detect(next(iter_recording(recording))) == ()
    assert detector.is_fresh is False
    with pytest.raises((AttributeError, TypeError)):
        detector.is_fresh = True
    output = tmp_path / "must-not-be-created"
    with pytest.raises(ValueError, match="fresh|consumed|used"):
        track_recording(recording, output, detector, preview_max_frames=2)
    assert not output.exists()


def test_reinference_requires_a_new_detector_instance_and_does_not_reset_used_state(tmp_path):
    recording, specification, _ = _recording(tmp_path, [_image(), _image(target=(34, 36))])
    detector = ActorFlowDetector(recording, specification)
    output = tmp_path / "tracking"
    track_recording(recording, output, detector, preview_max_frames=2)
    assert detector.is_fresh is False
    original_report = (output / "report.json").read_bytes()
    with pytest.raises(ValueError, match="fresh|consumed|used"):
        verify_recording_tracking(recording, output, detector)
    assert (output / "report.json").read_bytes() == original_report
    assert detector.is_fresh is False
    verified = verify_recording_tracking(
        recording, output, ActorFlowDetector(recording, specification)
    )
    assert verified["verified"] is True


def test_optional_opencv_is_not_imported_until_the_detector_is_requested(tmp_path):
    recording, specification, _ = _recording(tmp_path, [_image()])
    # A fresh process models the minimal installed runtime. Blocking cv2 must
    # not stop importing the module, but using it must fail without fallback.
    script = """
import importlib.abc
import sys
from pathlib import Path
class NoOpenCV(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'cv2' or fullname.startswith('cv2.'):
            raise ModuleNotFoundError('cv2 deliberately absent')
sys.meta_path.insert(0, NoOpenCV())
from maple_vision.actor_flow import ActorFlowDetector
try:
    ActorFlowDetector(Path(sys.argv[1]), Path(sys.argv[2]))
except (ValueError, ImportError) as error:
    assert any(word in str(error).lower() for word in ('opencv', 'cv2', 'video'))
else:
    raise AssertionError('missing native dependency silently accepted')
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(recording), str(specification)],
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_same_bound_source_regenerates_identical_calibration_without_raw_pixels(tmp_path):
    recording, _, document = _recording(tmp_path, [_image()])
    again = build_recording_actor_flow(
        recording,
        source_sequence=0,
        actor_bbox=_box(ANCHOR_POINT),
        reviewer="independent authored-pixel reviewer",
        subject="original textured figure",
    )
    assert again == document
    assert document["anchor"]["rgb_sha256"] == hashlib.sha256(_image().tobytes()).hexdigest()
    assert "pixels" not in document
    assert "pixels" not in document["anchor"]
