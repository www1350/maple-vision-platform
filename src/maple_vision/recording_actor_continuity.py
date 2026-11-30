"""Replay saved observations through an explicitly opt-in continuity candidate.

This path recomputes state and the historical selector, checks both against the
saved trajectory, then runs the new selector on the same current RGB. It never
loads a model. Independent identity references are opened only by the separate
benchmark, after the entire prediction sequence has been recomputed.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

from .actor_continuity import ActorContinuityConfig, ActorContinuitySelector
from .actor_selection import ActorAnchor, ActorSelectionConfig, ActorSelector
from .catalog import canonical_json, strict_json
from .contracts import Detection, Status
from .evaluation import _threshold
from .local_files import publish_new, read_regular
from .recording_actor_evaluation import (
    _destination,
    _labels,
    _metrics,
    _outcome,
    _reference_match,
)
from .recording_movement_evaluation import (
    MAX_LABEL_BYTES,
    MAX_MANIFEST_BYTES,
    _frame_identity,
    _manifest_snapshot,
)
from .recording_tracking import (
    MAX_REPORT_BYTES,
    MAX_TRACK_BYTES,
    MAX_TRACK_LINE_BYTES,
    _actor_selection_spec,
    _source_identity,
    validate_actor_initialization_rows,
)
from .recordings import _load_frame, _validated_manifest
from .state_estimation import StateConfig, TemporalStateEstimator
from .vision import VisualObservation

CONTINUITY_REPLAY_VERSION = "saved-observation-actor-continuity-v1"
MAX_CONTINUITY_BYTES = 64 * 1024 * 1024
CONTINUITY_STRATEGIES = ("global_appearance", "motion_scoped_appearance")


def _bytes(value: object) -> bytes:
    return canonical_json(value).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _same(actual: object, expected: object, label: str) -> None:
    if _bytes(actual) != _bytes(expected):
        raise ValueError("continuity evidence differs: " + label)


def _document(raw: bytes, label: str) -> dict[str, Any]:
    value = strict_json(raw.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError(label + " must be an object")
    return value


def _observation(value: object) -> VisualObservation:
    fields = {
        "sequence",
        "timestamp_ms",
        "status",
        "confidence",
        "detections",
        "hp_ratio",
        "mp_ratio",
        "map_id",
        "dialogue_visible",
        "source_id",
    }
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("invalid saved continuity observation fields")
    detections = value["detections"]
    if not isinstance(detections, list) or len(detections) > 512:
        raise ValueError("invalid saved continuity detections")
    parsed = []
    for detection in detections:
        if (
            not isinstance(detection, dict)
            or set(detection) != {"class_id", "bbox", "confidence"}
            or not isinstance(detection["bbox"], list)
        ):
            raise ValueError("invalid saved continuity detection")
        parsed.append(
            Detection(detection["class_id"], tuple(detection["bbox"]), detection["confidence"])
        )
    return VisualObservation(
        sequence=value["sequence"],
        timestamp_ms=value["timestamp_ms"],
        status=Status(value["status"]),
        confidence=value["confidence"],
        detections=tuple(parsed),
        hp_ratio=value["hp_ratio"],
        mp_ratio=value["mp_ratio"],
        map_id=value["map_id"],
        dialogue_visible=value["dialogue_visible"],
        source_id=value["source_id"],
    )


def _recompute(
    recording: Path,
    replay: Path,
    config: ActorContinuityConfig,
    *,
    strategy: str = "global_appearance",
) -> dict[str, Any]:
    if strategy not in CONTINUITY_STRATEGIES:
        raise ValueError("unsupported actor continuity strategy")
    manifest, manifest_raw = _manifest_snapshot(recording)
    report_raw = read_regular(replay / "report.json", MAX_REPORT_BYTES, "saved tracking report")
    tracks_raw = read_regular(replay / "tracks.jsonl", MAX_TRACK_BYTES, "saved tracking rows")
    report = _document(report_raw, "saved tracking report")
    if (
        report.get("schema_version") != 1
        or report.get("kind") != "recording_tracking_replay"
        or report.get("retain_detection_hypotheses") is not True
        or report.get("retain_multiple_player_hypotheses") is not True
    ):
        raise ValueError("continuity requires a saved all-player detector-only actor replay")
    _same(report.get("source"), _source_identity(manifest), "recording source")
    _same(report.get("source_sha256"), manifest["source_sha256"], "source hash")
    _same(report.get("session_id"), manifest["session_id"], "session identity")
    _same(report.get("frames_processed"), manifest["frame_count"], "frame count")
    _same(report.get("tracks_sha256"), _sha(tracks_raw), "saved tracking hash")
    _same(report.get("files", {}).get("tracks.jsonl"), _sha(tracks_raw), "tracking file hash")
    lines = tracks_raw.splitlines()
    if len(lines) != manifest["frame_count"] or any(
        not line or len(line) > MAX_TRACK_LINE_BYTES for line in lines
    ):
        raise ValueError("saved continuity rows have an invalid count or line budget")
    rows = [_document(line, "saved tracking row") for line in lines]
    specification = _actor_selection_spec(
        manifest, report.get("actor_selection_analysis", {}).get("specification")
    )
    validate_actor_initialization_rows(manifest, report, rows)
    anchor = ActorAnchor.from_dict(specification["anchor"])
    selection_config = ActorSelectionConfig.from_dict(specification["config"])
    state_config = StateConfig.from_dict(report.get("state_config"))
    legacy = ActorSelector(
        anchor,
        selection_config,
        state_config=state_config,
        initialization=specification.get("initialization"),
    )
    selector_type: type[ActorContinuitySelector] = ActorContinuitySelector
    if strategy == "motion_scoped_appearance":
        from .actor_continuity_scoped import MotionScopedActorContinuitySelector

        selector_type = MotionScopedActorContinuitySelector
    candidate = selector_type(
        anchor, config, selection_config=selection_config, state_config=state_config
    )
    estimator = TemporalStateEstimator(
        state_config, retain_detection_hypotheses=True, retain_multiple_player_hypotheses=True
    )
    predictions: list[dict[str, Any]] = []
    statuses: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    first_invalidated: dict[str, Any] | None = None
    for row, item in zip(rows, manifest["frames"], strict=True):
        identity = _frame_identity(manifest, item)
        for key, expected in identity.items():
            _same(row.get("frame_rgb_sha256" if key == "rgb_sha256" else key), expected, key)
        for key, expected in {
            "schema_version": 1,
            "session_id": manifest["session_id"],
            "source_sha256": manifest["source_sha256"],
            "tracking_window_id": report["tracking_window_id"],
            "frame_sha256": item["sha256"],
            "source_start_frame": manifest.get("source_start_frame", 0),
            "source_name": item["source_name"],
            "source_frame_sha256": item["source_sha256"],
            "timebase": manifest["timebase"],
            "video_clock": manifest.get("video_clock"),
        }.items():
            _same(row.get(key), expected, "row " + key)
        saved_belief = row.get("belief")
        if not isinstance(saved_belief, dict):
            raise ValueError("saved continuity row lacks belief")
        observation = _observation(saved_belief.get("observation"))
        _same(observation.sequence, identity["source_sequence"], "observation sequence")
        _same(observation.timestamp_ms, identity["timestamp_ms"], "observation time")
        _same(
            observation.source_id,
            f"recording-window:{report['tracking_window_id']}",
            "observation source",
        )
        frame = replace(_load_frame(recording, item), sequence=identity["source_sequence"])
        _same(_sha(frame.pixels), identity["rgb_sha256"], "current RGB")
        belief = estimator.update(observation, now_ms=frame.timestamp_ms)
        if (
            specification.get("initialization") is not None
            and frame.sequence == anchor.source_sequence
        ):
            issue = legacy.prepare_fresh_anchor(belief, rgb_sha256=identity["rgb_sha256"])
            candidate.prepare_fresh_anchor(belief, rgb_sha256=identity["rgb_sha256"])
            if not issue:
                estimator = TemporalStateEstimator(
                    state_config,
                    retain_detection_hypotheses=True,
                    retain_multiple_player_hypotheses=True,
                    epoch_base=belief.epoch,
                )
                belief = estimator.update(observation, now_ms=frame.timestamp_ms)
        _same(belief.to_dict(), saved_belief, "recomputed historical belief")
        old_selection = legacy.update(belief, rgb_sha256=identity["rgb_sha256"])
        _same(old_selection.to_dict(), row.get("actor_selection"), "historical actor selection")
        current_selection = candidate.update(belief, frame)
        selected = current_selection.to_dict()
        actor_box = None
        if selected["status"] == "selected":
            actors = [
                track for track in belief.tracks if track.track_id == selected["actor_track_id"]
            ]
            if len(actors) != 1 or not actors[0].observed_this_frame:
                raise ValueError("continuity selected an absent current measurement")
            actor_box = list(actors[0].bbox)
        elif selected["actor_track_id"] is not None:
            raise ValueError("unselected continuity result retained a selected identity")
        prediction = {**identity, "selection": selected, "selected_bbox": actor_box}
        if frame.sequence == anchor.source_sequence and candidate.preparation_receipt is not None:
            prediction["initialization_preparation"] = candidate.preparation_receipt
        predictions.append(prediction)
        statuses[current_selection.status] += 1
        reasons[current_selection.reason] += 1
        if selected["status"] == "invalidated" and first_invalidated is None:
            first_invalidated = {**identity, "reason": selected["reason"]}
    for path, raw, limit in (
        (recording / "manifest.json", manifest_raw, MAX_MANIFEST_BYTES),
        (replay / "report.json", report_raw, MAX_REPORT_BYTES),
        (replay / "tracks.jsonl", tracks_raw, MAX_TRACK_BYTES),
    ):
        if read_regular(path, limit, "continuity input") != raw:
            raise ValueError("continuity input changed during replay")
    _same(_validated_manifest(recording), manifest, "unchanged recording pixels")
    result = {
        "schema_version": 1,
        "kind": "recording_actor_continuity_replay",
        "algorithm_version": CONTINUITY_REPLAY_VERSION,
        "scope": "development_saved_observations_with_frozen_appearance_veto",
        "config": config.to_dict(),
        "candidate_identity": candidate.identity_metadata,
        "initialization_preparation": candidate.preparation_receipt,
        "selection_specification": specification,
        "state_config": state_config.to_dict(),
        "source": _source_identity(manifest),
        "input_hashes": {
            "manifest_sha256": _sha(manifest_raw),
            "tracking_report_sha256": _sha(report_raw),
            "tracking_rows_sha256": _sha(tracks_raw),
            "detector_metadata_sha256": _sha(_bytes(report["detector_metadata"])),
        },
        "frames_processed": len(predictions),
        "status_counts": dict(sorted(statuses.items())),
        "reason_counts": dict(sorted(reasons.items())),
        "first_invalidated": first_invalidated,
        "frames": predictions,
        "verification_scope": {
            "saved_observations_replayed": len(predictions),
            "historical_beliefs_recomputed": len(predictions),
            "historical_selections_recomputed": len(predictions),
            "new_model_calls": 0,
            "detector_reinference": False,
            "movement_recomputed": False,
            "references_read_during_prediction": False,
        },
        "read_only": True,
        "actionable": False,
        "owner_identity_verified": False,
        "action_execution": "none",
        "model_promoted": False,
        "ready_for_user_acceptance": False,
    }
    if strategy != "global_appearance":
        # Preserve the complete historical default report, including absent keys.
        result["strategy"] = strategy
    return result


def analyze_recording_actor_continuity(
    recording: Path,
    replay: Path,
    output: Path,
    *,
    config: ActorContinuityConfig | None = None,
    strategy: str = "global_appearance",
) -> dict[str, Any]:
    """Create separate, source-bound continuity evidence; never overwrite old runs."""
    recording, replay, output = Path(recording), Path(replay), Path(output)
    _destination(output, recording, replay)
    candidate_config = ActorContinuityConfig.from_dict(
        (config or ActorContinuityConfig()).to_dict()
    )
    report = _recompute(recording, replay, candidate_config, strategy=strategy)
    publish_new(output, _bytes(report) + b"\n", MAX_CONTINUITY_BYTES, "actor continuity replay")
    return report


def verify_recording_actor_continuity(
    recording: Path, replay: Path, report_path: Path
) -> dict[str, Any]:
    """Recompute every state, legacy result and candidate result without a model."""
    recording, replay, report_path = Path(recording), Path(replay), Path(report_path)
    raw = read_regular(report_path, MAX_CONTINUITY_BYTES, "actor continuity replay")
    saved = _document(raw, "actor continuity replay")
    config = ActorContinuityConfig.from_dict(saved.get("config"))
    recomputed = _recompute(
        recording, replay, config, strategy=saved.get("strategy", "global_appearance")
    )
    _same(saved, recomputed, "complete recomputed continuity report")
    if read_regular(report_path, MAX_CONTINUITY_BYTES, "actor continuity replay") != raw:
        raise ValueError("continuity report changed during verification")
    return recomputed


def benchmark_recording_actor_continuity(
    recording: Path,
    replay: Path,
    report_path: Path,
    labels: Path,
    output: Path,
    *,
    actor_iou_threshold: float = 0.5,
) -> dict[str, Any]:
    """Score all saved frames, retaining waiting/suspended/invalidated in denominators."""
    recording, replay = Path(recording), Path(replay)
    report_path, labels, output = Path(report_path), Path(labels), Path(output)
    _destination(output, recording, replay, report_path, labels)
    threshold = _threshold(actor_iou_threshold, "actor_iou_threshold", positive=True)
    # References are deliberately opened after the entire prediction path completes.
    prediction = verify_recording_actor_continuity(recording, replay, report_path)
    manifest, manifest_raw = _manifest_snapshot(recording)
    _same(
        _sha(manifest_raw),
        prediction["input_hashes"]["manifest_sha256"],
        "verified prediction manifest",
    )
    _same(_source_identity(manifest), prediction["source"], "verified prediction source")
    labels_raw = read_regular(labels, MAX_LABEL_BYTES, "continuity identity labels")
    reference = _labels(labels_raw, manifest)
    calibration_end = prediction["selection_specification"]["anchor"]["source_sequence"]
    sections: dict[str, dict[str, Counter[str]]] = {
        name: {key: Counter() for key in ("coverage", "outcomes", "selected", "statuses")}
        for name in ("all_frames", "strict_post_anchor")
    }
    outcomes: list[dict[str, Any]] = []
    longest = current = 0
    previous_correct: int | None = None
    for row, entry in zip(prediction["frames"], reference["frames"], strict=True):
        identity = {
            key: row[key]
            for key in _frame_identity(manifest, manifest["frames"][entry["sequence"]])
        }
        _same({key: entry[key] for key in identity}, identity, "reference frame")
        raw_selection, review = row["selection"], entry["review"]
        selection = {
            "status": raw_selection["status"],
            "reason": raw_selection["reason"],
            "track_id": raw_selection["actor_track_id"],
            "bbox": row["selected_bbox"],
        }
        match = _reference_match(selection, review, threshold)
        outcome = _outcome(selection, review, match)
        for name, counters in sections.items():
            if name == "strict_post_anchor" and row["source_sequence"] <= calibration_end:
                continue
            counters["coverage"]["frames"] += 1
            counters["coverage"]["reviewed" if review is not None else "unreviewed"] += 1
            counters["statuses"][selection["status"]] += 1
            counters["outcomes"][outcome] += 1
            if review is not None:
                counters["coverage"][review["visibility"]] += 1
                if selection["status"] == "selected":
                    counters["selected"][review["visibility"]] += 1
        if outcome == "correct_target":
            current = current + 1 if previous_correct == row["source_sequence"] - 1 else 1
            previous_correct = row["source_sequence"]
            longest = max(longest, current)
        else:
            current, previous_correct = 0, None
        outcomes.append(
            {
                **identity,
                "selection": selection,
                "outcome": outcome,
                "reference_visibility": review["visibility"] if review else None,
                "reference_match": match,
            }
        )
    metrics = {}
    for name, counters in sections.items():
        metrics[name] = {
            "coverage": dict(sorted(counters["coverage"].items())),
            "outcomes": dict(sorted(counters["outcomes"].items())),
            "selection_status_counts": dict(sorted(counters["statuses"].items())),
            "selected_reference_visibility": dict(sorted(counters["selected"].items())),
            "metrics": _metrics(counters["coverage"], counters["outcomes"], counters["selected"]),
        }
    if read_regular(labels, MAX_LABEL_BYTES, "continuity identity labels") != labels_raw:
        raise ValueError("continuity labels changed during evaluation")
    if (
        read_regular(recording / "manifest.json", MAX_MANIFEST_BYTES, "recording manifest")
        != manifest_raw
    ):
        raise ValueError("recording manifest changed during continuity evaluation")
    _same(_validated_manifest(recording), manifest, "unchanged evaluation pixels")
    _same(
        _document(
            read_regular(report_path, MAX_CONTINUITY_BYTES, "actor continuity replay"),
            "actor continuity replay",
        ),
        prediction,
        "prediction unchanged during evaluation",
    )
    for path, expected_hash, limit in (
        (
            replay / "report.json",
            prediction["input_hashes"]["tracking_report_sha256"],
            MAX_REPORT_BYTES,
        ),
        (
            replay / "tracks.jsonl",
            prediction["input_hashes"]["tracking_rows_sha256"],
            MAX_TRACK_BYTES,
        ),
    ):
        if _sha(read_regular(path, limit, "continuity evaluation input")) != expected_hash:
            raise ValueError("continuity input changed during evaluation")
    result = {
        "schema_version": 1,
        "kind": "recording_actor_continuity_benchmark",
        "algorithm_version": CONTINUITY_REPLAY_VERSION,
        "prediction_sha256": _sha(_bytes(prediction)),
        "labels_sha256": _sha(labels_raw),
        "source": prediction["source"],
        "config": prediction["config"],
        "actor_iou_threshold": threshold,
        "calibration_end_source_sequence": calibration_end,
        "sections": metrics,
        "longest_contiguous_correct_frames": longest,
        "first_invalidated": prediction["first_invalidated"],
        "frames": outcomes,
        "references_read_during_prediction": False,
        "new_model_calls": 0,
        "independent_holdout_claimed": False,
        "model_promoted": False,
        "ready_for_user_acceptance": False,
        "read_only": True,
        "action_execution": "none",
    }
    if "strategy" in prediction:
        result["strategy"] = prediction["strategy"]
    publish_new(output, _bytes(result) + b"\n", MAX_CONTINUITY_BYTES, "continuity benchmark")
    return result
