"""Saved candidate/assigned reports, without inference or metric production.

The base replay and reports are independently authored. Collection/projection
builders only copy and validate reviewed source pixels and immutable labels.
"""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from test_recording_reference_projection import _reference
from test_recording_result_viewer import (
    ACTOR_VERSION,
    ORIGIN,
    OTHER,
    TARGET,
    _actor_benchmark,
    _archive,
    _digest,
    _read,
    _ready,
    _sha,
    _snapshot,
    _write,
)

from maple_vision.catalog import canonical_json
from maple_vision.recording_candidates import CandidatePairingConfig
from maple_vision.recording_collection import create_recording_collection
from maple_vision.recording_reference_projection import create_recording_reference_projection
from maple_vision.recording_result_viewer import RecordingResults
from maple_vision.workbench_api import create_app

REGION = [0, 0, 96, 64]
CLASSES = ["player", "actor_caption"]


def _candidate_labels(case, *, split):
    source = case["manifest"]
    return {
        "schema_version": 1,
        "kind": "recording_detection_annotations",
        "domain": "authorized_recordings",
        "reviewer": "independent authored saved-result fixture",
        "source_sha256": source["source_sha256"],
        "session_id": source["session_id"],
        "manifest_sha256": _digest(source),
        "region": REGION,
        "frames": [
            {
                "source_sequence": index + 5,
                "frame_rgb_sha256": frame["rgb_sha256"],
                "split": split,
                "complete_classes": CLASSES,
                "objects": [
                    {"object_id": "blue", "class_id": "player", "bbox": TARGET},
                    {"object_id": "red", "class_id": "player", "bbox": OTHER},
                ],
                "associations": [],
                "association_coverage": "complete",
                "note": "Two hand-drawn people, no captions; static test data only.",
            }
            for index, frame in enumerate(source["frames"])
        ],
    }


def _bind_region_metadata(case):
    """Author a region-bound metadata identity, without constructing a model."""
    report = case["report"]
    report["detector_metadata"].update(
        {
            "region_identity_bound": True,
            "region_identity": {
                "schema_version": 1,
                "algorithm_version": "independently-authored-region-fixture-v1",
                "source": report["source"],
                "region": REGION,
                "model": {"confidence_threshold": 0.25, "fixture_only": True},
                "output_coordinates": "original_recording_pixels",
                "outside_region_observed": False,
                "identity_verified": False,
            },
        }
    )
    window_id = _digest(
        {
            "recording_manifest": case["manifest"],
            "state_config": report["state_config"],
            "detector_metadata": report["detector_metadata"],
            "retain_detection_hypotheses": True,
            "actor_selection": {
                "algorithm_version": ACTOR_VERSION,
                "specification": report["actor_selection_analysis"]["specification"],
                "retain_multiple_player_hypotheses": True,
            },
        }
    )
    report["tracking_window_id"] = window_id
    source_id = f"recording-window:{window_id}"
    for row in case["rows"]:
        row["tracking_window_id"] = window_id
        row["belief"]["observation"]["source_id"] = source_id
        for track in row["belief"]["tracks"]:
            track["source_id"] = source_id
        row["actor_selection"]["source_id"] = source_id
        row["actor_selection"]["belief_sha256"] = _digest(row["belief"])
    raw = b"".join((canonical_json(row) + "\n").encode() for row in case["rows"])
    replay = case["root"] / "replay"
    (replay / "tracks.jsonl").write_bytes(raw)
    report["tracks_sha256"] = _sha(raw)
    report["files"]["tracks.jsonl"] = _sha(raw)
    _write(replay / "report.json", report)


def _saved_metrics(name, reviewed):
    # Exact arithmetic for the authored trace: half the provided people are missed.
    tp = reviewed if name == "player" else 0
    fn = tp
    summary = {
        "tp": tp,
        "fp": 0,
        "fn": fn,
        "ground_truth": tp + fn,
        "predictions": tp,
        "precision": 1.0 if tp else None,
        "recall": 0.5 if tp else None,
        "f1": 2 / 3 if tp else None,
    }
    ap = 51 / 101 if tp else None
    return {
        "images": reviewed,
        "confidence_threshold": 0.25,
        "iou_threshold": 0.5,
        "ap_definition": "101-point interpolated precision envelope after confidence filtering",
        "map_at_iou": ap,
        "map50": ap,
        "map50_95": None,
        "ap_classes_with_ground_truth": 1 if tp else 0,
        "class_count": 1,
        "classes": [name],
        "unrecognized_prediction_classes": [],
        "predictions_below_confidence_threshold": 0,
        "micro": summary,
        "per_class": {name: {**summary, "ap_at_iou": ap, "ap50": ap}},
    }


def _candidate_report(case, labels_path):
    labels = _read(labels_path)
    reviewed = sum(frame["split"] == "evaluation" for frame in labels["frames"])
    config = CandidatePairingConfig().to_dict()
    diagnostics = []
    for row, reference in zip(case["rows"], labels["frames"], strict=True):
        detections = deepcopy(row["belief"]["observation"]["detections"])
        players = list(range(len(detections)))
        reviewable = reference["split"] == "evaluation"
        diagnostics.append(
            {
                "source_sequence": row["source_sequence"],
                "frame_rgb_sha256": row["frame_rgb_sha256"],
                "review_status": "evaluation" if reviewable else "excluded",
                "complete_classes": CLASSES if reviewable else [],
                "review_note": reference["note"],
                "detections": detections,
                "spatial_pairing": {
                    "schema_version": 1,
                    "algorithm_version": "unique-caption-below-player-v1",
                    "scope": "body_caption_geometry_only",
                    "identity_verified": False,
                    "ocr_performed": False,
                    "config": config,
                    "player_indices": players,
                    "caption_indices": [],
                    "relations": [
                        {
                            "player_index": index,
                            "caption_index": None,
                            "candidate_caption_indices": [],
                            "status": "unknown",
                            "reason": "no_caption",
                        }
                        for index in players
                    ],
                    "caption_competition": [],
                },
                "pair_reference_outcomes": [],
            }
        )
    return {
        "schema_version": 1,
        "kind": "recording_candidate_benchmark",
        "algorithm_version": "reviewed-recording-candidates-v1",
        "scope": "reviewed_region_development_candidates",
        "session_id": case["manifest"]["session_id"],
        "source_sha256": case["manifest"]["source_sha256"],
        "region": REGION,
        "labels_sha256": _sha(labels_path.read_bytes()),
        "tracks_sha256": case["report"]["tracks_sha256"],
        "reviewed_frames": reviewed,
        "frames_processed": 3,
        "class_coverage": {name: {"complete_frames": reviewed} for name in CLASSES},
        "class_metrics_on_complete_frames": {
            name: _saved_metrics(name, reviewed) for name in CLASSES
        },
        "known_reference_coverage": {
            name: {
                "reference_objects": reviewed * 2 if name == "player" else 0,
                "matched_objects": reviewed if name == "player" else 0,
                "recall_of_provided_objects": 0.5 if name == "player" else None,
                "precision": None,
                "unmatched_predictions_graded": False,
                "scope": "provided_positive_references_only_not_all_players",
            }
            for name in CLASSES
        },
        "pair_metrics_on_complete_frames": {
            "complete_reference_frames": reviewed,
            "partial_reference_frames": 0,
            "reference_pairs": 0,
            "proposed_pairs": 0,
            "correct": 0,
            "incorrect": 0,
            "precision": None,
            "recall": None,
        },
        "verification": {
            "verified": True,
            "session_id": case["manifest"]["session_id"],
            "tracking_window_id": case["report"]["tracking_window_id"],
            "frames_verified": 3,
            "fixture_only": True,
        },
        "detector_metadata": case["report"]["detector_metadata"],
        "pairing_config": config,
        "candidate_iou_threshold": 0.5,
        "candidate_confidence_threshold": 0.25,
        "diagnostics": diagnostics,
        "identity_verified": False,
        "action_execution": "none",
        "limitations": ["Independently authored static report, not actual inference or scoring."],
    }


def _collection_projection(case, tmp_path):
    root = case["root"]
    original = root / "original-annotations.json"
    _write(original, _candidate_labels(case, split="excluded"))
    train = _reference(tmp_path, "independent_train", 31, ("excluded",) * 4)
    references, groups, selections, bindings = [], [], [], []
    for name, recording, annotations, source, split, sequences in (
        ("review", root / "source", original, case["manifest"], "val", [5, 6]),
        ("train", train.recording, train.annotations, train.source, "train", [0]),
    ):
        references.append(
            {
                "reference_id": name,
                "kind": "recording_reference",
                "source_sha256": source["source_sha256"],
                "session_id": source["session_id"],
                "source_manifest_sha256": _digest(source),
                "source_manifest_file_sha256": _sha((recording / "manifest.json").read_bytes()),
                "annotations_sha256": _sha(annotations.read_bytes()),
                "dataset_manifest_sha256": None,
                "previous_use": ["independent_authored_fixture"],
            }
        )
        groups.append(
            {
                "group_id": f"{name}_group",
                "source_sha256s": [source["source_sha256"]],
                "split": split,
                "reason": "Distinct hand-drawn source group.",
                "reviewer": "test-author",
            }
        )
        selections.append(
            {
                "reference_id": name,
                "source_sequences": sequences,
                "omission_reason": "Only the explicit development selection is projected.",
            }
        )
        bindings.append(
            {"reference_id": name, "path": str(recording), "annotations": str(annotations)}
        )
    assignment_path = tmp_path / "candidate-assignment.json"
    bindings_path = tmp_path / "candidate-bindings.json"
    _write(
        assignment_path,
        {
            "schema_version": 1,
            "kind": "recording_collection_assignment",
            "scope": "development",
            "split_unit": "source_groups_development",
            "classes": CLASSES,
            "reviewer": "test-author",
            "references": references,
            "source_groups": groups,
            "selections": selections,
            "independent_session_evaluation": False,
        },
    )
    _write(
        bindings_path,
        {"schema_version": 1, "kind": "recording_collection_bindings", "references": bindings},
    )
    create_recording_collection(assignment_path, bindings_path, root / "collection")
    receipt = create_recording_reference_projection(
        root / "collection", "review", root / "projection"
    )
    return {key: value for key, value in receipt.items() if key != "output"}


def _candidate_archive(tmp_path, *, assigned=False, full_collection=False):
    case = _archive(tmp_path)
    _bind_region_metadata(case)
    root = case["root"]
    if assigned:
        receipt = _collection_projection(case, tmp_path)
        labels_path = root / "projection" / "projected-annotations.json"
    else:
        receipt = None
        labels_path = root / "candidate-labels.json"
        _write(labels_path, _candidate_labels(case, split="evaluation"))
    report = _candidate_report(case, labels_path)
    if receipt is not None:
        report.update(
            {
                "kind": "recording_assigned_candidate_benchmark",
                "algorithm_version": "recording-assigned-candidates-v1",
                "candidate_benchmark_algorithm_version": "reviewed-recording-candidates-v1",
                "reference_projection": receipt,
                **{
                    key: receipt[key]
                    for key in (
                        "original_annotations_sha256",
                        "projected_annotations_sha256",
                        "collection_manifest_sha256",
                        "assignment_sha256",
                    )
                },
                "independent_session_evaluation": False,
            }
        )
    _write(root / "candidate-score.json", report)
    spec = {"report": "candidate-score.json", "labels": labels_path.relative_to(root).as_posix()}
    if full_collection:
        spec.update({"collection": "collection", "projection": "projection"})
    case["catalog"]["entries"][0]["benchmarks"] = [spec]
    _write(root / "index.json", case["catalog"])
    case["candidate_report"] = report
    return case


@pytest.fixture
def candidate_archive(tmp_path):
    return _candidate_archive(tmp_path)


@pytest.fixture
def assigned_archive(tmp_path):
    return _candidate_archive(tmp_path, assigned=True, full_collection=True)


def _forbid_inference(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Saved candidate results must not run inference or scoring")

    for path in (
        "maple_vision.onnx_detector.OnnxDetector.__init__",
        "maple_vision.state_estimation.TemporalStateEstimator.update",
        "maple_vision.recording_tracking.track_recording",
        "maple_vision.recording_tracking.verify_recording_tracking",
        "maple_vision.recording_candidate_evaluation.verify_recording_tracking",
        "maple_vision.recording_candidate_evaluation.benchmark_recording_candidates",
        "maple_vision.recording_reference_projection.benchmark_recording_candidates",
        "maple_vision.recording_reference_projection.benchmark_recording_assigned_candidates",
    ):
        monkeypatch.setattr(path, forbidden)


def test_legacy_candidate_report_displays_saved_metrics_and_reference_misses(
    candidate_archive, monkeypatch
):
    _forbid_inference(monkeypatch)
    case = candidate_archive
    before = _snapshot(case["root"])
    service = RecordingResults(case["root"])
    identity = _ready(service)
    detail = service.detail(identity)
    benchmark = detail["benchmarks"][0]
    assert benchmark["kind"] == "recording_candidate_benchmark"
    assert benchmark["report"] == {
        key: value for key, value in case["candidate_report"].items() if key != "diagnostics"
    }
    assert benchmark["checks"]["inference_performed"] is False
    assert benchmark["checks"]["metrics_recomputed"] is False
    assert benchmark["checks"]["projection_assignment_revalidated"] is False
    assert (
        service.frame(identity, 0)["benchmarks"][0]["display_comparison"]["unmatched_reference_ids"]
        == []
    )
    frame = service.frame(identity, 1)
    assert frame["tracking"]["source_sequence"] == 6
    comparison = frame["benchmarks"][0]["display_comparison"]
    assert comparison["scope"] == "display_matching_of_provided_references_only"
    assert comparison["unmatched_reference_ids"] == ["blue", "red"]
    assert comparison["inference_performed"] is False
    assert "unmatched_reference" in frame["issues"]
    assert service.frame(identity, 2)["benchmarks"][0]["display_comparison"][
        "unmatched_reference_ids"
    ] == ["blue"]
    assert _snapshot(case["root"]) == before


@pytest.mark.parametrize("full_collection", [False, True])
def test_assigned_candidate_http_distinguishes_stored_receipt_from_full_projection_check(
    tmp_path, monkeypatch, full_collection
):
    case = _candidate_archive(tmp_path, assigned=True, full_collection=full_collection)
    _forbid_inference(monkeypatch)
    before = _snapshot(case["root"])
    with TestClient(create_app(case["workspace"]), base_url=ORIGIN) as http:
        catalog = http.get("/api/recording-results").json()
        assert catalog["ready"], catalog["error"]
        identity = catalog["results"][0]["id"]
        detail = http.get(f"/api/recording-results/{identity}").json()
        benchmark = detail["benchmarks"][0]
        assert benchmark["kind"] == "recording_assigned_candidate_benchmark"
        assert benchmark["checks"]["projection_assignment_revalidated"] is full_collection
        assert benchmark["checks"]["inference_performed"] is False
        assert benchmark["checks"]["metrics_recomputed"] is False
        assert benchmark["checks"]["saved_verification_is_current_verification"] is False
        assert benchmark["report"]["verification"]["verified"] is True
        assert benchmark["report"]["reference_projection"]["validated"] is True
        assert benchmark["report"]["reference_projection"]["selected_source_sequences"] == [5, 6]
        assert benchmark["report"]["reviewed_frames"] == 2
        assert (
            benchmark["report"]["original_annotations_sha256"]
            != benchmark["report"]["projected_annotations_sha256"]
        )
        frame = http.get(f"/api/recording-results/{identity}/frames/1").json()
        assert frame["benchmarks"][0]["display_comparison"]["unmatched_reference_ids"] == [
            "blue",
            "red",
        ]
        excluded = http.get(f"/api/recording-results/{identity}/frames/2").json()
        assert excluded["benchmarks"][0]["reference"]["split"] == "excluded"
        assert excluded["benchmarks"][0]["display_comparison"] is None
        assert "unmatched_reference" not in excluded["issues"]
        assert http.post("/api/recording-results/reload", json={}).json()["ready"]
    assert _snapshot(case["root"]) == before


@pytest.mark.parametrize(
    "field",
    [
        "source_sha256",
        "session_id",
        "source_manifest_file_sha256",
        "source_manifest_sha256",
        "projected_annotations_sha256",
    ],
)
def test_assigned_saved_receipt_rejects_a_different_bound_source(assigned_archive, field):
    case = assigned_archive
    report = deepcopy(case["candidate_report"])
    report["reference_projection"][field] = "f" * 64
    _write(case["root"] / "candidate-score.json", report)
    catalog = RecordingResults(case["root"]).catalog()
    assert not catalog["ready"]
    assert catalog["results"] == []
    assert catalog["error"]


def test_complete_check_rejects_another_valid_references_projection(assigned_archive):
    case = assigned_archive
    root = case["root"]
    # This is a valid projection from the same collection, but of the other source.
    receipt = create_recording_reference_projection(
        root / "collection", "train", root / "other-projection", purpose="development_diagnostic"
    )
    assert receipt["validated"]
    assert receipt["source_sha256"] != case["manifest"]["source_sha256"]
    catalog = deepcopy(case["catalog"])
    catalog["entries"][0]["benchmarks"][0]["projection"] = "other-projection"
    _write(root / "index.json", catalog)
    result = RecordingResults(root).catalog()
    assert not result["ready"]
    assert result["error"]


def test_complete_check_rederives_projection_instead_of_trusting_its_new_hash(assigned_archive):
    case = assigned_archive
    root = case["root"]
    labels_path = root / "projection" / "projected-annotations.json"
    document = _read(labels_path)
    document["frames"][1]["objects"][0]["bbox"] = [13, 22, 25, 46]
    _write(labels_path, document)
    digest = _sha(labels_path.read_bytes())
    projection_path = root / "projection" / "projection.json"
    projection = _read(projection_path)
    projection["projected_annotations_sha256"] = digest
    _write(projection_path, projection)
    report = deepcopy(case["candidate_report"])
    report["labels_sha256"] = report["projected_annotations_sha256"] = digest
    report["reference_projection"]["projected_annotations_sha256"] = digest
    report["reference_projection"]["manifest_sha256"] = _sha(projection_path.read_bytes())
    _write(root / "candidate-score.json", report)
    result = RecordingResults(root).catalog()
    assert not result["ready"]
    assert result["error"]


def test_candidate_diagnostics_cannot_replace_the_registered_trace_predictions(candidate_archive):
    case = candidate_archive
    report = deepcopy(case["candidate_report"])
    report["diagnostics"][1]["detections"] = [
        {"class_id": "player", "bbox": TARGET, "confidence": 0.95}
    ]
    _write(case["root"] / "candidate-score.json", report)
    result = RecordingResults(case["root"]).catalog()
    assert not result["ready"]
    assert result["error"]


@pytest.mark.parametrize(
    "variant",
    [
        "reviewed-count",
        "diagnostic-review",
        "diagnostic-completeness",
        "diagnostic-note",
        "model-confidence",
        "class-confidence",
        "class-iou",
        "class-coverage",
        "complete-image-count",
        "metric-denominator",
        "class-denominator",
        "provided-reference-count",
        "pair-reference-count",
        "pair-configuration",
    ],
)
def test_candidate_report_cannot_change_bound_reference_denominators_or_thresholds(
    candidate_archive, variant
):
    case = candidate_archive
    report = deepcopy(case["candidate_report"])
    player = report["class_metrics_on_complete_frames"]["player"]
    if variant == "reviewed-count":
        report["reviewed_frames"] = 211
    elif variant == "diagnostic-review":
        report["diagnostics"][0]["review_status"] = "excluded"
    elif variant == "diagnostic-completeness":
        report["diagnostics"][0]["complete_classes"] = []
    elif variant == "diagnostic-note":
        report["diagnostics"][0]["review_note"] = "A different review."
    elif variant == "model-confidence":
        report["candidate_confidence_threshold"] = 0.999
        for metrics in report["class_metrics_on_complete_frames"].values():
            metrics["confidence_threshold"] = 0.999
    elif variant == "class-confidence":
        player["confidence_threshold"] = 0.999
    elif variant == "class-iou":
        player["iou_threshold"] = 0.75
    elif variant == "class-coverage":
        report["class_coverage"]["player"] = {"complete_frames": 2, "partial_frames": 1}
    elif variant == "complete-image-count":
        player["images"] = 211
    elif variant == "metric-denominator":
        player["micro"]["ground_truth"] = 422
    elif variant == "class-denominator":
        player["per_class"]["player"]["ground_truth"] = 422
    elif variant == "provided-reference-count":
        report["known_reference_coverage"]["player"]["reference_objects"] = 422
    elif variant == "pair-reference-count":
        report["pair_metrics_on_complete_frames"]["reference_pairs"] = 211
    else:
        report["diagnostics"][0]["spatial_pairing"]["config"] = {
            **report["pairing_config"],
            "min_confidence": 0.9,
        }
    _write(case["root"] / "candidate-score.json", report)
    catalog = RecordingResults(case["root"]).catalog()
    assert not catalog["ready"]
    assert catalog["results"] == []
    assert catalog["error"]


def test_sparse_partial_references_keep_distinct_saved_denominators(candidate_archive, monkeypatch):
    case = candidate_archive
    labels_path = case["root"] / "candidate-labels.json"
    labels = _read(labels_path)
    labels["frames"].pop()
    labels["frames"][1]["complete_classes"] = []
    labels["frames"][1]["association_coverage"] = "partial"
    _write(labels_path, labels)
    report = deepcopy(case["candidate_report"])
    report["labels_sha256"] = _sha(labels_path.read_bytes())
    report["reviewed_frames"] = 2
    report["class_coverage"] = {
        name: {"complete_frames": 1, "partial_frames": 1} for name in CLASSES
    }
    report["class_metrics_on_complete_frames"] = {name: _saved_metrics(name, 1) for name in CLASSES}
    # Only frame 5 is complete: its two provided players are both present.
    player = report["class_metrics_on_complete_frames"]["player"]
    summary = {
        "tp": 2,
        "fp": 0,
        "fn": 0,
        "ground_truth": 2,
        "predictions": 2,
        "precision": 1.0,
        "recall": 1.0,
        "f1": 1.0,
    }
    player.update(
        micro=summary,
        per_class={"player": {**summary, "ap_at_iou": 1.0, "ap50": 1.0}},
        map_at_iou=1.0,
        map50=1.0,
    )
    report["known_reference_coverage"]["player"].update(reference_objects=4, matched_objects=2)
    report["pair_metrics_on_complete_frames"].update(
        complete_reference_frames=1, partial_reference_frames=1
    )
    report["diagnostics"][1]["complete_classes"] = []
    report["diagnostics"][2].update(
        review_status="unreviewed", complete_classes=[], review_note=None
    )
    _write(case["root"] / "candidate-score.json", report)
    before = _snapshot(case["root"])
    _forbid_inference(monkeypatch)
    service = RecordingResults(case["root"])
    identity = _ready(service)
    saved = service.detail(identity)["benchmarks"][0]
    assert saved["report"]["frames_processed"] == 3
    assert saved["report"]["reviewed_frames"] == 2
    assert (
        saved["report"]["class_metrics_on_complete_frames"]
        == report["class_metrics_on_complete_frames"]
    )
    assert saved["report"]["known_reference_coverage"]["player"]["reference_objects"] == 4
    assert saved["checks"]["metrics_recomputed"] is False
    assert service.frame(identity, 1)["benchmarks"][0]["reference"]["complete_classes"] == []
    assert service.frame(identity, 2)["benchmarks"][0]["reference"] is None
    assert service.frame(identity, 2)["benchmarks"][0]["display_comparison"] is None
    assert _snapshot(case["root"]) == before


def test_assigned_receipt_cannot_omit_one_projected_evaluation_frame(assigned_archive):
    case = assigned_archive
    report = deepcopy(case["candidate_report"])
    report["reference_projection"]["selected_source_sequences"] = [5]
    _write(case["root"] / "candidate-score.json", report)
    result = RecordingResults(case["root"]).catalog()
    assert not result["ready"]
    assert result["error"]


def test_legacy_candidate_and_actor_reports_share_one_bound_replay(candidate_archive, monkeypatch):
    case = candidate_archive
    _actor_benchmark(case["root"], case["manifest"], case["report"], case["rows"])
    catalog = deepcopy(case["catalog"])
    catalog["entries"][0]["benchmarks"].append({"report": "score.json", "labels": "labels.json"})
    _write(case["root"] / "index.json", catalog)
    _forbid_inference(monkeypatch)
    before = _snapshot(case["root"])
    service = RecordingResults(case["root"])
    identity = _ready(service)
    detail = service.detail(identity)
    assert [entry["kind"] for entry in detail["benchmarks"]] == [
        "recording_candidate_benchmark",
        "recording_actor_benchmark",
    ]
    frame = service.frame(identity, 1)
    assert {"unmatched_reference", "missed_visible_target", "target_unavailable"} <= set(
        frame["issues"]
    )
    assert frame["benchmarks"][0]["display_comparison"]["unmatched_reference_ids"] == [
        "blue",
        "red",
    ]
    assert frame["benchmarks"][1]["diagnostic"]["outcome"] == "missed_visible_target"
    assert all(entry["checks"]["inference_performed"] is False for entry in detail["benchmarks"])
    assert all(entry["checks"]["metrics_recomputed"] is False for entry in detail["benchmarks"])
    assert _snapshot(case["root"]) == before
