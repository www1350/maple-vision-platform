"""Run the frozen recording candidate trial in separate training/evaluation phases.

Training and original pixels remain private. Only numerical reports are published.
Every output is create-only; an evaluation never starts a second training attempt.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from maple_vision.catalog import strict_json
from maple_vision.contracts import Detection
from maple_vision.evaluation import _iou
from maple_vision.recording_actor_evaluation import benchmark_actor_recording
from maple_vision.recording_candidate_evaluation import benchmark_recording_candidates
from maple_vision.recording_candidates import CandidatePairingConfig, RecordingRegionDetector
from maple_vision.recording_dataset import create_recording_dataset
from maple_vision.recording_tracking import track_recording
from maple_vision.recording_training import train_recording_yolo
from maple_vision.recordings import import_recording
from maple_vision.training import export_yolo

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "reports/recording-reviews/2026-11-29-dead-forest-ii-candidates"
INPUTS = {
    "evaluation-protocol.json",
    "preparation-record.json",
    "training-annotations.json",
    "candidate-labels.json",
    "training-source-manifest.json",
    "evaluation-source-manifest.json",
    "legacy-actor-labels.json",
    "legacy-actor-selection.json",
}
TRAINING_FILES = {
    "dataset/manifest.json",
    "training/training.json",
    "training/run/weights/best.pt",
    "training/run/weights/last.pt",
    "model/model.onnx",
    "model/manifest.json",
    "model/export.json",
    "training-recording/manifest.json",
    "evaluation-recording/manifest.json",
}


def _sha(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("case files must be regular files")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _read(path: Path) -> Any:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("case JSON must be a bounded regular file")
    return strict_json(path.read_text())


def _write(path: Path, value: object) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def _inputs() -> tuple[dict[str, Any], dict[str, str]]:
    freeze = _read(CASE / "reference-freeze.json")
    if set(freeze["files"]) != INPUTS:
        raise ValueError("candidate reference freeze has a different input set")
    hashes = {name: _sha(CASE / name) for name in sorted(INPUTS)}
    if hashes != freeze["files"]:
        raise ValueError("candidate frozen reference bytes differ")
    protocol = _read(CASE / "evaluation-protocol.json")
    config = ROOT / protocol["training"]["config"]
    if _sha(config) != protocol["training"]["config_sha256"]:
        raise ValueError("candidate model topology differs from protocol")
    hashes["reference-freeze.json"] = _sha(CASE / "reference-freeze.json")
    return protocol, hashes


def _implementation() -> dict[str, str]:
    paths = [Path(__file__).resolve(), *sorted((ROOT / "src/maple_vision").glob("*.py"))]
    return {path.relative_to(ROOT).as_posix(): _sha(path) for path in paths}


def _new_output(path: Path) -> None:
    if path.exists() or path.is_symlink():
        raise FileExistsError("candidate case output must not already exist")
    path.mkdir(parents=True)


def train(source: Path, output: Path) -> dict[str, Any]:
    protocol, inputs = _inputs()
    implementation = _implementation()
    if _sha(source) != protocol["source_sha256"]:
        raise ValueError("candidate source video differs")
    _new_output(output)
    for name in ("training", "evaluation"):
        imported = import_recording(
            source,
            output / f"{name}-recording",
            source_uri=protocol["import"]["source_uri"],
            permission=protocol["import"]["permission"],
            license=protocol["import"]["license"],
            presentation_time=True,
            start_frame=protocol["windows"][name]["start_frame"],
            max_frames=protocol["windows"][name]["max_frames"],
        )
        if (
            imported["session_id"] != protocol["windows"][name]["session_id"]
            or _sha(output / f"{name}-recording/manifest.json")
            != inputs[f"{name}-source-manifest.json"]
        ):
            raise ValueError("candidate decoded source window differs")
    dataset = create_recording_dataset(
        output / "training-recording", CASE / "training-annotations.json", output / "dataset"
    )
    settings = protocol["training"]
    trained = train_recording_yolo(
        output / "dataset",
        output / "training",
        ROOT / settings["config"],
        epochs=settings["epochs"],
        image_size=settings["image_size"],
        batch=settings["batch"],
        seed=settings["seed"],
        threads=settings["threads"],
    )
    exported = export_yolo(
        Path(trained["weights"]),
        output / "model",
        image_size=settings["image_size"],
        scope="authorized_recordings",
    )
    if _inputs()[1] != inputs or _implementation() != implementation:
        raise ValueError("candidate inputs or implementation changed during training/export")
    receipt = {
        "schema_version": 1,
        "kind": "recording_candidate_training_receipt",
        "source_sha256": protocol["source_sha256"],
        "inputs_sha256": inputs,
        "implementation_files_sha256": implementation,
        "files_sha256": {name: _sha(output / name) for name in sorted(TRAINING_FILES)},
        "dataset": dataset,
        "selected_checkpoint": "best_validation_fitness_within_fixed_budget",
        "model_sha256": exported["model_sha256"],
        "real_candidate_training_attempts": 1,
        "quality_acceptance_claimed": False,
        "original_pixels_private": True,
    }
    _write(output / "training-receipt.json", receipt)
    return receipt


def _legacy_overlap(rows: list[dict[str, Any]], labels: dict[str, Any]) -> dict[str, Any]:
    diagnostics = []
    for row, entry in zip(rows, labels["frames"], strict=True):
        if row["source_sequence"] != entry["source_sequence"]:
            raise ValueError("legacy reference and candidate source order differ")
        reference = entry["review"]
        visible = reference is not None and reference["visibility"] == "visible"
        overlap = None
        if visible:
            target = Detection("player", tuple(reference["actor_bbox"]), 1.0)
            overlap = max(
                (
                    _iou(target, Detection("player", tuple(p["bbox"]), p["confidence"]))
                    for p in row["belief"]["observation"]["detections"]
                    if p["class_id"] == "player"
                ),
                default=0.0,
            )
        diagnostics.append(
            {
                "source_sequence": row["source_sequence"],
                "visible_reference": visible,
                "max_box_iou": overlap,
                "box_overlap_hit": overlap is not None and overlap >= 0.5,
            }
        )
    selected = [row for row in diagnostics if row["source_sequence"] > 2231]
    denominator = sum(row["visible_reference"] for row in selected)
    hits = sum(row["box_overlap_hit"] for row in selected)
    return {
        "scope": "legacy_provisional_visual_extent_overlap_not_identity_or_segmentation",
        "post_anchor_reference_frames": denominator,
        "post_anchor_overlap_hits": hits,
        "post_anchor_overlap_fraction": hits / denominator if denominator else None,
        "identity_verified": False,
        "diagnostics": diagnostics,
    }


def evaluate(run: Path, output: Path) -> dict[str, Any]:
    protocol, inputs = _inputs()
    implementation = _implementation()
    receipt = _read(run / "training-receipt.json")
    if (
        receipt["kind"] != "recording_candidate_training_receipt"
        or receipt["inputs_sha256"] != inputs
        or set(receipt["files_sha256"]) != TRAINING_FILES
        or receipt["implementation_files_sha256"] != implementation
        or any(_sha(run / name) != sha for name, sha in receipt["files_sha256"].items())
    ):
        raise ValueError("training receipt, files, or implementation differ")
    _new_output(output)
    recording = run / "evaluation-recording"

    def detector() -> RecordingRegionDetector:
        return RecordingRegionDetector(
            recording,
            run / "model/model.onnx",
            run / "model/manifest.json",
            region=tuple(protocol["region"]),
            confidence_threshold=protocol["candidate_confidence"],
            iou_threshold=protocol["candidate_nms_iou"],
        )

    replay = output / "tracking"
    track_recording(
        recording,
        replay,
        detector=detector(),
        actor_selection=_read(CASE / "legacy-actor-selection.json"),
        preview_stride=1,
        preview_max_frames=85,
    )
    candidates = benchmark_recording_candidates(
        recording,
        replay,
        CASE / "candidate-labels.json",
        output / "candidate-benchmark.json",
        detector=detector(),
        iou_threshold=protocol["candidate_iou"],
        pairing_config=CandidatePairingConfig.from_dict(protocol["pairing_config"]),
    )
    legacy = benchmark_actor_recording(
        recording,
        replay,
        CASE / "legacy-actor-labels.json",
        output / "legacy-actor-benchmark.json",
        detector=detector(),
        actor_iou_threshold=0.5,
    )
    rows = [strict_json(line) for line in (replay / "tracks.jsonl").read_text().splitlines()]
    overlap = _legacy_overlap(rows, _read(CASE / "legacy-actor-labels.json"))
    post_anchor = [row for row in legacy["diagnostics"] if row["source_sequence"] > 2231]
    visible = [row for row in post_anchor if row["reference_visibility"] == "visible"]
    correct = sum(row["outcome"] == "correct_target" for row in visible)
    if (
        _inputs()[1] != inputs
        or _implementation() != implementation
        or any(_sha(run / name) != sha for name, sha in receipt["files_sha256"].items())
    ):
        raise ValueError("candidate sources changed during evaluation")
    summary = {
        "schema_version": 1,
        "kind": "recording_candidate_development_case",
        "source_sha256": protocol["source_sha256"],
        "region": protocol["region"],
        "model_sha256": receipt["model_sha256"],
        "inputs_sha256": inputs,
        "implementation_files_sha256": implementation,
        "training_receipt_sha256": _sha(run / "training-receipt.json"),
        "known_reference_coverage": candidates["known_reference_coverage"],
        "class_coverage": candidates["class_coverage"],
        "class_metrics_on_complete_frames": candidates["class_metrics_on_complete_frames"],
        "pair_metrics_on_complete_frames": candidates["pair_metrics_on_complete_frames"],
        "legacy_visual_extent_overlap": overlap,
        "legacy_selected_actor_post_anchor": {
            "visible_reference_frames": len(visible),
            "correct_reference_matches": correct,
            "fraction": correct / len(visible) if visible else None,
            "uncertain_reference_frames": sum(
                row["reference_visibility"] == "uncertain" for row in post_anchor
            ),
            "scope": "unchanged_provisional_reference_compatibility_not_new_body_ground_truth",
        },
        "first_selection_invalidated": next(
            (
                row["actor_selection"]
                for row in rows
                if row["actor_selection"]["status"] == "invalidated"
            ),
            None,
        ),
        "detection_frames": sum(bool(row["belief"]["observation"]["detections"]) for row in rows),
        "frames_with_multiple_player_candidates": sum(
            sum(p["class_id"] == "player" for p in row["belief"]["observation"]["detections"]) >= 2
            for row in rows
        ),
        "spatial_hypotheses": sum(
            relation["status"] == "spatial_hypothesis"
            for row in candidates["diagnostics"]
            for relation in row["spatial_pairing"]["relations"]
        ),
        "candidate_classes": ["player", "actor_caption"],
        "files_sha256": {
            name: _sha(output / name)
            for name in (
                "candidate-benchmark.json",
                "legacy-actor-benchmark.json",
                "tracking/report.json",
                "tracking/tracks.jsonl",
                "tracking/preview.gif",
            )
        },
        "full_scene_accuracy_established": False,
        "identity_during_uncertainty_established": False,
        "independent_session_evaluated": False,
        "automatic_reidentification_implemented": False,
        "deployment_promoted": False,
        "action_execution": "none",
    }
    _write(output / "summary.json", summary)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="phase", required=True)
    training = commands.add_parser("train")
    training.add_argument("--source", type=Path, required=True)
    training.add_argument("--output", type=Path, required=True)
    scoring = commands.add_parser("evaluate")
    scoring.add_argument("--run", type=Path, required=True)
    scoring.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = (
        train(args.source, args.output)
        if args.phase == "train"
        else evaluate(args.run, args.output)
    )
    print(
        json.dumps(
            {
                key: result[key]
                for key in (
                    "kind",
                    "model_sha256",
                    "known_reference_coverage",
                    "legacy_selected_actor_post_anchor",
                )
                if key in result
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
