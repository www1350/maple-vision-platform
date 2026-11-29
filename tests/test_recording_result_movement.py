"""Legacy movement-report display probes; no model or movement inference.

Movement predictions and review outcomes below are independently authored schema
examples. They test saved-report navigation, not physical movement accuracy.
"""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from test_recording_result_viewer import (
    ORIGIN,
    OTHER,
    TARGET,
    _archive,
    _digest,
    _frame_identity,
    _read,
    _sha,
    _snapshot,
    _write,
)

from maple_vision.catalog import canonical_json
from maple_vision.movement_hypotheses import MovementConfig
from maple_vision.recording_result_viewer import RecordingResults
from maple_vision.workbench_api import create_app

PREDICATES = ("rope_climb_visible", "arrival_after_climb_visible")
STATES = ("near_rope", "unknown", "climbing_candidate")
BOXES = (TARGET, TARGET, OTHER)
OUTCOMES = (("fn", "tn"), ("abstained_positive", "abstained_negative"), ("fp", "tn"))


def _movement_archive(tmp_path):
    case = _archive(tmp_path)
    root, manifest, report, rows = case["root"], case["manifest"], case["report"], case["rows"]
    config = MovementConfig().to_dict()
    report.pop("actor_selection_analysis")
    report.pop("retain_multiple_player_hypotheses")
    report["movement_analysis"] = {
        "schema_version": 1,
        "algorithm_version": "geometric-movement-v1",
        "config": config,
        "frames_processed": 3,
        "state_counts": {state: 1 for state in STATES},
        "scope": "read_only_geometric_candidates",
        "owner_identity_verified": False,
        "rope_grip_verified": False,
        "real_domain_accuracy_available": False,
        "actionable": False,
    }
    window = _digest(
        {
            "recording_manifest": manifest,
            "state_config": report["state_config"],
            "detector_metadata": report["detector_metadata"],
            "retain_detection_hypotheses": True,
            "movement_hypotheses": {
                "algorithm_version": "geometric-movement-v1",
                "config": config,
            },
        }
    )
    report["tracking_window_id"] = window
    report["preview"]["renderer"] = "recording_movement_overlay_v1"
    source_id = f"recording-window:{window}"
    for index, row in enumerate(rows):
        row.pop("actor_selection")
        row["tracking_window_id"] = window
        row["belief"]["observation"]["source_id"] = source_id
        for track in row["belief"]["tracks"]:
            track["source_id"] = source_id
        row["movement"] = {
            "schema_version": 1,
            "algorithm_version": "geometric-movement-v1",
            "state": STATES[index],
            "source_id": source_id,
            "source_sequence": index + 5,
            "timestamp_ms": index * 50,
            "epoch": 1,
            "now_ms": index * 50,
            "actor_track_id": ("track-1-1", None, "track-1-2")[index],
            "rope_track_id": None,
            "platform_track_id": None,
            "camera": {
                "status": "unknown",
                "reason": "authored_archive_probe",
                "delta_px": None,
                "landmark_ids": [],
                "landmarks": [],
                "rejected_landmark_ids": [],
                "previous_frame": None,
                "current_frame": None,
            },
            "relative_motion": None,
            "evidence_frames": [],
            "reasons": ["authored_archive_probe"],
            "read_only": True,
            "actionable": False,
            "action_execution": "none",
            "limitations": ["Static display fixture; no physical movement inference."],
        }
    raw = b"".join((canonical_json(row) + "\n").encode() for row in rows)
    (root / "replay" / "tracks.jsonl").write_bytes(raw)
    report["tracks_sha256"] = report["files"]["tracks.jsonl"] = _sha(raw)
    _write(root / "replay" / "report.json", report)
    labels = {
        "schema_version": 1,
        "kind": "recording_movement_labels",
        "session_id": manifest["session_id"],
        "source_sha256": manifest["source_sha256"],
        "manifest_sha256": _digest(manifest),
        "domain": "authored_fixture",
        "reviewer": "independent static movement report",
        "subject": "authored movement display examples",
        "frames": [
            {
                **_frame_identity(manifest, index),
                "review": {
                    "actor_bbox": BOXES[index],
                    "rope_climb_visible": index < 2,
                    "arrival_after_climb_visible": False,
                    "note": "Authored predicate probe, not a claim about physical motion.",
                },
            }
            for index in range(3)
        ],
    }
    _write(root / "movement-labels.json", labels)
    diagnostics = []
    for index, row in enumerate(rows):
        reviewed = labels["frames"][index]["review"]
        diagnostics.append(
            {
                **_frame_identity(manifest, index),
                "review_status": "reviewed",
                "review_note": reviewed["note"],
                "review_actor_bbox": BOXES[index],
                "expected": {name: reviewed[name] for name in PREDICATES},
                "predicted": dict(
                    zip(
                        PREDICATES,
                        ((False, False), (None, None), (True, False))[index],
                        strict=True,
                    )
                ),
                "predicted_state": STATES[index],
                "predicted_reasons": ["authored_archive_probe"],
                "actor_match": {
                    "status": "missing_prediction" if index == 1 else "matched",
                    "track_id": row["movement"]["actor_track_id"],
                    "bbox": None if index == 1 else BOXES[index],
                    "iou": None if index == 1 else 1.0,
                },
                "outcomes": dict(zip(PREDICATES, OUTCOMES[index], strict=True)),
            }
        )
    benchmark = {
        "schema_version": 1,
        "kind": "recording_movement_benchmark",
        "scope": "single_imported_recording_window",
        "declared_domain": "authored_fixture",
        "reviewer": labels["reviewer"],
        "subject": labels["subject"],
        "frames": 3,
        "evaluation_status": "evaluated",
        "actor_iou_threshold": 0.5,
        "coverage": {
            "reviewed": 3,
            "unreviewed": 0,
            "reviewed_uncertain": 0,
            "reviewed_with_decidable_predicate": 3,
        },
        "actor_alignment": {
            "matched": 2,
            "mismatched": 0,
            "missing_prediction": 1,
            "unreviewed": 0,
            "reference_unknown": 0,
            "wrong_actor_positive_candidates": 0,
        },
        "predicates": {
            "rope_climb_visible": {
                "positives": 2,
                "negatives": 1,
                "true_positives": 0,
                "false_positives": 1,
                "true_negatives": 0,
                "false_negatives": 2,
                "abstained_positive": 1,
                "abstained_negative": 0,
                "unreviewed": 0,
                "uncertain": 0,
                "decision_coverage": 2 / 3,
                "precision": 0.0,
                "recall": 0.0,
            },
            "arrival_after_climb_visible": {
                "positives": 0,
                "negatives": 3,
                "true_positives": 0,
                "false_positives": 0,
                "true_negatives": 2,
                "false_negatives": 0,
                "abstained_positive": 0,
                "abstained_negative": 1,
                "unreviewed": 0,
                "uncertain": 0,
                "decision_coverage": 2 / 3,
                "precision": None,
                "recall": None,
            },
        },
        "diagnostics": diagnostics,
        "source": {
            "session_id": manifest["session_id"],
            "source_sha256": manifest["source_sha256"],
            "manifest_sha256": _digest(manifest),
            "timebase": manifest["timebase"],
            "video_clock": None,
        },
        "bindings": {
            "manifest_raw_sha256": _sha((root / "source" / "manifest.json").read_bytes()),
            "labels_sha256": _sha((root / "movement-labels.json").read_bytes()),
            "tracking_report_sha256": _sha((root / "replay" / "report.json").read_bytes()),
            "tracks_sha256": report["tracks_sha256"],
            "preview_sha256": report["preview_sha256"],
            "tracking_window_id": window,
            "detector_metadata": report["detector_metadata"],
            "state_config": report["state_config"],
            "movement_analysis": report["movement_analysis"],
            "actor_iou_threshold": 0.5,
        },
        "verification": {
            "verified": True,
            "movement_recomputed": True,
            "session_id": manifest["session_id"],
            "tracking_window_id": window,
            "frames_verified": 3,
            "fixture_only": True,
        },
        "read_only": True,
        "actionable": False,
        "action_execution": "none",
        "owner_identity_verified": False,
        "grip_verified": False,
        "action_success_evaluated": False,
        "limitations": ["Independently authored saved movement report; no inference or scoring."],
    }
    _write(root / "movement-score.json", benchmark)
    case["catalog"]["entries"][0]["benchmarks"] = [
        {"report": "movement-score.json", "labels": "movement-labels.json"}
    ]
    _write(root / "index.json", case["catalog"])
    case["movement_benchmark"] = benchmark
    return case


@pytest.fixture
def movement_archive(tmp_path):
    return _movement_archive(tmp_path)


def test_saved_movement_unknown_and_fn_fp_are_in_the_navigation_index(
    movement_archive, monkeypatch
):
    def forbidden(*args, **kwargs):
        raise AssertionError("Saved movement display must not run inference or scoring")

    for path in (
        "maple_vision.onnx_detector.OnnxDetector.__init__",
        "maple_vision.movement_hypotheses.MovementHypothesisEstimator.update",
        "maple_vision.recording_tracking.track_recording",
        "maple_vision.recording_tracking.verify_recording_tracking",
        "maple_vision.recording_movement_evaluation.verify_recording_tracking",
        "maple_vision.recording_movement_evaluation.benchmark_movement_recording",
    ):
        monkeypatch.setattr(path, forbidden)
    case = movement_archive
    before = _snapshot(case["root"])
    with TestClient(create_app(case["workspace"]), base_url=ORIGIN) as http:
        catalog = http.get("/api/recording-results").json()
        assert catalog["ready"], catalog["error"]
        identity = catalog["results"][0]["id"]
        detail = http.get(f"/api/recording-results/{identity}").json()
        benchmark = detail["benchmarks"][0]
        assert benchmark["kind"] == "recording_movement_benchmark"
        assert benchmark["report"]["verification"]["movement_recomputed"] is True
        assert benchmark["checks"]["inference_performed"] is False
        assert benchmark["checks"]["metrics_recomputed"] is False
        assert benchmark["checks"]["saved_verification_is_current_verification"] is False
        assert benchmark["report"]["predicates"] == case["movement_benchmark"]["predicates"]
        assert [
            frame["source_sequence"]
            for frame in detail["frames"]
            if "movement_unknown" in frame["issues"]
        ] == [6]
        assert [
            frame["source_sequence"]
            for frame in detail["frames"]
            if "movement_reference_mismatch" in frame["issues"]
        ] == [5, 6, 7]
        for sequence, outcomes in enumerate(OUTCOMES):
            frame = http.get(f"/api/recording-results/{identity}/frames/{sequence}").json()
            assert frame["tracking"]["movement"]["state"] == STATES[sequence]
            assert frame["benchmarks"][0]["diagnostic"]["outcomes"] == dict(
                zip(PREDICATES, outcomes, strict=True)
            )
            assert frame["benchmarks"][0]["reference"]["actor_bbox"] == BOXES[sequence]
            assert "movement_reference_mismatch" in frame["issues"]
    assert _snapshot(case["root"]) == before


@pytest.mark.parametrize("variant", ["movement-config", "labels", "missing-movement-analysis"])
def test_saved_movement_report_rejects_configuration_or_label_mismatch(movement_archive, variant):
    case = movement_archive
    root = case["root"]
    benchmark = deepcopy(case["movement_benchmark"])
    if variant == "movement-config":
        benchmark["bindings"]["movement_analysis"]["config"]["max_age_ms"] += 1
    elif variant == "missing-movement-analysis":
        del benchmark["bindings"]["movement_analysis"]
    else:
        labels_path = root / "movement-labels.json"
        labels = _read(labels_path)
        labels["frames"][0]["review"]["rope_climb_visible"] = False
        _write(labels_path, labels)
    _write(root / "movement-score.json", benchmark)
    result = RecordingResults(root).catalog()
    assert not result["ready"]
    assert result["results"] == []
    assert result["error"]
