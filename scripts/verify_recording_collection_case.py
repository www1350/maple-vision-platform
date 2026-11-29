"""Execute one registered source-group candidate, without retries or promotion.

The fixed output is claimed before any training. A failed attempt preserves its
training artifacts and a parent failure receipt. The seven post-export stages
use fresh source-bound detectors; their completed detect calls are measured at
that API boundary, not presented as a global native/model-forward counter.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from copy import deepcopy
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from maple_vision.catalog import canonical_json, strict_json
from maple_vision.local_files import publish_new, read_regular
from maple_vision.recording_actor_evaluation import benchmark_actor_recording
from maple_vision.recording_candidate_evaluation import benchmark_recording_candidates
from maple_vision.recording_candidates import CandidatePairingConfig, RecordingRegionDetector
from maple_vision.recording_collection import validate_recording_collection
from maple_vision.recording_dataset import (
    MAX_ANNOTATION_BYTES,
    _new_destination,
    _no_symlinks,
    _source_metadata,
    validate_recording_annotations,
)
from maple_vision.recording_input_contract import validate_collection_project_inputs
from maple_vision.recording_reference_projection import (
    _expected_projection,
    benchmark_recording_assigned_candidates,
    create_recording_reference_projection,
)
from maple_vision.recording_tracking import MAX_PREVIEW_FRAMES, track_recording
from maple_vision.recording_training import train_recording_collection_yolo
from maple_vision.recordings import MAX_FRAME_BYTES, _validated_manifest, import_recording
from maple_vision.training import export_yolo

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "reports/recording-collections/2026-11-29-source-groups-v1"
PROTOCOL = CASE / "candidate-protocol.json"
REGISTERED_OUTPUT = "collection-work/source-group-candidate-run"
FILE_KEYS = {
    "architecture_audit",
    "architecture_script",
    "source_i_manifest",
    "source_i_annotations",
    "source_ii_training_manifest",
    "source_ii_training_annotations",
    "source_ii_evaluation_manifest",
    "candidate_labels",
    "legacy_actor_labels",
    "legacy_actor_selection",
}
PACKAGES = {"ultralytics", "torch", "numpy", "Pillow", "onnx", "onnxruntime", "opencv-python", "av"}
STAGE_CALLS = {
    "train_track": 30,
    "train_benchmark": 30,
    "val_track": 211,
    "val_benchmark": 211,
    "legacy_track": 85,
    "legacy_candidates": 85,
    "legacy_actor": 85,
}
TRAINING = {
    "epochs": 200,
    "image_size": 512,
    "batch": 4,
    "nominal_batch_size": 4,
    "seed": 20261129,
    "threads": 2,
    "input_contract": "project_pil_v1",
    "pretrained": False,
    "optimizer": "AdamW",
    "lr0": 0.001,
    "warmup_epochs": 0,
    "geometric_augmentation": False,
    "color_augmentation": False,
    "checkpoint": "best_validation_fitness_within_fixed_epoch_budget",
    "expected_optimizer_steps": 1600,
}
WINDOWS = {
    "source_i_manifest": (705, 30),
    "source_ii_training_manifest": (1980, 211),
    "source_ii_evaluation_manifest": (2220, 85),
}
ARTIFACTS = {
    "training/training.json",
    "training/training-failure.json",
    "training/input_snapshot/manifest.json",
    "training/project_inputs/manifest.json",
    "training/run/weights/best.pt",
    "training/run/weights/last.pt",
    "model/model.onnx",
    "model/manifest.json",
    "model/export.json",
    "source-i/manifest.json",
    "source-ii-training/manifest.json",
    "source-ii-evaluation/manifest.json",
    "train-projection/projection.json",
    "train-projection/projected-annotations.json",
    "val-projection/projection.json",
    "val-projection/projected-annotations.json",
    "training-receipt.json",
    "evaluation/train-benchmark.json",
    "evaluation/val-benchmark.json",
    "evaluation/legacy-candidates.json",
    "evaluation/legacy-actor.json",
} | {
    f"evaluation/{stage}/{name}"
    for stage in ("train-tracking", "val-tracking", "legacy-tracking")
    for name in ("report.json", "tracks.jsonl", "preview.gif")
}


def _sha(path: Path) -> str:
    _no_symlinks(path)
    if not path.is_file() or path.stat().st_size > 1024 * 1024 * 1024:
        raise ValueError("case input must be a bounded regular file")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _read(path: Path) -> dict[str, Any]:
    _no_symlinks(path)
    value = strict_json(read_regular(path, MAX_ANNOTATION_BYTES, "case JSON").decode())
    if not isinstance(value, dict):
        raise ValueError("case JSON must be an object")
    return value


def _write(path: Path, value: Any) -> None:
    _no_symlinks(path)
    publish_new(path, (canonical_json(value) + "\n").encode(), MAX_ANNOTATION_BYTES, "case receipt")


def _repository_file(relative: str) -> Path:
    if not isinstance(relative, str):
        raise ValueError("registered repository path must be text")
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("registered input must stay inside the repository")
    result = ROOT / path
    _no_symlinks(result)
    return result


def _implementation() -> dict[str, str]:
    paths = [Path(__file__).resolve(), *sorted((ROOT / "src/maple_vision").glob("*.py"))]
    return {path.relative_to(ROOT).as_posix(): _sha(path) for path in paths}


def _fixed_contract(protocol: dict[str, Any]) -> None:
    if (
        type(protocol.get("schema_version")) is not int
        or protocol["schema_version"] != 1
        or protocol.get("kind") != "recording_collection_candidate_protocol"
        or type(protocol.get("candidate_count")) is not int
        or protocol["candidate_count"] != 1
        or protocol.get("parameter_search_planned") is not False
        or protocol.get("post_result_reference_changes_allowed") is not False
        or protocol.get("registered_output") != REGISTERED_OUTPUT
    ):
        raise ValueError("unsupported or non-fixed collection candidate protocol")
    training = protocol.get("training")
    if not isinstance(training, dict) or set(training) != set(TRAINING) | {
        "config",
        "config_sha256",
    }:
        raise ValueError("registered candidate training fields differ")
    if any(
        canonical_json(training[key]) != canonical_json(value) for key, value in TRAINING.items()
    ):
        raise ValueError("registered candidate training budget/configuration differs")
    inference = protocol.get("inference")
    if not isinstance(inference, dict) or inference != {
        "confidence": 0.25,
        "nms_iou": 0.45,
        "match_iou": 0.5,
        "pairing_config": CandidatePairingConfig().to_dict(),
        "legacy_anchor": 2231,
    }:
        raise ValueError("registered inference thresholds or pairing differ")
    if protocol.get("evaluation") != {
        "stage_calls": STAGE_CALLS,
        "total_calls": 737,
        "screening_minimum": 0.90,
    }:
        raise ValueError("registered evaluation budget or screening differs")
    expected_collection = {
        "frames": 36,
        "split_frames": {"train": 30, "val": 6},
        "class_counts": {
            "train": {"player": 60, "actor_caption": 60},
            "val": {"player": 6, "actor_caption": 6},
        },
    }
    collection = protocol.get("collection")
    if not isinstance(collection, dict) or any(
        canonical_json(collection.get(key)) != canonical_json(value)
        for key, value in expected_collection.items()
    ):
        raise ValueError("registered collection denominator differs")
    if set(protocol.get("files", {})) != FILE_KEYS or set(protocol.get("projections", {})) != {
        "train_manifest_sha256",
        "val_manifest_sha256",
    }:
        raise ValueError("registered reference/audit/projection set differs")


def _inputs(protocol_path: Path) -> tuple[dict[str, Any], dict[str, Path], dict[str, Any]]:
    protocol = _read(protocol_path)
    _fixed_contract(protocol)
    files = {}
    hashes = {}
    for key in sorted(FILE_KEYS):
        entry = protocol["files"][key]
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
            raise ValueError("registered reference file needs path and hash")
        files[key] = _repository_file(entry["path"])
        hashes[key] = _sha(files[key])
        if hashes[key] != entry["sha256"]:
            raise ValueError(f"frozen reference differs: {key}")
    implementation = _implementation()
    if implementation != protocol["implementation_files_sha256"]:
        raise ValueError("registered implementation differs")
    versions = protocol["runtime_versions"]
    if (
        not isinstance(versions, dict)
        or set(versions) != PACKAGES
        or any(version(package) != expected for package, expected in versions.items())
    ):
        raise ValueError("registered native dependency versions differ")
    config = _repository_file(protocol["training"]["config"])
    if _sha(config) != protocol["training"]["config_sha256"]:
        raise ValueError("registered model configuration differs")
    audit = _read(files["architecture_audit"])
    if (
        audit["model_config_sha256"] != protocol["training"]["config_sha256"]
        or audit["image_size"] != 512
        or audit["collection_manifest_sha256"] != protocol["collection"]["manifest_sha256"]
        or audit["assignment_sha256"] != protocol["collection"]["assignment_sha256"]
        or audit["canonical_input_manifest_sha256"]
        != protocol["collection"]["canonical_input_manifest_sha256"]
        or audit["implementation_sha256"]["audit_candidate_architecture.py"]
        != hashes["architecture_script"]
        or audit["architecture"]["reg_max"] != 16
        or audit["architecture"]["nc"] != 2
        or audit["overall"]["objects"] != 132
        or audit["overall"]["with_training_unclipped_anchor"] != 132
        or audit["evidence_boundaries"]["real_image_model_forwards"] != 0
        or audit["evidence_boundaries"]["training_attempts"] != 0
    ):
        raise ValueError("registered architecture audit bindings or capacity differ")
    for key, expected in audit["implementation_sha256"].items():
        if key.startswith("maple_vision."):
            relative = "src/" + key.replace(".", "/") + ".py"
            if implementation.get(relative) != expected:
                raise ValueError("audited source implementation differs from this candidate")
    proof = {
        "protocol_sha256": _sha(protocol_path),
        "inputs_sha256": hashes,
        "implementation_files_sha256": implementation,
        "runtime_versions": versions,
        "model_config_sha256": _sha(config),
    }
    return protocol, files, proof


def _preflight(
    protocol_path: Path, collection: Path, project_inputs: Path, source_i: Path, source_ii: Path
) -> tuple[dict[str, Any], dict[str, Path], dict[str, Any]]:
    protocol, files, proof = _inputs(protocol_path)
    actual = validate_recording_collection(collection)
    canonical = validate_collection_project_inputs(collection, project_inputs)
    specified = protocol["collection"]
    if (
        any(
            actual[key] != specified[key]
            for key in (
                "manifest_sha256",
                "assignment_sha256",
                "frames",
                "split_frames",
                "class_counts",
            )
        )
        or canonical["manifest_sha256"] != specified["canonical_input_manifest_sha256"]
    ):
        raise ValueError("registered collection or canonical inputs differ")
    if canonical["image_size"] != 512:
        raise ValueError("registered canonical input size differs")
    for split, purpose in (("train", "development_diagnostic"), ("val", "development_validation")):
        projected, _ = _expected_projection(collection, specified[f"{split}_reference_id"], purpose)
        projected_hash = hashlib.sha256((canonical_json(projected) + "\n").encode()).hexdigest()
        if projected_hash != protocol["projections"][f"{split}_manifest_sha256"]:
            raise ValueError("registered projection identity differs from its source assignment")
    manifests = {
        key: _source_metadata(read_regular(files[key], MAX_ANNOTATION_BYTES, "source manifest"))
        for key in WINDOWS
    }
    for key, (start, count) in WINDOWS.items():
        if (manifests[key].get("source_start_frame"), manifests[key]["frame_count"]) != (
            start,
            count,
        ):
            raise ValueError("registered source window differs")
    for split, key in (("train", "source_i"), ("val", "source_ii_training")):
        reference_id = specified[f"{split}_reference_id"]
        reference = next(
            (row for row in canonical["references"] if row["reference_id"] == reference_id), None
        )
        if (
            reference is None
            or reference["source_manifest_file_sha256"] != proof["inputs_sha256"][f"{key}_manifest"]
            or reference["annotations_sha256"] != proof["inputs_sha256"][f"{key}_annotations"]
        ):
            raise ValueError("registered scoring reference differs from its collection identity")
        selected = [row for row in canonical["samples"] if row["reference_id"] == reference_id]
        if len(selected) != specified["split_frames"][split] or any(
            row["split"] != split for row in selected
        ):
            raise ValueError("scoring reference does not cover the complete assigned split")
    if _sha(source_i / "manifest.json") != proof["inputs_sha256"]["source_i_manifest"]:
        raise ValueError("source I window manifest differs")
    validate_recording_annotations(source_i, files["source_i_annotations"])
    video_sha = _sha(source_ii)
    if set(protocol["source_ii"]["import"]) != {"source_uri", "permission", "license"}:
        raise ValueError("registered source II import fields differ")
    if video_sha != protocol["source_ii"]["sha256"] or any(
        manifests[key]["source_sha256"] != video_sha
        or manifests[key]["source_name"] != source_ii.name
        for key in ("source_ii_training_manifest", "source_ii_evaluation_manifest")
    ):
        raise ValueError("source II video bytes or original filename differ")
    for key in ("source_ii_training_manifest", "source_ii_evaluation_manifest"):
        if any(
            manifests[key][name] != value for name, value in protocol["source_ii"]["import"].items()
        ):
            raise ValueError("source II import provenance differs")
    proof.update(
        collection_manifest_sha256=actual["manifest_sha256"],
        assignment_sha256=actual["assignment_sha256"],
        canonical_input_manifest_sha256=canonical["manifest_sha256"],
        source_i_video_sha256=manifests["source_i_manifest"]["source_sha256"],
        source_i_video_hash_basis="bound original window manifest; raw I MP4 is not reread",
        source_ii_video_sha256=video_sha,
    )
    return protocol, files, proof


def _prepare(
    protocol: dict, files: dict, collection: Path, source_i: Path, source_ii: Path, output: Path
) -> dict[str, Path]:
    manifest = _validated_manifest(source_i)
    copied = output / "source-i"
    copied.mkdir()
    for relative in ["manifest.json", *[frame["file"] for frame in manifest["frames"]]]:
        _no_symlinks(source_i / relative)
        raw = read_regular(source_i / relative, MAX_FRAME_BYTES, "source I copy")
        path = copied / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(raw)
    validate_recording_annotations(copied, files["source_i_annotations"])
    if _sha(copied / "manifest.json") != protocol["files"]["source_i_manifest"]["sha256"]:
        raise ValueError("copied source I manifest differs")
    paths = {"train_recording": copied}
    for split, key, directory in (
        ("val", "source_ii_training_manifest", "source-ii-training"),
        ("legacy", "source_ii_evaluation_manifest", "source-ii-evaluation"),
    ):
        start, count = WINDOWS[key]
        destination = output / directory
        import_recording(
            source_ii,
            destination,
            **protocol["source_ii"]["import"],
            presentation_time=True,
            start_frame=start,
            max_frames=count,
        )
        if _sha(destination / "manifest.json") != protocol["files"][key]["sha256"]:
            raise ValueError("decoded source II window differs from frozen PTS/pixel identity")
        paths[f"{split}_recording"] = destination
    validate_recording_annotations(paths["val_recording"], files["source_ii_training_annotations"])
    validate_recording_annotations(paths["legacy_recording"], files["candidate_labels"])
    for split, purpose in (("train", "development_diagnostic"), ("val", "development_validation")):
        path = output / f"{split}-projection"
        result = create_recording_reference_projection(
            collection, protocol["collection"][f"{split}_reference_id"], path, purpose=purpose
        )
        if result["manifest_sha256"] != protocol["projections"][f"{split}_manifest_sha256"]:
            raise ValueError("generated scoring projection differs from preregistration")
        paths[f"{split}_projection"] = path
    return paths


def _verify_training(trained: dict[str, Any], protocol: dict[str, Any]) -> None:
    progress = trained["training_progress"]
    expected = {
        "complete": True,
        "epochs_completed": 200,
        "optimizer_steps": 1600,
        "microbatches_started": 1600,
        "microbatches_completed": 1600,
        "ema_updates": 1600,
        "adamw_step_min": 1600,
        "adamw_step_max": 1600,
        "train_images": 30,
        "loader_batch_size": 4,
        "accumulate": 1,
    }
    if any(progress.get(key) != value for key, value in expected.items()):
        raise ValueError("actual native optimizer progress differs from the registered budget")
    specified = protocol["collection"]
    pipeline = trained["input_pipeline"]
    if (
        trained.get("status") != "trained"
        or trained.get("dataset_kind") != "recording_detection_collection"
        or trained["dataset_manifest_sha256"] != specified["manifest_sha256"]
        or trained["assignment_sha256"] != specified["assignment_sha256"]
        or trained["derived_inputs"]["manifest_sha256"]
        != specified["canonical_input_manifest_sha256"]
        or pipeline.get("complete") is not True
        or pipeline["derived_manifest_sha256"] != specified["canonical_input_manifest_sha256"]
        or pipeline["stages"]["train"]["images"] != 6000
        or pipeline["stages"]["epoch_validation"]["images"] != 1200
        or pipeline["stages"]["final_validation"]["images"] != 6
        or trained.get("independent_session_evaluation") is not False
    ):
        raise ValueError("native input/source receipt differs from registered collection coverage")


class DetectCounter:
    """Observe one detector instance while retaining its original metadata type."""

    def __init__(self, detector: RecordingRegionDetector, manifest: dict, expected: int):
        self.detector, self.manifest, self.expected = detector, manifest, expected
        self.started = self.completed = self.failed = self.rejected = 0
        self.rows: list[dict[str, Any]] = []
        self._had_override = "detect" in vars(detector)
        self._override = vars(detector).get("detect")
        self._original = detector.detect

    def __enter__(self) -> DetectCounter:
        def observe(frame: Any) -> Any:
            if self.started >= self.expected or frame.sequence != self.started:
                self.rejected += 1
                raise ValueError("registered detector call budget or source sequence differs")
            self.started += 1
            try:
                predictions = self._original(frame)
            except BaseException:
                self.failed += 1
                raise
            self.completed += 1
            self.rows.append(
                {
                    "source_sequence": self.manifest.get("source_start_frame", 0) + frame.sequence,
                    "frame_rgb_sha256": hashlib.sha256(frame.pixels).hexdigest(),
                    "detections": len(predictions),
                }
            )
            return predictions

        object.__setattr__(self.detector, "detect", observe)
        return self

    def __exit__(self, *_: Any) -> None:
        if self._had_override:
            object.__setattr__(self.detector, "detect", self._override)
        else:
            object.__delattr__(self.detector, "detect")

    def receipt(self) -> dict[str, Any]:
        start = self.manifest.get("source_start_frame", 0)
        return {
            "measurement": "RecordingRegionDetector.detect completed calls",
            "expected_calls": self.expected,
            "started_calls": self.started,
            "completed_calls": self.completed,
            "failed_calls": self.failed,
            "rejected_before_call": self.rejected,
            "complete": (
                self.started == self.completed == self.expected
                and self.failed == self.rejected == 0
                and [row["source_sequence"] for row in self.rows]
                == list(range(start, start + self.expected))
            ),
            "source_sha256": self.manifest["source_sha256"],
            "session_id": self.manifest["session_id"],
            "frames": deepcopy(self.rows),
            "global_model_forward_counter": False,
            "training_and_export_zero_probes_included": False,
        }


def _stage(
    name: str,
    recording: Path,
    region: list[int],
    output: Path,
    protocol: dict,
    state: dict,
    action: Any,
) -> Any:
    if name in state["detector_calls"]:
        raise ValueError("registered inference stage cannot be repeated")
    state["phase"] = name
    manifest = _validated_manifest(recording)
    expected = STAGE_CALLS[name]
    if manifest["frame_count"] != expected:
        raise ValueError("registered inference window has a different frame denominator")
    detector = RecordingRegionDetector(
        recording,
        output / "model/model.onnx",
        output / "model/manifest.json",
        region=tuple(region),
        confidence_threshold=protocol["inference"]["confidence"],
        iou_threshold=protocol["inference"]["nms_iou"],
    )
    counter = DetectCounter(detector, manifest, expected)
    try:
        with counter:
            result = action(detector)
    finally:
        state["detector_calls"][name] = counter.receipt()
    if not state["detector_calls"][name]["complete"]:
        raise ValueError("registered inference stage did not consume its exact complete window")
    state["completed_stages"].append(name)
    return result


def _screening(validation: dict[str, Any], minimum: float = 0.9) -> dict[str, Any]:
    checks = {}
    for category in ("player", "actor_caption"):
        metrics = validation["class_metrics_on_complete_frames"][category]["micro"]
        for metric in ("precision", "recall"):
            checks[f"{category}/{metric}"] = metrics[metric]
    for metric in ("precision", "recall"):
        checks[f"complete_pairs/{metric}"] = validation["pair_metrics_on_complete_frames"][metric]
    outcomes = {
        key: {
            "value": value,
            "minimum": minimum,
            "passed": type(value) in (int, float) and math.isfinite(value) and value >= minimum,
        }
        for key, value in checks.items()
    }
    return {
        "scope": "previously exposed development validation screening only",
        "checks": outcomes,
        "passed": all(row["passed"] for row in outcomes.values()),
        "deployment_promoted": False,
        "identity_acceptance_established": False,
        "independent_session_evaluation": False,
    }


def _evaluate(
    protocol: dict, files: dict, collection: Path, paths: dict, output: Path, state: dict
) -> dict[str, Any]:
    evaluation = output / "evaluation"
    evaluation.mkdir()
    candidates = {}
    for split, annotation_key in (
        ("train", "source_i_annotations"),
        ("val", "source_ii_training_annotations"),
    ):
        recording, projection = paths[f"{split}_recording"], paths[f"{split}_projection"]
        region = _read(files[annotation_key])["region"]
        replay = evaluation / f"{split}-tracking"
        _stage(
            f"{split}_track",
            recording,
            region,
            output,
            protocol,
            state,
            lambda detector: track_recording(
                recording,
                replay,
                detector,
                preview_stride=math.ceil(STAGE_CALLS[f"{split}_track"] / MAX_PREVIEW_FRAMES),
                preview_max_frames=min(MAX_PREVIEW_FRAMES, STAGE_CALLS[f"{split}_track"]),
            ),
        )
        candidates[split] = _stage(
            f"{split}_benchmark",
            recording,
            region,
            output,
            protocol,
            state,
            lambda detector: benchmark_recording_assigned_candidates(
                recording,
                replay,
                files[annotation_key],
                collection,
                projection,
                evaluation / f"{split}-benchmark.json",
                detector,
                iou_threshold=protocol["inference"]["match_iou"],
                pairing_config=CandidatePairingConfig.from_dict(
                    protocol["inference"]["pairing_config"]
                ),
            ),
        )
        if candidates[split]["reviewed_frames"] != protocol["collection"]["split_frames"][split]:
            raise ValueError("assigned scoring frame denominator differs")
    recording = paths["legacy_recording"]
    region = _read(files["candidate_labels"])["region"]
    replay = evaluation / "legacy-tracking"
    _stage(
        "legacy_track",
        recording,
        region,
        output,
        protocol,
        state,
        lambda detector: track_recording(
            recording,
            replay,
            detector,
            actor_selection=_read(files["legacy_actor_selection"]),
            preview_stride=1,
            preview_max_frames=85,
        ),
    )
    partial = _stage(
        "legacy_candidates",
        recording,
        region,
        output,
        protocol,
        state,
        lambda detector: benchmark_recording_candidates(
            recording,
            replay,
            files["candidate_labels"],
            evaluation / "legacy-candidates.json",
            detector,
            iou_threshold=protocol["inference"]["match_iou"],
            pairing_config=CandidatePairingConfig.from_dict(
                protocol["inference"]["pairing_config"]
            ),
        ),
    )
    legacy = _stage(
        "legacy_actor",
        recording,
        region,
        output,
        protocol,
        state,
        lambda detector: benchmark_actor_recording(
            recording,
            replay,
            files["legacy_actor_labels"],
            evaluation / "legacy-actor.json",
            detector,
            actor_iou_threshold=protocol["inference"]["match_iou"],
        ),
    )
    rows = [
        row
        for row in legacy["diagnostics"]
        if row["source_sequence"] > protocol["inference"]["legacy_anchor"]
    ]
    visible = [row for row in rows if row["reference_visibility"] == "visible"]
    uncertain = sum(row["reference_visibility"] == "uncertain" for row in rows)
    if len(visible) != 48 or uncertain != 25:
        raise ValueError("unchanged provisional legacy reference denominators differ")
    if (
        set(state["detector_calls"]) != set(STAGE_CALLS)
        or sum(row["completed_calls"] for row in state["detector_calls"].values()) != 737
    ):
        raise ValueError("total registered detect-call budget differs")
    matches = sum(row["outcome"] == "correct_target" for row in visible)
    return {
        "train_diagnostic": candidates["train"],
        "development_validation": candidates["val"],
        "development_screening": _screening(
            candidates["val"], protocol["evaluation"]["screening_minimum"]
        ),
        "legacy_partial_candidates": partial,
        "legacy_actor": {
            "visible_reference_frames": len(visible),
            "correct_reference_matches": matches,
            "fraction": matches / len(visible),
            "uncertain_reference_frames": uncertain,
            "scope": "unchanged_provisional_visual_extent_compatibility_not_new_identity_truth",
        },
        "post_export_real_frame_detect_calls": 737,
        "measurement": "RecordingRegionDetector.detect completed calls; not global model forwards",
        "deployment_promoted": False,
        "real_client_execution": "none",
        "identity_during_uncertainty_established": False,
        "automatic_reidentification_implemented": False,
        "full_scene_accuracy_established": False,
    }


def _artifacts(output: Path) -> dict[str, str]:
    return {name: _sha(output / name) for name in sorted(ARTIFACTS) if (output / name).is_file()}


def check(
    collection: Path,
    project_inputs: Path,
    source_i: Path,
    source_ii: Path,
    output: Path,
    *,
    protocol_path: Path = PROTOCOL,
) -> dict[str, Any]:
    """Validate registration and output absence without claiming or running it."""
    collection, project_inputs, source_i, source_ii, output, protocol_path = map(
        Path, (collection, project_inputs, source_i, source_ii, output, protocol_path)
    )
    destination = _new_destination(
        output, collection, project_inputs, source_i, source_ii, protocol_path
    )
    if destination.resolve() != (ROOT.parent / REGISTERED_OUTPUT).resolve():
        raise ValueError("candidate output differs from the single registered attempt path")
    _, _, proof = _preflight(protocol_path, collection, project_inputs, source_i, source_ii)
    return {
        "schema_version": 1,
        "kind": "recording_collection_candidate_preflight",
        "validated": True,
        "registered_output_absent": True,
        "proof": proof,
        "model_constructors": 0,
        "training_attempts": 0,
        "real_frame_detect_calls": 0,
    }


def run(
    collection: Path,
    project_inputs: Path,
    source_i: Path,
    source_ii: Path,
    output: Path,
    *,
    protocol_path: Path = PROTOCOL,
) -> dict[str, Any]:
    collection, project_inputs, source_i, source_ii, output, protocol_path = map(
        Path, (collection, project_inputs, source_i, source_ii, output, protocol_path)
    )
    destination = _new_destination(
        output, collection, project_inputs, source_i, source_ii, protocol_path
    )
    if destination.resolve() != (ROOT.parent / REGISTERED_OUTPUT).resolve():
        raise ValueError("candidate output differs from the single registered attempt path")
    protocol, files, proof = _preflight(
        protocol_path, collection, project_inputs, source_i, source_ii
    )
    destination.mkdir(parents=True)
    state: dict[str, Any] = {
        "schema_version": 1,
        "kind": "recording_collection_candidate_attempt",
        "started_at": datetime.now(UTC).isoformat(),
        "status": "started",
        "phase": "prepare",
        "completed_stages": [],
        "real_candidate_training_attempts": 0,
        "export_attempts": 0,
        "detector_calls": {},
        "proof": proof,
        "deployment_promoted": False,
        "independent_session_evaluation": False,
    }
    _write(destination / "attempt-start.json", state)

    def recheck() -> None:
        if _preflight(protocol_path, collection, project_inputs, source_i, source_ii)[2] != proof:
            raise ValueError("registered inputs or source implementation changed during attempt")

    try:
        paths = _prepare(protocol, files, collection, source_i, source_ii, destination)
        state["completed_stages"].append("prepare")
        recheck()
        state["phase"] = "training"
        state["real_candidate_training_attempts"] = 1
        settings = protocol["training"]
        trained = train_recording_collection_yolo(
            collection,
            destination / "training",
            _repository_file(settings["config"]),
            **{
                name: settings[name]
                for name in (
                    "epochs",
                    "image_size",
                    "batch",
                    "seed",
                    "threads",
                    "nominal_batch_size",
                )
            },
        )
        _verify_training(trained, protocol)
        state["completed_stages"].append("training")
        recheck()
        state["phase"] = "export"
        state["export_attempts"] = 1
        exported = export_yolo(
            Path(trained["weights"]),
            destination / "model",
            image_size=512,
            scope="authorized_recordings",
        )
        if (
            exported["scope"] != "authorized_recordings"
            or exported["input_shape"] != [1, 3, 512, 512]
            or exported["output_shape"] != [1, 6, 20480]
            or exported["class_names"] != ["player", "actor_caption"]
            or exported["weights_sha256"] != trained["weights_sha256"]
        ):
            raise ValueError("exported model identity or native output contract differs")
        state["completed_stages"].append("export")
        recheck()
        training_receipt = {
            "schema_version": 1,
            "kind": "recording_collection_candidate_training_receipt",
            "proof": proof,
            "training_progress": trained["training_progress"],
            "input_pipeline": trained["input_pipeline"],
            "native_validation_metrics": trained["metrics_validation_split"],
            "native_validation_is_project_screening": False,
            "model_sha256": exported["model_sha256"],
            "files_sha256": _artifacts(destination),
            "real_candidate_training_attempts": 1,
            "quality_acceptance_claimed": False,
        }
        _write(destination / "training-receipt.json", training_receipt)
        results = _evaluate(protocol, files, collection, paths, destination, state)
        state["phase"] = "final_verification"
        recheck()
        if any(
            _sha(destination / name) != digest
            for name, digest in training_receipt["files_sha256"].items()
        ):
            raise ValueError("training/source/model artifacts changed during evaluation")
        state.update(status="completed", completed_at=datetime.now(UTC).isoformat())
        summary = {
            **state,
            "kind": "recording_collection_candidate_result",
            **results,
            "model_sha256": exported["model_sha256"],
            "training_receipt_sha256": _sha(destination / "training-receipt.json"),
            "native_validation_metrics": trained["metrics_validation_split"],
            "native_validation_is_project_screening": False,
            "files_sha256": _artifacts(destination),
            "accuracy_scope": "previously viewed source-group development references only",
        }
        _write(destination / "summary.json", summary)
        return summary
    except BaseException as exc:
        failure = {
            **state,
            "status": "failed",
            "failed_at": datetime.now(UTC).isoformat(),
            "error_type": type(exc).__name__,
            "error": str(exc)[:8192],
            "partial_run_preserved": True,
            "automatic_retry_permitted": False,
            "files_sha256": _artifacts(destination),
        }
        _write(destination / "attempt-failure.json", failure)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("collection", type=Path)
    parser.add_argument("project_inputs", type=Path)
    parser.add_argument("source_i", type=Path)
    parser.add_argument("source_ii", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--protocol", type=Path, default=PROTOCOL)
    parser.add_argument("--check", action="store_true", help="read-only registration preflight")
    args = parser.parse_args()
    operation = check if args.check else run
    result = operation(
        args.collection,
        args.project_inputs,
        args.source_i,
        args.source_ii,
        args.output,
        protocol_path=args.protocol,
    )
    if args.check:
        print(json.dumps(result, sort_keys=True))
        return
    print(
        json.dumps(
            {
                "output": str(args.output),
                "status": result["status"],
                "development_screening": result["development_screening"],
                "post_export_real_frame_detect_calls": result[
                    "post_export_real_frame_detect_calls"
                ],
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
