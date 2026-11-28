"""Independent coordinate and competition oracles for recording candidates."""

import hashlib
import json
from dataclasses import asdict, replace

import numpy as np
import pytest
from PIL import Image

from maple_vision.contracts import Detection
from maple_vision.evaluation import _detector_metadata
from maple_vision.onnx_detector import ModelManifest
from maple_vision.recording_candidates import (
    CandidatePairingConfig,
    RecordingRegionDetector,
    pair_actor_candidates,
)
from maple_vision.recording_tracking import track_recording, verify_recording_tracking
from maple_vision.recordings import import_recording, iter_recording

REGION = (8, 4, 40, 36)


@pytest.fixture
def recording(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for index in range(3):
        image = Image.new("RGB", (64, 48), (20 + index * 30, 60, 90))
        image.putpixel((10, 8), (200, 50 + index, 20))
        image.save(source / f"{index:04}.png")
    path = tmp_path / "recording"
    import_recording(
        source,
        path,
        source_uri="urn:test:independent-candidate-coordinates",
        permission="explicit_permission",
        license="Self-authored test pixels",
        fps=20,
    )
    return path


def constant_model(
    tmp_path, name="constant", *, score=0.9, scope="authorized_recordings", classes=None
):
    onnx = pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")
    # The 32x32 crop is resized by exactly 2. No predicted coordinates or
    # transforms from production code are used to construct the expectations.
    values = np.array(
        [[[4, 6, 20, 22, score, 0], [2, 24, 28, 30, score - 0.1, 1]]], dtype=np.float32
    )
    node = onnx.helper.make_node(
        "Constant", [], ["detections"], value=onnx.numpy_helper.from_array(values)
    )
    graph = onnx.helper.make_graph(
        [node],
        name,
        [onnx.helper.make_tensor_value_info("images", onnx.TensorProto.FLOAT, [1, 3, 64, 64])],
        [onnx.helper.make_tensor_value_info("detections", onnx.TensorProto.FLOAT, [1, 2, 6])],
    )
    model = onnx.helper.make_model(
        graph, opset_imports=[onnx.helper.make_opsetid("", 17)], ir_version=9
    )
    model_path, manifest_path = tmp_path / f"{name}.onnx", tmp_path / f"{name}.json"
    onnx.save(model, model_path)
    manifest = ModelManifest(
        hashlib.sha256(model_path.read_bytes()).hexdigest(),
        classes or ("player", "actor_caption"),
        64,
        64,
        "end2end_xyxy",
        scope,
    )
    manifest_path.write_text(json.dumps(asdict(manifest)), encoding="utf-8")
    return model_path, manifest_path


def make_detector(recording, paths, *, region=REGION, **kwargs):
    return RecordingRegionDetector(recording, *paths, region=region, **kwargs)


def test_native_region_inference_restores_hand_calculated_original_coordinates(recording, tmp_path):
    paths = constant_model(tmp_path)
    detector = make_detector(recording, paths)
    before = detector.identity_metadata
    actual = detector.detect(next(iter_recording(recording)))
    assert [item.class_id for item in actual] == ["player", "actor_caption"]
    assert actual[0].bbox == pytest.approx((10, 7, 18, 15))
    assert actual[1].bbox == pytest.approx((9, 16, 22, 19))
    assert actual[0].confidence == pytest.approx(0.9)
    assert actual[1].confidence == pytest.approx(0.8)
    assert detector.identity_metadata == before
    metadata = _detector_metadata(detector, include_runtime=True)
    assert metadata["scope"] == "authorized_recordings"
    assert metadata["region_identity_bound"] is True
    assert metadata["outside_region_observed"] is False
    assert metadata["identity_verified"] is False
    serialized = json.dumps(metadata, sort_keys=True)
    source = json.loads((recording / "manifest.json").read_text())
    assert source["session_id"] in serialized
    assert source["source_sha256"] in serialized
    assert hashlib.sha256(paths[0].read_bytes()).hexdigest() in serialized
    assert "CPUExecutionProvider" in serialized
    before.clear()
    assert detector.identity_metadata


def test_native_model_actually_receives_crop_pixels_not_only_translated_output(tmp_path):
    onnx = pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")
    source = tmp_path / "pixel-source"
    source.mkdir()
    picture = Image.new("RGB", (64, 48), (0, 0, 0))
    picture.paste((255, 0, 0), REGION)
    picture.save(source / "0000.png")
    recording = tmp_path / "pixel-recording"
    import_recording(
        source,
        recording,
        source_uri="urn:test:roi-pixels-are-observed",
        permission="explicit_permission",
        license="Self-authored test pixels",
        fps=20,
    )
    # Confidence equals the actual input tensor's mean red channel. The square
    # all-red ROI must produce exactly 1; the black full frame plus its resize
    # padding cannot. This graph does no learned detection or real-video inference.
    arrays = {
        "red_channel": np.array([0], dtype=np.int64),
        "one_dimension": np.array([1], dtype=np.int64),
        "output_shape": np.array([1, 1, 6], dtype=np.int64),
        "coordinates": np.array([4, 6, 20, 22], dtype=np.float32),
        "class_zero": np.array([0], dtype=np.float32),
    }
    nodes = [
        onnx.helper.make_node("Gather", ["images", "red_channel"], ["red"], axis=1),
        onnx.helper.make_node("ReduceMean", ["red"], ["mean"], axes=[0, 1, 2, 3], keepdims=0),
        onnx.helper.make_node("Reshape", ["mean", "one_dimension"], ["score"]),
        onnx.helper.make_node("Concat", ["coordinates", "score", "class_zero"], ["row"], axis=0),
        onnx.helper.make_node("Reshape", ["row", "output_shape"], ["detections"]),
    ]
    graph = onnx.helper.make_graph(
        nodes,
        "input-pixel-oracle",
        [onnx.helper.make_tensor_value_info("images", onnx.TensorProto.FLOAT, [1, 3, 64, 64])],
        [onnx.helper.make_tensor_value_info("detections", onnx.TensorProto.FLOAT, [1, 1, 6])],
        initializer=[onnx.numpy_helper.from_array(array, name) for name, array in arrays.items()],
    )
    model = onnx.helper.make_model(
        graph, opset_imports=[onnx.helper.make_opsetid("", 17)], ir_version=9
    )
    model_path, manifest_path = tmp_path / "pixel.onnx", tmp_path / "pixel-manifest.json"
    onnx.save(model, model_path)
    manifest = ModelManifest(
        hashlib.sha256(model_path.read_bytes()).hexdigest(),
        ("player", "actor_caption"),
        64,
        64,
        "end2end_xyxy",
        "authorized_recordings",
    )
    manifest_path.write_text(json.dumps(asdict(manifest)), encoding="utf-8")
    actual = make_detector(recording, (model_path, manifest_path)).detect(
        next(iter_recording(recording))
    )
    assert len(actual) == 1
    assert actual[0].confidence == 1.0
    assert actual[0].bbox == pytest.approx((10, 7, 18, 15))


@pytest.mark.parametrize("field", ["pixels", "timestamp", "sequence", "size"])
def test_source_identity_is_checked_on_every_frame(recording, tmp_path, field):
    detector = make_detector(recording, constant_model(tmp_path))
    frame = next(iter_recording(recording))
    if field == "pixels":
        changed = bytes([frame.pixels[0] ^ 1]) + frame.pixels[1:]
        frame = replace(frame, pixels=changed)
    elif field == "timestamp":
        frame = replace(frame, timestamp_ms=frame.timestamp_ms + 1)
    elif field == "sequence":
        frame = replace(frame, sequence=2)
    else:
        frame = replace(frame, width=48, height=64)
    with pytest.raises(ValueError):
        detector.detect(frame)


@pytest.mark.parametrize(
    "region",
    [(0, 0, 65, 48), (-1, 0, 20, 20), (4, 4, 4, 20), (4, 20, 20, 4), (True, 4, 20, 20)],
)
def test_invalid_regions_are_rejected(recording, tmp_path, region):
    with pytest.raises(ValueError):
        make_detector(recording, constant_model(tmp_path), region=region)


@pytest.mark.parametrize(
    "scope,classes",
    [
        ("synthetic_fixture", ("player", "actor_caption")),
        ("authorized_recordings", ("player", "monster")),
        ("authorized_recordings", ("actor_caption", "player")),
    ],
)
def test_wrong_domain_or_class_contract_is_not_a_recording_candidate_model(
    recording, tmp_path, scope, classes
):
    with pytest.raises(ValueError):
        make_detector(recording, constant_model(tmp_path, scope=scope, classes=classes))


@pytest.mark.parametrize("difference", ["region", "model", "threshold"])
def test_empty_predictions_do_not_hide_changed_region_model_or_settings(
    recording, tmp_path, difference
):
    paths = constant_model(tmp_path, score=0.2)
    replay = tmp_path / "replay"
    track_recording(recording, replay, detector=make_detector(recording, paths))
    verify_recording_tracking(recording, replay, detector=make_detector(recording, paths))
    kwargs = {}
    if difference == "region":
        kwargs["region"] = (12, 4, 44, 36)
    elif difference == "model":
        paths = constant_model(tmp_path, "same-outputs-different-bytes", score=0.2)
    else:
        kwargs["confidence_threshold"] = 0.4
    changed = make_detector(recording, paths, **kwargs)
    assert changed.detect(next(iter_recording(recording))) == ()
    with pytest.raises(ValueError):
        verify_recording_tracking(recording, replay, detector=changed)


def player(box, confidence=0.9):
    return Detection("player", tuple(box), confidence)


def caption(box, confidence=0.9):
    return Detection("actor_caption", tuple(box), confidence)


def relations(value):
    assert value["identity_verified"] is False
    assert value["ocr_performed"] is False
    return {item["player_index"]: item for item in value["relations"]}


def test_two_separate_people_keep_two_independent_spatial_hypotheses():
    detections = (
        player((10, 10, 20, 20)),
        player((40, 10, 50, 20)),
        caption((7, 22, 23, 26)),
        caption((37, 22, 53, 26)),
    )
    actual = relations(pair_actor_candidates(detections))
    assert actual[0]["caption_index"] == 2
    assert actual[1]["caption_index"] == 3
    for value in actual.values():
        assert value["status"] == "spatial_hypothesis"
        assert value["reason"] == "unique_mutual_geometry"
    # The result follows detection indices, not a fixed left-to-right identity.
    reordered = (detections[3], detections[1], detections[2], detections[0])
    actual = relations(pair_actor_candidates(reordered))
    assert actual[1]["caption_index"] == 0
    assert actual[3]["caption_index"] == 2


def test_one_caption_near_two_players_remains_unknown_even_if_one_is_closer():
    actual = relations(
        pair_actor_candidates(
            (
                player((10, 10, 20, 20)),
                player((14, 10, 24, 20)),
                caption((9, 22, 25, 27)),
            )
        )
    )
    assert set(actual) == {0, 1}
    for value in actual.values():
        assert value["caption_index"] is None
        assert value["candidate_caption_indices"] == [2]
        assert value["status"] == "unknown"
        assert value["reason"] == "competing_players"


def test_two_possible_captions_do_not_use_nearest_as_identity():
    actual = relations(
        pair_actor_candidates(
            (
                player((10, 10, 30, 20)),
                caption((8, 22, 32, 25)),
                caption((10, 26, 30, 29)),
            )
        )
    )[0]
    assert actual["candidate_caption_indices"] == [1, 2]
    assert actual["caption_index"] is None
    assert actual["reason"] == "multiple_captions"


@pytest.mark.parametrize(
    "box,eligible",
    [
        ((8, 18, 32, 23), True),
        ((8, 17.99, 32, 23), False),
        ((8, 52, 32, 56), True),
        ((8, 52.01, 32, 56), False),
        ((15, 22, 55, 26), True),
        ((15, 22, 55.01, 26), False),
        ((4, 22, 19.9, 26), False),
    ],
)
def test_geometric_boundaries_have_explicit_inclusive_limits(box, eligible):
    actual = relations(pair_actor_candidates((player((10, 10, 30, 20)), caption(box))))[0]
    assert actual["caption_index"] == (1 if eligible else None)
    assert actual["status"] == ("spatial_hypothesis" if eligible else "unknown")


def test_low_confidence_caption_cannot_form_a_pair_and_exact_threshold_can():
    body = player((10, 10, 30, 20))
    low = relations(pair_actor_candidates((body, caption((8, 22, 32, 26), 0.249))))[0]
    assert low["caption_index"] is None
    at_threshold = relations(pair_actor_candidates((body, caption((8, 22, 32, 26), 0.25))))[0]
    assert at_threshold["caption_index"] == 1
    low_body = pair_actor_candidates((replace(body, confidence=0.249), caption((8, 22, 32, 26))))
    assert not any(row["status"] == "spatial_hypothesis" for row in low_body["relations"])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_confidence": -0.01},
        {"min_confidence": 1.01},
        {"min_confidence": float("nan")},
        {"max_vertical_gap": float("inf")},
        {"min_vertical_gap": 40, "max_vertical_gap": 32},
        {"max_horizontal_center_offset_ratio": float("nan")},
    ],
)
def test_pairing_rejects_non_finite_or_incoherent_configuration(kwargs):
    with pytest.raises(ValueError):
        CandidatePairingConfig(**kwargs)


def test_pairing_bounds_total_work_and_empty_input_is_not_identity_evidence():
    actual = pair_actor_candidates(())
    assert relations(actual) == {}
    with pytest.raises(ValueError):
        pair_actor_candidates(tuple(player((1, 1, 2, 2)) for _ in range(129)))
