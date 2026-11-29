"""Explicit, bounded deployment envelope for a source-canvas recording model.

Loading checks saved bytes and report consistency only. It neither constructs an
ONNX session nor repeats training, export smoke inference, or source scoring.
Export is a separate operation on a completed training directory and performs
the existing generic export exactly once before wrapping its original evidence.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from .catalog import canonical_json
from .recording_canvas_inputs import (
    MAX_CANVAS_INPUT_PIXELS,
    _no_links,
    _read,
    _tree_without_links,
    validate_collection_canvas_inputs,
)
from .recording_collection import (
    MAX_COLLECTION_REFERENCES,
    _identifier,
    validate_recording_collection,
)
from .recording_dataset import (
    MAX_ANNOTATION_BYTES,
    MAX_OBJECTS,
    RECORDING_DETECTION_CLASSES,
    _data_yaml,
    _document,
    _encoded,
    _hash,
    _integer,
    _new_destination,
    _sha,
    _write,
)
from .recording_source_canvas import (
    MODEL_INPUT_SIZE,
    PROJECT_CANVAS_CONTRACT,
    PROJECT_CANVAS_POSITION_CONTRACT,
    canvas_geometry,
    canvas_input_spec,
    position_canvas_input_spec,
)
from .training import _new_output, _validate_model_config, export_yolo

MAX_CANVAS_MODEL_BYTES = 512 * 1024 * 1024
MAX_CANVAS_TRAINING_REPORT_BYTES = 64 * 1024 * 1024
_SMALL_REPORT_BYTES = 64 * 1024
_FILES = {
    "model.onnx",
    "onnx-manifest.json",
    "training.json",
    "export.json",
    "recording-model.json",
}
_ENVELOPE_FIELDS = {
    "schema_version",
    "kind",
    "scope",
    "contract",
    "input_spec",
    "model",
    "model_sha256",
    "onnx_manifest",
    "onnx_manifest_sha256",
    "training_report",
    "training_report_sha256",
    "export_report",
    "export_report_sha256",
    "weights_sha256",
    "derived_manifest_sha256",
    "source_collection_manifest_sha256",
    "assignment_sha256",
    "input_pipeline_sha256",
}
_RECEIPT_FIELDS = {
    "validated",
    "manifest_sha256",
    "frames",
    "split_frames",
    "class_counts",
    "omitted_canonical_views_materialized",
    "independent_session_evaluation",
}
_DERIVED_FIELDS = {
    "schema_version",
    "kind",
    "contract",
    "input_spec",
    "scope",
    "split_unit",
    "source_collection_manifest_sha256",
    "assignment_sha256",
    "references",
    "source_groups",
    "statistics",
    "classes",
    "image_size",
    "data_yaml_sha256",
    "implementation_sha256",
    "dependencies",
    "samples",
    "omitted_frames",
}
_DERIVED_IMPLEMENTATIONS = {
    "recording_canvas_inputs.py",
    "recording_source_canvas.py",
    "recording_input_contract.py",
    "recording_collection.py",
    "recording_dataset.py",
    "recordings.py",
    "onnx_detector.py",
}
_SAMPLE_FIELDS = {
    "sample_id",
    "reference_id",
    "source_sha256",
    "session_id",
    "region",
    "group_id",
    "original_split",
    "source_sequence",
    "split",
    "source_image",
    "source_image_sha256",
    "source_rgb_sha256",
    "source_crop",
    "source_crop_sha256",
    "source_crop_rgb_sha256",
    "image",
    "label",
    "image_sha256",
    "image_rgb_sha256",
    "canvas_rgb_sha256",
    "label_sha256",
    "width",
    "height",
    "objects",
    "class_counts",
    "transform",
    "targets",
}
_IDENTITY_FIELDS = (
    "sample_id",
    "reference_id",
    "source_sha256",
    "session_id",
    "region",
    "group_id",
    "original_split",
    "source_sequence",
    "split",
)
_STAGES = ("train", "epoch_validation", "final_validation")


def _same(actual: object, expected: object, label: str) -> None:
    # Python equality would accept True == 1 inside arbitrary nested contracts.
    if canonical_json(actual) != canonical_json(expected):
        raise ValueError(f"canvas model {label} differs")


def _object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"canvas model {label} must be an object")
    return value


def _version(value: dict[str, Any], label: str, expected: int = 1) -> None:
    if type(value.get("schema_version")) is not int or value["schema_version"] != expected:
        raise ValueError(f"unsupported canvas model {label} version")


def _versions(value: object, label: str) -> dict[str, Any]:
    data = _object(value, label)
    if not data or any(
        not isinstance(name, str)
        or not name
        or not isinstance(number, str)
        or not number
        or len(name) > 128
        or len(number) > 256
        for name, number in data.items()
    ):
        raise ValueError(f"canvas model {label} must contain bounded version strings")
    return data


def _bundle_inventory(root: Path) -> None:
    _no_links(root)
    if not root.is_dir():
        raise ValueError("canvas model bundle must be a directory")
    names: set[str] = set()
    for path in root.iterdir():
        _no_links(path)
        if not path.is_file() or path.name not in _FILES:
            raise ValueError("canvas model bundle contains extra or non-regular entries")
        names.add(path.name)
    if names != _FILES:
        raise ValueError("canvas model bundle must contain exactly its five fixed files")


def _region(value: object) -> list[int]:
    if (
        not isinstance(value, list)
        or len(value) != 4
        or any(type(item) is not int or not 0 <= item <= 8192 for item in value)
        or value[0] >= value[2]
        or value[1] >= value[3]
    ):
        raise ValueError("canvas model source region must be an integer rectangle")
    return value


def _sample(sample: dict[str, Any], references: dict[str, Any], groups: dict[str, Any]) -> None:
    if set(sample) != _SAMPLE_FIELDS:
        raise ValueError("canvas model derived sample has missing or unknown fields")
    region = _region(sample["region"])
    left, top, right, bottom = region
    geometry = canvas_geometry(right - left, bottom - top)
    _same(sample["transform"], geometry.to_dict(), "sample geometry")
    _same([sample["width"], sample["height"]], [512, 512], "sample image size")
    split = sample["split"]
    if (
        not isinstance(split, str)
        or split not in {"train", "val"}
        or not isinstance(sample["original_split"], str)
        or sample["original_split"] not in {"train", "val", "evaluation", "excluded"}
    ):
        raise ValueError("canvas model sample split is invalid")
    _integer(sample["source_sequence"], "source sequence", 0, 2**63 - 1)
    for key, value in sample.items():
        if key.endswith("sha256") or key in {"sample_id", "session_id"}:
            _hash(value, f"canvas model sample {key}")
    sample_id = _sha(
        canonical_json(
            {key: sample[key] for key in ("source_sha256", "source_sequence", "region")}
        ).encode()
    )
    if (
        sample["sample_id"] != sample_id
        or sample["image"] != f"images/{split}/{sample_id}.png"
        or sample["source_crop"] != sample["image"]
        or sample["label"] != f"labels/{split}/{sample_id}.txt"
        or sample["source_image"] != f"sources/{sample['source_image_sha256']}.png"
    ):
        raise ValueError("canvas model sample identity or paths differ")
    for name in ("reference_id", "group_id"):
        _identifier(sample[name], f"canvas sample {name}")
    reference = references.get(sample["reference_id"])
    group = groups.get(sample["group_id"])
    if (
        reference is None
        or group is None
        or sample["source_sha256"] != reference.get("source_sha256")
        or sample["session_id"] != reference.get("session_id")
        or canonical_json(region) != canonical_json(reference.get("region"))
        or sample["source_sha256"] not in group["source_sha256s"]
        or sample["split"] != group["split"]
    ):
        raise ValueError("canvas model sample differs from collection provenance")
    targets = sample["targets"]
    if not isinstance(targets, list) or len(targets) > MAX_OBJECTS:
        raise ValueError("canvas model sample targets exceed their bound")
    _same(sample["objects"], len(targets), "sample object count")
    counts: Counter[str] = Counter()
    object_ids: set[str] = set()
    for value in targets:
        target = _object(value, "target")
        if set(target) != {
            "object_id",
            "class_id",
            "class_index",
            "source_bbox",
            "canonical_bbox",
            "normalized_xywh",
        }:
            raise ValueError("canvas model target has missing or unknown fields")
        object_id = target["object_id"]
        if (
            not isinstance(object_id, str)
            or not 1 <= len(object_id) <= 64
            or object_id in object_ids
        ):
            raise ValueError("canvas model target IDs must be nonempty and unique")
        object_ids.add(object_id)
        class_index = _integer(target["class_index"], "canvas class index", 0, 1)
        if target["class_id"] != RECORDING_DETECTION_CLASSES[class_index]:
            raise ValueError("canvas model target class differs")
        box = _region(target["source_bbox"])
        x1, y1, x2, y2 = box
        if not left <= x1 < x2 <= right or not top <= y1 < y2 <= bottom:
            raise ValueError("canvas model source bbox falls outside its reviewed ROI")
        expected = [
            (x1 - left + geometry.pad_left) * geometry.scale_x,
            (y1 - top + geometry.pad_top) * geometry.scale_y,
            (x2 - left + geometry.pad_left) * geometry.scale_x,
            (y2 - top + geometry.pad_top) * geometry.scale_y,
        ]
        normalized = [
            (expected[0] + expected[2]) / 1024,
            (expected[1] + expected[3]) / 1024,
            (expected[2] - expected[0]) / 512,
            (expected[3] - expected[1]) / 512,
        ]
        _same(target["canonical_bbox"], expected, "target native-pixel transform")
        _same(target["normalized_xywh"], normalized, "target normalized coordinates")
        counts[target["class_id"]] += 1
    _same(
        sample["class_counts"],
        {name: counts[name] for name in RECORDING_DETECTION_CLASSES},
        "sample class counts",
    )


def _derived(value: object) -> dict[str, Any]:
    derived = _object(value, "derived input receipt")
    position = derived.get("contract") == PROJECT_CANVAS_POSITION_CONTRACT
    extra = (
        {
            "base_samples",
            "variants",
            "base_loader_order",
            "base_loader_order_sha256",
            "variant_statistics",
        }
        if position
        else set()
    )
    if set(derived) != _DERIVED_FIELDS | _RECEIPT_FIELDS | extra:
        raise ValueError("canvas model derived receipt has missing or unknown fields")
    _version(derived, "derived input", 2 if position else 1)
    if (
        derived["kind"] != "recording_collection_canvas_inputs"
        or derived["contract"]
        != (PROJECT_CANVAS_POSITION_CONTRACT if position else PROJECT_CANVAS_CONTRACT)
        or derived["scope"] != "development"
        or derived["split_unit"] != "source_groups_development"
        or derived["validated"] is not True
        or derived["omitted_canonical_views_materialized"] is not False
        or derived["independent_session_evaluation"] is not False
    ):
        raise ValueError("canvas model needs a validated collection canvas receipt")
    _same(
        derived["input_spec"],
        position_canvas_input_spec() if position else canvas_input_spec(),
        "derived input specification",
    )
    _same(derived["image_size"], 512, "derived image size")
    _same(derived["classes"], list(RECORDING_DETECTION_CLASSES), "derived classes")
    for key in (
        "manifest_sha256",
        "source_collection_manifest_sha256",
        "assignment_sha256",
        "data_yaml_sha256",
    ):
        _hash(derived[key], f"canvas model derived {key}")
    _same(derived["data_yaml_sha256"], _sha(_encoded(_data_yaml())), "derived data YAML")
    implementations = _object(derived["implementation_sha256"], "derived implementations")
    if set(implementations) != _DERIVED_IMPLEMENTATIONS:
        raise ValueError("canvas model derived implementation bindings are incomplete or unknown")
    for digest in implementations.values():
        _hash(digest, "canvas model derived implementation")
    _versions(derived["dependencies"], "derived dependencies")
    manifest_bytes = _encoded({key: derived[key] for key in _DERIVED_FIELDS | extra})
    if (
        len(manifest_bytes) > MAX_ANNOTATION_BYTES
        or _sha(manifest_bytes) != derived["manifest_sha256"]
    ):
        raise ValueError("canvas model derived receipt does not reconstruct its manifest bytes")
    references = derived["references"]
    groups = derived["source_groups"]
    if (
        not isinstance(references, list)
        or not 1 <= len(references) <= MAX_COLLECTION_REFERENCES
        or not isinstance(groups, list)
        or not 1 <= len(groups) <= MAX_COLLECTION_REFERENCES
    ):
        raise ValueError("canvas model collection reference/group bounds differ")
    by_reference: dict[str, Any] = {}
    by_group: dict[str, Any] = {}
    source_groups: set[str] = set()
    for value in references:
        reference = _object(value, "collection reference")
        identity = _identifier(reference.get("reference_id"), "canvas reference ID")
        if identity in by_reference:
            raise ValueError("canvas model contains duplicate reference IDs")
        _hash(reference.get("source_sha256"), "canvas reference source")
        _hash(reference.get("session_id"), "canvas reference session")
        _region(reference.get("region"))
        by_reference[identity] = reference
    for value in groups:
        group = _object(value, "source group")
        identity = _identifier(group.get("group_id"), "canvas group ID")
        sources = group.get("source_sha256s")
        if (
            identity in by_group
            or not isinstance(group.get("split"), str)
            or group["split"] not in {"train", "val"}
            or not isinstance(sources, list)
            or not sources
        ):
            raise ValueError("canvas model source group identity or split differs")
        for digest in sources:
            _hash(digest, "canvas source group source")
            if digest in source_groups:
                raise ValueError("canvas model source groups repeat or overlap")
            source_groups.add(digest)
        by_group[identity] = group
    if source_groups != {reference["source_sha256"] for reference in by_reference.values()}:
        raise ValueError("canvas model source groups do not cover the references")
    samples = derived["samples"]
    if not isinstance(samples, list) or not 2 <= len(samples) <= MAX_CANVAS_INPUT_PIXELS // (
        512 * 512
    ):
        raise ValueError("canvas model derived sample bounds differ")
    seen: set[str] = set()
    rgb_splits: dict[str, str] = {}
    for value in samples:
        sample = _object(value, "derived sample")
        _sample(sample, by_reference, by_group)
        if sample["sample_id"] in seen:
            raise ValueError("canvas model derived samples repeat an identity")
        seen.add(sample["sample_id"])
        digest, split = sample["image_rgb_sha256"], sample["split"]
        if digest in rgb_splits and rgb_splits[digest] != split:
            raise ValueError("canvas model derived RGB leaks across splits")
        rgb_splits[digest] = split
    splits = {
        split: sum(sample["split"] == split for sample in samples) for split in ("train", "val")
    }
    if not all(splits.values()):
        raise ValueError("canvas model needs nonempty train and validation views")
    _same(derived["frames"], len(samples), "derived frame count")
    _same(derived["split_frames"], splits, "derived split counts")
    _same(
        derived["class_counts"],
        {
            split: {
                name: sum(
                    sample["class_counts"][name] for sample in samples if sample["split"] == split
                )
                for name in RECORDING_DETECTION_CLASSES
            }
            for split in ("train", "val")
        },
        "derived class counts",
    )
    if position:
        from .recording_canvas_position_model import validate_position_derived

        validate_position_derived(derived)
    return derived


def _pipeline(value: object, derived: dict[str, Any], epochs: int) -> dict[str, Any]:
    if derived["contract"] == PROJECT_CANVAS_POSITION_CONTRACT:
        from .recording_canvas_position_model import validate_position_pipeline

        return validate_position_pipeline(value, derived, epochs)
    pipeline = _object(value, "input pipeline")
    _version(pipeline, "input pipeline")
    required_values = {
        "contract": PROJECT_CANVAS_CONTRACT,
        "measurement": "native_preprocess_and_model_entry",
        "complete": True,
        "derived_manifest_sha256": derived["manifest_sha256"],
        "input_kind": derived["kind"],
        "source_collection_manifest_sha256": derived["source_collection_manifest_sha256"],
        "assignment_sha256": derived["assignment_sha256"],
        "audited_ultralytics": "8.4.218",
        "image_shape_chw": [3, 512, 512],
        "image_dtype": "float32",
        "device": "cpu",
        "normalization": "numpy_float32_divide_float32_255",
        "target_float32_absolute_tolerance": 2e-7,
        "epoch_validations": epochs,
        "final_validations": 1,
        "training_epoch_images": {
            str(epoch): derived["split_frames"]["train"] for epoch in range(1, epochs + 1)
        },
        "model_entry_pending": False,
        "model_entry_error": None,
        "input_spec": canvas_input_spec(),
        "train_target_measurement": "native_forward_batch_dictionary",
        "validation_target_measurement": "native_metric_batch",
    }
    for key, expected in required_values.items():
        if key not in pipeline:
            raise ValueError(f"canvas model input pipeline is missing {key}")
        _same(pipeline[key], expected, f"input pipeline {key}")
    _hash(pipeline.get("implementation_sha256"), "canvas runtime implementation")
    dependencies = _versions(pipeline.get("dependencies"), "input pipeline dependencies")
    if dependencies.get("ultralytics") != "8.4.218":
        raise ValueError("canvas model native dependency does not match the audited runtime")
    stages = _object(pipeline.get("stages"), "preprocessing stages")
    if set(stages) != set(_STAGES):
        raise ValueError("canvas model input stages are incomplete")
    _same(pipeline.get("model_entry_stages"), stages, "actual network-entry coverage")
    _same(
        pipeline.get("validation_target_stages"),
        {stage: stages[stage] for stage in _STAGES[1:]},
        "actual validation-metric target coverage",
    )
    observed_float_hashes: dict[str, str] = {}
    for stage_name in _STAGES:
        stage = _object(stages[stage_name], f"{stage_name} stage")
        if set(stage) != {"batches", "images", "samples"}:
            raise ValueError("canvas model stage has missing or unknown fields")
        split = "train" if stage_name == "train" else "val"
        observations = 1 if stage_name == "final_validation" else epochs
        expected = {
            sample["image"]: sample for sample in derived["samples"] if sample["split"] == split
        }
        image_count = len(expected) * observations
        _same(stage["images"], image_count, f"{stage_name} observed image count")
        _integer(stage["batches"], f"canvas {stage_name} batches", 1, image_count)
        samples = _object(stage["samples"], f"{stage_name} observed samples")
        if set(samples) != set(expected):
            raise ValueError("canvas model stage did not observe every assigned sample")
        for filename, sample in expected.items():
            measured = _object(samples[filename], "observed sample")
            digest = _hash(measured.get("float32_chw_sha256"), "observed float32 CHW")
            desired = {
                **{key: sample[key] for key in _IDENTITY_FIELDS},
                "rgb_sha256": sample["image_rgb_sha256"],
                "float32_chw_sha256": digest,
                "observations": observations,
            }
            _same(measured, desired, f"{stage_name} sample identity/observation count")
            if filename in observed_float_hashes and observed_float_hashes[filename] != digest:
                raise ValueError("canvas model sample tensor differs between native stages")
            observed_float_hashes[filename] = digest
    return pipeline


def _training_progress(
    value: object, settings: dict[str, Any], derived: dict[str, Any], epochs: int
) -> dict[str, Any]:
    """Check the saved observed counters, without inferring an update formula."""
    progress = _object(value, "training progress")
    _version(progress, "training progress")
    if (
        progress.get("measurement") != "torch_optimizer_step_post_hook"
        or progress.get("complete") is not True
    ):
        raise ValueError("canvas model training has no completed optimizer observation")
    batch = _integer(settings.get("batch"), "canvas configured batch", 1, 64)
    nominal = _integer(settings.get("nominal_batch_size"), "canvas nominal batch", batch, 1024)
    train_images = derived["split_frames"]["train"]
    batches = _integer(
        progress.get("batches_per_epoch"), "canvas batches per epoch", 1, train_images
    )
    loader_batch = _integer(progress.get("loader_batch_size"), "canvas loader batch", 1, batch)
    if loader_batch > train_images:
        raise ValueError("canvas model saved loader batch exceeds the train views")
    accumulate = _integer(progress.get("accumulate"), "canvas observed accumulation", 1, 1024)
    steps = _integer(
        progress.get("optimizer_steps"), "canvas observed optimizer steps", 1, 2**63 - 1
    )
    _integer(progress.get("adamw_parameters_with_state"), "canvas AdamW state count", 1, 2**31 - 1)
    expected = {
        "configured_batch_size": batch,
        "nominal_batch_size": nominal,
        "train_images": train_images,
        "epochs_completed": epochs,
        "microbatches_started": batches * epochs,
        "microbatches_completed": batches * epochs,
        "ema_updates": steps,
        # The existing successful runtime requires every nonempty AdamW state
        # to carry the observed step count; this is not a new optimizer rule.
        "adamw_step_min": steps,
        "adamw_step_max": steps,
    }
    for key, item in expected.items():
        _same(progress.get(key), item, f"saved training progress {key}")
    rows = progress.get("epochs")
    if not isinstance(rows, list) or len(rows) != epochs:
        raise ValueError("canvas model training epoch evidence is incomplete")
    cumulative = 0
    for number, value in enumerate(rows, start=1):
        row = _object(value, "training epoch")
        observed = _integer(row.get("optimizer_steps"), "canvas epoch optimizer steps", 0, steps)
        cumulative += observed
        _same(
            row,
            {
                "epoch": number,
                "microbatches": batches,
                "optimizer_steps": observed,
                "ema_updates": observed,
                "optimizer_steps_total": cumulative,
                "ema_updates_total": cumulative,
                "accumulate": accumulate,
            },
            "saved epoch counter evidence",
        )
    if cumulative != steps:
        raise ValueError("canvas model epoch updates disagree with completed training")
    return progress


def _training_report(value: object) -> tuple[dict[str, Any], dict[str, Any]]:
    report = _object(value, "training report")
    _version(report, "training report")
    if (
        report.get("status") != "trained"
        or report.get("scope") != "authorized_recordings"
        or report.get("dataset_kind") != "recording_detection_collection"
        or report.get("split_unit") != "source_groups_development"
        or report.get("independent_session_evaluation") is not False
        or report.get("weights") != "run/weights/best.pt"
    ):
        raise ValueError(
            "canvas model requires a completed source-group collection training report"
        )
    _same(report.get("class_names"), list(RECORDING_DETECTION_CLASSES), "trained classes")
    weights = _hash(report.get("weights_sha256"), "trained weights")
    if report.get("best_weights_sha256") != weights:
        raise ValueError("canvas model best checkpoint identity differs")
    _hash(report.get("model_config_sha256"), "trained model configuration")
    settings = _object(report.get("settings"), "training settings")
    if settings.get("input_contract") not in {
        PROJECT_CANVAS_CONTRACT,
        PROJECT_CANVAS_POSITION_CONTRACT,
    }:
        raise ValueError("canvas model training used a different input contract")
    _same(settings.get("image_size"), 512, "training input size")
    epochs = _integer(settings.get("epochs"), "canvas training epochs", 1, 200)
    derived = _derived(report.get("derived_inputs"))
    _same(settings["input_contract"], derived["contract"], "training input contract")
    dataset = _object(report.get("dataset"), "source collection receipt")
    _version(dataset, "source collection receipt")
    if (
        dataset.get("validated") is not True
        or dataset.get("scope") != "development"
        or dataset.get("split_unit") != "source_groups_development"
        or dataset.get("independent_session_evaluation") is not False
    ):
        raise ValueError("canvas model original collection was not validated")
    _same(
        report.get("dataset_manifest_sha256"),
        derived["source_collection_manifest_sha256"],
        "training source collection manifest",
    )
    _same(report.get("assignment_sha256"), derived["assignment_sha256"], "training assignment")
    _same(dataset.get("manifest_sha256"), report["dataset_manifest_sha256"], "dataset manifest")
    for key in (
        "assignment_sha256",
        "frames",
        "split_frames",
        "class_counts",
        "classes",
        "source_groups",
        "statistics",
        "omitted_frames",
    ):
        _same(dataset.get(key), derived[key], f"source collection {key}")
    progress = _training_progress(report.get("training_progress"), settings, derived, epochs)
    pipeline = _pipeline(report.get("input_pipeline"), derived, epochs)
    _same(
        pipeline["stages"]["train"]["batches"],
        progress["microbatches_completed"],
        "native preprocessing and training batch counts",
    )
    if derived["contract"] == PROJECT_CANVAS_POSITION_CONTRACT:
        from .recording_canvas_position_model import validate_position_progress

        validate_position_progress(pipeline, progress, settings, derived)
    return derived, pipeline


def _export_report(report: dict[str, Any], model_hash: str, weights_hash: str) -> None:
    expected = {
        "schema_version": 1,
        "status": "exported",
        "scope": "authorized_recordings",
        "weights_sha256": weights_hash,
        "model_sha256": model_hash,
        "class_names": list(RECORDING_DETECTION_CLASSES),
        "input_shape": [1, 3, 512, 512],
        "output_format": "raw_xywh",
        "opset": 17,
        "nms": False,
        "simplify": False,
        "smoke_inference": "passed",
        "model": "model.onnx",
        # Preserve the original generic export report, whose manifest had this
        # name before packaging. The outer envelope binds its new saved name.
        "manifest": "manifest.json",
    }
    if set(report) != set(expected) | {"output_shape", "dependencies"}:
        raise ValueError("canvas model export report has missing or unknown fields")
    for key, value in expected.items():
        _same(report[key], value, f"generic export {key}")
    shape = report["output_shape"]
    if not isinstance(shape, list) or len(shape) != 3:
        raise ValueError("canvas model export must have one raw detection output")
    _same(shape[:2], [1, 6], "raw output shape")
    _integer(shape[2], "canvas raw output prediction count", 1, 100_000)
    _versions(report["dependencies"], "export dependencies")


def load_canvas_model(model: Path, manifest: Path) -> dict[str, Any]:
    """Check an immutable five-file envelope without loading or running a model."""
    model, manifest = Path(model), Path(manifest)
    _no_links(model)
    _no_links(manifest)
    if manifest.name != "recording-model.json" or model.name != "model.onnx":
        raise ValueError("canvas model entry requires model.onnx and recording-model.json")
    root = manifest.parent.resolve()
    if model.resolve() != root / "model.onnx":
        raise ValueError("canvas model and envelope must belong to the same fixed bundle")
    _bundle_inventory(root)
    raw_manifest = _read(manifest, _SMALL_REPORT_BYTES, "canvas model envelope")
    envelope = _document(raw_manifest, "canvas model envelope")
    if set(envelope) != _ENVELOPE_FIELDS:
        raise ValueError("canvas model envelope has missing or unknown fields")
    position = envelope.get("contract") == PROJECT_CANVAS_POSITION_CONTRACT
    _version(envelope, "envelope", 2 if position else 1)
    expected = {
        "kind": "recording_canvas_model",
        "scope": "authorized_recordings",
        "contract": PROJECT_CANVAS_POSITION_CONTRACT if position else PROJECT_CANVAS_CONTRACT,
        "input_spec": position_canvas_input_spec() if position else canvas_input_spec(),
        "model": "model.onnx",
        "onnx_manifest": "onnx-manifest.json",
        "training_report": "training.json",
        "export_report": "export.json",
    }
    for key, value in expected.items():
        _same(envelope[key], value, f"envelope {key}")
    for key, value in envelope.items():
        if key.endswith("sha256"):
            _hash(value, f"canvas envelope {key}")
    limits = {
        "model.onnx": MAX_CANVAS_MODEL_BYTES,
        "onnx-manifest.json": _SMALL_REPORT_BYTES,
        "training.json": MAX_CANVAS_TRAINING_REPORT_BYTES,
        "export.json": _SMALL_REPORT_BYTES,
        "recording-model.json": _SMALL_REPORT_BYTES,
    }
    hashes = {"recording-model.json": _sha(raw_manifest)}
    documents: dict[str, dict[str, Any]] = {}
    for filename, field in (
        ("model.onnx", "model_sha256"),
        ("onnx-manifest.json", "onnx_manifest_sha256"),
        ("training.json", "training_report_sha256"),
        ("export.json", "export_report_sha256"),
    ):
        raw = _read(root / filename, limits[filename], f"canvas bundle {filename}")
        digest = _sha(raw)
        if not raw or digest != envelope[field]:
            raise ValueError(f"canvas model {filename} is empty or differs from its envelope")
        hashes[filename] = digest
        if filename.endswith(".json"):
            documents[filename] = _document(raw, f"canvas model {filename}")
    _same(
        documents["onnx-manifest.json"],
        {
            "schema_version": 1,
            "model_sha256": envelope["model_sha256"],
            "class_names": list(RECORDING_DETECTION_CLASSES),
            "input_width": 512,
            "input_height": 512,
            "output_format": "raw_xywh",
            "scope": "authorized_recordings",
        },
        "raw 512 ONNX manifest",
    )
    training = documents["training.json"]
    derived, pipeline = _training_report(training)
    _same(envelope["contract"], derived["contract"], "envelope input contract")
    bindings = {
        "weights_sha256": training["weights_sha256"],
        "derived_manifest_sha256": derived["manifest_sha256"],
        "source_collection_manifest_sha256": derived["source_collection_manifest_sha256"],
        "assignment_sha256": derived["assignment_sha256"],
        "input_pipeline_sha256": _sha(canonical_json(pipeline).encode()),
    }
    for key, value in bindings.items():
        _same(envelope[key], value, f"envelope training binding {key}")
    _export_report(documents["export.json"], envelope["model_sha256"], envelope["weights_sha256"])
    for filename, digest in hashes.items():
        if _sha(_read(root / filename, limits[filename], "validated canvas model file")) != digest:
            raise ValueError("canvas model bundle changed during validation")
    _bundle_inventory(root)
    return envelope


def _checked_training(training: Path) -> tuple[bytes, dict[str, Any]]:
    _tree_without_links(training)
    raw = _read(
        training / "training.json", MAX_CANVAS_TRAINING_REPORT_BYTES, "canvas training report"
    )
    report = _document(raw, "canvas training report")
    derived, _ = _training_report(report)
    snapshot, inputs = training / "input_snapshot", training / "project_inputs"
    _same(
        validate_collection_canvas_inputs(snapshot, inputs),
        derived,
        "revalidated complete training inputs",
    )
    _same(
        validate_recording_collection(snapshot), report["dataset"], "original collection snapshot"
    )
    config = training / "model.yaml"
    if (
        _sha(_read(config, 64 * 1024, "canvas training configuration"))
        != report["model_config_sha256"]
    ):
        raise ValueError("canvas model training configuration changed")
    _validate_model_config(config)
    if (
        _sha(
            _read(
                training / "run/weights/best.pt", MAX_CANVAS_MODEL_BYTES, "canvas best checkpoint"
            )
        )
        != report["weights_sha256"]
    ):
        raise ValueError("canvas model best checkpoint changed")
    if (
        _read(
            training / "training.json",
            MAX_CANVAS_TRAINING_REPORT_BYTES,
            "rechecked training report",
        )
        != raw
    ):
        raise ValueError("canvas training report changed during validation")
    return raw, report


def export_canvas_yolo(training: Path, output: Path) -> dict[str, Any]:
    """Export a completed canvas attempt once, preserving generic export evidence."""
    training, output = Path(training), Path(output)
    _no_links(output)
    destination = _new_destination(output, training)
    raw_training, report = _checked_training(training)
    derived = report["derived_inputs"]
    pipeline = report["input_pipeline"]
    position = derived["contract"] == PROJECT_CANVAS_POSITION_CONTRACT
    with _new_output(destination) as (staging, published):
        core = staging / "core"
        export_yolo(
            training / "run/weights/best.pt",
            core,
            image_size=MODEL_INPUT_SIZE,
            scope="authorized_recordings",
        )
        _no_links(core)
        if {path.name for path in core.iterdir()} != {"model.onnx", "manifest.json", "export.json"}:
            raise ValueError("generic canvas export contains unexpected files")
        for name, target in (
            ("model.onnx", "model.onnx"),
            ("manifest.json", "onnx-manifest.json"),
            ("export.json", "export.json"),
        ):
            _no_links(core / name)
            if not (core / name).is_file():
                raise ValueError("generic canvas export contains a non-regular entry")
            (core / name).rename(staging / target)
        core.rmdir()
        _write(staging / "training.json", raw_training)
        envelope = {
            "schema_version": 2 if position else 1,
            "kind": "recording_canvas_model",
            "scope": "authorized_recordings",
            "contract": derived["contract"],
            "input_spec": position_canvas_input_spec() if position else canvas_input_spec(),
            "model": "model.onnx",
            "model_sha256": _sha(
                _read(staging / "model.onnx", MAX_CANVAS_MODEL_BYTES, "exported model")
            ),
            "onnx_manifest": "onnx-manifest.json",
            "onnx_manifest_sha256": _sha(
                _read(staging / "onnx-manifest.json", _SMALL_REPORT_BYTES, "exported ONNX manifest")
            ),
            "training_report": "training.json",
            "training_report_sha256": _sha(raw_training),
            "export_report": "export.json",
            "export_report_sha256": _sha(
                _read(staging / "export.json", _SMALL_REPORT_BYTES, "generic export report")
            ),
            "weights_sha256": report["weights_sha256"],
            "derived_manifest_sha256": derived["manifest_sha256"],
            "source_collection_manifest_sha256": derived["source_collection_manifest_sha256"],
            "assignment_sha256": derived["assignment_sha256"],
            "input_pipeline_sha256": _sha(canonical_json(pipeline).encode()),
        }
        _write(staging / "recording-model.json", _encoded(envelope))
        _same(
            load_canvas_model(staging / "model.onnx", staging / "recording-model.json"),
            envelope,
            "new bundle",
        )
        checked_raw, checked_report = _checked_training(training)
        if checked_raw != raw_training:
            raise ValueError("canvas training evidence changed during export")
        _same(checked_report, report, "rechecked training evidence")
    return {
        **envelope,
        "status": "exported",
        "output": str(published),
        "model": str(published / "model.onnx"),
        "manifest": str(published / "recording-model.json"),
        "saved_evidence_checked": True,
        "training_performed": False,
        "generic_export_calls": 1,
    }
