"""One fixed canvas-input head audit, without training or real-image inference.

This report script holds the previous two-class, reg_max=16 topology fixed and
checks its capacity for the new fixed source-canvas targets.
It does not execute, change, or extend any archived model experiment. Existing
collection validators read real pixels for integrity; only zero RGB tensors enter
the model. Real annotation targets enter native formatting and geometry routines.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import inspect
import json
import platform
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

import numpy as np

from maple_vision.catalog import canonical_json
from maple_vision.local_files import publish_new, read_regular
from maple_vision.recording_canvas_inputs import validate_collection_canvas_inputs
from maple_vision.recording_collection import validate_recording_collection
from maple_vision.recording_dataset import _new_destination, _no_symlinks
from maple_vision.recording_source_canvas import canvas_input_spec
from maple_vision.training import _offline_runtime, _validate_model_config

SIZE = 512
REG_MAX = 16
STRIDES = (4, 8)
MAX_OBJECTS = 1024
MAX_REPORT_BYTES = 16 * 1024 * 1024
EXPECTED_CONFIG = {
    "nc": 2,
    "depth_multiple": 1.0,
    "width_multiple": 1.0,
    "reg_max": REG_MAX,
    "end2end": False,
    "backbone": [
        [-1, 1, "Conv", [16, 3, 2]],
        [-1, 1, "Conv", [32, 3, 2]],
        [-1, 1, "C2f", [32, True]],
        [-1, 1, "Conv", [64, 3, 2]],
        [-1, 1, "C2f", [64, True]],
        [-1, 1, "SPPF", [64, 5]],
    ],
    "head": [[[2, 5], 1, "Detect", ["nc"]]],
}
SOURCE_MODULES = (
    "maple_vision.recording_collection",
    "maple_vision.recording_canvas_inputs",
    "maple_vision.recording_source_canvas",
    "maple_vision.recording_canvas_runtime",
    "maple_vision.onnx_detector",
    "maple_vision.training",
)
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


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def source_hashes(names: tuple[str, ...]) -> dict[str, str]:
    return {
        name: sha(read_regular(Path(inspect.getfile(importlib.import_module(name))), 2**20, name))
        for name in names
    }


def xywh_to_corners(values: np.ndarray) -> np.ndarray:
    """Independent float32 arithmetic; no project/native geometry helper."""
    result = np.empty_like(values)
    half = values[..., 2:] / np.float32(2)
    result[..., :2] = values[..., :2] - half
    result[..., 2:] = values[..., :2] + half
    return result


def corners_to_xywh(values: np.ndarray) -> np.ndarray:
    result = np.empty_like(values)
    result[..., :2] = (values[..., :2] + values[..., 2:]) / np.float32(2)
    result[..., 2:] = values[..., 2:] - values[..., :2]
    return result


def independent_target_pipeline(normalized: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    # Identity LetterBox still converts normalized xywh to pixel xyxy. Format
    # converts back and normalizes; the native loss then scales and converts.
    letterbox_corners = xywh_to_corners(normalized) * np.float32(SIZE)
    formatted = corners_to_xywh(letterbox_corners) / np.float32(SIZE)
    loss_boxes = xywh_to_corners(formatted * np.float32(SIZE))
    return formatted, loss_boxes


def independent_anchors() -> tuple[np.ndarray, np.ndarray]:
    points, scales = [], []
    for stride in STRIDES:
        side = SIZE // stride
        axis = np.arange(side, dtype=np.float32) + np.float32(0.5)
        x, y = np.meshgrid(axis, axis, indexing="xy")
        points.append(np.stack((x.ravel(), y.ravel()), axis=1))
        scales.append(np.full((side * side, 1), stride, dtype=np.float32))
    return np.concatenate(points), np.concatenate(scales)


def capacity(torch: Any, tal: Any, assigner: Any, anchors: Any, scales: Any, box: Any) -> dict:
    points = anchors * scales
    mask = assigner.select_candidates_in_gts(
        points, box.reshape(1, 1, 4), torch.ones((1, 1, 1), dtype=torch.bool)
    )[0, 0]
    unclamped = tal.bbox2dist(anchors, box.reshape(1, 4) / scales)
    clamped = tal.bbox2dist(anchors, box.reshape(1, 4) / scales, REG_MAX - 1)
    limit = np.float32(REG_MAX - 1 - 0.01)
    eligible = mask.cpu().numpy()
    distances = unclamped.cpu().numpy()
    full = eligible & ((distances >= np.float32(0)) & (distances <= limit)).all(axis=1)
    closure = eligible & ((distances >= 0) & (distances <= REG_MAX - 1)).all(axis=1)
    if not np.array_equal(clamped.cpu().numpy(), np.clip(distances, np.float32(0), limit)):
        raise ValueError("actual native bbox2dist clamp differs from independent float32 oracle")
    independent_points, independent_scales = independent_anchors()
    actual_box = box.cpu().numpy()
    expanded = corners_to_xywh(actual_box)
    tiny = expanded[2:] < np.float32(assigner.stride_val)
    expanded[2:] = np.maximum(expanded[2:], np.float32(assigner.stride_val))
    expanded = xywh_to_corners(expanded)
    oracle_pixels = independent_points * independent_scales
    oracle_distances = np.concatenate(
        (
            independent_points - actual_box[:2] / independent_scales,
            actual_box[2:] / independent_scales - independent_points,
        ),
        axis=1,
    )
    oracle_eligible = ((oracle_pixels - expanded[:2]) > np.float32(1e-9)).all(axis=1) & (
        (expanded[2:] - oracle_pixels) > np.float32(1e-9)
    ).all(axis=1)
    if not np.array_equal(eligible, oracle_eligible) or not np.array_equal(
        distances, oracle_distances
    ):
        raise ValueError("actual native candidate mask or distances differ from independent oracle")
    by_stride = {}
    offset = 0
    for stride in STRIDES:
        side = SIZE // stride
        indices = np.arange(offset, offset + side * side)
        axis = np.arange(side, dtype=np.float32) + np.float32(0.5)
        axis_pixels = axis * np.float32(stride)
        # A separate one-dimensional product oracle avoids reusing either the
        # native 2-D candidate mask or the joint distance mask for its count.
        axis_counts = []
        eligible_axis_counts = []
        for dimension in (0, 1):
            low, high = actual_box[dimension], actual_box[dimension + 2]
            within = (axis_pixels - expanded[dimension] > np.float32(1e-9)) & (
                expanded[dimension + 2] - axis_pixels > np.float32(1e-9)
            )
            left = axis - np.float32(low / np.float32(stride))
            right = np.float32(high / np.float32(stride)) - axis
            supported = within & (left >= 0) & (right >= 0) & (left <= limit) & (right <= limit)
            axis_counts.append(int(supported.sum()))
            eligible_axis_counts.append(int(within.sum()))
        observed = int(full[indices].sum())
        independent_count = axis_counts[0] * axis_counts[1]
        if observed != independent_count or int(eligible[indices].sum()) != (
            eligible_axis_counts[0] * eligible_axis_counts[1]
        ):
            raise ValueError("independent per-axis capacity count disagrees with native geometry")
        witnesses = indices[full[indices]]
        witness = None
        if len(witnesses):
            index = int(witnesses[0])
            witness = {
                "anchor_index": index,
                "grid_xy": anchors[index].cpu().tolist(),
                "pixel_xy": points[index].cpu().tolist(),
                "ltrb_stride_units_float32": distances[index].tolist(),
            }
        by_stride[str(stride)] = {
            "eligible_anchor_centers": int(eligible[indices].sum()),
            "support_closure_anchors": int(closure[indices].sum()),
            "training_unclipped_anchors": observed,
            "independent_axis_product": independent_count,
            "independent_axis_counts": axis_counts,
            "first_unclipped_witness": witness,
        }
        offset += side * side
    return {
        "eligible_anchor_centers": int(eligible.sum()),
        "support_closure_anchors": int(closure.sum()),
        "training_unclipped_anchors": int(full.sum()),
        "candidate_box_xyxy_float32": expanded.tolist(),
        "tiny_side_expansion": tiny.tolist(),
        "native_candidate_mask_sha256": sha(eligible.tobytes()),
        "native_unclamped_distances_sha256": sha(distances.tobytes()),
        "native_and_independent_masks_equal": True,
        "by_stride": by_stride,
    }


def coverage(records: list[dict]) -> dict:
    counts = [row["capacity"]["training_unclipped_anchors"] for row in records]
    return {
        "objects": len(records),
        "with_candidate_anchor": sum(
            row["capacity"]["eligible_anchor_centers"] > 0 for row in records
        ),
        "with_training_unclipped_anchor": sum(count > 0 for count in counts),
        "minimum_unclipped_anchors": min(counts) if counts else None,
        "maximum_unclipped_anchors": max(counts) if counts else None,
        "all_have_training_unclipped_anchor": all(count > 0 for count in counts)
        if counts
        else None,
    }


def run(collection: Path, project_inputs: Path, config: Path, output: Path) -> dict:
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
    receipt = validate_collection_canvas_inputs(collection, project_inputs)
    if receipt["image_size"] != SIZE:
        raise ValueError("the selected candidate audit requires 512-square canonical inputs")
    samples = receipt["samples"]
    if not 1 <= sum(item["objects"] for item in samples) <= MAX_OBJECTS:
        raise ValueError("candidate architecture audit exceeds its bounded object inventory")
    labels = []
    for sample in samples:
        raw = read_regular(project_inputs / sample["label"], 64 * 1024, "canonical target rows")
        if sha(raw) != sample["label_sha256"]:
            raise ValueError("canonical labels changed after input validation")
        rows = np.asarray(
            [line.split() for line in raw.decode().splitlines()], dtype=np.float32
        ).reshape(-1, 5)
        expected = np.asarray(
            [[target["class_index"], *target["normalized_xywh"]] for target in sample["targets"]],
            dtype=np.float32,
        ).reshape(-1, 5)
        if not np.array_equal(rows, expected) or len(np.unique(rows, axis=0)) != len(rows):
            raise ValueError(
                "canonical labels differ from targets or native deduplication would remove rows"
            )
        labels.append(rows)
    implementations = source_hashes(SOURCE_MODULES)
    script_hash = sha(read_regular(Path(__file__), 256 * 1024, "audit implementation"))
    constructor_events, forward_events, records = [], [], []
    native_hashes: dict[str, str]
    with TemporaryDirectory(prefix="maple-candidate-architecture-") as temporary:
        with _offline_runtime(Path(temporary)) as (torch, ultralytics):
            if ultralytics.__version__ != "8.4.218":
                raise ValueError("candidate audit requires the same audited Ultralytics 8.4.218")
            native = {name: importlib.import_module(name) for name in NATIVE_MODULES}
            native_hashes = source_hashes(NATIVE_MODULES)
            tasks, head_module, block_module, tal, loss, _, instances, augment, _ = native.values()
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
            formatter = augment.Format(bbox_format="xywh", normalize=True, batch_idx=True, bgr=0.0)
            letterbox = augment.LetterBox(new_shape=SIZE, scaleup=False)
            for sample, rows in zip(samples, labels, strict=True):
                target_input = {
                    "img": np.zeros((SIZE, SIZE, 3), dtype=np.uint8),
                    "cls": rows[:, :1].copy(),
                    "instances": instances.Instances(
                        rows[:, 1:].copy(), bbox_format="xywh", normalized=True
                    ),
                }
                formatted = formatter(letterbox(target_input))
                oracle_formatted, oracle_boxes = independent_target_pipeline(rows[:, 1:])
                if not np.array_equal(formatted["bboxes"].numpy(), oracle_formatted):
                    raise ValueError(
                        "native target formatting differs from independent float32 oracle"
                    )
                targets = torch.cat(
                    (formatted["batch_idx"].reshape(-1, 1), formatted["cls"], formatted["bboxes"]),
                    1,
                )
                processed = criterion.preprocess(
                    targets, 1, torch.full((4,), SIZE, dtype=torch.float32)
                )[0]
                if not np.array_equal(processed[:, 1:].numpy(), oracle_boxes) or not np.array_equal(
                    processed[:, :1].numpy(), rows[:, :1]
                ):
                    raise ValueError("native loss scaling differs from independent float32 oracle")
                for index, target in enumerate(sample["targets"]):
                    box = processed[index, 1:]
                    records.append(
                        {
                            **{
                                key: sample[key]
                                for key in (
                                    "sample_id",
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
                            "native_formatted_normalized_xywh_float32": formatted["bboxes"][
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
                "native_target_formatting_calls": len(samples),
                "native_loss_preprocess_calls": len(samples),
                "native_candidate_geometry_calls": len(records),
                "native_bbox2dist_calls": 2 * len(records),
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
        or validate_collection_canvas_inputs(collection, project_inputs) != receipt
        or read_regular(config, 64 * 1024, "selected candidate config") != raw_config
        or source_hashes(SOURCE_MODULES) != implementations
        or sha(read_regular(Path(__file__), 256 * 1024, "audit implementation")) != script_hash
    ):
        raise ValueError("bound source inputs or audit implementation changed during audit")
    groups: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        groups[f"{record['split']}/{record['class_id']}"].append(record)
    report = {
        "schema_version": 1,
        "kind": "recording_canvas_candidate_architecture_audit",
        "created_at": datetime.now(UTC).isoformat(),
        "scope": "source_group_development_geometry_only",
        "model_config_sha256": sha(raw_config),
        "image_size": SIZE,
        "input_contract": "project_canvas320_v1",
        "input_spec": canvas_input_spec(),
        "collection_manifest_sha256": collection_receipt["manifest_sha256"],
        "assignment_sha256": collection_receipt["assignment_sha256"],
        "canonical_input_manifest_sha256": receipt["manifest_sha256"],
        "source_groups": collection_receipt["source_groups"],
        "frames": len(samples),
        "frame_split_counts": collection_receipt["split_frames"],
        "references": receipt["references"],
        "architecture": architecture,
        "overall": coverage(records),
        "by_split_and_class": {name: coverage(rows) for name, rows in sorted(groups.items())},
        "maximum_native_vs_canonical_corner_difference_pixels": max(
            row["maximum_native_vs_canonical_corner_difference_pixels"] for row in records
        ),
        "native_float32_and_independent_oracle_agree": True,
        "records": records,
        "dependencies": dependencies,
        "implementation_sha256": {
            "audit_recording_canvas_architecture.py": script_hash,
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
                "canonical labels, native identity LetterBox/Format and loss float32 scaling"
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
        "candidate architecture audit",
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
