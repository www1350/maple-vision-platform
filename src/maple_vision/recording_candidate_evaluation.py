"""Score reviewed body/caption candidates separately from selected-actor identity."""

from __future__ import annotations

import hashlib
from collections import Counter
from pathlib import Path
from typing import Any

from .catalog import canonical_json
from .contracts import Detection
from .evaluation import EvaluationSample, _iou, _threshold, evaluate_predictions
from .local_files import publish_new, read_regular
from .recording_actor_evaluation import _destination
from .recording_candidates import CANDIDATE_CLASSES, CandidatePairingConfig, pair_actor_candidates
from .recording_dataset import MAX_ANNOTATION_BYTES, validate_recording_annotations
from .recording_movement_evaluation import (
    MAX_BENCHMARK_BYTES,
    _chunks,
    _document,
    _file_digest,
    _manifest_snapshot,
    _Snapshot,
    _unchanged,
)
from .recording_tracking import (
    MAX_PREVIEW_BYTES,
    MAX_REPORT_BYTES,
    MAX_TRACK_BYTES,
    verify_recording_tracking,
)
from .vision import Detector

CANDIDATE_EVALUATION_VERSION = "reviewed-recording-candidates-v1"


def _object_matches(
    predictions: tuple[Detection, ...], references: list[dict[str, Any]], threshold: float
) -> dict[int, str]:
    used: set[str] = set()
    result: dict[int, str] = {}
    for index in sorted(range(len(predictions)), key=lambda i: (-predictions[i].confidence, i)):
        prediction = predictions[index]
        candidates = [
            (
                _iou(prediction, Detection(item["class_id"], tuple(item["bbox"]), 1.0)),
                offset,
                item["object_id"],
            )
            for offset, item in enumerate(references)
            if item["class_id"] == prediction.class_id and item["object_id"] not in used
        ]
        best = max(candidates, key=lambda item: (item[0], -item[1]), default=None)
        if best is not None and best[0] >= threshold:
            result[index] = best[2]
            used.add(best[2])
    return result


def benchmark_recording_candidates(
    recording: Path,
    replay: Path,
    labels: Path,
    output: Path,
    detector: Detector | None = None,
    *,
    iou_threshold: float = 0.5,
    pairing_config: CandidatePairingConfig | None = None,
) -> dict[str, Any]:
    """Fully re-infer first; score only completely reviewed classes/relations."""
    recording, replay, labels, output = map(Path, (recording, replay, labels, output))
    threshold = _threshold(iou_threshold, "candidate_iou_threshold", positive=True)
    config = CandidatePairingConfig() if pairing_config is None else pairing_config
    if not isinstance(config, CandidatePairingConfig):
        raise ValueError("candidate benchmark requires CandidatePairingConfig")
    _destination(output, recording, replay, labels)
    manifest, manifest_raw = _manifest_snapshot(recording)
    labels_raw = read_regular(labels, MAX_ANNOTATION_BYTES, "candidate annotations")
    document = validate_recording_annotations(recording, labels)
    if read_regular(labels, MAX_ANNOTATION_BYTES, "candidate annotations") != labels_raw:
        raise ValueError("candidate annotations changed during validation")
    if any(item["split"] not in {"evaluation", "excluded"} for item in document["frames"]):
        raise ValueError("candidate evaluation requires evaluation/excluded references")
    report_raw = read_regular(replay / "report.json", MAX_REPORT_BYTES, "tracking report")
    tracking_report = _document(report_raw, "tracking report")
    metadata = tracking_report["detector_metadata"]
    identity = metadata.get("region_identity")
    if (
        metadata.get("region_identity_bound") is not True
        or not isinstance(identity, dict)
        or identity.get("region") != document["region"]
    ):
        raise ValueError("candidate evaluation region differs from bound detector region")
    model_identity = identity.get("model")
    if not isinstance(model_identity, dict) or "confidence_threshold" not in model_identity:
        raise ValueError("candidate benchmark requires the bound model decoding threshold")
    candidate_confidence = _threshold(
        model_identity["confidence_threshold"], "bound_candidate_confidence"
    )
    snapshot: _Snapshot = {
        "manifest_raw": manifest_raw,
        "report_raw": report_raw,
        "labels_raw": labels_raw,
        "tracks_hash": _file_digest(replay / "tracks.jsonl", MAX_TRACK_BYTES),
        "preview_hash": _file_digest(replay / "preview.gif", MAX_PREVIEW_BYTES),
    }
    verification = verify_recording_tracking(recording, replay, detector)
    _unchanged(recording, replay, labels, **snapshot)
    reviews = {item["source_sequence"]: item for item in document["frames"]}
    samples: dict[str, list[EvaluationSample]] = {name: [] for name in CANDIDATE_CLASSES}
    coverage: dict[str, Counter[str]] = {name: Counter() for name in CANDIDATE_CLASSES}
    known: dict[str, Counter[str]] = {name: Counter() for name in CANDIDATE_CLASSES}
    pair_counts: Counter[str] = Counter()
    diagnostics: list[dict[str, Any]] = []
    scored_hash = hashlib.sha256()
    reviewed_count = 0
    for raw in _chunks(replay / "tracks.jsonl", MAX_TRACK_BYTES, lines=True):
        scored_hash.update(raw)
        row = _document(raw, "candidate tracking row")
        predictions = tuple(
            Detection(item["class_id"], tuple(item["bbox"]), item["confidence"])
            for item in row["belief"]["observation"]["detections"]
        )
        spatial = pair_actor_candidates(predictions, config=config)
        review = reviews.get(row["source_sequence"])
        reviewable = review is not None and review["split"] == "evaluation"
        pair_outcomes = []
        if review is not None and review["frame_rgb_sha256"] != row["frame_rgb_sha256"]:
            raise ValueError("candidate review and replay RGB identities differ")
        if reviewable and review is not None:
            reviewed_count += 1
            retained = tuple(p for p in predictions if p.confidence >= candidate_confidence)
            matched_reference_ids = set(
                _object_matches(retained, review["objects"], threshold).values()
            )
            for name in CANDIDATE_CLASSES:
                complete = name in review["complete_classes"]
                coverage[name]["complete_frames" if complete else "partial_frames"] += 1
                provided = [item for item in review["objects"] if item["class_id"] == name]
                known[name]["reference_objects"] += len(provided)
                known[name]["matched_objects"] += sum(
                    item["object_id"] in matched_reference_ids for item in provided
                )
                if complete:
                    truth = tuple(
                        Detection(item["class_id"], tuple(item["bbox"]), 1.0)
                        for item in review["objects"]
                        if item["class_id"] == name
                    )
                    samples[name].append(
                        EvaluationSample(truth, tuple(p for p in predictions if p.class_id == name))
                    )
            pair_eligible = review["association_coverage"] == "complete" and set(
                review["complete_classes"]
            ) == set(CANDIDATE_CLASSES)
            if pair_eligible:
                pair_counts["complete_reference_frames"] += 1
                pairs = {(item["player_id"], item["caption_id"]) for item in review["associations"]}
                pair_counts["reference_pairs"] += len(pairs)
                eligible_indices = [
                    index
                    for index, p in enumerate(predictions)
                    if p.confidence >= config.min_confidence
                ]
                eligible_predictions = tuple(predictions[index] for index in eligible_indices)
                matches = _object_matches(eligible_predictions, review["objects"], threshold)
                eligible_spatial = pair_actor_candidates(eligible_predictions, config=config)
                for relation in eligible_spatial["relations"]:
                    if relation["status"] != "spatial_hypothesis":
                        continue
                    pair_counts["proposed_pairs"] += 1
                    actual = (
                        matches.get(relation["player_index"]),
                        matches.get(relation["caption_index"]),
                    )
                    correct = actual in pairs
                    pair_counts["correct_pairs" if correct else "incorrect_pairs"] += 1
                    pair_outcomes.append(
                        {
                            "player_index": eligible_indices[relation["player_index"]],
                            "caption_index": eligible_indices[relation["caption_index"]],
                            "player_reference_id": actual[0],
                            "caption_reference_id": actual[1],
                            "correct": correct,
                        }
                    )
            else:
                pair_counts["partial_reference_frames"] += 1
        diagnostics.append(
            {
                "source_sequence": row["source_sequence"],
                "frame_rgb_sha256": row["frame_rgb_sha256"],
                "review_status": "evaluation"
                if reviewable
                else ("excluded" if review is not None else "unreviewed"),
                "complete_classes": (
                    review["complete_classes"] if reviewable and review is not None else []
                ),
                "review_note": review["note"] if review is not None else None,
                "detections": row["belief"]["observation"]["detections"],
                "spatial_pairing": spatial,
                "pair_reference_outcomes": pair_outcomes,
            }
        )
    if scored_hash.hexdigest() != snapshot["tracks_hash"]:
        raise ValueError("candidate tracking data changed during scoring")
    _unchanged(recording, replay, labels, **snapshot)
    metrics = {
        name: evaluate_predictions(
            samples[name],
            class_names=(name,),
            confidence_threshold=candidate_confidence,
            iou_threshold=threshold,
        )
        for name in CANDIDATE_CLASSES
    }
    correct_count, proposed, expected = (
        pair_counts["correct_pairs"],
        pair_counts["proposed_pairs"],
        pair_counts["reference_pairs"],
    )
    result: dict[str, Any] = {
        "schema_version": 1,
        "kind": "recording_candidate_benchmark",
        "algorithm_version": CANDIDATE_EVALUATION_VERSION,
        "scope": "reviewed_region_development_candidates",
        "session_id": manifest["session_id"],
        "source_sha256": manifest["source_sha256"],
        "region": document["region"],
        "labels_sha256": hashlib.sha256(labels_raw).hexdigest(),
        "tracks_sha256": snapshot["tracks_hash"],
        "reviewed_frames": reviewed_count,
        "frames_processed": len(diagnostics),
        "class_coverage": {name: dict(counts) for name, counts in coverage.items()},
        "class_metrics_on_complete_frames": metrics,
        "known_reference_coverage": {
            name: {
                "reference_objects": counts["reference_objects"],
                "matched_objects": counts["matched_objects"],
                "recall_of_provided_objects": (
                    counts["matched_objects"] / counts["reference_objects"]
                    if counts["reference_objects"]
                    else None
                ),
                "precision": None,
                "unmatched_predictions_graded": False,
                "scope": "provided_positive_references_only_not_all_players",
            }
            for name, counts in known.items()
        },
        "pair_metrics_on_complete_frames": {
            **{
                name: pair_counts[name]
                for name in (
                    "complete_reference_frames",
                    "partial_reference_frames",
                    "reference_pairs",
                    "proposed_pairs",
                )
            },
            "correct": correct_count,
            "incorrect": pair_counts["incorrect_pairs"],
            "precision": correct_count / proposed if proposed else None,
            "recall": correct_count / expected if expected else None,
        },
        "verification": verification,
        "detector_metadata": metadata,
        "pairing_config": config.to_dict(),
        "candidate_iou_threshold": threshold,
        "candidate_confidence_threshold": candidate_confidence,
        "diagnostics": diagnostics,
        "identity_verified": False,
        "action_execution": "none",
        "limitations": [
            "only the declared region is observed; outside-region players are not evaluated",
            "partial class references are excluded from full precision and recall",
            "caption regions are visual text groups, not decoded names or authenticated identities",
            "unique geometry is a spatial hypothesis and never authorizes actor reselection",
            "single previously viewed development recording; no independent-session claim",
        ],
    }
    publish_new(
        output,
        (canonical_json(result) + "\n").encode(),
        MAX_BENCHMARK_BYTES,
        "recording candidate benchmark",
    )
    return result
