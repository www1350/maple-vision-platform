"""Independent authored-coordinate oracle for candidate and pair evaluation.

This module was written against the public evaluation contract before reading
the scorer. Its six tiny frames and fixed decoder outputs are engineering probes,
not real-recording model results. The reference table and decoder table are
authored separately; neither detector nor replay is given the review document.
"""

import copy
import hashlib
import json
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from maple_vision.catalog import canonical_json
from maple_vision.contracts import Detection
from maple_vision.onnx_detector import ModelManifest
from maple_vision.recording_candidate_evaluation import benchmark_recording_candidates
from maple_vision.recording_candidates import CandidatePairingConfig, RecordingRegionDetector
from maple_vision.recording_tracking import track_recording
from maple_vision.recordings import import_recording

START = 4
REGION = (20, 10, 140, 110)
CLASSES = ["player", "actor_caption"]
P1 = (30, 20, 42, 40)
C1 = (25, 42, 50, 48)
P2 = (80, 20, 92, 40)
C2 = (75, 42, 100, 48)
FALSE_P = (115, 65, 125, 80)
FALSE_C = (110, 82, 135, 90)


def _write(path, document):
    path.write_text(canonical_json(document) + "\n", encoding="utf-8")


def _object(object_id, class_id, bbox):
    return {"object_id": object_id, "class_id": class_id, "bbox": list(bbox)}


def _pair(player_id, caption_id):
    return {"player_id": player_id, "caption_id": caption_id}


def _decoder_table():
    # Captions precede bodies deliberately: pair indices must refer to the raw
    # interleaved output, not a separately filtered player/caption array.
    return [
        (
            ("actor_caption", C1),
            ("player", P1),
            ("actor_caption", C2),
            ("player", P2),
            ("actor_caption", FALSE_C),
            ("player", FALSE_P),
        ),
        (("actor_caption", C1), ("player", P1), ("player", P2)),
        (("actor_caption", C1), ("player", P1), ("actor_caption", FALSE_C)),
        (("actor_caption", FALSE_C), ("player", FALSE_P)),
        (("actor_caption", FALSE_C), ("player", FALSE_P)),
        (("player", P1),),
    ]


def _review_table():
    two_people = [
        _object("p1", "player", P1),
        _object("c1", "actor_caption", C1),
        _object("p2", "player", P2),
        _object("c2", "actor_caption", C2),
    ]
    one_person = [
        _object("p1", "player", P1),
        _object("c1", "actor_caption", C1),
    ]
    return [
        ("evaluation", CLASSES, two_people, [_pair("p1", "c1"), _pair("p2", "c2")], "complete"),
        ("evaluation", CLASSES, two_people, [_pair("p1", "c1")], "partial"),
        ("evaluation", ["player"], one_person, [_pair("p1", "c1")], "partial"),
        ("excluded", CLASSES, one_person, [_pair("p1", "c1")], "complete"),
        ("evaluation", CLASSES, [], [], "complete"),
        ("evaluation", CLASSES, one_person, [_pair("p1", "c1")], "complete"),
    ]


@pytest.fixture
def candidate_case(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    # Pixel presence is authored independently of the review table. Frame four
    # is visibly empty; the two decoder boxes there are deliberate false alarms.
    pixel_boxes = [
        (P1, C1, P2, C2),
        (P1, C1, P2, C2),
        (P1, C1, FALSE_C),
        (P1, C1),
        (),
        (P1, C1),
    ]
    for index in range(START + 6):
        image = Image.new("RGB", (160, 120), (12 + index, 18, 24))
        draw = ImageDraw.Draw(image)
        for box in pixel_boxes[max(0, index - START)]:
            color = (218, 51, 77) if box == P1 else (44, 203, 230) if box == P2 else (238, 238, 238)
            draw.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=color)
        image.save(source / f"{index:04d}.png")
        image.close()
    recording = tmp_path / "recording"
    import_recording(
        source,
        recording,
        source_uri="urn:self:independent-candidate-score-probe",
        permission="self_authored",
        license="CC0",
        fps=20,
        start_frame=START,
        max_frames=6,
    )
    manifest = json.loads((recording / "manifest.json").read_text())
    rows = []
    for index, (split, complete, objects, pairs, coverage) in enumerate(_review_table()):
        rows.append(
            {
                "source_sequence": START + index,
                "frame_rgb_sha256": manifest["frames"][index]["rgb_sha256"],
                "split": split,
                "complete_classes": list(complete),
                "objects": copy.deepcopy(objects),
                "associations": copy.deepcopy(pairs),
                "association_coverage": coverage,
                "note": "Independent authored coordinate oracle; no real model quality claim.",
            }
        )
    document = {
        "schema_version": 1,
        "kind": "recording_detection_annotations",
        "domain": "authorized_recordings",
        "reviewer": "independent authored-score reviewer",
        "session_id": manifest["session_id"],
        "source_sha256": manifest["source_sha256"],
        "manifest_sha256": hashlib.sha256(canonical_json(manifest).encode()).hexdigest(),
        "region": list(REGION),
        "frames": rows,
    }
    labels = tmp_path / "labels.json"
    _write(labels, document)
    outputs, seen = _decoder_table(), []

    class AuthoredOnnx:
        def __init__(self, model, model_manifest, *, confidence_threshold, iou_threshold):
            self.manifest = ModelManifest(
                "a" * 64, tuple(CLASSES), 128, 128, "raw_xywh", "authorized_recordings"
            )
            self.loaded_model_sha256 = "a" * 64
            self.confidence_threshold = confidence_threshold
            self.iou_threshold = iou_threshold
            self.runtime_settings = {"providers": ["authored-decoder-probe"]}

        def detect(self, frame):
            assert (frame.width, frame.height) == (120, 100)
            assert not hasattr(frame, "labels")
            assert not hasattr(frame, "review")
            seen.append(frame.sequence)
            # Emulate only the local decoder interface. RegionDetector must add
            # the original-image offset before the independent evaluator matches.
            return tuple(
                Detection(
                    class_id,
                    (box[0] - 20, box[1] - 10, box[2] - 20, box[3] - 10),
                    0.95,
                )
                for class_id, box in outputs[frame.sequence]
            )

    monkeypatch.setattr("maple_vision.recording_candidates.OnnxDetector", AuthoredOnnx)

    def detector():
        return RecordingRegionDetector(
            recording,
            tmp_path / "unused-authored-model.onnx",
            tmp_path / "unused-authored-model-manifest.json",
            region=REGION,
        )

    replay = tmp_path / "replay"
    track_recording(recording, replay, detector(), preview_max_frames=2)
    seen.clear()
    return SimpleNamespace(
        root=tmp_path,
        recording=recording,
        replay=replay,
        labels=labels,
        document=document,
        detector=detector,
        outputs=outputs,
        seen=seen,
    )


def _score(case, *, document=None, name="score.json", **kwargs):
    if document is not None:
        _write(case.labels, document)
    output = case.root / name
    benchmark_recording_candidates(
        case.recording, case.replay, case.labels, output, case.detector(), **kwargs
    )
    return json.loads(output.read_text())


def test_complete_class_and_pair_denominators_are_independent(candidate_case):
    report = _score(candidate_case)
    body = report["class_metrics_on_complete_frames"]["player"]
    caption = report["class_metrics_on_complete_frames"]["actor_caption"]
    assert body["images"] == 5
    assert caption["images"] == 4
    assert {key: body["micro"][key] for key in ("tp", "fp", "fn")} == {
        "tp": 6,
        "fp": 2,
        "fn": 0,
    }
    assert {key: caption["micro"][key] for key in ("tp", "fp", "fn")} == {
        "tp": 3,
        "fp": 2,
        "fn": 2,
    }
    assert body["micro"]["precision"] == 0.75
    assert body["micro"]["recall"] == 1
    assert caption["micro"]["precision"] == 0.6
    assert caption["micro"]["recall"] == 0.6
    pairs = report["pair_metrics_on_complete_frames"]
    assert pairs["reference_pairs"] == 3
    assert pairs["proposed_pairs"] == 4
    assert pairs["correct"] == 2
    assert pairs["incorrect"] == 2
    assert pairs["precision"] == 0.5
    assert pairs["recall"] == pytest.approx(2 / 3)
    assert set(candidate_case.seen) == set(range(6))
    assert report["identity_verified"] is False


def test_diagnostics_keep_every_source_frame_and_raw_interleaved_indices(candidate_case):
    report = _score(candidate_case)
    rows = report["diagnostics"]
    assert [row["source_sequence"] for row in rows] == list(range(START, START + 6))
    assert [row["frame_rgb_sha256"] for row in rows] == [
        row["frame_rgb_sha256"] for row in candidate_case.document["frames"]
    ]
    first = rows[0]["spatial_pairing"]
    assert first["identity_verified"] is False
    assert first["ocr_performed"] is False
    assert first["player_indices"] == [1, 3, 5]
    assert first["caption_indices"] == [0, 2, 4]
    assert [(row["player_index"], row["caption_index"]) for row in first["relations"]] == [
        (1, 0),
        (3, 2),
        (5, 4),
    ]
    outcomes = rows[0]["pair_reference_outcomes"]
    assert [(row["player_index"], row["caption_index"], row["correct"]) for row in outcomes] == [
        (1, 0, True),
        (3, 2, True),
        (5, 4, False),
    ]
    assert outcomes[2]["player_reference_id"] is None
    assert outcomes[2]["caption_reference_id"] is None
    # This empty-reference evaluation frame still has a false proposed pair.
    assert rows[4]["pair_reference_outcomes"][0]["correct"] is False


def test_partial_known_positives_have_coverage_without_inventing_precision(candidate_case):
    document = copy.deepcopy(candidate_case.document)
    for row in document["frames"]:
        row["complete_classes"] = []
        row["association_coverage"] = "partial"
    report = _score(candidate_case, document=document)
    for name in CLASSES:
        metrics = report["class_metrics_on_complete_frames"][name]
        assert metrics["images"] == 0
        assert metrics["micro"]["ground_truth"] == 0
        assert metrics["micro"]["predictions"] == 0
        assert metrics["micro"]["precision"] is None
        assert metrics["micro"]["recall"] is None
    pairs = report["pair_metrics_on_complete_frames"]
    for key in ("reference_pairs", "proposed_pairs", "correct", "incorrect"):
        assert pairs[key] == 0
    assert pairs["precision"] is None
    assert pairs["recall"] is None
    body = report["known_reference_coverage"]["player"]
    caption = report["known_reference_coverage"]["actor_caption"]
    assert body["reference_objects"] == 6
    assert body["matched_objects"] == 6
    assert body["recall_of_provided_objects"] == 1
    assert caption["reference_objects"] == 6
    assert caption["matched_objects"] == 4
    assert caption["recall_of_provided_objects"] == pytest.approx(2 / 3)
    for metrics in (body, caption):
        assert metrics["precision"] is None
        assert metrics["unmatched_predictions_graded"] is False


def test_unreviewed_source_frames_remain_in_diagnostics(candidate_case):
    document = copy.deepcopy(candidate_case.document)
    del document["frames"][2]
    report = _score(candidate_case, document=document)
    rows = report["diagnostics"]
    assert [row["source_sequence"] for row in rows] == list(range(START, START + 6))
    missing = rows[2]
    assert missing["review_status"] == "unreviewed"
    assert missing["complete_classes"] == []
    assert len(missing["detections"]) == 3
    assert missing["spatial_pairing"]["player_indices"] == [1]
    assert missing["pair_reference_outcomes"] == []
    assert report["class_metrics_on_complete_frames"]["player"]["images"] == 4


def test_missing_known_positive_denominator_is_null(candidate_case):
    document = copy.deepcopy(candidate_case.document)
    for row in document["frames"]:
        row["complete_classes"] = []
        row["objects"] = []
        row["associations"] = []
        row["association_coverage"] = "partial"
    report = _score(candidate_case, document=document)
    for name in CLASSES:
        metrics = report["known_reference_coverage"][name]
        assert metrics["reference_objects"] == 0
        assert metrics["matched_objects"] == 0
        assert metrics["recall_of_provided_objects"] is None
        assert metrics["precision"] is None
        assert metrics["unmatched_predictions_graded"] is False


def test_known_positive_coverage_cannot_reuse_one_prediction(candidate_case):
    document = copy.deepcopy(candidate_case.document)
    for row in document["frames"]:
        row["split"] = "excluded"
    last = document["frames"][-1]
    last.update(
        split="evaluation",
        complete_classes=[],
        objects=[
            _object("left", "player", P1),
            _object("overlapping", "player", (31, 20, 43, 40)),
        ],
        associations=[],
        association_coverage="partial",
    )
    report = _score(candidate_case, document=document)
    coverage = report["known_reference_coverage"]["player"]
    assert coverage["reference_objects"] == 2
    assert coverage["matched_objects"] == 1
    assert coverage["recall_of_provided_objects"] == 0.5
    assert coverage["precision"] is None


def test_iou_threshold_controls_detection_known_positive_and_pair_matches(candidate_case):
    document = copy.deepcopy(candidate_case.document)
    # Original prediction [30,20,42,40] versus reference [34,20,46,40]:
    # intersection 8*20, union 16*20, hence independently computed IoU=0.5.
    document["frames"][0]["objects"][0]["bbox"] = [34, 20, 46, 40]
    report = _score(candidate_case, document=document, iou_threshold=0.75)
    metrics = report["class_metrics_on_complete_frames"]["player"]
    assert metrics["iou_threshold"] == 0.75
    assert {key: metrics["micro"][key] for key in ("tp", "fp", "fn")} == {
        "tp": 5,
        "fp": 3,
        "fn": 1,
    }
    assert report["known_reference_coverage"]["player"]["matched_objects"] == 5
    pairs = report["pair_metrics_on_complete_frames"]
    assert pairs["reference_pairs"] == 3
    assert pairs["proposed_pairs"] == 4
    assert pairs["correct"] == 1
    assert pairs["incorrect"] == 3


def test_pairing_threshold_does_not_erase_raw_detection_metrics(candidate_case):
    report = _score(candidate_case, pairing_config=CandidatePairingConfig(min_confidence=0.99))
    assert report["class_metrics_on_complete_frames"]["player"]["micro"]["tp"] == 6
    assert report["known_reference_coverage"]["player"]["matched_objects"] == 6
    pairs = report["pair_metrics_on_complete_frames"]
    assert pairs["reference_pairs"] == 3
    assert pairs["proposed_pairs"] == 0
    assert pairs["correct"] == 0
    assert pairs["incorrect"] == 0
    assert pairs["precision"] is None
    assert pairs["recall"] == 0


def test_matching_both_objects_does_not_make_a_wrong_correspondence_correct(candidate_case):
    document = copy.deepcopy(candidate_case.document)
    document["frames"][0]["associations"] = [_pair("p1", "c2"), _pair("p2", "c1")]
    report = _score(candidate_case, document=document)
    pairs = report["pair_metrics_on_complete_frames"]
    assert pairs["reference_pairs"] == 3
    assert pairs["proposed_pairs"] == 4
    assert pairs["correct"] == 0
    assert pairs["incorrect"] == 4
    assert pairs["precision"] == 0
    assert pairs["recall"] == 0


@pytest.mark.parametrize("split", ["train", "val"])
def test_training_rows_cannot_be_scored_as_evaluation(candidate_case, split):
    document = copy.deepcopy(candidate_case.document)
    document["frames"][0]["split"] = split
    _write(candidate_case.labels, document)
    output = candidate_case.root / "must-not-exist.json"
    with pytest.raises(ValueError):
        benchmark_recording_candidates(
            candidate_case.recording,
            candidate_case.replay,
            candidate_case.labels,
            output,
            candidate_case.detector(),
        )
    assert not output.exists()


def test_review_region_must_equal_source_bound_detector_region(candidate_case):
    document = copy.deepcopy(candidate_case.document)
    # Still contains every reference box, so the mismatch is the observation
    # scope itself, not incidental annotation geometry invalidity.
    document["region"] = [19, 9, 141, 111]
    _write(candidate_case.labels, document)
    output = candidate_case.root / "must-not-exist.json"
    with pytest.raises(ValueError):
        benchmark_recording_candidates(
            candidate_case.recording,
            candidate_case.replay,
            candidate_case.labels,
            output,
            candidate_case.detector(),
        )
    assert not output.exists()


def test_reinference_of_the_last_frame_is_required_before_scoring(candidate_case):
    # Leave replay bytes, metadata and every earlier decoder output unchanged.
    # Only a complete source replay can discover this final-frame disagreement.
    candidate_case.outputs[5] = ()
    output = candidate_case.root / "must-not-exist.json"
    with pytest.raises(ValueError):
        benchmark_recording_candidates(
            candidate_case.recording,
            candidate_case.replay,
            candidate_case.labels,
            output,
            candidate_case.detector(),
        )
    assert 5 in candidate_case.seen
    assert not output.exists()
