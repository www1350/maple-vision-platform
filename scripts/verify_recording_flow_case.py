"""Reproduce one frozen original-seed flow experiment on the private recording.

The prior RGB failures are historical controls. Each new pass constructs a fresh
sequential detector, and independent identity references are used only for scoring.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from maple_vision.actor_flow import ActorFlowConfig, ActorFlowDetector, create_recording_actor_flow
from maple_vision.catalog import canonical_json, strict_json
from maple_vision.local_files import read_regular
from maple_vision.recording_actor_evaluation import benchmark_actor_recording
from maple_vision.recording_tracking import MAX_TRACK_BYTES, track_recording
from maple_vision.recordings import _load_frame, _validated_manifest, import_recording

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "reports/recording-reviews/2026-11-28-dead-forest-ii-flow"
BASELINE = ROOT / "reports/recording-reviews/2026-11-28-dead-forest-ii-cue/calibration-revision-2"
INPUT_FILES = {
    "actor-labels.json",
    "source-manifest.json",
    "actor-selection.json",
    "evaluation-protocol.json",
}
VARIANTS = ("synthetic_palette", "supplied_synthetic_lifecycle_onnx", "frozen_rgb_cue")
BASELINE_FILES = {
    "summary.json",
    "evaluation-protocol.json",
    "actor-selection.json",
    "actor-labels.json",
    "source-manifest.json",
    *(f"{variant}-benchmark.json" for variant in VARIANTS),
}


def _sha(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("case inputs must be regular files, not symlinks")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _document(path: Path, maximum: int = 64 * 1024) -> Any:
    return strict_json(read_regular(path, maximum, "flow case input").decode())


def _write(path: Path, value: object) -> None:
    with path.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _implementation_hashes() -> dict[str, str]:
    paths = [Path(__file__).resolve(), *sorted((ROOT / "src/maple_vision").glob("*.py"))]
    return {path.relative_to(ROOT).as_posix(): _sha(path) for path in paths}


def _input_hashes(case: Path) -> dict[str, str]:
    return {name: _sha(case / name) for name in sorted(INPUT_FILES | {"reference-freeze.json"})}


def _segment_summary(rows: list[dict[str, Any]]) -> dict[str, object]:
    outcomes = Counter(row["outcome"] for row in rows)
    visible = sum(row["reference_visibility"] == "visible" for row in rows)
    correct = outcomes["correct_target"]
    return {
        "frames": len(rows),
        "visible_target_frames": visible,
        "uncertain_target_frames": sum(row["reference_visibility"] == "uncertain" for row in rows),
        "correct_target_frames": correct,
        "target_recall": correct / visible if visible else None,
        "outcome_counts": dict(sorted(outcomes.items())),
    }


def _summarize(benchmark: dict[str, Any], sections: dict[str, Any]) -> dict[str, object]:
    rows = benchmark["diagnostics"]
    result = {
        "all_frame_metrics": benchmark["metrics"],
        "all_frame_outcomes": benchmark["outcomes"],
        "post_anchor": _segment_summary(
            [row for row in rows if row["source_sequence"] > sections["calibration_frame"]]
        ),
        "continuity": benchmark["continuity"],
    }
    for name, key in (
        ("before_uncertainty", "visible_before_uncertainty"),
        ("uncertain", "uncertain_range"),
        ("after_uncertainty", "visible_after_uncertainty"),
    ):
        low, high = sections[key]
        result[name] = _segment_summary(
            [row for row in rows if low <= row["source_sequence"] <= high]
        )
    return result


def run(source: Path, output: Path, *, case: Path | None = None) -> dict[str, object]:
    implementation_hashes = _implementation_hashes()
    case = CASE if case is None else case
    freeze = _document(case / "reference-freeze.json")
    if not isinstance(freeze, dict) or set(freeze.get("files", {})) != INPUT_FILES:
        raise ValueError("reference freeze must bind all flow case inputs")
    for name, expected in freeze["files"].items():
        if _sha(case / name) != expected:
            raise ValueError(f"frozen case input differs: {name}")
    inputs = _input_hashes(case)
    protocol = _document(case / "evaluation-protocol.json")
    expected_baselines = protocol["baselines"]
    if not isinstance(expected_baselines, dict) or set(expected_baselines) != BASELINE_FILES:
        raise ValueError("protocol must bind all historical baseline inputs")
    baseline_hashes = {name: _sha(BASELINE / name) for name in sorted(BASELINE_FILES)}
    if baseline_hashes != expected_baselines:
        raise ValueError("historical baseline inputs differ")
    for name in ("actor-labels.json", "source-manifest.json", "actor-selection.json"):
        if inputs[name] != baseline_hashes[name]:
            raise ValueError("flow and baseline reference/selection inputs must remain identical")
    if _sha(source) != protocol["source"]["sha256"]:
        raise ValueError("source video differs from the frozen flow case")
    if output.exists() or output.is_symlink():
        raise FileExistsError("flow case output must not already exist")
    output.mkdir(parents=True)
    recording = output / "recording"
    settings = protocol["import"]
    imported = import_recording(
        source,
        recording,
        source_uri=settings["source_uri"],
        permission=settings["permission"],
        license=settings["license"],
        presentation_time=settings["presentation_time"],
        start_frame=settings["start_frame"],
        max_frames=settings["max_frames"],
    )
    if (
        imported["session_id"] != settings["session_id"]
        or _sha(recording / "manifest.json") != inputs["source-manifest.json"]
    ):
        raise ValueError("decoded session or manifest differs; inspect decoder versions")
    anchor = protocol["anchor"]
    flow_path = output / "actor-flow.json"
    flow = create_recording_actor_flow(
        recording,
        flow_path,
        source_sequence=anchor["source_sequence"],
        actor_bbox=tuple(anchor["actor_bbox"]),
        reviewer=anchor["reviewer"],
        subject=anchor["subject"],
        config=ActorFlowConfig.from_dict(protocol["config"]),
    )
    saved_flow = case / "actor-flow.json"
    if saved_flow.exists() and canonical_json(flow) != canonical_json(_document(saved_flow)):
        raise ValueError("regenerated flow specification differs from recorded calibration")
    selection = _document(case / "actor-selection.json")
    replay = output / "original_seed_flow"
    track_recording(
        recording,
        replay,
        detector=ActorFlowDetector(recording, flow_path),
        actor_selection=selection,
        preview_stride=1,
        preview_max_frames=85,
    )
    score_path = output / "original_seed_flow-benchmark.json"
    benchmark = benchmark_actor_recording(
        recording,
        replay,
        case / "actor-labels.json",
        score_path,
        detector=ActorFlowDetector(recording, flow_path),
        actor_iou_threshold=protocol["evaluation"]["actor_iou_threshold"],
    )
    tracks = [
        strict_json(line)
        for line in read_regular(replay / "tracks.jsonl", MAX_TRACK_BYTES, "flow tracks")
        .decode()
        .splitlines()
    ]
    manifest = _validated_manifest(recording)
    if len(tracks) != manifest["frame_count"]:
        raise ValueError("diagnostic pass track count differs from source")
    # A third fresh pass records internal evidence without changing the generic
    # recording format; its actual outputs must equal the verified trajectory.
    diagnostic_detector = ActorFlowDetector(recording, flow_path)
    diagnostics = []
    for item, row in zip(manifest["frames"], tracks, strict=True):
        detections = diagnostic_detector.detect(_load_frame(recording, item))
        actual = [
            {"class_id": d.class_id, "bbox": list(d.bbox), "confidence": d.confidence}
            for d in detections
        ]
        if actual != row["belief"]["observation"]["detections"]:
            raise ValueError("diagnostic pass differs from verified detection trajectory")
        diagnostics.append(
            {
                "sequence": row["sequence"],
                "source_sequence": row["source_sequence"],
                "frame_rgb_sha256": row["frame_rgb_sha256"],
                "flow": diagnostic_detector.diagnostic_state,
                "detections": actual,
                "actor_selection": row["actor_selection"],
            }
        )
    _write(output / "flow-diagnostics.json", diagnostics)
    first_invalidated = next(
        (
            row["actor_selection"]
            for row in tracks
            if row["actor_selection"]["status"] == "invalidated"
        ),
        None,
    )
    baseline_scores = {
        variant: _summarize(
            _document(BASELINE / f"{variant}-benchmark.json", 2 * 1024 * 1024),
            protocol["evaluation"],
        )
        for variant in VARIANTS
    }
    if (
        _input_hashes(case) != inputs
        or {name: _sha(BASELINE / name) for name in baseline_hashes} != baseline_hashes
    ):
        raise ValueError("frozen case or baseline inputs changed during evaluation")
    if _implementation_hashes() != implementation_hashes:
        raise ValueError("implementation files changed during evaluation")
    summary = {
        "schema_version": 1,
        "kind": "source_conditioned_original_seed_flow_case",
        "scope": protocol["scope"],
        "source_sha256": protocol["source"]["sha256"],
        "session_id": imported["session_id"],
        "input_sha256": inputs,
        "historical_baseline_sha256": baseline_hashes,
        "historical_baselines_reinferred_in_this_run": False,
        "historical_baselines": baseline_scores,
        "flow_result": _summarize(benchmark, protocol["evaluation"]),
        "calibration_frames": [anchor["source_sequence"]],
        "flow_final_diagnostic": diagnostic_detector.diagnostic_state,
        "selection_first_invalidated": first_invalidated,
        "detection_frames": sum(bool(row["belief"]["observation"]["detections"]) for row in tracks),
        "low_confidence_detection_source_frames": [
            row["source_sequence"]
            for row in tracks
            if row["belief"]["observation"]["detections"]
            and row["belief"]["observation"]["detections"][0]["confidence"]
            < selection["config"]["min_confidence"]
        ],
        "diagnostic_pass_matches_recorded_detections": True,
        "implementation_files_sha256": implementation_hashes,
        "implementation_files_unchanged_during_evaluation": True,
        "files_sha256": {
            name: _sha(output / name)
            for name in [
                "actor-flow.json",
                "flow-diagnostics.json",
                "original_seed_flow-benchmark.json",
                "original_seed_flow/report.json",
                "original_seed_flow/tracks.jsonl",
                "original_seed_flow/preview.gif",
            ]
        },
        "identity_during_uncertain_frames_established": False,
        "automatic_reidentification_implemented": False,
        "held_out_session_evaluated": False,
        "action_execution": "none",
        "limitations": protocol["limitations"],
    }
    _write(output / "summary.json", summary)
    print(
        json.dumps(
            {
                "flow_result": summary["flow_result"],
                "flow_final_diagnostic": summary["flow_final_diagnostic"],
                "selection_first_invalidated": first_invalidated,
            }
        )
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case", type=Path, default=CASE)
    args = parser.parse_args()
    run(args.source, args.output, case=args.case)


if __name__ == "__main__":
    main()
