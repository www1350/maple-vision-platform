"""One finite-position geometry audit; no training or image-backed model call.

Every registered train slot and center validation view is checked, including
empty views. Targets use the actual new runtime route: complete variant targets
are converted directly to float32 before the loss preprocess call. Legacy
LetterBox/Format operations do not consume these replacement targets.
"""

from __future__ import annotations

import argparse
import importlib
import json
import platform
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

import numpy as np
from audit_recording_canvas_architecture import (
    EXPECTED_CONFIG,
    MAX_OBJECTS,
    MAX_REPORT_BYTES,
    NATIVE_MODULES,
    REG_MAX,
    SIZE,
    STRIDES,
    capacity,
    coverage,
    independent_anchors,
    sha,
    source_hashes,
)
from audit_recording_canvas_architecture import (
    SOURCE_MODULES as CENTER_SOURCE_MODULES,
)

from maple_vision.catalog import canonical_json
from maple_vision.local_files import publish_new, read_regular
from maple_vision.recording_canvas_inputs import validate_collection_position_inputs
from maple_vision.recording_canvas_model import _derived
from maple_vision.recording_collection import validate_recording_collection
from maple_vision.recording_dataset import _new_destination, _no_symlinks
from maple_vision.recording_source_canvas import (
    PROJECT_CANVAS_POSITION_CONTRACT,
    position_canvas_input_spec,
)
from maple_vision.training import _offline_runtime, _validate_model_config

SOURCE_MODULES = CENTER_SOURCE_MODULES + (
    "maple_vision.recording_canvas_model",
    "maple_vision.recording_canvas_position_model",
    "maple_vision.recording_dataset",
)


def independent_loss_boxes(normalized: np.ndarray) -> np.ndarray:
    """The direct replacement route: float32 normalized xywh, scale, then xyxy."""
    values = np.array(normalized, dtype=np.float32, copy=True)
    if values.ndim != 2 or values.shape[1] != 4 or not np.isfinite(values).all():
        raise ValueError("position target oracle requires finite [N,4] normalized xywh")
    values *= np.float32(SIZE)
    result = np.empty_like(values)
    half = values[:, 2:] / np.float32(2)
    result[:, :2] = values[:, :2] - half
    result[:, 2:] = values[:, :2] + half
    return result


def variant_target_rows(project_inputs: Path, receipt: dict[str, Any]) -> list[np.ndarray]:
    """Verify all saved label bytes, then build the direct runtime target arrays."""
    if receipt.get("contract") != PROJECT_CANVAS_POSITION_CONTRACT:
        raise ValueError("position architecture audit requires its explicit input contract")
    _derived(receipt)
    variants = receipt["variants"]
    if not 1 <= sum(item["objects"] for item in variants) <= MAX_OBJECTS:
        raise ValueError("position architecture audit exceeds its bounded variant object inventory")
    result = []
    for sample in variants:
        raw = read_regular(project_inputs / sample["label"], 64 * 1024, "position target rows")
        if sha(raw) != sample["label_sha256"]:
            raise ValueError("position label changed after input validation")
        saved = np.asarray(
            [line.split() for line in raw.decode().splitlines()], dtype=np.float32
        ).reshape(-1, 5)
        rows = np.asarray(
            [[t["class_index"], *t["normalized_xywh"]] for t in sample["targets"]],
            dtype=np.float32,
        ).reshape(-1, 5)
        if not np.array_equal(saved, rows):
            raise ValueError("position saved label differs from complete variant targets")
        result.append(rows)
    return result


def input_inventory(receipt: dict[str, Any]) -> dict[str, Any]:
    """Separate base sample exposure counts from the complete slot inventory."""
    return {
        "base_frames": receipt["frames"],
        "base_split_counts": receipt["split_frames"],
        "variant_frames": len(receipt["variants"]),
        "variant_split_counts": receipt["variant_statistics"]["split_variant_frames"],
        "base_loader_order_sha256": receipt["base_loader_order_sha256"],
    }


def validate_native_inventory(
    receipt: dict[str, Any],
    observations: list[dict[str, Any]],
    records: list[dict[str, Any]],
    callbacks: list[dict[str, Any]],
) -> None:
    """Reconcile actual callbacks with every registered slot, including negatives."""
    variants = receipt["variants"]
    if [row["variant_id"] for row in observations] != [v["variant_id"] for v in variants]:
        raise ValueError("position native observations do not cover the exact ordered variants")
    expected_calls: Counter[tuple[str, str | None, str]] = Counter()
    expected_objects = []
    for variant, observation in zip(variants, observations, strict=True):
        for key in ("base_sample_id", "sample_id", "slot_id", "split", "objects"):
            if canonical_json(observation[key]) != canonical_json(variant[key]):
                raise ValueError("position native observation differs from its registered slot")
        count = variant["objects"]
        if (
            observation["native_target_shape"] != [count, 6]
            or observation["native_loss_shape"] != [count, 5]
            or observation["independent_loss_targets_agree"] is not True
        ):
            raise ValueError("position native target/negative-view observation is incomplete")
        variant_id = variant["variant_id"]
        expected_calls[(variant_id, None, "loss_preprocess")] += 1
        for target in variant["targets"]:
            identity = (variant_id, target["object_id"])
            expected_objects.append(identity)
            expected_calls[(*identity, "select_candidates_in_gts")] += 1
            expected_calls[(*identity, "bbox2dist")] += 2
    if [(row["variant_id"], row["object_id"]) for row in records] != expected_objects:
        raise ValueError("position native capacity records omit or reorder variant objects")
    actual_calls = Counter(
        (row["variant_id"], row["object_id"], row["operation"]) for row in callbacks
    )
    if actual_calls != expected_calls:
        raise ValueError("position native callback coverage differs from complete variant targets")


def run(collection: Path, project_inputs: Path, config: Path, output: Path) -> dict[str, Any]:
    collection, project_inputs, config = map(Path, (collection, project_inputs, config))
    destination = _new_destination(output, collection, project_inputs, config)
    _no_symlinks(config)
    raw_config = read_regular(config, 64 * 1024, "selected candidate configuration")
    _validate_model_config(config)
    yaml = importlib.import_module("yaml")
    if canonical_json(yaml.safe_load(raw_config)) != canonical_json(EXPECTED_CONFIG):
        raise ValueError(
            "this audit accepts only the one selected two-class reg_max16 tiny topology"
        )
    collection_receipt = validate_recording_collection(collection)
    receipt = validate_collection_position_inputs(collection, project_inputs)
    if receipt["image_size"] != SIZE:
        raise ValueError("the selected candidate audit requires 512-square canonical inputs")
    samples = receipt["variants"]
    labels = variant_target_rows(project_inputs, receipt)
    implementations = source_hashes(SOURCE_MODULES)
    script_hash = sha(read_regular(Path(__file__), 256 * 1024, "audit implementation"))
    helper_hash = sha(
        read_regular(
            Path(__file__).with_name("audit_recording_canvas_architecture.py"),
            256 * 1024,
            "reused architecture geometry helper",
        )
    )
    constructor_events, forward_events, records = [], [], []
    variant_observations: list[dict[str, Any]] = []
    native_calls: list[dict[str, Any]] = []
    native_hashes: dict[str, str]
    with TemporaryDirectory(prefix="maple-candidate-architecture-") as temporary:
        with _offline_runtime(Path(temporary)) as (torch, ultralytics):
            if ultralytics.__version__ != "8.4.218":
                raise ValueError("candidate audit requires the same audited Ultralytics 8.4.218")
            native = {name: importlib.import_module(name) for name in NATIVE_MODULES}
            native_hashes = source_hashes(NATIVE_MODULES)
            tasks, head_module, block_module, tal, loss, _, _, _, _ = native.values()
            original_init, original_forward = (
                tasks.DetectionModel.__init__,
                tasks.DetectionModel.forward,
            )
            phase = "constructor"

            def observed_init(model: Any, *args: Any, **kwargs: Any) -> None:
                constructor_events.append({"model_object": id(model)})
                original_init(model, *args, **kwargs)

            def observed_forward(model: Any, tensor: Any, *args: Any, **kwargs: Any) -> Any:
                if (
                    not isinstance(tensor, torch.Tensor)
                    or tensor.ndim != 4
                    or torch.count_nonzero(tensor).item()
                ):
                    raise ValueError(
                        "architecture audit attempted a nonzero/image-backed model forward"
                    )
                forward_events.append(
                    {
                        "phase": phase,
                        "shape": list(tensor.shape),
                        "dtype": str(tensor.dtype),
                        "all_zero": True,
                    }
                )
                return original_forward(model, tensor, *args, **kwargs)

            with (
                torch.random.fork_rng(devices=[]),
                torch.no_grad(),
                patch.object(tasks.DetectionModel, "__init__", observed_init),
                patch.object(tasks.DetectionModel, "forward", observed_forward),
            ):
                torch.manual_seed(20261129)
                model = (
                    ultralytics.YOLO(str(config), task="detect", verbose=False).model.cpu().eval()
                )
                phase = "explicit_structure_probe"
                output_value = model(torch.zeros((1, 3, SIZE, SIZE), dtype=torch.float32))
            if len(constructor_events) != 1 or [event["shape"] for event in forward_events] != [
                [1, 3, 256, 256],
                [1, 3, SIZE, SIZE],
            ]:
                raise ValueError(
                    "actual native constructor/zero-probe coverage differs from the fixed audit"
                )
            head = model.model[-1]
            if (
                type(head) is not head_module.Detect
                or head.nc != 2
                or head.reg_max != REG_MAX
                or head.end2end
                or head.xyxy
                or type(head.dfl) is not block_module.DFL
                or head.stride.tolist() != list(STRIDES)
            ):
                raise ValueError("actual native head differs from selected plain Detect contract")
            bins = torch.arange(REG_MAX, dtype=torch.float32)
            if not torch.equal(head.dfl.conv.weight.detach().flatten(), bins):
                raise ValueError("actual DFL projection differs from bins 0 through 15")
            criterion = model.init_criterion()
            if (
                type(criterion) is not loss.v8DetectionLoss
                or type(criterion.assigner) is not tal.TaskAlignedAssigner
                or type(criterion.bbox_loss.dfl_loss) is not loss.DFLoss
                or criterion.reg_max != REG_MAX
                or not torch.equal(criterion.proj, bins)
            ):
                raise ValueError("actual native loss/assigner differs from selected DFL contract")
            target_probe = torch.tensor([[-1.0, 0.5, 15.0, 17.0]], dtype=torch.float32)
            criterion.bbox_loss.dfl_loss(torch.zeros((4, REG_MAX)), target_probe)
            if not torch.equal(target_probe, torch.tensor([[0.0, 0.5, 14.99, 14.99]])):
                raise ValueError("native DFLoss target clamp differs")
            if not isinstance(output_value, tuple) or set(output_value[1]) != {
                "boxes",
                "scores",
                "feats",
            }:
                raise ValueError("actual zero probe returned an unexpected detection schema")
            prediction, raw = output_value
            features = raw["feats"]
            anchors, scales = tal.make_anchors(features, head.stride, 0.5)
            independent_points, independent_scales = independent_anchors()
            if (
                list(prediction.shape) != [1, 6, 20480]
                or not np.array_equal(anchors.numpy(), independent_points)
                or not np.array_equal(scales.numpy(), independent_scales)
                or not torch.equal(head.anchors.T, anchors)
                or not torch.equal(head.strides.T, scales)
            ):
                raise ValueError(
                    "actual native anchors/output differ from independent grid geometry"
                )
            context: dict[str, Any] = {"variant_id": None, "object_id": None}
            original_preprocess = criterion.preprocess
            original_candidates = criterion.assigner.select_candidates_in_gts
            original_distances = tal.bbox2dist

            def observed_preprocess(targets: Any, batch_size: int, scale: Any) -> Any:
                result = original_preprocess(targets, batch_size, scale)
                native_calls.append(
                    {
                        **context,
                        "operation": "loss_preprocess",
                        "input_shape": list(targets.shape),
                        "output_shape": list(result.shape),
                        "input_float32_sha256": sha(targets.detach().cpu().numpy().tobytes()),
                        "output_float32_sha256": sha(result.detach().cpu().numpy().tobytes()),
                    }
                )
                return result

            def observed_candidates(*args: Any, **kwargs: Any) -> Any:
                result = original_candidates(*args, **kwargs)
                native_calls.append({**context, "operation": "select_candidates_in_gts"})
                return result

            def observed_distances(*args: Any, **kwargs: Any) -> Any:
                result = original_distances(*args, **kwargs)
                native_calls.append({**context, "operation": "bbox2dist"})
                return result

            with (
                patch.object(criterion, "preprocess", observed_preprocess),
                patch.object(criterion.assigner, "select_candidates_in_gts", observed_candidates),
                patch.object(tal, "bbox2dist", observed_distances),
            ):
                for sample, rows in zip(samples, labels, strict=True):
                    context.update(variant_id=sample["variant_id"], object_id=None)
                    direct_classes = torch.from_numpy(rows[:, :1].copy())
                    direct_boxes = torch.from_numpy(rows[:, 1:].copy())
                    direct_indices = torch.zeros((len(rows), 1), dtype=torch.float32)
                    targets = torch.cat((direct_indices, direct_classes, direct_boxes), 1)
                    processed = criterion.preprocess(
                        targets, 1, torch.full((4,), SIZE, dtype=torch.float32)
                    )[0]
                    oracle_boxes = independent_loss_boxes(rows[:, 1:])
                    if (
                        not np.array_equal(direct_boxes.numpy(), rows[:, 1:])
                        or not np.array_equal(processed[:, 1:].numpy(), oracle_boxes)
                        or not np.array_equal(processed[:, :1].numpy(), rows[:, :1])
                    ):
                        raise ValueError(
                            "position native direct loss targets differ from float32 oracle"
                        )
                    variant_observations.append(
                        {
                            **{
                                key: sample[key]
                                for key in (
                                    "variant_id",
                                    "base_sample_id",
                                    "sample_id",
                                    "slot_id",
                                    "split",
                                    "reference_id",
                                    "source_sha256",
                                    "source_sequence",
                                    "region",
                                    "image_sha256",
                                    "label_sha256",
                                    "float32_tensor_sha256",
                                    "objects",
                                )
                            },
                            "native_target_shape": list(targets.shape),
                            "native_loss_shape": list(processed.shape),
                            "native_direct_targets_float32_sha256": sha(targets.numpy().tobytes()),
                            "native_loss_targets_float32_sha256": sha(processed.numpy().tobytes()),
                            "independent_loss_targets_agree": True,
                        }
                    )
                    for index, target in enumerate(sample["targets"]):
                        context["object_id"] = target["object_id"]
                        box = processed[index, 1:]
                        records.append(
                            {
                                **{
                                    key: sample[key]
                                    for key in (
                                        "sample_id",
                                        "variant_id",
                                        "base_sample_id",
                                        "slot_id",
                                        "reference_id",
                                        "source_sha256",
                                        "session_id",
                                        "source_sequence",
                                        "region",
                                        "group_id",
                                        "split",
                                        "original_split",
                                    )
                                },
                                "object_id": target["object_id"],
                                "class_id": target["class_id"],
                                "source_bbox": target["source_bbox"],
                                "canonical_bbox_float64": target["canonical_bbox"],
                                "label_normalized_xywh_float32": rows[index, 1:].tolist(),
                                "native_direct_normalized_xywh_float32": direct_boxes[
                                    index
                                ].tolist(),
                                "native_loss_box_xyxy_float32": box.tolist(),
                                "maximum_native_vs_canonical_corner_difference_pixels": float(
                                    np.max(
                                        np.abs(
                                            box.numpy().astype(np.float64)
                                            - np.asarray(target["canonical_bbox"])
                                        )
                                    )
                                ),
                                "capacity": capacity(
                                    torch, tal, criterion.assigner, anchors, scales, box
                                ),
                            }
                        )
            validate_native_inventory(receipt, variant_observations, records, native_calls)
            architecture = {
                "head_type": f"{type(head).__module__}.{type(head).__name__}",
                "classes": receipt["classes"],
                "nc": head.nc,
                "reg_max": head.reg_max,
                "dfl_bins": bins.tolist(),
                "end2end": head.end2end,
                "strides": head.stride.tolist(),
                "feature_shapes": [list(feature.shape) for feature in features],
                "anchor_count": len(anchors),
                "output_shape": list(prediction.shape),
                "parameters": sum(parameter.numel() for parameter in model.parameters()),
                "trainable_parameters": sum(
                    parameter.numel() for parameter in model.parameters() if parameter.requires_grad
                ),
                "assigner": {
                    "type": type(criterion.assigner).__name__,
                    "topk": criterion.assigner.topk,
                    "stride_val": float(criterion.assigner.stride_val),
                    "epsilon": 1e-9,
                    "candidate_stage_only": True,
                },
                "training_target_interval_stride_units_float32": [0.0, float(np.float32(14.99))],
                "support_closure_stride_units": [0, 15],
                "native_dfl_clamp_probe": target_probe.tolist(),
                "observed_model_constructors": len(constructor_events),
                "observed_zero_model_forwards": forward_events,
                "model_forward_observation": (
                    "temporary DetectionModel.forward wrapper, including direct constructor call; "
                    "restored on exit"
                ),
                "native_target_formatting_calls": 0,
                "native_variant_target_construction_calls": len(variant_observations),
                "native_loss_preprocess_calls": sum(
                    c["operation"] == "loss_preprocess" for c in native_calls
                ),
                "native_candidate_geometry_calls": sum(
                    c["operation"] == "select_candidates_in_gts" for c in native_calls
                ),
                "native_bbox2dist_calls": sum(c["operation"] == "bbox2dist" for c in native_calls),
                "native_dfl_clamp_probe_calls": 1,
            }
            dependencies = {
                "python": platform.python_version(),
                "ultralytics": ultralytics.__version__,
                "torch": torch.__version__,
                "numpy": np.__version__,
            }
            if source_hashes(NATIVE_MODULES) != native_hashes:
                raise ValueError("native source implementation changed during architecture audit")
    if (
        validate_recording_collection(collection) != collection_receipt
        or validate_collection_position_inputs(collection, project_inputs) != receipt
        or read_regular(config, 64 * 1024, "selected candidate config") != raw_config
        or source_hashes(SOURCE_MODULES) != implementations
        or sha(read_regular(Path(__file__), 256 * 1024, "audit implementation")) != script_hash
        or sha(
            read_regular(
                Path(__file__).with_name("audit_recording_canvas_architecture.py"),
                256 * 1024,
                "reused architecture helper",
            )
        )
        != helper_hash
    ):
        raise ValueError("bound source inputs or audit implementation changed during audit")
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        groups[f"{record['split']}/{record['class_id']}"].append(record)
    report = {
        "schema_version": 2,
        "kind": "recording_position_candidate_architecture_audit",
        "created_at": datetime.now(UTC).isoformat(),
        "scope": "source_group_development_geometry_only",
        "model_config_sha256": sha(raw_config),
        "image_size": SIZE,
        "input_contract": PROJECT_CANVAS_POSITION_CONTRACT,
        "input_spec": position_canvas_input_spec(),
        "collection_manifest_sha256": collection_receipt["manifest_sha256"],
        "assignment_sha256": collection_receipt["assignment_sha256"],
        "canonical_input_manifest_sha256": receipt["manifest_sha256"],
        "source_groups": collection_receipt["source_groups"],
        **input_inventory(receipt),
        "references": receipt["references"],
        "architecture": architecture,
        "overall": coverage(records),
        "by_split_and_class": {name: coverage(rows) for name, rows in sorted(groups.items())},
        "maximum_native_vs_canonical_corner_difference_pixels": max(
            row["maximum_native_vs_canonical_corner_difference_pixels"] for row in records
        ),
        "native_float32_and_independent_oracle_agree": True,
        "variants": variant_observations,
        "native_callbacks": native_calls,
        "records": records,
        "dependencies": dependencies,
        "implementation_sha256": {
            "audit_recording_position_architecture.py": script_hash,
            "audit_recording_canvas_architecture.py": helper_hash,
            **implementations,
        },
        "primary_native_source_sha256": native_hashes,
        "evidence_boundaries": {
            "model_candidates_constructed": 1,
            "real_image_model_forwards": 0,
            "training_attempts": 0,
            "optimizer_steps": 0,
            "model_weights_saved": False,
            "independent_session_evaluation": False,
            "accuracy_measured": False,
            "actual_positive_assignment_measured": False,
            "source_pixels_read": "collection/canonical integrity validation only",
            "native_geometry_targets": (
                "complete variant normalized xywh, direct torch.float32 construction, "
                "native loss preprocess scaling; no LetterBox/Format target roundtrip"
            ),
            "candidate_stage": (
                "inside-box eligibility after native tiny-side expansion, "
                "before task-aligned top-k/competition"
            ),
        },
        "limitations": [
            "An eligible anchor with four unclipped targets establishes geometric capacity, "
            "not learned accuracy.",
            "Actual task-aligned positives depend on model scores, predicted boxes and competition "
            "and are not audited here.",
            "Validation references retain prior development/training exposure; "
            "there is no held-out or independent-session claim.",
            "One selected architecture is inspected; no alternatives are constructed "
            "or selected using model accuracy.",
            "No trained checkpoint, ONNX model, latency benchmark or character identity "
            "acceptance is produced.",
        ],
    }
    publish_new(
        destination,
        (canonical_json(report) + "\n").encode(),
        MAX_REPORT_BYTES,
        "position candidate architecture audit",
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("collection", type=Path)
    parser.add_argument("project_inputs", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report = run(args.collection, args.project_inputs, args.config, args.output)
    print(
        json.dumps(
            {
                "output": str(args.output),
                "overall": report["overall"],
                "by_split_and_class": report["by_split_and_class"],
                "evidence_boundaries": report["evidence_boundaries"],
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
