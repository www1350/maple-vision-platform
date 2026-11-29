"""Run one preregistered fixed-source-canvas candidate on unchanged spread references.

This is a new input-scale experiment. The two earlier failed attempts and their
runners remain unchanged. Every selected reference is projected and scored in its own
coordinate system. A started destination is never reused, and no threshold
search, test-set scoring, model promotion, or external input is performed.
"""

from __future__ import annotations

import argparse
import hashlib
import math
import platform
from datetime import UTC, datetime
from importlib.metadata import distribution, version
from pathlib import Path
from typing import Any

# Reuse the already reviewed read/write and measured-call helpers unchanged.
# Their source bytes are explicitly included in the new protocol's code binding.
from verify_recording_collection_case import DetectCounter, _read, _screening, _sha, _write

from maple_vision.catalog import canonical_json
from maple_vision.local_files import read_regular
from maple_vision.recording_actor_evaluation import _labels, benchmark_actor_recording
from maple_vision.recording_candidate_evaluation import benchmark_recording_candidates
from maple_vision.recording_candidates import CandidatePairingConfig
from maple_vision.recording_canvas_detector import RecordingCanvasDetector
from maple_vision.recording_canvas_inputs import validate_collection_canvas_inputs
from maple_vision.recording_canvas_model import (
    _training_report,
    export_canvas_yolo,
    load_canvas_model,
)
from maple_vision.recording_collection import validate_recording_collection
from maple_vision.recording_dataset import _new_destination, validate_recording_annotations
from maple_vision.recording_reference_projection import (
    _expected_projection,
    _scoring_source,
    benchmark_recording_assigned_candidates,
    create_recording_reference_projection,
)
from maple_vision.recording_source_canvas import canvas_input_spec
from maple_vision.recording_tracking import (
    MAX_PREVIEW_FRAMES,
    _actor_selection_spec,
    track_recording,
)
from maple_vision.recording_training import train_recording_collection_yolo
from maple_vision.recordings import MAX_FRAME_BYTES, _validated_manifest

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "reports/recording-collections/2026-11-29-fixed-source-canvas-v3"
PROTOCOL = CASE / "candidate-protocol.json"
OUTPUT = "collection-work/canvas-candidate-v3-run"
SOURCE_SPLITS = {
    "274efc91aa9bb0d63d0c3546bc2ef1810189ccabe9bb217a7f22ef6e9c901d8f": "train",
    "dd4ccde5c8c05bcfda4823c8b4b818b52b35e56e000694ecdefde90dccc33040": "val",
}
SETTINGS = {
    "epochs": 200,
    "image_size": 512,
    "batch": 4,
    "nominal_batch_size": 4,
    "seed": 20261129,
    "threads": 2,
    "input_contract": "project_canvas320_v1",
    "pretrained": False,
    "optimizer": "AdamW",
    "lr0": 0.001,
    "warmup_epochs": 0,
    "geometric_augmentation": False,
    "color_augmentation": False,
    "checkpoint": "best_validation_fitness_within_fixed_epoch_budget",
}
PACKAGES = {"ultralytics", "torch", "numpy", "Pillow", "onnx", "onnxruntime", "opencv-python", "av"}
NATIVE_MODULES = (
    "ultralytics.nn.tasks",
    "ultralytics.nn.modules.head",
    "ultralytics.nn.modules.block",
    "ultralytics.utils.tal",
    "ultralytics.utils.loss",
    "ultralytics.utils.ops",
    "ultralytics.utils.instance",
    "ultralytics.data.augment",
    "ultralytics.data.dataset",
)
BASELINE = {
    "implementation_commit": "61f629e9ed49ef734cdf3e13878353dbdd23d3ae",
    "protocol": {
        "path": (
            "reports/recording-collections/2026-11-29-spread-references-v2/candidate-protocol.json"
        ),
        "sha256": "fcf5ffa9388442972861a40ca459ecceb62db744a04d012f5fac494762469056",
    },
    "summary": {
        "path": "reports/recording-reviews/2026-11-29-spread-candidate/summary.json",
        "sha256": "e0b7b375de534a8e12c7fbb162fcae396d1ec76db23c4140fbc1317099bdf427",
    },
    "collection_manifest_sha256": (
        "6979015820a29041dcdd14d30485429967adb3753721ba0b27e44c90eceb17d0"
    ),
    "assignment_sha256": "be29ffd9ab08ce111f002fcbe981085f946d4d4ec24df147aab1099ad7d2ed11",
    "changed_factor": "fixed_source_pixel_canvas_and_explicit_input_evidence",
    "same_references_source_groups_architecture_training_budget_and_thresholds": True,
    "previously_exposed_development_comparison": True,
    "independent_holdout": False,
}


class CanvasDetectCounter(DetectCounter):
    """Use the unchanged per-instance counter with the actual adapter's name."""

    def receipt(self) -> dict[str, Any]:
        return {
            **super().receipt(),
            "measurement": "RecordingCanvasDetector.detect completed calls",
        }


def native_source_hashes() -> dict[str, str]:
    """Read the fixed audit sources via distribution metadata, without imports."""
    package = distribution("ultralytics")
    result = {}
    for name in NATIVE_MODULES:
        path = Path(package.locate_file(name.replace(".", "/") + ".py"))
        result[name] = hashlib.sha256(
            read_regular(path, 1024 * 1024, "registered native architecture source")
        ).hexdigest()
    return result


def implementation() -> dict[str, str]:
    paths = [
        Path(__file__).resolve(),
        ROOT / "scripts/verify_recording_collection_case.py",
        *sorted((ROOT / "src/maple_vision").glob("*.py")),
    ]
    return {path.relative_to(ROOT).as_posix(): _sha(path) for path in paths}


def repo_file(entry: dict[str, str]) -> Path:
    if set(entry) != {"path", "sha256"}:
        raise ValueError("registered file requires only path and SHA-256")
    relative = Path(entry["path"])
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("registered file must stay inside this repository")
    result = ROOT / relative
    if _sha(result) != entry["sha256"]:
        raise ValueError(f"registered file changed: {relative}")
    return result


def _fixed_protocol(protocol: dict[str, Any]) -> None:
    if (
        type(protocol.get("schema_version")) is not int
        or protocol.get("schema_version") != 1
        or protocol.get("kind") != "recording_canvas_candidate_protocol"
        or type(protocol.get("candidate_count")) is not int
        or protocol.get("candidate_count") != 1
        or protocol.get("parameter_search_planned") is not False
        or protocol.get("post_result_reference_changes_allowed") is not False
        or protocol.get("independent_session_evaluation") is not False
        or protocol.get("registered_output") != OUTPUT
    ):
        raise ValueError("unsupported canvas-candidate registration")
    if canonical_json(protocol.get("comparison_baseline")) != canonical_json(
        BASELINE
    ) or canonical_json(protocol.get("input_spec")) != canonical_json(canvas_input_spec()):
        raise ValueError("registered input contract or closed baseline comparison differs")
    for key in ("protocol", "summary"):
        repo_file(BASELINE[key])
    settings = protocol["training"]
    if set(settings) != set(SETTINGS) | {"config", "expected_optimizer_steps"} or any(
        canonical_json(settings[key]) != canonical_json(value) for key, value in SETTINGS.items()
    ):
        raise ValueError("registered training settings differ from the single fixed budget")
    inference = {
        "confidence": 0.25,
        "nms_iou": 0.45,
        "match_iou": 0.5,
        "pairing_config": CandidatePairingConfig().to_dict(),
    }
    if canonical_json(protocol["inference"]) != canonical_json(inference):
        raise ValueError("registered candidate thresholds or pairing differ")
    if protocol["evaluation"]["screening_minimum"] != 0.9:
        raise ValueError("registered screening threshold differs")
    if (
        protocol["evaluation"]["per_reference_required_metrics"]
        != ["player/precision", "player/recall", "actor_caption/precision", "actor_caption/recall"]
        or protocol["evaluation"]["pair_screening_scope"] != "complete_association_frames_only"
    ):
        raise ValueError("registered detection and association screening scopes differ")
    if protocol["runtime_versions"] != {name: version(name) for name in sorted(PACKAGES)}:
        raise ValueError("native runtime differs from registration")
    if implementation() != protocol["implementation_files_sha256"]:
        raise ValueError("registered source implementation differs")


def preflight(
    collection: Path, project_inputs: Path, bindings: Path, protocol_path: Path = PROTOCOL
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    protocol = _read(protocol_path)
    _fixed_protocol(protocol)
    settings = protocol["training"]
    repo_file(settings["config"])
    for entry in protocol["review_files"]:
        repo_file(entry)
    architecture = _read(repo_file(protocol["architecture_audit"]))
    repo_file(protocol["architecture_script"])
    audited_sources = {
        "audit_recording_canvas_architecture.py": protocol["architecture_script"]["sha256"],
        **{
            "maple_vision." + name: _sha(ROOT / "src/maple_vision" / (name + ".py"))
            for name in (
                "recording_collection",
                "recording_canvas_inputs",
                "recording_source_canvas",
                "recording_canvas_runtime",
                "onnx_detector",
                "training",
            )
        },
    }
    if architecture["implementation_sha256"] != audited_sources or architecture["dependencies"] != {
        "python": platform.python_version(),
        **{name: protocol["runtime_versions"][name] for name in ("numpy", "torch", "ultralytics")},
    }:
        raise ValueError("architecture audit source or native dependency binding differs")
    if canonical_json(architecture.get("primary_native_source_sha256")) != canonical_json(
        native_source_hashes()
    ):
        raise ValueError("architecture audit native source bytes changed")
    actual = validate_recording_collection(collection)
    canonical = validate_collection_canvas_inputs(collection, project_inputs)
    expected = protocol["collection"]
    if any(
        actual[key] != BASELINE[baseline_key]
        for key, baseline_key in (
            ("manifest_sha256", "collection_manifest_sha256"),
            ("assignment_sha256", "assignment_sha256"),
        )
    ):
        raise ValueError("canvas comparison must keep the closed baseline's collection unchanged")
    for key in ("manifest_sha256", "assignment_sha256", "frames", "split_frames", "class_counts"):
        if canonical_json(actual[key]) != canonical_json(expected[key]):
            raise ValueError(f"registered collection differs: {key}")
    if (
        canonical["manifest_sha256"] != expected["canonical_input_manifest_sha256"]
        or canonical["image_size"] != 512
        or type(settings["expected_optimizer_steps"]) is not int
        or settings["expected_optimizer_steps"]
        != math.ceil(actual["split_frames"]["train"] / 4) * 200
    ):
        raise ValueError("canonical inputs or optimizer budget differ")
    object_count = sum(sum(group.values()) for group in actual["class_counts"].values())
    if (
        architecture.get("kind") != "recording_canvas_candidate_architecture_audit"
        or architecture.get("input_contract") != "project_canvas320_v1"
        or canonical_json(architecture.get("input_spec")) != canonical_json(canvas_input_spec())
        or architecture["collection_manifest_sha256"] != actual["manifest_sha256"]
        or architecture["assignment_sha256"] != actual["assignment_sha256"]
        or architecture["canonical_input_manifest_sha256"] != canonical["manifest_sha256"]
        or architecture["model_config_sha256"] != settings["config"]["sha256"]
        or architecture["image_size"] != 512
        or architecture["architecture"]["reg_max"] != 16
        or architecture["architecture"]["nc"] != 2
        or architecture["architecture"]["output_shape"] != [1, 6, 20480]
        or architecture["architecture"]["anchor_count"] != 20480
        or architecture["architecture"]["strides"] != [4.0, 8.0]
        or architecture["overall"]["objects"] != object_count
        or architecture["overall"]["with_training_unclipped_anchor"] != object_count
        or architecture["evidence_boundaries"]["real_image_model_forwards"] != 0
        or architecture["evidence_boundaries"]["training_attempts"] != 0
    ):
        raise ValueError("architecture audit does not cover the complete registered target set")
    if _sha(bindings) != protocol["bindings_sha256"]:
        raise ValueError("local source binding inventory changed")
    local = _read(bindings)
    if (
        set(local) != {"schema_version", "kind", "references", "legacy_recording"}
        or local["kind"] != "spread_candidate_bindings"
        or type(local["schema_version"]) is not int
        or local["schema_version"] != 1
    ):
        raise ValueError("invalid local source binding schema")
    inventory = local["references"]
    if not isinstance(inventory, list) or any(
        set(row) != {"reference_id", "recording"} for row in inventory
    ):
        raise ValueError("invalid local reference binding fields")
    paths = {row["reference_id"]: Path(row["recording"]) for row in inventory}
    registered = protocol["references"]
    ids = [row["reference_id"] for row in registered]
    if len(paths) != len(inventory) or len(ids) != len(set(ids)) or set(paths) != set(ids):
        raise ValueError("source reference inventory is incomplete or duplicated")
    collection_manifest = _read(collection / "manifest.json")
    selected = collection_manifest["samples"]
    selected_ids = {row["reference_id"] for row in selected}
    if set(ids) != selected_ids:
        raise ValueError("scoring omits or adds assigned references")
    resolved = []
    totals = {"train": 0, "val": 0}
    calls = 0
    for row in registered:
        reference_id = row["reference_id"]
        recording = paths[reference_id]
        manifest = _validated_manifest(recording)
        annotation_path = repo_file(row["annotations"])
        manifest_path = repo_file(row["source_manifest"])
        validate_recording_annotations(recording, annotation_path)
        annotations = _read(annotation_path)
        if (
            _sha(recording / "manifest.json") != _sha(manifest_path)
            or manifest["source_sha256"] != row["source_sha256"]
            or SOURCE_SPLITS.get(manifest["source_sha256"]) != row["split"]
            or manifest["frame_count"] != row["frame_count"]
            or annotations["region"] != row["region"]
        ):
            raise ValueError(f"source group, ROI, or window differs: {reference_id}")
        assigned = [item for item in selected if item["reference_id"] == reference_id]
        if sorted(item["source_sequence"] for item in assigned) != row["selected_sequences"] or any(
            item["split"] != row["split"] or item["region"] != row["region"] for item in assigned
        ):
            raise ValueError("scoring reference differs from the exact assignment")
        purpose = "development_diagnostic" if row["split"] == "train" else "development_validation"
        projection, _ = _expected_projection(collection, reference_id, purpose)
        _scoring_source(recording, annotation_path, projection)
        if (
            hashlib.sha256((canonical_json(projection) + "\n").encode()).hexdigest()
            != row["projection_sha256"]
        ):
            raise ValueError("registered projection differs from its full assigned reference")
        totals[row["split"]] += len(assigned)
        calls += manifest["frame_count"] * 2
        resolved.append(
            {**row, "recording": recording, "annotation_path": annotation_path, "purpose": purpose}
        )
    legacy = protocol["legacy"]
    if (
        legacy["source_sha256"]
        != next(source for source, split in SOURCE_SPLITS.items() if split == "val")
        or legacy["source_start_frame"] != 2220
        or legacy["frame_count"] != 85
        or legacy["anchor"] != 2231
        or legacy["post_anchor_visible_frames"] != 48
        or legacy["post_anchor_uncertain_frames"] != 25
    ):
        raise ValueError("legacy development reference scope differs")
    legacy_recording = Path(local["legacy_recording"])
    legacy_manifest = _validated_manifest(legacy_recording)
    legacy_files = {
        key: repo_file(legacy[key])
        for key in ("source_manifest", "candidate_labels", "actor_labels", "actor_selection")
    }
    validate_recording_annotations(legacy_recording, legacy_files["candidate_labels"])
    actor_document = _labels(
        read_regular(legacy_files["actor_labels"], MAX_FRAME_BYTES, "legacy actor labels"),
        legacy_manifest,
    )
    actor_selection = _actor_selection_spec(legacy_manifest, _read(legacy_files["actor_selection"]))
    actor_rows = [
        row for row in actor_document["frames"] if row["source_sequence"] > legacy["anchor"]
    ]
    if (
        actor_selection["anchor"]["source_sequence"] != legacy["anchor"]
        or sum(
            row["review"] is not None and row["review"]["visibility"] == "visible"
            for row in actor_rows
        )
        != 48
        or sum(
            row["review"] is not None and row["review"]["visibility"] == "uncertain"
            for row in actor_rows
        )
        != 25
    ):
        raise ValueError("legacy actor anchor or reviewed visibility denominators differ")
    if (
        _sha(legacy_recording / "manifest.json") != _sha(legacy_files["source_manifest"])
        or legacy_manifest["source_sha256"] != legacy["source_sha256"]
        or legacy_manifest.get("source_start_frame") != 2220
        or legacy_manifest["frame_count"] != 85
        or _read(legacy_files["candidate_labels"])["region"] != legacy["region"]
    ):
        raise ValueError("legacy source pixels, labels, or ROI differ")
    calls += 3 * legacy_manifest["frame_count"]
    if totals != actual["split_frames"] or calls != protocol["evaluation"]["total_detect_calls"]:
        raise ValueError("complete scoring denominators differ")
    proof = {
        "protocol_sha256": _sha(protocol_path),
        "bindings_sha256": _sha(bindings),
        "implementation_files_sha256": implementation(),
        "collection_manifest_sha256": actual["manifest_sha256"],
        "assignment_sha256": actual["assignment_sha256"],
        "canonical_input_manifest_sha256": canonical["manifest_sha256"],
        "runtime_versions": protocol["runtime_versions"],
        "input_spec": canvas_input_spec(),
        "comparison_baseline": BASELINE,
        "legacy": legacy,
        "references": [
            {
                key: row[key]
                for key in (
                    "reference_id",
                    "split",
                    "source_sha256",
                    "source_manifest",
                    "annotations",
                    "region",
                    "selected_sequences",
                    "frame_count",
                    "projection_sha256",
                )
            }
            for row in registered
        ],
    }
    return protocol, resolved, proof


def verify_training(trained: dict[str, Any], protocol: dict[str, Any]) -> None:
    # Validate the saved report's complete per-sample, epoch, native-entry and
    # metric-target evidence before accepting a fixed-budget training stage.
    # This reads no model and performs no inference or training.
    _training_report(trained)
    expected = protocol["training"]["expected_optimizer_steps"]
    train_frames = protocol["collection"]["split_frames"]["train"]
    val_frames = protocol["collection"]["split_frames"]["val"]
    progress = trained["training_progress"]
    required = {
        "complete": True,
        "epochs_completed": 200,
        "train_images": train_frames,
        "loader_batch_size": 4,
        "accumulate": 1,
    }
    required.update(
        {
            key: expected
            for key in (
                "optimizer_steps",
                "microbatches_started",
                "microbatches_completed",
                "ema_updates",
                "adamw_step_min",
                "adamw_step_max",
            )
        }
    )
    if any(
        canonical_json(progress.get(key)) != canonical_json(value)
        for key, value in required.items()
    ):
        raise ValueError("measured optimizer progress differs from the fixed budget")
    pipeline = trained["input_pipeline"]
    expected_counts = {
        "train": train_frames * 200,
        "epoch_validation": val_frames * 200,
        "final_validation": val_frames,
    }
    if (
        trained.get("status") != "trained"
        or trained.get("dataset_kind") != "recording_detection_collection"
        or trained["dataset_manifest_sha256"] != protocol["collection"]["manifest_sha256"]
        or trained["assignment_sha256"] != protocol["collection"]["assignment_sha256"]
        or trained["derived_inputs"]["manifest_sha256"]
        != protocol["collection"]["canonical_input_manifest_sha256"]
        or pipeline.get("complete") is not True
        or pipeline.get("contract") != "project_canvas320_v1"
        or trained["derived_inputs"].get("contract") != "project_canvas320_v1"
        or trained["settings"].get("input_contract") != "project_canvas320_v1"
        or canonical_json(pipeline.get("input_spec")) != canonical_json(canvas_input_spec())
        or canonical_json(pipeline.get("model_entry_stages")) != canonical_json(pipeline["stages"])
        or canonical_json(pipeline.get("validation_target_stages"))
        != canonical_json(
            {name: pipeline["stages"][name] for name in expected_counts if name != "train"}
        )
        or pipeline.get("model_entry_pending") is not False
        or pipeline.get("model_entry_error") is not None
        or pipeline.get("train_target_measurement") != "native_forward_batch_dictionary"
        or pipeline.get("validation_target_measurement") != "native_metric_batch"
        or pipeline["derived_manifest_sha256"]
        != protocol["collection"]["canonical_input_manifest_sha256"]
        or any(
            pipeline["stages"][name]["images"] != count for name, count in expected_counts.items()
        )
        or trained.get("independent_session_evaluation") is not False
    ):
        raise ValueError("native observations do not cover the registered input stages")


def _copy_recording(source: Path, destination: Path) -> None:
    manifest = _validated_manifest(source)
    destination.mkdir(parents=True)
    for name in ["manifest.json", *[row["file"] for row in manifest["frames"]]]:
        raw = read_regular(source / name, MAX_FRAME_BYTES, "registered source copy")
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(raw)
    if _sha(source / "manifest.json") != _sha(destination / "manifest.json"):
        raise ValueError("copied recording manifest differs")
    _validated_manifest(destination)


def _stage(
    name: str,
    reference: dict[str, Any],
    output: Path,
    protocol: dict[str, Any],
    state: dict[str, Any],
    operation: Any,
) -> Any:
    if name in state["detector_calls"]:
        raise ValueError("a registered inference stage cannot be repeated")
    state["phase"] = name
    recording = reference["recording"]
    manifest = _validated_manifest(recording)
    detector = RecordingCanvasDetector(
        recording,
        output / "model/model.onnx",
        output / "model/recording-model.json",
        region=tuple(reference["region"]),
        confidence_threshold=0.25,
        iou_threshold=0.45,
    )
    counter = CanvasDetectCounter(detector, manifest, reference["frame_count"])
    try:
        with counter:
            result = operation(detector)
    finally:
        state["detector_calls"][name] = counter.receipt()
    if not state["detector_calls"][name]["complete"]:
        raise ValueError("inference did not cover its entire bound source window")
    state["completed_stages"].append(name)
    return result


def aggregate(reports: list[dict[str, Any]]) -> dict[str, Any]:
    classes = {}
    for name in ("player", "actor_caption"):
        rows = [report["class_metrics_on_complete_frames"][name]["micro"] for report in reports]
        counts = {key: sum(row[key] for row in rows) for key in ("tp", "fp", "fn")}
        tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
        classes[name] = {
            "micro": {
                **counts,
                "precision": tp / (tp + fp) if tp + fp else None,
                "recall": tp / (tp + fn) if tp + fn else None,
            }
        }
    pair_rows = [report["pair_metrics_on_complete_frames"] for report in reports]
    pairs = {
        key: sum(row[key] for row in pair_rows)
        for key in (
            "complete_reference_frames",
            "partial_reference_frames",
            "reference_pairs",
            "proposed_pairs",
            "correct",
            "incorrect",
        )
    }
    pairs["precision"] = (
        pairs["correct"] / pairs["proposed_pairs"] if pairs["proposed_pairs"] else None
    )
    pairs["recall"] = (
        pairs["correct"] / pairs["reference_pairs"] if pairs["reference_pairs"] else None
    )
    return {
        "reviewed_roi_views": sum(report["reviewed_frames"] for report in reports),
        "class_metrics_on_complete_frames": classes,
        "pair_metrics_on_complete_frames": pairs,
        "aggregation": (
            "sum TP/FP/FN and pair counts across every registered reference; no new matching"
        ),
        "identity_verified": False,
        "independent_session_evaluation": False,
    }


def artifacts(output: Path) -> dict[str, str]:
    return {
        path.relative_to(output).as_posix(): _sha(path)
        for path in sorted(output.rglob("*"))
        if path.is_file()
    }


def run(
    collection: Path,
    project_inputs: Path,
    bindings: Path,
    output: Path,
    *,
    protocol_path: Path = PROTOCOL,
    check_only: bool = False,
) -> dict[str, Any]:
    destination = _new_destination(output, collection, project_inputs, bindings, protocol_path)
    if destination.resolve() != (ROOT.parent / OUTPUT).resolve():
        raise ValueError("output differs from the only registered attempt path")
    protocol, references, proof = preflight(collection, project_inputs, bindings, protocol_path)
    if check_only:
        return {
            "schema_version": 1,
            "kind": "canvas_candidate_preflight",
            "validated": True,
            "registered_output_absent": True,
            "training_attempts": 0,
            "model_constructors": 0,
            "real_frame_detect_calls": 0,
            "proof": proof,
        }
    destination.mkdir(parents=True)
    state: dict[str, Any] = {
        "schema_version": 1,
        "kind": "canvas_candidate_attempt",
        "started_at": datetime.now(UTC).isoformat(),
        "status": "started",
        "phase": "prepare",
        "completed_stages": [],
        "real_candidate_training_attempts": 0,
        "export_attempts": 0,
        "detector_calls": {},
        "proof": proof,
        "deployment_promoted": False,
        "real_client_execution": "none",
        "independent_session_evaluation": False,
    }
    _write(destination / "attempt-start.json", state)

    def recheck() -> None:
        if preflight(collection, project_inputs, bindings, protocol_path)[2] != proof:
            raise ValueError("registered inputs changed during the attempt")

    try:
        for reference in references:
            copied = destination / "recordings" / reference["reference_id"]
            _copy_recording(reference["recording"], copied)
            validate_recording_annotations(copied, reference["annotation_path"])
            reference["recording"] = copied
            projection = destination / "projections" / reference["reference_id"]
            projected = create_recording_reference_projection(
                collection, reference["reference_id"], projection, purpose=reference["purpose"]
            )
            if projected["manifest_sha256"] != reference["projection_sha256"]:
                raise ValueError("created projection differs from preregistration")
            reference["projection"] = projection
        legacy = protocol["legacy"]
        legacy_recording = destination / "recordings" / "legacy-85"
        _copy_recording(Path(_read(bindings)["legacy_recording"]), legacy_recording)
        legacy_reference = {**legacy, "recording": legacy_recording}
        state["completed_stages"].append("prepare")
        recheck()
        state["phase"] = "training"
        state["real_candidate_training_attempts"] = 1
        train_recording_collection_yolo(
            collection,
            destination / "training",
            repo_file(protocol["training"]["config"]),
            **{
                name: SETTINGS[name]
                for name in (
                    "epochs",
                    "image_size",
                    "batch",
                    "nominal_batch_size",
                    "seed",
                    "threads",
                    "input_contract",
                )
            },
        )
        # The API additionally returns absolute convenience paths. The saved
        # relative-path report is the durable artifact checked and exported.
        trained = _read(destination / "training/training.json")
        verify_training(trained, protocol)
        state["completed_stages"].append("training")
        recheck()
        state["phase"] = "export"
        state["export_attempts"] = 1
        envelope = export_canvas_yolo(destination / "training", destination / "model")
        exported = _read(destination / "model/export.json")
        if (
            envelope["contract"] != "project_canvas320_v1"
            or envelope["generic_export_calls"] != 1
            or envelope["training_performed"] is not False
            or envelope["model_sha256"] != exported["model_sha256"]
            or canonical_json(envelope["input_spec"]) != canonical_json(canvas_input_spec())
            or canonical_json(
                load_canvas_model(
                    destination / "model/model.onnx", destination / "model/recording-model.json"
                )
            )
            != canonical_json(_read(destination / "model/recording-model.json"))
        ):
            raise ValueError("exported canvas envelope or fixed input contract differs")
        if (
            exported["scope"] != "authorized_recordings"
            or exported["input_shape"] != [1, 3, 512, 512]
            or exported["output_shape"] != [1, 6, 20480]
            or exported["class_names"] != ["player", "actor_caption"]
            or exported["weights_sha256"] != trained["weights_sha256"]
        ):
            raise ValueError("exported model contract or checkpoint binding differs")
        state["completed_stages"].append("export")
        recheck()
        training_files = artifacts(destination)
        _write(
            destination / "training-receipt.json",
            {
                "schema_version": 1,
                "kind": "canvas_candidate_training_receipt",
                "proof": proof,
                "training_progress": trained["training_progress"],
                "input_pipeline": trained["input_pipeline"],
                "native_validation_metrics": trained["metrics_validation_split"],
                "model_sha256": exported["model_sha256"],
                "files_sha256": training_files,
                "native_validation_is_project_screening": False,
                "real_candidate_training_attempts": 1,
                "quality_acceptance_claimed": False,
            },
        )
        reports: dict[str, list[dict[str, Any]]] = {"train": [], "val": []}
        individual = {}
        for reference in references:
            rid = reference["reference_id"]
            target = destination / "evaluation" / rid
            target.mkdir(parents=True)
            replay = target / "tracking"
            count = reference["frame_count"]
            _stage(
                rid + "/track",
                reference,
                destination,
                protocol,
                state,
                lambda detector: track_recording(
                    reference["recording"],
                    replay,
                    detector,
                    preview_stride=math.ceil(count / MAX_PREVIEW_FRAMES),
                    preview_max_frames=max(2, min(count, MAX_PREVIEW_FRAMES)),
                ),
            )
            report = _stage(
                rid + "/benchmark",
                reference,
                destination,
                protocol,
                state,
                lambda detector: benchmark_recording_assigned_candidates(
                    reference["recording"],
                    replay,
                    reference["annotation_path"],
                    collection,
                    reference["projection"],
                    target / "benchmark.json",
                    detector,
                    iou_threshold=0.5,
                    pairing_config=CandidatePairingConfig(),
                ),
            )
            if report["reviewed_frames"] != len(reference["selected_sequences"]):
                raise ValueError("scored reference denominator differs")
            reports[reference["split"]].append(report)
            individual[rid] = {
                "split": reference["split"],
                "report": str((target / "benchmark.json").relative_to(destination)),
                "report_sha256": _sha(target / "benchmark.json"),
                "screening": _screening(report, 0.9),
            }
        legacy_target = destination / "evaluation" / "legacy-85"
        legacy_target.mkdir(parents=True)
        legacy_replay = legacy_target / "tracking"
        _stage(
            "legacy/track",
            legacy_reference,
            destination,
            protocol,
            state,
            lambda detector: track_recording(
                legacy_recording,
                legacy_replay,
                detector,
                actor_selection=_read(repo_file(legacy["actor_selection"])),
                preview_stride=1,
                preview_max_frames=85,
            ),
        )
        legacy_candidates = _stage(
            "legacy/candidates",
            legacy_reference,
            destination,
            protocol,
            state,
            lambda detector: benchmark_recording_candidates(
                legacy_recording,
                legacy_replay,
                repo_file(legacy["candidate_labels"]),
                legacy_target / "candidates.json",
                detector,
                iou_threshold=0.5,
                pairing_config=CandidatePairingConfig(),
            ),
        )
        legacy_actor = _stage(
            "legacy/actor",
            legacy_reference,
            destination,
            protocol,
            state,
            lambda detector: benchmark_actor_recording(
                legacy_recording,
                legacy_replay,
                repo_file(legacy["actor_labels"]),
                legacy_target / "actor.json",
                detector,
                actor_iou_threshold=0.5,
            ),
        )
        after_anchor = [
            row for row in legacy_actor["diagnostics"] if row["source_sequence"] > legacy["anchor"]
        ]
        visible = [row for row in after_anchor if row["reference_visibility"] == "visible"]
        uncertain = sum(row["reference_visibility"] == "uncertain" for row in after_anchor)
        if (
            len(visible) != legacy["post_anchor_visible_frames"]
            or uncertain != legacy["post_anchor_uncertain_frames"]
        ):
            raise ValueError("legacy post-anchor denominators changed")
        measured = sum(row["completed_calls"] for row in state["detector_calls"].values())
        if (
            len(state["detector_calls"]) != len(references) * 2 + 3
            or measured != protocol["evaluation"]["total_detect_calls"]
        ):
            raise ValueError("total real-frame detect-call budget differs")
        state["phase"] = "final_verification"
        recheck()
        if any(_sha(destination / path) != digest for path, digest in training_files.items()):
            raise ValueError("prepared/trained artifacts changed during evaluation")
        aggregated = {split: aggregate(rows) for split, rows in reports.items()}
        screening = _screening(aggregated["val"], 0.9)
        screening["each_validation_reference_detection_checks_passed"] = all(
            all(
                row["screening"]["checks"][key]["passed"]
                for key in protocol["evaluation"]["per_reference_required_metrics"]
            )
            for row in individual.values()
            if row["split"] == "val"
        )
        screening["pair_reference_coverage"] = {
            key: aggregated["val"]["pair_metrics_on_complete_frames"][key]
            for key in ("complete_reference_frames", "partial_reference_frames", "reference_pairs")
        }
        screening["pair_screening_scope"] = "complete_association_frames_only"
        screening["unknown_pairings_counted_as_success"] = False
        screening["passed"] = (
            screening["passed"] and screening["each_validation_reference_detection_checks_passed"]
        )
        state.update(status="completed", completed_at=datetime.now(UTC).isoformat())
        summary = {
            **state,
            "kind": "canvas_candidate_result",
            "references": individual,
            "train_diagnostic": aggregated["train"],
            "development_validation": aggregated["val"],
            "development_screening": screening,
            "legacy_partial_candidates": legacy_candidates,
            "legacy_actor": {
                "visible_reference_frames": len(visible),
                "correct_reference_matches": sum(
                    row["outcome"] == "correct_target" for row in visible
                ),
                "uncertain_reference_frames": uncertain,
                "scope": "unchanged provisional visible-extent compatibility, not identity truth",
                "report": "evaluation/legacy-85/actor.json",
            },
            "post_export_real_frame_detect_calls": measured,
            "measurement": (
                "completed RecordingCanvasDetector.detect calls, not global model forwards"
            ),
            "model_sha256": exported["model_sha256"],
            "recording_model_contract_sha256": _sha(destination / "model/recording-model.json"),
            "input_contract": "project_canvas320_v1",
            "comparison_baseline": BASELINE,
            "native_validation_metrics": trained["metrics_validation_split"],
            "native_validation_is_project_screening": False,
            "files_sha256": artifacts(destination),
            "identity_acceptance_established": False,
            "full_scene_accuracy_established": False,
            "accuracy_scope": "previously viewed source-group development ROI references only",
        }
        _write(destination / "summary.json", summary)
        return summary
    except BaseException as exc:
        _write(
            destination / "attempt-failure.json",
            {
                **state,
                "status": "failed",
                "failed_at": datetime.now(UTC).isoformat(),
                "error_type": type(exc).__name__,
                "error": str(exc)[:8192],
                "partial_run_preserved": True,
                "automatic_retry_permitted": False,
                "files_sha256": artifacts(destination),
            },
        )
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("collection", type=Path)
    parser.add_argument("project_inputs", type=Path)
    parser.add_argument("bindings", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--protocol", type=Path, default=PROTOCOL)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = run(
        args.collection,
        args.project_inputs,
        args.bindings,
        args.output,
        protocol_path=args.protocol,
        check_only=args.check,
    )
    import json

    if args.check:
        print(json.dumps(result, sort_keys=True))
    else:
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
