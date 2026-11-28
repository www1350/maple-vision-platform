"""Run one registered nominal-batch-size comparison on the original recording dataset.

Training and original pixels remain private. Only numerical reports are published.
Every output is create-only; an evaluation never starts a second training attempt.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from importlib.metadata import version
from pathlib import Path
from typing import Any

from maple_vision.catalog import strict_json
from maple_vision.contracts import Detection
from maple_vision.evaluation import _iou
from maple_vision.onnx_detector import OnnxDetector
from maple_vision.recording_actor_evaluation import benchmark_actor_recording
from maple_vision.recording_candidate_evaluation import benchmark_recording_candidates
from maple_vision.recording_candidates import CandidatePairingConfig, RecordingRegionDetector
from maple_vision.recording_dataset import create_recording_dataset, validate_recording_dataset
from maple_vision.recording_tracking import track_recording
from maple_vision.recording_training import train_recording_yolo
from maple_vision.recordings import import_recording
from maple_vision.scene import ImageFrame
from maple_vision.training import export_yolo

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "reports/recording-reviews/2026-11-29-candidate-fit"
REFERENCE_CASE = ROOT / "reports/recording-reviews/2026-11-29-dead-forest-ii-candidates"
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
    freeze = _read(REFERENCE_CASE / "reference-freeze.json")
    if set(freeze["files"]) != INPUTS:
        raise ValueError("historical reference freeze has a different input set")
    hashes = {name: _sha(REFERENCE_CASE / name) for name in sorted(INPUTS)}
    if hashes != freeze["files"]:
        raise ValueError("historical frozen reference bytes differ")
    historical = _read(REFERENCE_CASE / "evaluation-protocol.json")
    protocol = _read(CASE / "update-budget-protocol.json")
    expected_training = {**historical["training"], "nominal_batch_size": 4}
    if protocol["training"] != expected_training:
        raise ValueError("this comparison changes only the registered nominal batch size")
    for name in (
        "source_sha256",
        "import",
        "windows",
        "region",
        "candidate_confidence",
        "candidate_nms_iou",
        "candidate_iou",
        "pairing_config",
        "reviewed_training_frames",
        "reviewed_validation_frames",
    ):
        if protocol[name] != historical[name]:
            raise ValueError("comparison changed a frozen historical condition")
    if protocol["historical_protocol_sha256"] != hashes["evaluation-protocol.json"]:
        raise ValueError("comparison historical protocol differs")
    if protocol["expected_optimizer_steps"] != 400:
        raise ValueError("comparison requires the registered 400-update budget")
    packages = {
        "ultralytics",
        "torch",
        "numpy",
        "Pillow",
        "onnx",
        "onnxruntime",
        "opencv-python",
        "av",
    }
    if set(protocol["runtime_versions"]) != packages or any(
        version(package) != expected for package, expected in protocol["runtime_versions"].items()
    ):
        raise ValueError("comparison native runtime differs from registration")
    if _sha(REFERENCE_CASE / "dataset-manifest.json") != protocol["dataset_manifest_sha256"]:
        raise ValueError("comparison historical dataset manifest differs")
    if protocol["implementation_files_sha256"] != _implementation():
        raise ValueError("comparison implementation differs from registration")
    config = ROOT / protocol["training"]["config"]
    if _sha(config) != protocol["training"]["config_sha256"]:
        raise ValueError("comparison model topology differs from protocol")
    hashes["reference-freeze.json"] = _sha(REFERENCE_CASE / "reference-freeze.json")
    hashes["update-budget-protocol.json"] = _sha(CASE / "update-budget-protocol.json")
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
    if output.resolve() != (ROOT.parent / protocol["registered_output"]).resolve():
        raise ValueError("this single attempt must use its registered create-only output")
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
        output / "training-recording",
        REFERENCE_CASE / "training-annotations.json",
        output / "dataset",
    )
    dataset_manifest = _read(output / "dataset/manifest.json")
    if _sha(output / "dataset/manifest.json") != protocol["dataset_manifest_sha256"]:
        raise ValueError("comparison dataset bytes differ before any training")
    for split, key in (
        ("train", "reviewed_training_frames"),
        ("val", "reviewed_validation_frames"),
    ):
        actual = sorted(
            sample["source_sequence"]
            for sample in dataset_manifest["samples"]
            if sample["split"] == split
        )
        if actual != sorted(protocol[key]):
            raise ValueError("comparison training/validation images differ before any training")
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
        nominal_batch_size=settings["nominal_batch_size"],
    )
    progress = trained["training_progress"]
    if (
        progress["optimizer_steps"] != protocol["expected_optimizer_steps"]
        or progress["accumulate"] != 1
        or not progress["complete"]
    ):
        raise ValueError("registered actual training update budget was not completed")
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
        "kind": "recording_update_budget_training_receipt",
        "source_sha256": protocol["source_sha256"],
        "inputs_sha256": inputs,
        "implementation_files_sha256": implementation,
        "files_sha256": {name: _sha(output / name) for name in sorted(TRAINING_FILES)},
        "dataset": dataset,
        "selected_checkpoint": "best_validation_fitness_within_fixed_budget",
        "model_sha256": exported["model_sha256"],
        "real_candidate_training_attempts": 1,
        "training_progress": progress,
        "registered_change": "nominal_batch_size_64_to_4",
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


def _fit_diagnostics(run: Path, protocol: dict[str, Any]) -> dict[str, Any]:
    """Six registered forwards; seen-image diagnostics, not model acceptance."""
    before = validate_recording_dataset(run / "dataset")
    manifest = _read(run / "dataset/manifest.json")
    annotations = _read(REFERENCE_CASE / "training-annotations.json")
    frames = {row["source_sequence"]: row for row in annotations["frames"]}
    expected = sorted(protocol["reviewed_training_frames"] + protocol["reviewed_validation_frames"])
    if sorted(sample["source_sequence"] for sample in manifest["samples"]) != expected:
        raise ValueError("fit diagnostic image set differs from registration")
    detector = OnnxDetector(
        run / "model/model.onnx",
        run / "model/manifest.json",
        confidence_threshold=protocol["candidate_confidence"],
        iou_threshold=protocol["candidate_nms_iou"],
    )
    rows = []
    left, top, _, _ = protocol["region"]
    for sample in manifest["samples"]:
        predictions = detector.detect(ImageFrame.from_file(run / "dataset" / sample["image"]))
        reference = [
            Detection(
                obj["class_id"],
                (
                    obj["bbox"][0] - left,
                    obj["bbox"][1] - top,
                    obj["bbox"][2] - left,
                    obj["bbox"][3] - top,
                ),
                1.0,
            )
            for obj in frames[sample["source_sequence"]]["objects"]
        ]
        matches = sorted(
            (
                (_iou(prediction, truth), i, j)
                for i, prediction in enumerate(predictions)
                for j, truth in enumerate(reference)
                if prediction.class_id == truth.class_id
                and _iou(prediction, truth) >= protocol["candidate_iou"]
            ),
            reverse=True,
        )
        used_predictions, used_references = set(), set()
        for _, i, j in matches:
            if i not in used_predictions and j not in used_references:
                used_predictions.add(i)
                used_references.add(j)
        rows.append(
            {
                "source_sequence": sample["source_sequence"],
                "split": sample["split"],
                "image_sha256": _sha(run / "dataset" / sample["image"]),
                "detections": [
                    {"class_id": p.class_id, "bbox": list(p.bbox), "confidence": p.confidence}
                    for p in predictions
                ],
                "true_positive": len(used_references),
                "false_positive": len(predictions) - len(used_predictions),
                "false_negative": len(reference) - len(used_references),
            }
        )
    if validate_recording_dataset(run / "dataset") != before:
        raise ValueError("fit diagnostic dataset changed during inference")
    return {
        "kind": "previously_used_train_val_images_fixed_preprocessing_diagnostic",
        "forward_calls": len(rows),
        "model_sha256": detector.loaded_model_sha256,
        "preprocessing": "unchanged_project_pil_letterbox",
        "counts_by_split": {
            split: {
                key: sum(row[key] for row in rows if row["split"] == split)
                for key in ("true_positive", "false_positive", "false_negative")
            }
            for split in ("train", "val")
        },
        "rows": rows,
        "independent_quality_acceptance": False,
    }


def evaluate(run: Path, output: Path) -> dict[str, Any]:
    protocol, inputs = _inputs()
    implementation = _implementation()
    receipt = _read(run / "training-receipt.json")
    if (
        receipt["kind"] != "recording_update_budget_training_receipt"
        or receipt["inputs_sha256"] != inputs
        or set(receipt["files_sha256"]) != TRAINING_FILES
        or receipt["implementation_files_sha256"] != implementation
        or any(_sha(run / name) != sha for name, sha in receipt["files_sha256"].items())
    ):
        raise ValueError("training receipt, files, or implementation differ")
    _new_output(output)
    fit = _fit_diagnostics(run, protocol)
    _write(output / "fit-diagnostics.json", fit)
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
        actor_selection=_read(REFERENCE_CASE / "legacy-actor-selection.json"),
        preview_stride=1,
        preview_max_frames=85,
    )
    candidates = benchmark_recording_candidates(
        recording,
        replay,
        REFERENCE_CASE / "candidate-labels.json",
        output / "candidate-benchmark.json",
        detector=detector(),
        iou_threshold=protocol["candidate_iou"],
        pairing_config=CandidatePairingConfig.from_dict(protocol["pairing_config"]),
    )
    legacy = benchmark_actor_recording(
        recording,
        replay,
        REFERENCE_CASE / "legacy-actor-labels.json",
        output / "legacy-actor-benchmark.json",
        detector=detector(),
        actor_iou_threshold=0.5,
    )
    rows = [strict_json(line) for line in (replay / "tracks.jsonl").read_text().splitlines()]
    overlap = _legacy_overlap(rows, _read(REFERENCE_CASE / "legacy-actor-labels.json"))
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
        "kind": "recording_update_budget_development_case",
        "evaluation_scope": "previously_observed_development_window_not_holdout",
        "training_progress": receipt["training_progress"],
        "fit_diagnostics": fit,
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
                "fit-diagnostics.json",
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
