"""Independently audit one completed position candidate from saved evidence only.

No project scorer, tracker, model, checkpoint loader or native inference is used.
The completion notice and exact protocol/result hashes are required before RUN
is inspected. This verifier does not rewrite the frozen v4 audit or its results.
Pure matching/projection arithmetic is adapted from its preserved helpers;
source hashes are recorded below. Position schedule and schema2 checks are new.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import copy
import csv
import hashlib
import importlib
import io
import json
import math
import stat
import subprocess
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image

CLASSES = ("player", "actor_caption")
SLOTS = ("center", "nw", "ne", "sw", "se")
CONTRACT = "project_canvas320_position_v1"
PAIR_CONFIG = {
    "schema_version": 1,
    "min_confidence": 0.25,
    "min_vertical_gap": -2.0,
    "max_vertical_gap": 32.0,
    "max_horizontal_center_offset_ratio": 0.75,
}
INITIALIZATION = {
    "mode": "fresh_current_observation",
    "algorithm_version": "manual-anchor-fresh-state-v1",
}
IDENTITY_FIELDS = (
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
ADAPTED_ARITHMETIC_SOURCE_SHA256 = {
    "stored_metric_helpers.py": "b4d66cd562f9a686cfa93a25b4c725b5a207364cf580e5750f072c462248c960",
    "audit_coverage_candidate_result.py": (
        "05f2ccc28a9bd4193a13472e17f197f41eb2475f17da405b61a90bfb9d3fc2b0"
    ),
    "canvas_input_audit.py": "137e7c55fda114f723fac1ed25b4c50169855d8b83992fa268a4c2ff0ce73f53",
}

INPUT_SPEC = {
    "base_loader_order": "unchanged_center_sample_filenames_sorted",
    "box_coordinates": "continuous_xyxy_source_pixels",
    "color_order": "RGB",
    "contract": "project_canvas320_position_v1",
    "decode_order": [
        "validate_raw_shape_and_prediction_bound",
        "subtract_effective_canvas_padding_in_float64",
        "inverse_scale",
        "clip_to_reviewed_roi",
        "discard_zero_area",
        "class_aware_nms",
        "add_original_region_origin",
    ],
    "duplicate_slots": "retain_schedule_report_distinct_transforms_and_rgb",
    "effective_scale_denominator": 5,
    "effective_scale_numerator": 8,
    "end2end_outputs_supported": False,
    "inference_placement": "center",
    "kind": "recording_source_canvas_input_contract",
    "label_source": "immutable_original_integer_annotations",
    "max_offset_source_px": 32,
    "model_input_height": 512,
    "model_input_width": 512,
    "normalization": "numpy_float32_divide_float32_255",
    "outside_region_observed": False,
    "oversize_policy": "reject_before_allocation_or_model_load",
    "padding_rgb": [114, 114, 114],
    "padding_source": "synthetic_constant_only",
    "placement": "finite_native_padding_five_slots_v1",
    "position_slots": ["center", "nw", "ne", "sw", "se"],
    "resize": "pillow_bilinear_once",
    "schema_version": 2,
    "slot_order_version": "canvas-position-five-v1",
    "slot_schedule": "(epoch_zero_based+int(base_sample_id[:8],16)%5)%5",
    "source_canvas_height": 320,
    "source_canvas_width": 320,
    "source_pixel_scale": [1, 1],
    "supported_output_format": "raw_xywh",
    "tensor_dtype": "float32",
    "tensor_layout": "contiguous_NCHW",
    "train_sampling": "one_variant_per_base_per_epoch_v1",
    "validation_placement": "center",
}


def encoded(value):
    def fallback(item):
        if isinstance(item, Path):
            return item.as_posix()
        if isinstance(item, (set, frozenset)):
            return sorted(item)
        if isinstance(item, bytes):
            return {"bytes": len(item), "sha256": hashlib.sha256(item).hexdigest()}
        raise TypeError("unsupported audit value")

    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=fallback,
    ).encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def strict_json(raw):
    def reject(value):
        raise ValueError("non-finite JSON value")

    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject)


def joined(root, relative):
    part = Path(relative)
    if part.is_absolute() or not part.parts or ".." in part.parts:
        raise ValueError("artifact path escapes its fixed root")
    return root / part


def regular(path):
    for item in (path, *path.parents):
        if item.is_symlink():
            raise ValueError("symlink in audited path")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 1024**3:
        raise ValueError("not a bounded regular artifact")


def raw_hash(path):
    regular(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(root):
    result = []
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("symlink in run inventory")
        if path.is_file():
            result.append(path.relative_to(root).as_posix())
    return sorted(result)


def ratio(a, b):
    return a / b if b else None


def overlap(a, b):
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[2], b[2]), min(a[3], b[3])
    common = max(right - left, 0) * max(bottom - top, 0)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - common
    return common / union if union > 0 else 0.0


def match_objects(predictions, references, confidence=0.25, threshold=0.5):
    """Independent per-frame confidence-ordered, one-to-one IoU matching."""
    remaining = set(range(len(references)))
    result = {}
    for index in sorted(range(len(predictions)), key=lambda i: (-predictions[i]["confidence"], i)):
        pred = predictions[index]
        if pred["confidence"] < confidence:
            continue
        options = [j for j in remaining if references[j]["class_id"] == pred["class_id"]]
        if not options:
            continue
        best = min(options, key=lambda j: (-overlap(pred["bbox"], references[j]["bbox"]), j))
        if overlap(pred["bbox"], references[best]["bbox"]) >= threshold:
            remaining.remove(best)
            result[index] = references[best]["object_id"]
    return result


def spatial_pairs(predictions):
    """Construct a bipartite geometry graph; accept only degree-one endpoints."""
    bodies = [
        i
        for i, p in enumerate(predictions)
        if p["class_id"] == "player" and p["confidence"] >= 0.25
    ]
    captions = [
        i
        for i, p in enumerate(predictions)
        if p["class_id"] == "actor_caption" and p["confidence"] >= 0.25
    ]
    edges = []
    for p in bodies:
        body = predictions[p]["bbox"]
        center = (body[0] + body[2]) / 2
        for c in captions:
            caption = predictions[c]["bbox"]
            gap = caption[1] - body[3]
            if (
                -2 <= gap <= 32
                and caption[0] <= center <= caption[2]
                and abs((caption[0] + caption[2]) / 2 - center) <= 0.75 * (body[2] - body[0])
            ):
                edges.append((p, c))
    body_degree = Counter(p for p, _ in edges)
    caption_degree = Counter(c for _, c in edges)
    return [(p, c) for p, c in edges if body_degree[p] == caption_degree[c] == 1]


def count_metrics(tp, fp, fn):
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "ground_truth": tp + fn,
        "predictions": tp + fp,
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
    }


def projection_document(
    collection_manifest,
    assignment_sha,
    collection_sha,
    reference,
    annotation,
    source,
    selected,
):
    document = copy.deepcopy(annotation)
    sequences = [row["source_sequence"] for row in selected]
    selected_set = set(sequences)
    for frame in document["frames"]:
        frame["split"] = "evaluation" if frame["source_sequence"] in selected_set else "excluded"
    projected_sha = hashlib.sha256(encoded(document) + b"\n").hexdigest()
    original_frames = {frame["source_sequence"]: frame for frame in annotation["frames"]}
    split = selected[0]["split"]
    projection = {
        "schema_version": 1,
        "kind": "recording_reference_projection",
        "algorithm_version": "recording-reference-projection-v1",
        "scope": "development",
        "purpose": "development_validation" if split == "val" else "development_diagnostic",
        "reference_id": reference["reference_id"],
        "reference_kind": reference["kind"],
        "source_sha256": source["source_sha256"],
        "session_id": source["session_id"],
        "region": annotation["region"],
        "source_manifest_sha256": annotation["manifest_sha256"],
        "source_manifest_file_sha256": reference["source_manifest_file_sha256"],
        "original_annotations_sha256": reference["annotations_sha256"],
        "projected_annotations": "projected-annotations.json",
        "projected_annotations_sha256": projected_sha,
        "collection_manifest_sha256": collection_sha,
        "assignment_sha256": assignment_sha,
        "previous_use": reference["previous_use"],
        "group_id": selected[0]["group_id"],
        "experiment_split": split,
        "selected_source_sequences": sequences,
        "frame_uses": [
            {
                "source_sequence": seq,
                "original_split": original_frames[seq]["split"],
                "experiment_split": split,
            }
            for seq in sequences
        ],
        "independent_session_evaluation": False,
    }
    return projection, document


def screening(metrics, minimum):
    values = {}
    for category in CLASSES:
        for measure in ("precision", "recall"):
            values[f"{category}/{measure}"] = metrics["class_metrics_on_complete_frames"][category][
                "micro"
            ][measure]
    for measure in ("precision", "recall"):
        values[f"complete_pairs/{measure}"] = metrics["pair_metrics_on_complete_frames"][measure]
    checks = {
        key: {
            "value": value,
            "minimum": minimum,
            "passed": type(value) in (int, float) and math.isfinite(value) and value >= minimum,
        }
        for key, value in values.items()
    }
    return {
        "scope": "previously exposed development validation screening only",
        "checks": checks,
        "passed": all(row["passed"] for row in checks.values()),
        "deployment_promoted": False,
        "identity_acceptance_established": False,
        "independent_session_evaluation": False,
    }


def aggregate(metrics):
    classes = {}
    for category in CLASSES:
        counts = {
            key: sum(row["classes"][category][key] for row in metrics) for key in ("tp", "fp", "fn")
        }
        tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
        classes[category] = {
            "micro": {
                **counts,
                "precision": tp / (tp + fp) if tp + fp else None,
                "recall": tp / (tp + fn) if tp + fn else None,
            }
        }
    pairs = {
        key: sum(row["complete_pairs"][key] for row in metrics)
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
        "reviewed_roi_views": sum(len(row["reviewed_source_sequences"]) for row in metrics),
        "class_metrics_on_complete_frames": classes,
        "pair_metrics_on_complete_frames": pairs,
        "aggregation": (
            "sum TP/FP/FN and pair counts across every registered reference; no new matching"
        ),
        "identity_verified": False,
        "independent_session_evaluation": False,
    }


@contextmanager
def no_native_imports():
    """Fail on project/native imports even when an installed module is cached."""
    original, dynamic = builtins.__import__, importlib.import_module
    forbidden = {"maple_vision", "torch", "ultralytics", "onnx", "onnxruntime", "cv2"}
    attempts = []

    def check(name):
        if name.split(".")[0] in forbidden:
            attempts.append(name)
            raise RuntimeError("saved-result audit attempted a forbidden project/native import")

    def imported(name, *args, **kwargs):
        check(name)
        return original(name, *args, **kwargs)

    def imported_dynamic(name, *args, **kwargs):
        check(name)
        return dynamic(name, *args, **kwargs)

    builtins.__import__, importlib.import_module = imported, imported_dynamic
    try:
        yield attempts
    finally:
        builtins.__import__, importlib.import_module = original, dynamic


def position_geometry(width, height, slot):
    if any(type(n) is not int or not 1 <= n <= 320 for n in (width, height)) or slot not in SLOTS:
        raise ValueError("position geometry needs a bounded integer ROI and registered slot")
    horizontal = 0 if slot == "center" else (-32 if slot in ("nw", "sw") else 32)
    vertical = 0 if slot == "center" else (-32 if slot in ("nw", "ne") else 32)
    left = min(320 - width, max(0, (320 - width) // 2 + horizontal))
    top = min(320 - height, max(0, (320 - height) // 2 + vertical))
    content = [left, top, left + width, top + height]
    return {
        "original_width": width,
        "original_height": height,
        "canvas_width": 320,
        "canvas_height": 320,
        "model_width": 512,
        "model_height": 512,
        "pad_left": left,
        "pad_top": top,
        "pad_right": 320 - width - left,
        "pad_bottom": 320 - height - top,
        "content_rect": content,
        "model_content_rect": [n * 1.6 for n in content],
        "effective_pad_x": left * 1.6,
        "effective_pad_y": top * 1.6,
        "scale_numerator": 8,
        "scale_denominator": 5,
        "scale_x": 1.6,
        "scale_y": 1.6,
        "outside_region_observed": False,
        "slot_id": slot,
    }


def fraction_targets(objects, region, slot):
    """Use original integer boxes and rational arithmetic, without a project projection."""
    left, top, right, bottom = region
    geometry = position_geometry(right - left, bottom - top, slot)
    result = []
    for obj in objects:
        x1, y1, x2, y2 = obj["bbox"]
        if any(type(n) is not int for n in obj["bbox"]) or not (
            left <= x1 < x2 <= right and top <= y1 < y2 <= bottom
        ):
            raise ValueError("original integer box is outside its reviewed ROI")
        native = [
            x1 - left + geometry["pad_left"],
            y1 - top + geometry["pad_top"],
            x2 - left + geometry["pad_left"],
            y2 - top + geometry["pad_top"],
        ]
        normalized = [
            Fraction(native[0] + native[2], 640),
            Fraction(native[1] + native[3], 640),
            Fraction(native[2] - native[0], 320),
            Fraction(native[3] - native[1], 320),
        ]
        result.append(
            {
                "object_id": obj["object_id"],
                "class_id": obj["class_id"],
                "class_index": CLASSES.index(obj["class_id"]),
                "source_bbox": obj["bbox"],
                "canonical_bbox": [float(Fraction(n * 8, 5)) for n in native],
                "normalized_xywh": [float(n) for n in normalized],
            }
        )
    return result


def array_sha(values):
    return hashlib.sha256(np.ascontiguousarray(values, dtype="<f4").tobytes()).hexdigest()


def loss_target_hashes(selected_targets):
    classes, boxes, indices = [], [], []
    for index, targets in enumerate(selected_targets):
        for target in targets:
            classes.append([target["class_index"]])
            boxes.append(target["normalized_xywh"])
            indices.append(index)
    return {
        "cls_sha256": array_sha(classes),
        "bboxes_sha256": array_sha(boxes),
        "batch_idx_sha256": array_sha(indices),
    }


def verify_position_schedule(pipeline, variants, targets, *, epochs=200, batch=4):
    """Reconstruct every observed batch from base identity, epoch and rational targets."""
    bases = pipeline["base_loader_order"]["train"]
    if len(set(bases)) != len(bases) or not bases:
        raise ValueError("training base inventory is empty or repeated")
    indexed = {(v["base_sample_id"], v["slot_id"]): v for v in variants}
    if len(indexed) != len(variants):
        raise ValueError("position variants repeat a base/slot")
    rows = pipeline["training_schedule"]
    batches = math.ceil(len(bases) / batch)
    if len(rows) != epochs * batches or encoded(rows) != encoded(
        pipeline["model_entry_training_schedule"]
    ):
        raise ValueError("measured preprocess/model-entry schedule is incomplete or differs")
    frequencies = Counter()
    for epoch in range(epochs):
        seen = []
        for b in range(batches):
            index = epoch * batches + b
            row = rows[index]
            ids = row["base_sample_ids"]
            if not isinstance(ids, list) or len(ids) != min(batch, len(bases) - b * batch):
                raise ValueError("measured batch size differs from base sampling")
            slots = [SLOTS[(epoch + int(sid[:8], 16)) % 5] for sid in ids]
            chosen = [indexed[(sid, slot)] for sid, slot in zip(ids, slots, strict=True)]
            expected = {
                "epoch_index": epoch,
                "batch_index": b,
                "global_batch_index": index,
                "optimizer_updates_before": index,
                "base_sample_ids": ids,
                "slot_ids": slots,
                "variant_sample_ids": [v["variant_id"] for v in chosen],
                "image_sha256s": [v["image_sha256"] for v in chosen],
                "float32_chw_sha256s": [v["float32_tensor_sha256"] for v in chosen],
                **loss_target_hashes([targets[v["variant_id"]] for v in chosen]),
            }
            if encoded(row) != encoded(expected):
                raise ValueError("actual slot, tensor, loss targets or optimizer sequence differs")
            seen.extend(ids)
            frequencies.update(zip(ids, slots, strict=True))
        if Counter(seen) != Counter(bases):
            raise ValueError("epoch omitted or repeated an original base frame")
    actual_order = [
        {"epoch_index": r["epoch_index"], "base_sample_ids": r["base_sample_ids"]} for r in rows
    ]
    if pipeline["training_base_batch_order_sha256"] != digest(actual_order):
        raise ValueError("measured base batch order digest differs")
    canonical_schedule = [
        {
            "epoch_index": epoch,
            "selections": [
                {
                    "base_sample_id": sid,
                    "slot_id": SLOTS[(epoch + int(sid[:8], 16)) % 5],
                    "variant_id": indexed[(sid, SLOTS[(epoch + int(sid[:8], 16)) % 5])][
                        "variant_id"
                    ],
                }
                for sid in bases
            ],
        }
        for epoch in range(epochs)
    ]
    return {
        "epochs": epochs,
        "batches": len(rows),
        "exposures": sum(frequencies.values()),
        "base_count": len(bases),
        "slot_observations": sorted(frequencies.values()),
        "epoch_slot_schedule_sha256": digest(canonical_schedule),
        "actual_base_batch_order_sha256": digest(actual_order),
        "loss_target_hashes_recomputed_from_original_integer_boxes": True,
    }


class Audit:
    def __init__(self, root, run, protocol_path, protocol_sha, summary_sha):
        self.root, self.run = root, run
        self.protocol_path, self.protocol_sha = protocol_path, protocol_sha
        self.notified_summary_sha = summary_sha
        self.read_hashes, self.failures, self.checks = {}, [], 0
        self.initial_inventory = inventory(run)
        self.initial_code_sha = raw_hash(Path(__file__))
        self.result = {
            "schema_version": 1,
            "kind": "independent_saved_position_candidate_result_audit",
            "created_at_utc": datetime.now(UTC).isoformat(),
            "completed_result_notification_received": True,
            "project_modules_imported": False,
            "training_runs_performed_by_audit": 0,
            "model_inference_calls_performed_by_audit": 0,
            "export_calls_performed_by_audit": 0,
            "checkpoint_or_onnx_loaded_by_audit": False,
            "old_experiments_reexecuted": False,
            "original_mp4_redecoded_by_audit": False,
            "deployment_promoted": False,
            "identity_acceptance_established": False,
            "independent_session_evaluation": False,
            "client_task_acceptance_established": False,
            "adapted_arithmetic_source_sha256": ADAPTED_ARITHMETIC_SOURCE_SHA256,
        }

    def frozen_checkout(self):
        identity = subprocess.check_output(
            ["git", "-C", str(self.root), "rev-parse", "HEAD", "HEAD^{tree}"], text=True
        ).splitlines()
        implementation = self.protocol["implementation"]
        self.equal(
            "frozen_git_identity", identity, [implementation["commit"], implementation["tree"]]
        )
        self.equal("registered_clean_checkout", implementation["clean"], True)
        self.equal(
            "frozen_checkout_remains_clean",
            subprocess.check_output(
                ["git", "-C", str(self.root), "status", "--porcelain", "--untracked-files=all"],
                text=True,
            ),
            "",
        )
        self.file_map("frozen_implementation", implementation["files_sha256"], self.root)

    def bound_file(self, item, *, local=False):
        if set(item) != {"path", "sha256"}:
            raise ValueError("bound evidence needs exactly path and sha256")
        path = Path(item["path"]) if local else joined(self.root, item["path"])
        if local and (not path.is_absolute() or ".." in path.parts):
            raise ValueError("local evidence needs a fixed absolute path")
        self.equal("bound_evidence_sha256", self.sha(path), item["sha256"])
        return path

    def provenance(self):
        self.protocol = p = self.document(self.protocol_path)
        self.equal(
            "explicit_registered_protocol_sha256", self.sha(self.protocol_path), self.protocol_sha
        )
        self.summary = summary = self.document(self.run / "summary.json")
        self.start = start = self.document(self.run / "attempt-start.json")
        self.receipt = receipt = self.document(self.run / "training-receipt.json")
        self.equal(
            "completion_notice_summary_sha256",
            self.sha(self.run / "summary.json"),
            self.notified_summary_sha,
        )
        self.equal("protocol_kind", p["kind"], "recording_position_candidate_protocol")
        self.equal("result_kind", summary["kind"], "position_candidate_result")
        self.equal("attempt_kind", start["kind"], "position_candidate_attempt")
        self.equal("receipt_kind", receipt["kind"], "position_candidate_training_receipt")
        self.equal("completed_result", summary["status"], "completed")
        self.equal(
            "registered_output", p["registered_output"], "collection-work/position-candidate-v5-run"
        )
        self.equal(
            "actual_registered_destination", self.run, self.root.parent / p["registered_output"]
        )
        self.equal("one_registered_candidate", p["candidate_count"], 1)
        for key in (
            "parameter_search_planned",
            "post_result_reference_changes_allowed",
            "automatic_retry_permitted",
            "test_set_scoring_planned",
            "model_promotion_planned",
            "independent_session_evaluation",
        ):
            self.equal("registered_boundary/" + key, p[key], False)
        for key in (
            "deployment_promoted",
            "independent_session_evaluation",
            "identity_acceptance_established",
            "full_scene_accuracy_established",
        ):
            self.equal("result_boundary/" + key, summary[key], False)
        self.equal("no_client_execution", summary["real_client_execution"], "none")
        self.equal("new_contract", summary["input_contract"], CONTRACT)
        self.equal("exact_input_spec", p["input_spec"], INPUT_SPEC)
        self.equal("one_actual_fit", summary["real_candidate_training_attempts"], 1)
        self.equal("one_actual_export", summary["export_attempts"], 1)
        self.equal("start_status", start["status"], "started")
        for key in ("real_candidate_training_attempts", "export_attempts"):
            self.equal("before_first_call/" + key, start[key], 0)
        self.equal("before_first_stage", start["completed_stages"], [])
        self.equal("receipt_one_fit", receipt["real_candidate_training_attempts"], 1)
        self.equal("receipt_no_quality_claim", receipt["quality_acceptance_claimed"], False)
        self.equal("start_time_preserved", start["started_at"], summary["started_at"])
        times = [
            datetime.fromisoformat(value)
            for value in (
                p["frozen_before_real_training_utc"],
                start["started_at"],
                summary["completed_at"],
            )
        ]
        self.require("chronological_registration_and_completion", times[0] <= times[1] <= times[2])
        self.frozen_checkout()
        fixed = {
            key: p[key]
            for key in (
                "bindings_sha256",
                "implementation",
                "runtime_versions",
                "input_spec",
                "comparison_baseline",
                "actor_comparison_baseline",
                "references",
                "legacy",
                "derived_contract",
                "architecture_audit",
                "engineering_acceptance",
                "input_audit",
            )
        }
        fixed.update(
            protocol_sha256=self.protocol_sha,
            collection_manifest_sha256=p["collection"]["manifest_sha256"],
            assignment_sha256=p["collection"]["assignment_sha256"],
            canonical_input_manifest_sha256=p["collection"]["canonical_input_manifest_sha256"],
        )
        for document in (summary, start, receipt):
            self.equal("complete_frozen_proof", document["proof"], fixed)
        for key in (
            "references",
            "derived_contract",
            "comparison_baseline",
            "actor_comparison_baseline",
        ):
            if key != "references":
                self.equal("result_bound_" + key, summary[key], p[key])
        baseline = p["comparison_baseline"]
        prior = self.document(self.bound_file(baseline["protocol"]))
        self.bound_file(baseline["summary"])
        self.previous_center = self.document(self.bound_file(baseline["canonical_inputs"]))
        self.equal("unchanged_references", p["references"], prior["references"])
        self.equal("unchanged_inference", p["inference"], prior["inference"])
        self.equal("unchanged_screening_and_denominators", p["evaluation"], prior["evaluation"])
        self.equal(
            "fixed_inference",
            p["inference"],
            {"confidence": 0.25, "match_iou": 0.5, "nms_iou": 0.45, "pairing_config": PAIR_CONFIG},
        )
        self.equal("fixed_screen_minimum", p["evaluation"]["screening_minimum"], 0.9)
        for key in (
            "frames",
            "split_frames",
            "class_counts",
            "manifest_sha256",
            "assignment_sha256",
        ):
            self.equal(
                "unchanged_collection/" + key, p["collection"][key], prior["collection"][key]
            )
        self.equal(
            "unchanged_200_epoch_training",
            p["training"],
            {
                **prior["training"],
                "input_contract": CONTRACT,
            },
        )
        fresh = p["actor_comparison_baseline"]
        self.bound_file(fresh["protocol"])
        historical = self.document(self.bound_file(fresh["summary"]))
        self.bound_file(fresh["actor_selection"])
        self.equal("saved_fresh_baseline_only", fresh["saved_result_only"], True)
        self.equal("old_model_not_rerun", fresh["old_model_rerun_planned"], False)
        self.equal(
            "saved_fresh_baseline_post_anchor",
            {
                key: historical["strictly_after_anchor"][key]
                for key in ("visible", "correct_target_frames", "uncertain")
            },
            {"visible": 48, "correct_target_frames": 1, "uncertain": 25},
        )
        for ref in [*p["references"], p["legacy"]]:
            for key in (
                "annotations",
                "source_manifest",
                "candidate_labels",
                "actor_labels",
                "actor_selection",
            ):
                if key in ref:
                    self.bound_file(ref[key])
        for key in ("architecture_script", "input_audit_script"):
            self.bound_file(p[key])
        self.bound_file(p["training"]["config"])
        for key in ("architecture_audit", "engineering_acceptance", "input_audit"):
            self.bound_file(p[key], local=True)
        self.require(
            "no_preserved_failed_run_marker",
            not any(
                name.endswith(("attempt-failure.json", "training-failure.json"))
                for name in self.initial_inventory
            ),
        )
        self.equal(
            "exact_saved_run_inventory",
            self.initial_inventory,
            sorted([*summary["files_sha256"], "summary.json"]),
        )
        self.file_map("all_summary_artifacts", summary["files_sha256"], self.run)
        self.file_map("all_pre_evaluation_artifacts", receipt["files_sha256"], self.run)
        self.expected_stages = [
            name
            for ref in p["references"]
            for name in (ref["reference_id"] + "/track", ref["reference_id"] + "/benchmark")
        ]
        self.expected_stages += ["legacy/track", "legacy/candidates", "legacy/actor"]
        self.equal(
            "completed_stage_order",
            summary["completed_stages"],
            ["prepare", "training", "export", *self.expected_stages],
        )
        self.equal("frozen_stage_count", len(self.expected_stages), 53)
        self.result["provenance"] = {
            "protocol_sha256": self.protocol_sha,
            "summary_sha256": self.notified_summary_sha,
            "implementation": p["implementation"],
            "training_attempts": 1,
            "export_attempts": 1,
            "failed_attempt_markers_present": False,
        }

    def source_phases(self):
        gate = self.document(self.bound_file(self.protocol["engineering_acceptance"], local=True))
        for key, expected in {
            "passed": True,
            "total_synthetic_training_invocations": 2,
            "total_synthetic_optimizer_steps": 20,
            "total_export_invocations": 2,
            "total_onnx_calls": {"export_zero": 2, "val_center": 2},
            "real_recording_training_invocations": 0,
        }.items():
            self.equal("engineering_history/" + key, gate[key], expected)
        current = {
            name: value
            for name, value in self.protocol["implementation"]["files_sha256"].items()
            if name.startswith("src/maple_vision/") and name.endswith(".py")
        }
        self.equal("engineering_current_source_phase", gate["source_files_sha256"], current)
        change = self.document(self.bound_file(gate["export_only_source_change"], local=True))
        before = self.document(self.bound_file(change["before_inventory"], local=True))[
            "source_files_sha256"
        ]
        after = self.document(self.bound_file(change["after_inventory"], local=True))[
            "source_files_sha256"
        ]
        self.equal("engineering_fit_phase_preserved", before, gate["training_source_files_sha256"])
        self.equal("engineering_export_phase_preserved", after, current)
        self.equal("same_source_inventory", set(before), set(after))
        self.equal(
            "single_export_repair_file",
            sorted(k for k in before if before[k] != after[k]),
            ["src/maple_vision/training.py"],
        )
        trees = [
            ast.parse(self.raw(self.bound_file(change[key], local=True)).decode())
            for key in ("before_file", "after_file")
        ]
        exports = []
        for tree in trees:
            functions = [
                n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "export_yolo"
            ]
            self.equal("one_export_function_in_each_phase", len(functions), 1)
            exports.append(ast.dump(functions[0], include_attributes=False))
            tree.body.remove(functions[0])
        self.require("export_function_changed", exports[0] != exports[1])
        added = 0
        for node in list(trees[1].body):
            if isinstance(node, ast.ImportFrom) and node.module == "tempfile" and node.level == 0:
                selected = [
                    a for a in node.names if a.name == "TemporaryDirectory" and a.asname is None
                ]
                added += len(selected)
                node.names = [a for a in node.names if a not in selected]
                if not node.names:
                    trees[1].body.remove(node)
        self.equal("sole_added_temporary_directory_import", added, 1)
        self.equal(
            "training_and_other_definitions_unchanged_by_export_repair",
            ast.dump(trees[0], include_attributes=False),
            ast.dump(trees[1], include_attributes=False),
        )
        for key in ("failed_attempt", "failed_export_attempt"):
            self.equal("engineering_failed_receipt_retained/" + key, gate[key]["preserved"], True)
            self.bound_file(gate[key]["diagnosis"], local=True)
        self.result["engineering_source_phases"] = {
            "successful_fit_phase_preserved": True,
            "export_only_change_checked_by_ast": True,
            "total_synthetic_fits": 2,
            "total_synthetic_optimizer_updates": 20,
            "total_engineering_exports": 2,
            "failed_attempts_retained": True,
            "current_real_candidate_uses_frozen_repaired_source": True,
        }

    def inputs_and_training(self):
        p = self.protocol
        training_root = self.run / "training"
        snapshot, canonical = training_root / "input_snapshot", training_root / "project_inputs"
        source = self.document(snapshot / "manifest.json")
        derived = self.document(canonical / "manifest.json")
        self.training = training = self.document(training_root / "training.json")
        pipeline, progress = training["input_pipeline"], training["training_progress"]
        for path, expected in (
            (snapshot / "manifest.json", p["collection"]["manifest_sha256"]),
            (snapshot / "assignment.json", p["collection"]["assignment_sha256"]),
            (canonical / "manifest.json", p["collection"]["canonical_input_manifest_sha256"]),
        ):
            self.equal("fixed_private_input_bytes", self.sha(path), expected)
        self.equal("schema2_position_inputs", derived["schema_version"], 2)
        self.equal("position_input_contract", derived["contract"], CONTRACT)
        self.equal("position_input_spec", derived["input_spec"], INPUT_SPEC)
        self.equal(
            "unchanged_center_base_records", derived["samples"], self.previous_center["samples"]
        )
        self.equal(
            "whole_original_sample_inventory",
            [s["sample_id"] for s in derived["samples"]],
            [s["sample_id"] for s in source["samples"]],
        )
        self.equal("exact_base_count", len(derived["samples"]), 32)
        self.equal("exact_variant_count", len(derived["variants"]), 120)
        self.equal(
            "variant_statistics",
            derived["variant_statistics"],
            {
                "base_frames": 32,
                "variant_frames": 120,
                "split_variant_frames": {"train": 110, "val": 10},
                "stored_image_frames": 152,
            },
        )
        for key in ("references", "source_groups", "statistics", "omitted_frames"):
            self.equal("original_input_metadata/" + key, derived[key], source[key])
            self.equal("historical_input_metadata/" + key, derived[key], self.previous_center[key])
        for base, manifest in ((snapshot, source), (canonical, derived)):
            self.equal(
                "data_yaml_bytes", self.sha(base / "data.yaml"), manifest["data_yaml_sha256"]
            )
            for sample in manifest["samples"]:
                for key in ("image", "label"):
                    self.equal(
                        "saved_input/" + key,
                        self.sha(joined(base, sample[key])),
                        sample[key + "_sha256"],
                    )
        references = {r["reference_id"]: r for r in source["references"]}
        originals = {r["sample_id"]: r for r in source["samples"]}
        reviews = {}
        for rid, reference in references.items():
            for key, digest_key in (
                ("annotations", "annotations_sha256"),
                ("source_manifest", "source_manifest_file_sha256"),
                ("dataset_manifest", "dataset_manifest_sha256"),
            ):
                if reference[key] is not None:
                    self.equal(
                        "original_reference/" + key,
                        self.sha(joined(snapshot, reference[key])),
                        reference[digest_key],
                    )
            if reference["annotations"] is not None:
                reviews[rid] = {
                    r["source_sequence"]: r
                    for r in self.document(joined(snapshot, reference["annotations"]))["frames"]
                }
        order = {
            split: [
                r["sample_id"]
                for r in sorted(derived["samples"], key=lambda row: row["image"])
                if r["split"] == split
            ]
            for split in ("train", "val")
        }
        self.equal("unchanged_base_filename_order", derived["base_loader_order"], order)
        self.equal("base_order_digest", derived["base_loader_order_sha256"], digest(order))
        self.equal(
            "train_val_base_counts", {k: len(v) for k, v in order.items()}, {"train": 22, "val": 10}
        )
        self.equal("observed_loader_base_order", pipeline["base_loader_order"], order)
        self.equal(
            "observed_loader_base_order_hash", pipeline["base_loader_order_sha256"], digest(order)
        )
        metadata = {r["base_sample_id"]: r for r in derived["base_samples"]}
        by_base = {r["sample_id"]: r for r in derived["samples"]}
        variants = {(r["base_sample_id"], r["slot_id"]): r for r in derived["variants"]}
        self.equal("unique_base_metadata", len(metadata), 32)
        self.equal("unique_variant_base_slots", len(variants), 120)
        expected_keys = {
            (sid, slot)
            for split, bases in order.items()
            for sid in bases
            for slot in (SLOTS if split == "train" else ("center",))
        }
        self.equal("all_declared_base_slots", set(variants), expected_keys)
        expected_files = {"manifest.json", "data.yaml"}
        numeric_targets, input_witnesses = {}, {}
        audited = self.document(self.bound_file(p["input_audit"], local=True))
        self.equal(
            "independent_input_audit_kind",
            audited["kind"],
            "recording_position_inputs_independent_audit",
        )
        self.equal("independent_input_source_unchanged", audited["source_unchanged"], True)
        self.equal("independent_input_derived_unchanged", audited["derived_unchanged"], True)
        self.equal(
            "independent_input_audit_manifest",
            audited["canonical_input_manifest_sha256"],
            self.sha(canonical / "manifest.json"),
        )
        audit_variants = {r["variant_id"]: r for r in audited["variants"]}
        self.equal(
            "independent_input_audit_variant_inventory",
            set(audit_variants),
            {r["variant_id"] for r in variants.values()},
        )
        for sid, base in by_base.items():
            original, meta = originals[sid], metadata[sid]
            review = reviews[base["reference_id"]][base["source_sequence"]]
            self.equal("complete_original_review", meta["source_review"], review)
            self.equal(
                "original_review_sha",
                meta["source_review_sha256"],
                hashlib.sha256(encoded(review) + b"\n").hexdigest(),
            )
            self.equal(
                "original_annotation_sha",
                meta["source_annotation_sha256"],
                references[base["reference_id"]]["annotations_sha256"],
            )
            self.equal(
                "complete_original_detection_classes", set(review["complete_classes"]), set(CLASSES)
            )
            self.equal(
                "source_png_sha",
                self.sha(joined(snapshot, original["source_image"])),
                original["source_image_sha256"],
            )
            with Image.open(
                io.BytesIO(self.raw(joined(snapshot, original["source_image"])))
            ) as image:
                full = image.convert("RGB")
                self.equal(
                    "full_source_rgb",
                    hashlib.sha256(full.tobytes()).hexdigest(),
                    original["source_rgb_sha256"],
                )
                crop = full.crop(base["region"])
            with Image.open(io.BytesIO(self.raw(joined(snapshot, original["image"])))) as image:
                self.equal(
                    "original_roi_crop_pixels", image.convert("RGB").tobytes(), crop.tobytes()
                )
            slots = SLOTS if base["split"] == "train" else ("center",)
            self.equal("ordered_base_slot_inventory", meta["slot_ids"], list(slots))
            placements, rgbs, ids = set(), set(), []
            for slot in slots:
                item = variants[(sid, slot)]
                vid = item["variant_id"]
                ids.append(vid)
                geometry = position_geometry(crop.width, crop.height, slot)
                self.equal("integer_padding_geometry", item["transform"], geometry)
                self.equal(
                    "contract_bound_variant_id",
                    vid,
                    digest(
                        {
                            "input_spec": INPUT_SPEC,
                            "base_sample_id": sid,
                            "slot_id": slot,
                            "transform": geometry,
                        }
                    ),
                )
                self.equal("variant_sample_id", item["sample_id"], vid)
                for key in IDENTITY_FIELDS:
                    if key != "sample_id":
                        self.equal("variant_preserved_" + key, item[key], base[key])
                for key in ("source_review_sha256", "source_annotation_sha256"):
                    self.equal("variant_preserved_" + key, item[key], meta[key])
                canvas = Image.new("RGB", (320, 320), (114, 114, 114))
                canvas.paste(crop, (geometry["pad_left"], geometry["pad_top"]))
                resized = canvas.resize((512, 512), Image.Resampling.BILINEAR)
                with Image.open(io.BytesIO(self.raw(joined(canonical, item["image"])))) as image:
                    self.equal("saved_model_rgb_dimensions", list(image.size), [512, 512])
                    self.equal(
                        "saved_model_rgb_bytes", image.convert("RGB").tobytes(), resized.tobytes()
                    )
                rgb = np.asarray(resized, dtype=np.uint8)
                tensor = np.ascontiguousarray(
                    rgb.transpose(2, 0, 1), dtype=np.float32
                ) / np.float32(255)
                hashes = {
                    "image_sha256": self.sha(joined(canonical, item["image"])),
                    "image_rgb_sha256": hashlib.sha256(resized.tobytes()).hexdigest(),
                    "canvas_rgb_sha256": hashlib.sha256(canvas.tobytes()).hexdigest(),
                    "float32_tensor_sha256": hashlib.sha256(tensor.tobytes()).hexdigest(),
                    "label_sha256": self.sha(joined(canonical, item["label"])),
                }
                for key, value in hashes.items():
                    self.equal("rebuilt_" + key, item[key], value)
                    self.equal("independent_input_audit_" + key, audit_variants[vid][key], value)
                expected = fraction_targets(review["objects"], base["region"], slot)
                self.equal("all_original_target_count", len(item["targets"]), len(expected))
                self.equal("declared_object_count", item["objects"], len(expected))
                for actual, target in zip(item["targets"], expected, strict=True):
                    for key in ("object_id", "class_id", "class_index", "source_bbox"):
                        self.equal("original_target_" + key, actual[key], target[key])
                    for key, tolerance in (("canonical_bbox", 1e-12), ("normalized_xywh", 2e-15)):
                        self.require(
                            "rational_projection/" + key,
                            len(actual[key]) == 4
                            and all(
                                type(a) in (int, float)
                                and math.isfinite(a)
                                and abs(a - b) <= tolerance
                                for a, b in zip(actual[key], target[key], strict=True)
                            ),
                        )
                label_rows = [
                    [float(n) for n in line.split()]
                    for line in self.raw(joined(canonical, item["label"])).decode().splitlines()
                ]
                self.equal("all_serialized_target_rows", len(label_rows), len(expected))
                self.equal(
                    "loss_float32_from_original_rationals",
                    array_sha(label_rows),
                    array_sha([[t["class_index"], *t["normalized_xywh"]] for t in expected]),
                )
                numeric_targets[vid] = expected
                input_witnesses[item["image"]] = {
                    **{k: item[k] for k in IDENTITY_FIELDS},
                    "base_sample_id": sid,
                    "variant_id": vid,
                    "slot_id": slot,
                    "image_sha256": hashes["image_sha256"],
                    "rgb_sha256": hashes["image_rgb_sha256"],
                    "float32_chw_sha256": hashes["float32_tensor_sha256"],
                }
                expected_files.update((item["image"], item["label"]))
                placements.add((geometry["pad_left"], geometry["pad_top"]))
                rgbs.add(hashes["image_rgb_sha256"])
                if slot == "center":
                    for key in (
                        "image_sha256",
                        "label_sha256",
                        "image_rgb_sha256",
                        "canvas_rgb_sha256",
                    ):
                        self.equal("center_bytes_unchanged", base[key], hashes[key])
            self.equal("ordered_variant_ids", meta["variant_ids"], ids)
            self.equal("honest_distinct_placements", meta["distinct_transforms"], len(placements))
            self.equal("honest_distinct_rgb", meta["distinct_rgb"], len(rgbs))
            expected_files.update((base["image"], base["label"]))
        self.equal("complete_materialized_inventory", inventory(canonical), sorted(expected_files))
        self.equal("trained_status", training["status"], "trained")
        for key, value in {
            "dataset_manifest_sha256": p["collection"]["manifest_sha256"],
            "assignment_sha256": p["collection"]["assignment_sha256"],
            "model_config_sha256": p["training"]["config"]["sha256"],
            "class_names": list(CLASSES),
        }.items():
            self.equal("actual_training_binding/" + key, training[key], value)
        self.equal(
            "exact_derived_input_receipt",
            training["derived_inputs"],
            {
                **derived,
                "validated": True,
                "manifest_sha256": self.sha(canonical / "manifest.json"),
                "frames": 32,
                "split_frames": {"train": 22, "val": 10},
                "class_counts": p["collection"]["class_counts"],
                "omitted_canonical_views_materialized": False,
                "independent_session_evaluation": False,
            },
        )
        settings = {
            key: p["training"][key]
            for key in (
                "epochs",
                "image_size",
                "batch",
                "nominal_batch_size",
                "seed",
                "input_contract",
                "pretrained",
                "optimizer",
                "geometric_augmentation",
                "color_augmentation",
            )
        }
        settings.update(
            cpu_threads=2,
            device="cpu",
            learning_rate=0.001,
            checkpoint_selection="best_validation_fitness_within_fixed_epoch_budget",
        )
        self.equal("exact_training_settings", training["settings"], settings)
        self.equal("actual_progress_complete", progress["complete"], True)
        for key, value in {
            "epochs_completed": 200,
            "train_images": 22,
            "loader_batch_size": 4,
            "configured_batch_size": 4,
            "nominal_batch_size": 4,
            "accumulate": 1,
            "batches_per_epoch": 6,
            **dict.fromkeys(
                (
                    "optimizer_steps",
                    "microbatches_started",
                    "microbatches_completed",
                    "ema_updates",
                    "adamw_step_min",
                    "adamw_step_max",
                ),
                1200,
            ),
        }.items():
            self.equal("actual_native_progress/" + key, progress[key], value)
        expected_epochs = [
            {
                "epoch": e,
                "microbatches": 6,
                "optimizer_steps": 6,
                "ema_updates": 6,
                "accumulate": 1,
                "optimizer_steps_total": 6 * e,
                "ema_updates_total": 6 * e,
            }
            for e in range(1, 201)
        ]
        self.equal("all_200_actual_epoch_events", progress["epochs"], expected_epochs)
        self.equal("receipt_native_progress", self.receipt["training_progress"], progress)
        self.equal("receipt_native_input_pipeline", self.receipt["input_pipeline"], pipeline)
        for key, value in {
            "schema_version": 2,
            "contract": CONTRACT,
            "input_spec": INPUT_SPEC,
            "complete": True,
            "model_entry_pending": False,
            "model_entry_error": None,
            "measurement": "native_preprocess_and_model_entry",
            "image_shape_chw": [3, 512, 512],
            "image_dtype": "float32",
            "device": "cpu",
            "normalization": "numpy_float32_divide_float32_255",
            "train_target_measurement": "native_forward_batch_dictionary",
            "validation_target_measurement": "native_metric_batch",
            "target_array_encoding": "little_endian_float32_c_order",
            "epoch_validations": 200,
            "final_validations": 1,
            "training_epoch_images": {str(e): 22 for e in range(1, 201)},
            "derived_manifest_sha256": p["collection"]["canonical_input_manifest_sha256"],
            "source_collection_manifest_sha256": p["collection"]["manifest_sha256"],
            "assignment_sha256": p["collection"]["assignment_sha256"],
        }.items():
            self.equal("measured_input_pipeline/" + key, pipeline[key], value)
        for name, value in derived["implementation_sha256"].items():
            self.equal(
                "derived_phase_source_hash",
                self.sha(self.root / "src/maple_vision" / name),
                value,
            )
        self.equal(
            "native_runtime_implementation_source_hash",
            pipeline["implementation_sha256"],
            self.sha(self.root / "src/maple_vision/recording_canvas_runtime.py"),
        )
        for group in (derived, pipeline):
            for package, value in group["dependencies"].items():
                self.equal("frozen_native_package_version", value, p["runtime_versions"][package])
        self.equal(
            "all_model_entry_observations", pipeline["model_entry_stages"], pipeline["stages"]
        )
        expected_stages = {}
        for name, split, observations, batches in (
            ("train", "train", 40, 1200),
            ("epoch_validation", "val", 200, 400),
            ("final_validation", "val", 1, 2),
        ):
            samples = {
                key: {**row, "observations": observations}
                for key, row in input_witnesses.items()
                if row["split"] == split
            }
            expected_stages[name] = {
                "images": len(samples) * observations,
                "batches": batches,
                "samples": samples,
            }
        self.equal("all_preprocess_stages_independent", pipeline["stages"], expected_stages)
        self.equal(
            "actual_validation_metric_entry",
            pipeline["validation_target_stages"],
            {name: expected_stages[name] for name in ("epoch_validation", "final_validation")},
        )
        schedule = verify_position_schedule(pipeline, derived["variants"], numeric_targets)
        self.equal(
            "registered_slot_schedule",
            schedule["epoch_slot_schedule_sha256"],
            p["derived_contract"]["epoch_slot_schedule_sha256"],
        )
        self.equal("40_observations_each_base_slot", schedule["slot_observations"], [40] * 110)
        curve = [
            {key.strip(): value.strip() for key, value in row.items()}
            for row in csv.DictReader(
                io.StringIO(self.raw(training_root / "run/results.csv").decode())
            )
        ]
        self.equal(
            "200_saved_csv_epochs",
            [int(float(row["epoch"].strip())) for row in curve],
            list(range(1, 201)),
        )
        self.result["training"] = {
            "epochs": 200,
            "optimizer_steps": 1200,
            "train_exposures": 4400,
            "epoch_validation_images": 2000,
            "final_validation_images": 10,
            "schedule": schedule,
            "source_boxes_and_all_120_variant_pixels_rebuilt": True,
            "loss_target_hashes_independently_recomputed": True,
            "native_event_counts_are_saved_observations_not_newly_observed_by_audit": True,
            "validation_target_scope": (
                "saved metric-entry identity and counts; native tensors were not observed again"
            ),
        }

    def model(self):
        bundle = self.run / "model"
        self.model_manifest = manifest = self.document(bundle / "onnx-manifest.json")
        self.envelope = envelope = self.document(bundle / "recording-model.json")
        self.envelope_sha = self.sha(bundle / "recording-model.json")
        self.model_hash = model_hash = self.sha(bundle / "model.onnx")
        export = self.document(bundle / "export.json")
        best = self.sha(self.run / "training/run/weights/best.pt")
        last = self.sha(self.run / "training/run/weights/last.pt")
        self.equal(
            "strict_five_file_model_bundle",
            inventory(bundle),
            sorted(
                (
                    "model.onnx",
                    "onnx-manifest.json",
                    "recording-model.json",
                    "export.json",
                    "training.json",
                )
            ),
        )
        self.equal(
            "unchanged_bundled_training",
            self.sha(bundle / "training.json"),
            self.sha(self.run / "training/training.json"),
        )
        for value in (
            manifest["model_sha256"],
            export["model_sha256"],
            self.summary["model_sha256"],
            self.receipt["model_sha256"],
        ):
            self.equal("model_bytes_binding", value, model_hash)
        for value in (
            export["weights_sha256"],
            self.training["weights_sha256"],
            self.training["best_weights_sha256"],
        ):
            self.equal("selected_best_checkpoint_bytes", value, best)
        self.equal("last_checkpoint_bytes", self.training["last_weights_sha256"], last)
        self.equal(
            "raw_model_manifest",
            manifest,
            {
                "schema_version": 1,
                "model_sha256": model_hash,
                "class_names": list(CLASSES),
                "input_width": 512,
                "input_height": 512,
                "output_format": "raw_xywh",
                "scope": "authorized_recordings",
            },
        )
        self.equal(
            "schema2_model_envelope",
            envelope,
            {
                "schema_version": 2,
                "kind": "recording_canvas_model",
                "scope": "authorized_recordings",
                "contract": CONTRACT,
                "input_spec": INPUT_SPEC,
                "model": "model.onnx",
                "model_sha256": model_hash,
                "onnx_manifest": "onnx-manifest.json",
                "onnx_manifest_sha256": self.sha(bundle / "onnx-manifest.json"),
                "training_report": "training.json",
                "training_report_sha256": self.sha(bundle / "training.json"),
                "export_report": "export.json",
                "export_report_sha256": self.sha(bundle / "export.json"),
                "weights_sha256": best,
                "derived_manifest_sha256": self.protocol["collection"][
                    "canonical_input_manifest_sha256"
                ],
                "source_collection_manifest_sha256": self.protocol["collection"]["manifest_sha256"],
                "assignment_sha256": self.protocol["collection"]["assignment_sha256"],
                "input_pipeline_sha256": digest(self.training["input_pipeline"]),
            },
        )
        self.equal(
            "summary_envelope_sha",
            self.summary["recording_model_contract_sha256"],
            self.envelope_sha,
        )
        for key, value in {
            "status": "exported",
            "scope": "authorized_recordings",
            "class_names": list(CLASSES),
            "input_shape": [1, 3, 512, 512],
            "output_shape": [1, 6, 20480],
            "output_format": "raw_xywh",
            "opset": 17,
            "nms": False,
            "simplify": False,
            "smoke_inference": "passed",
            "model": "model.onnx",
            "manifest": "manifest.json",
        }.items():
            self.equal("export_contract/" + key, export[key], value)
        self.result["model"] = {
            "model_sha256": model_hash,
            "recording_model_contract_sha256": self.envelope_sha,
            "best_checkpoint_sha256": best,
            "last_checkpoint_sha256": last,
            "input_shape": export["input_shape"],
            "output_shape": export["output_shape"],
            "raw_bytes_hashed_only": True,
            "checkpoint_loaded": False,
            "export_smoke_reexecuted": False,
        }

    def position_detector_identity(self, rid, identity, reference):
        left, top, right, bottom = reference["region"]
        for key, value in {
            "schema_version": 2,
            "algorithm_version": "recording-region-canvas320-position-onnx-v1",
            "input_contract": CONTRACT,
            "input_spec": INPUT_SPEC,
            "canvas_transform": position_geometry(right - left, bottom - top, "center"),
            "recording_model_contract": self.envelope,
            "recording_model_contract_sha256": self.envelope_sha,
            "output_coordinates": "original_recording_pixels",
            "outside_region_observed": False,
            "identity_verified": False,
        }.items():
            self.equal(rid + "/position_detector/" + key, identity[key], value)

    def fresh_anchor(self):
        report, rows = self.track_reports["legacy"], self.tracks["legacy"]
        selection = self.document(self.bound_file(self.protocol["legacy"]["actor_selection"]))
        self.equal("fresh_anchor_schema", selection["schema_version"], 2)
        self.equal("fresh_anchor_initialization", selection["initialization"], INITIALIZATION)
        self.equal("fixed_selected_actor_confidence", selection["config"]["min_confidence"], 0.7)
        self.equal("fixed_anchor_sequence", selection["anchor"]["source_sequence"], 2231)
        analysis = report["actor_selection_analysis"]
        self.equal("fresh_analysis_schema", analysis["schema_version"], 2)
        self.equal(
            "fresh_identity_scope",
            analysis["identity_scope"],
            "explicit_anchor_fresh_epoch_then_uninterrupted_geometric_track",
        )
        events = [row["actor_initialization"] for row in rows if "actor_initialization" in row]
        self.equal("one_anchor_initialization_event", len(events), 1)
        self.equal("all_saved_initialization_events", analysis["initialization_events"], events)
        self.equal(
            "saved_initialization_events_digest",
            analysis["initialization_events_sha256"],
            digest(events),
        )
        selector_id = digest(
            {
                "algorithm_version": "geometric-selected-actor-v1",
                "anchor": selection["anchor"],
                "config": selection["config"],
                "state_config": report["state_config"],
                "initialization": INITIALIZATION,
            }
        )
        prior_invalidated = False
        for row in rows:
            belief, state = row["belief"], row["actor_selection"]
            observation = belief["observation"]
            self.equal("selection_current_belief", state["belief_sha256"], digest(belief))
            self.equal("selection_identity", state["selection_id"], selector_id)
            self.equal(
                "selection_source_sequence", state["source_sequence"], observation["sequence"]
            )
            self.equal("selection_epoch", state["epoch"], belief["epoch"])
            self.equal("selection_not_actionable", state["actionable"], False)
            self.equal("selection_owner_unverified", state["owner_identity_verified"], False)
            self.equal(
                "exact_anchor_event_presence",
                "actor_initialization" in row,
                row["source_sequence"] == 2231,
            )
            if prior_invalidated:
                self.equal("terminal_selection_failure_preserved", state["status"], "invalidated")
            if "actor_initialization" in row:
                event = row["actor_initialization"]
                before = event["before_belief"]
                for key, value in {
                    "schema_version": 1,
                    "kind": "recording_actor_anchor_initialization",
                    "initialization": INITIALIZATION,
                    "selection_specification_sha256": digest(selection),
                    "selection_id": selector_id,
                    "source_sequence": 2231,
                    "timestamp_ms": selection["anchor"]["timestamp_ms"],
                    "rgb_sha256": selection["anchor"]["rgb_sha256"],
                    "before_belief_sha256": digest(before),
                    "after_belief_sha256": digest(belief),
                    "observation_sha256": digest(observation),
                    "before_epoch": before["epoch"],
                    "after_epoch": belief["epoch"],
                    "perception_calls_for_frame": 1,
                    "new_perception_calls_for_initialization": 0,
                    "selection_status": state["status"],
                    "selection_reason": state["reason"],
                    "read_only": True,
                    "actionable": False,
                    "owner_identity_verified": False,
                }.items():
                    self.equal("fresh_anchor_event/" + key, event[key], value)
                self.equal("unfiltered_current_observation", before["observation"], observation)
                if event["status"] == "rebuilt":
                    self.equal("fresh_epoch_increment", belief["epoch"], before["epoch"] + 1)
                    self.equal("fresh_rebuild_reason", event["reason"], "fresh_state_initialized")
                    self.equal(
                        "fresh_discarded_history",
                        event["discarded_history"],
                        ["tracks", "velocities", "fields", "accepted_watermarks", "movement"],
                    )
                    self.equal("no_movement_enabled", event["movement_restarted"], False)
                    self.require("fresh_does_not_revive_prior_failure", not prior_invalidated)

                    def measurement(value):
                        return digest({k: value[k] for k in ("class_id", "bbox", "confidence")})

                    self.equal(
                        "all_current_measurements_preserved",
                        Counter(measurement(t) for t in belief["tracks"]),
                        Counter(
                            measurement(d)
                            for d in observation["detections"]
                            if d["confidence"] >= report["state_config"]["min_confidence"]
                        ),
                    )
                    old_ids = {t["track_id"] for t in before["tracks"]}
                    for track in belief["tracks"]:
                        self.require("fresh_track_identity", track["track_id"] not in old_ids)
                        self.equal("fresh_track_current", track["observed_this_frame"], True)
                        self.equal(
                            "fresh_track_velocity_empty", track["velocity_px_per_second"], None
                        )
                        self.equal("fresh_track_candidates_empty", track["candidate_ids"], [])
                elif event["status"] == "rejected":
                    self.equal("rejected_initialization_keeps_belief", before, belief)
                    self.equal(
                        "rejected_initialization_keeps_history", event["discarded_history"], []
                    )
                    self.equal("rejected_initialization_terminal", state["status"], "invalidated")
                else:
                    self.require("supported_initialization_status", False)
            prior_invalidated = prior_invalidated or state["status"] == "invalidated"
        self.result["fresh_anchor"] = {
            "schema_version": 2,
            "initialization": INITIALIZATION,
            "anchor_source_sequence": 2231,
            "saved_initialization_events": 1,
            "new_inference_for_initialization": 0,
            "saved_baseline_matches": 1,
            "saved_baseline_visible": 48,
            "state_machine_reexecuted_by_audit": False,
            "saved_reset_boundary_and_observation_hashes_verified": True,
        }

    def finish(self):
        self.frozen_checkout()
        self.equal("run_inventory_unchanged", inventory(self.run), self.initial_inventory)
        for path, expected in list(self.read_hashes.items()):
            self.equal("read_bytes_still_unchanged", raw_hash(path), expected)
        self.equal("verifier_code_unchanged", raw_hash(Path(__file__)), self.initial_code_sha)
        self.result.update(
            audit_passed=not self.failures,
            checks_performed=self.checks,
            failures=self.failures,
            audit_code_sha256=self.initial_code_sha,
            run_inventory_file_count=len(self.initial_inventory),
            run_inventory_sha256=digest(self.initial_inventory),
            run_files_sha256={
                name: self.read_hashes[self.run / name] for name in self.initial_inventory
            },
            all_read_files_rehashed_at_end=len(self.read_hashes),
            limitations=[
                "Saved predictions are independently rematched; no detector or tracker is rerun.",
                "Native events and target hashes are saved observations from the completed run.",
                "AP and native validation metrics remain separate from the fixed-threshold gates.",
                "The same exposed videos remain development references; this does not establish "
                "full-scene or independent-session accuracy.",
                "The 60 visible full-window frames, 48 strictly post-anchor visible frames, "
                "and 25 uncertain frames remain separate.",
            ],
        )

    def equal(self, name, actual, expected):
        self.checks += 1
        if encoded(actual) != encoded(expected):
            self.failures.append(
                {
                    "check": name,
                    "actual_value_sha256": digest(actual),
                    "expected_value_sha256": digest(expected),
                }
            )

    def require(self, name, condition):
        self.equal(name, bool(condition), True)

    def sha(self, path):
        value = raw_hash(path)
        if path in self.read_hashes:
            self.equal("read_artifact_stayed_unchanged", value, self.read_hashes[path])
        self.read_hashes[path] = value
        return value

    def raw(self, path, limit=64 * 1024 * 1024):
        regular(path)
        if path.stat().st_size > limit:
            raise ValueError("Saved text or PNG exceeds the audit byte limit")
        raw = path.read_bytes()
        value = hashlib.sha256(raw).hexdigest()
        if path in self.read_hashes:
            self.equal("reopened_artifact_stayed_unchanged", value, self.read_hashes[path])
        self.read_hashes[path] = value
        return raw

    def document(self, path):
        return strict_json(self.raw(path))

    def file_map(self, label, mapping, base):
        for relative, expected in mapping.items():
            self.equal(label + "/" + relative, self.sha(joined(base, relative)), expected)

    def training_extras(self):
        training = self.training
        self.equal(
            "training_learning_rate",
            training["settings"]["learning_rate"],
            self.protocol["training"]["lr0"],
        )
        self.equal(
            "checkpoint_selection_policy",
            training["settings"]["checkpoint_selection"],
            self.protocol["training"]["checkpoint"],
        )
        for actual in (
            self.summary["native_validation_metrics"],
            self.receipt["native_validation_metrics"],
        ):
            self.equal(
                "native_best_metrics_consistent", actual, training["metrics_validation_split"]
            )
        self.equal(
            "native_not_project_screen",
            self.summary["native_validation_is_project_screening"],
            False,
        )
        rows = [
            {key.strip(): value.strip() for key, value in row.items()}
            for row in csv.DictReader(
                io.StringIO(self.raw(self.run / "training/run/results.csv").decode())
            )
        ]
        ranges = {}
        for column in rows[0]:
            if column.startswith("metrics/"):
                values = [float(row[column]) for row in rows]
                self.require(
                    "native_csv_finite/" + column, all(math.isfinite(value) for value in values)
                )
                best = max(values)
                ranges[column] = {
                    "minimum": min(values),
                    "maximum": best,
                    "epochs_at_column_maximum": [
                        int(float(row["epoch"]))
                        for row, value in zip(rows, values, strict=True)
                        if value == best
                    ],
                }
        self.result["native_checkpoint_selection"] = {
            "policy": training["settings"]["checkpoint_selection"],
            "best_checkpoint_export_byte_binding_verified": True,
            "recorded_epoch_fields": {
                key: training[key]
                for key in ("best_epoch", "selected_epoch", "checkpoint_epoch")
                if key in training
            },
            "exact_selected_epoch_inferred_without_receipt": False,
            "checkpoint_loaded": False,
            "csv_native_metric_ranges": ranges,
            "native_final_best_validation_metrics": training["metrics_validation_split"],
            "native_metrics_are_fixed_project_threshold_metrics": False,
        }
        self.result["training"]["native_csv_elapsed_time_last_seconds"] = (
            float(rows[-1]["time"]) if "time" in rows[-1] else None
        )

    def sources_and_tracks(self):
        self.manifests, self.tracks, self.track_reports = {}, {}, {}
        self.expected_selected = {
            row["reference_id"]: row["selected_sequences"] for row in self.protocol["references"]
        }
        windows = [
            (row["reference_id"], row, row["reference_id"]) for row in self.protocol["references"]
        ]
        windows.append(("legacy", self.protocol["legacy"], "legacy-85"))
        for rid, reference, directory in windows:
            source_dir = self.run / "recordings" / directory
            source = self.document(source_dir / "manifest.json")
            self.manifests[rid] = source
            self.equal(
                rid + "/frozen_source_manifest",
                self.sha(source_dir / "manifest.json"),
                reference["source_manifest"]["sha256"],
            )
            count, start = reference["frame_count"], source["source_start_frame"]
            self.equal(rid + "/source_count", source["frame_count"], count)
            self.equal(rid + "/source_video", source["source_sha256"], reference["source_sha256"])
            self.equal(
                rid + "/local_sequence",
                [frame["sequence"] for frame in source["frames"]],
                list(range(count)),
            )
            for frame in source["frames"]:
                path = joined(source_dir, frame["file"])
                self.equal(rid + "/source_png", self.sha(path), frame["sha256"])
                with Image.open(io.BytesIO(self.raw(path))) as image:
                    rgb = image.convert("RGB")
                    self.equal(
                        rid + "/decoded_source_dimensions",
                        list(rgb.size),
                        [frame["width"], frame["height"]],
                    )
                    self.equal(
                        rid + "/decoded_source_rgb",
                        hashlib.sha256(rgb.tobytes()).hexdigest(),
                        frame["rgb_sha256"],
                    )
            replay = self.run / "evaluation" / directory / "tracking"
            report = self.document(replay / "report.json")
            rows = [strict_json(line) for line in self.raw(replay / "tracks.jsonl").splitlines()]
            self.tracks[rid], self.track_reports[rid] = rows, report
            self.equal(rid + "/tracks_count", len(rows), count)
            self.equal(rid + "/report_count", report["frames_processed"], count)
            self.equal(
                rid + "/tracks_hash", report["tracks_sha256"], self.sha(replay / "tracks.jsonl")
            )
            self.equal(
                rid + "/preview_hash", report["preview_sha256"], self.sha(replay / "preview.gif")
            )
            self.equal(
                rid + "/source_identity", report["source"]["manifest_sha256"], digest(source)
            )
            self.equal(rid + "/read_only", report["mode"], "read_only")
            self.equal(rid + "/no_execution", report["action_execution"], "none")
            self.equal(rid + "/detector_only", report["perception_mode"], "detector_only")
            metadata = report["detector_metadata"]
            self.equal(rid + "/model_binding", metadata["model_sha256"], self.model_hash)
            self.equal(rid + "/region", metadata["region_identity"]["region"], reference["region"])
            bound_source = metadata["region_identity"]["source"]
            for key in (
                "frame_count",
                "height",
                "width",
                "session_id",
                "source_sha256",
                "source_start_frame",
                "timebase",
                "video_clock",
            ):
                self.equal(rid + "/region_source/" + key, bound_source[key], source[key])
            self.equal(
                rid + "/region_source_manifest", bound_source["manifest_sha256"], digest(source)
            )
            model = metadata["region_identity"]["model"]
            self.equal(rid + "/model_manifest", model["manifest"], self.model_manifest)
            self.position_detector_identity(rid, metadata["region_identity"], reference)
            self.equal(
                rid + "/confidence",
                model["confidence_threshold"],
                self.protocol["inference"]["confidence"],
            )
            self.equal(
                rid + "/nms", model["nms_iou_threshold"], self.protocol["inference"]["nms_iou"]
            )
            identity = {
                "recording_manifest": source,
                "state_config": report["state_config"],
                "detector_metadata": metadata,
                "retain_detection_hypotheses": True,
            }
            if rid == "legacy":
                selection = self.document(
                    joined(self.root, self.protocol["legacy"]["actor_selection"]["path"])
                )
                self.equal(
                    "legacy_selection_spec",
                    report["actor_selection_analysis"]["specification"],
                    selection,
                )
                identity["actor_selection"] = {
                    "algorithm_version": report["actor_selection_analysis"]["algorithm_version"],
                    "specification": selection,
                    "retain_multiple_player_hypotheses": True,
                }
            self.equal(rid + "/window_id", report["tracking_window_id"], digest(identity))
            detections = Counter()
            for index, (frame, row) in enumerate(zip(source["frames"], rows, strict=True)):
                for key, expected in {
                    "sequence": index,
                    "source_sequence": start + index,
                    "source_start_frame": start,
                    "frame_sha256": frame["sha256"],
                    "frame_rgb_sha256": frame["rgb_sha256"],
                    "timestamp_ms": frame["timestamp_ms"],
                    "pts": frame.get("pts"),
                    "tracking_window_id": report["tracking_window_id"],
                    "source_sha256": source["source_sha256"],
                    "session_id": source["session_id"],
                    "video_clock": source.get("video_clock"),
                }.items():
                    self.equal(rid + f"/frame/{index}/" + key, row[key], expected)
                observation = row["belief"]["observation"]
                self.equal(rid + "/observation_sequence", observation["sequence"], start + index)
                self.equal(
                    rid + "/observation_source",
                    observation["source_id"],
                    "recording-window:" + report["tracking_window_id"],
                )
                if frame.get("pts") is not None:
                    clock = source["video_clock"]
                    self.equal(
                        rid + "/absolute_pts_time",
                        row["source_timestamp_ms"],
                        round(
                            Fraction(frame["pts"] * clock["numerator"] * 1000, clock["denominator"])
                        ),
                    )
                for detection in observation["detections"]:
                    self.require(rid + "/detection_class", detection["class_id"] in CLASSES)
                    self.require(
                        rid + "/detection_confidence",
                        type(detection["confidence"]) in (int, float)
                        and math.isfinite(detection["confidence"])
                        and 0 <= detection["confidence"] <= 1,
                    )
                    self.require(
                        rid + "/detection_box",
                        len(detection["bbox"]) == 4
                        and all(
                            type(value) in (int, float) and math.isfinite(value)
                            for value in detection["bbox"]
                        ),
                    )
                    detections[detection["class_id"]] += 1
            self.equal(
                rid + "/detection_class_totals",
                report["detections_by_class"],
                dict(sorted(detections.items())),
            )
            self.equal(
                rid + "/frames_with_detections",
                report["frames_with_detections"],
                sum(bool(row["belief"]["observation"]["detections"]) for row in rows),
            )
        stages, total = {}, 0
        self.equal(
            "all_53_stage_keys", set(self.summary["detector_calls"]), set(self.expected_stages)
        )
        for name in self.expected_stages:
            rid = name.split("/")[0]
            source, rows = self.manifests[rid], self.tracks[rid]
            stage = self.summary["detector_calls"][name]
            count = self.protocol["evaluation"]["stage_detect_calls"][name]
            for key, expected in {
                "expected_calls": count,
                "started_calls": count,
                "completed_calls": count,
                "failed_calls": 0,
                "rejected_before_call": 0,
                "complete": True,
                "global_model_forward_counter": False,
                "source_sha256": source["source_sha256"],
                "session_id": source["session_id"],
            }.items():
                self.equal(name + "/" + key, stage[key], expected)
            expected_frames = [
                {
                    "source_sequence": row["source_sequence"],
                    "frame_rgb_sha256": row["frame_rgb_sha256"],
                    "detections": len(row["belief"]["observation"]["detections"]),
                }
                for row in rows
            ]
            self.equal(
                name + "/full_sequence_rgb_detection_counts", stage["frames"], expected_frames
            )
            total += stage["completed_calls"]
            stages[name] = {
                "completed_calls": count,
                "source_start": expected_frames[0]["source_sequence"],
                "source_end": expected_frames[-1]["source_sequence"],
                "sequence_rgb_counts_bound_to_saved_tracks": True,
            }
        self.equal("stage_count", len(stages), 53)
        self.equal(
            "911_completed_detect_calls", total, self.protocol["evaluation"]["total_detect_calls"]
        )
        self.equal(
            "summary_detect_count", self.summary["post_export_real_frame_detect_calls"], total
        )
        self.result["post_export_detection_calls"] = {
            "stage_count": len(stages),
            "total": total,
            "stages": stages,
            "global_native_forward_counter": False,
            "measurement": (
                "saved RecordingPositionCanvasDetector.detect completed-call receipts, checked "
                "against saved frame identities and detections"
            ),
        }

    def scoring(self):
        protocol = self.protocol
        data = self.document(self.run / "training/input_snapshot/manifest.json")
        original_refs = {row["reference_id"]: row for row in data["references"]}
        metrics, by_split, reference_checks = {}, {"train": [], "val": []}, {}
        for reference in protocol["references"]:
            rid, split = reference["reference_id"], reference["split"]
            original = self.document(joined(self.root, reference["annotations"]["path"]))
            source = self.manifests[rid]
            selected = [sample for sample in data["samples"] if sample["reference_id"] == rid]
            expected_projection, expected_labels = projection_document(
                data,
                protocol["collection"]["assignment_sha256"],
                protocol["collection"]["manifest_sha256"],
                original_refs[rid],
                original,
                source,
                selected,
            )
            projection_dir = self.run / "projections" / rid
            projection = self.document(projection_dir / "projection.json")
            labels = self.document(projection_dir / "projected-annotations.json")
            self.equal(
                rid + "/projection_independently_reconstructed", projection, expected_projection
            )
            self.equal(
                rid + "/projected_annotations_independently_reconstructed", labels, expected_labels
            )
            self.equal(
                rid + "/registered_projection_hash",
                self.sha(projection_dir / "projection.json"),
                reference["projection_sha256"],
            )
            self.equal(
                rid + "/projected_labels_hash",
                self.sha(projection_dir / "projected-annotations.json"),
                projection["projected_annotations_sha256"],
            )
            path = self.run / "evaluation" / rid / "benchmark.json"
            report = self.document(path)
            receipt = dict(projection)
            receipt["validated"] = True
            receipt["manifest_sha256"] = self.sha(projection_dir / "projection.json")
            self.equal(rid + "/report_projection", report["reference_projection"], receipt)
            for key, expected in {
                "labels_sha256": projection["projected_annotations_sha256"],
                "original_annotations_sha256": reference["annotations"]["sha256"],
                "projected_annotations_sha256": projection["projected_annotations_sha256"],
                "collection_manifest_sha256": protocol["collection"]["manifest_sha256"],
                "assignment_sha256": protocol["collection"]["assignment_sha256"],
                "source_sha256": source["source_sha256"],
                "session_id": source["session_id"],
                "independent_session_evaluation": False,
            }.items():
                self.equal(rid + "/benchmark_binding/" + key, report[key], expected)
            value = self.benchmark(rid, labels, report, len(reference["selected_sequences"]))
            metrics[rid] = value
            by_split[split].append(value)
            published = self.summary["references"][rid]
            self.equal(
                rid + "/summary_report_path",
                published["report"],
                f"evaluation/{rid}/benchmark.json",
            )
            self.equal(rid + "/summary_report_hash", published["report_sha256"], self.sha(path))
            self.equal(rid + "/summary_split", published["split"], split)
            per_ref = screening(aggregate([value]), protocol["evaluation"]["screening_minimum"])
            self.equal(rid + "/individual_saved_six_checks", published["screening"], per_ref)
            four = {
                key: per_ref["checks"][key]
                for key in protocol["evaluation"]["per_reference_required_metrics"]
            }
            reference_checks[rid] = {
                "split": split,
                "required_for_overall_gate": split == "val",
                "checks": four,
                "four_detection_checks_passed": all(row["passed"] for row in four.values()),
                "complete_pair_checks": {
                    key: per_ref["checks"][key]
                    for key in ("complete_pairs/precision", "complete_pairs/recall")
                },
                "partial_pair_nulls_are_not_individual_detection_failures": True,
            }
        self.equal("all_25_benchmarks", set(metrics), set(self.summary["references"]))
        aggregated = {split: aggregate(values) for split, values in by_split.items()}
        self.equal(
            "train_aggregate_independent", self.summary["train_diagnostic"], aggregated["train"]
        )
        self.equal(
            "validation_aggregate_independent",
            self.summary["development_validation"],
            aggregated["val"],
        )
        for split, expected in (
            ("train", {"player": 27, "actor_caption": 25}),
            ("val", {"player": 20, "actor_caption": 22}),
        ):
            for category, count in expected.items():
                actual = sum(row["classes"][category]["ground_truth"] for row in by_split[split])
                self.equal(split + "/full_class_denominator/" + category, actual, count)
        overall = screening(aggregated["val"], protocol["evaluation"]["screening_minimum"])
        overall["each_validation_reference_detection_checks_passed"] = all(
            row["four_detection_checks_passed"]
            for row in reference_checks.values()
            if row["split"] == "val"
        )
        overall["pair_reference_coverage"] = {
            key: aggregated["val"]["pair_metrics_on_complete_frames"][key]
            for key in ("complete_reference_frames", "partial_reference_frames", "reference_pairs")
        }
        overall["pair_screening_scope"] = "complete_association_frames_only"
        overall["unknown_pairings_counted_as_success"] = False
        overall["passed"] = (
            overall["passed"] and overall["each_validation_reference_detection_checks_passed"]
        )
        self.equal(
            "all_six_and_per_reference_four_gate", self.summary["development_screening"], overall
        )
        self.equal(
            "complete_pair_denominator",
            overall["pair_reference_coverage"],
            {"complete_reference_frames": 7, "partial_reference_frames": 3, "reference_pairs": 10},
        )
        legacy_labels = self.document(
            joined(self.root, protocol["legacy"]["candidate_labels"]["path"])
        )
        legacy_report = self.document(self.run / "evaluation/legacy-85/candidates.json")
        legacy_sequences = [
            frame["source_sequence"]
            for frame in legacy_labels["frames"]
            if frame["split"] == "evaluation"
        ]
        self.expected_selected["legacy"] = legacy_sequences
        legacy_value = self.benchmark("legacy", legacy_labels, legacy_report, len(legacy_sequences))
        self.equal(
            "legacy_candidate_report_embedded_unchanged",
            self.summary["legacy_partial_candidates"],
            legacy_report,
        )
        self.result["independently_recomputed_metrics"] = {
            "references": metrics,
            "aggregated_train_diagnostic": aggregated["train"],
            "aggregated_development_validation": aggregated["val"],
            "legacy_partial_candidates": legacy_value,
        }
        self.result["development_screening"] = {
            "aggregate_six_checks": overall["checks"],
            "per_reference_four_detection_checks": reference_checks,
            "required_validation_reference_count": sum(
                row["split"] == "val" for row in reference_checks.values()
            ),
            "pair_reference_coverage": overall["pair_reference_coverage"],
            "pair_screening_scope": overall["pair_screening_scope"],
            "each_validation_reference_detection_checks_passed": overall[
                "each_validation_reference_detection_checks_passed"
            ],
            "passed": overall["passed"],
            "unknown_pairings_counted_as_success": False,
            "scope": (
                "previously exposed development validation; "
                "no product release or identity acceptance"
            ),
        }

    def benchmark(self, split, labels, report, expected_reviewed):
        rows = self.tracks[split]
        refs = {r["source_sequence"]: r for r in labels["frames"]}
        diagnostics = report["diagnostics"]
        self.equal(split + "/diagnostic_frames", len(diagnostics), len(rows))
        self.equal(split + "/benchmark_frames_processed", report["frames_processed"], len(rows))
        self.equal(
            split + "/benchmark_reviewed_frames", report["reviewed_frames"], expected_reviewed
        )
        self.equal(
            split + "/benchmark_tracks_hash",
            report["tracks_sha256"],
            self.track_reports[split]["tracks_sha256"],
        )
        self.equal(
            split + "/benchmark_metadata",
            report["detector_metadata"],
            self.track_reports[split]["detector_metadata"],
        )
        self.equal(split + "/benchmark_region", report["region"], labels["region"])
        self.equal(
            split + "/detector_region",
            self.track_reports[split]["detector_metadata"]["region_identity"]["region"],
            labels["region"],
        )
        self.equal(split + "/pairing_contract", report["pairing_config"], PAIR_CONFIG)
        self.equal(split + "/benchmark_confidence", report["candidate_confidence_threshold"], 0.25)
        self.equal(split + "/benchmark_iou", report["candidate_iou_threshold"], 0.5)
        verification = report["verification"]
        for key in ("verified", "trajectory_recomputed", "preview_verified", "preview_recomputed"):
            self.equal(split + "/saved_reinference/" + key, verification[key], True)
        self.equal(split + "/saved_reinference_frames", verification["frames_verified"], len(rows))
        self.equal(
            split + "/saved_reinference_window",
            verification["tracking_window_id"],
            self.track_reports[split]["tracking_window_id"],
        )
        counts = {name: Counter() for name in CLASSES}
        known = {name: Counter() for name in CLASSES}
        pairs = Counter()
        selected = []
        for track, diagnostic in zip(rows, diagnostics):
            seq = track["source_sequence"]
            reference = refs.get(seq)
            predictions = track["belief"]["observation"]["detections"]
            self.equal(split + f"/diagnostic/{seq}/sequence", diagnostic["source_sequence"], seq)
            self.equal(
                split + f"/diagnostic/{seq}/rgb",
                diagnostic["frame_rgb_sha256"],
                track["frame_rgb_sha256"],
            )
            self.equal(
                split + f"/diagnostic/{seq}/detections", diagnostic["detections"], predictions
            )
            geometry = spatial_pairs(predictions)
            claimed_geometry = [
                (r["player_index"], r["caption_index"])
                for r in diagnostic["spatial_pairing"]["relations"]
                if r["status"] == "spatial_hypothesis"
            ]
            self.equal(split + f"/geometry/{seq}", claimed_geometry, geometry)
            eligible = reference is not None and reference["split"] == "evaluation"
            status = (
                "evaluation"
                if eligible
                else ("excluded" if reference is not None else "unreviewed")
            )
            self.equal(split + f"/review_status/{seq}", diagnostic["review_status"], status)
            if reference is not None:
                self.equal(
                    split + f"/reference_rgb/{seq}",
                    reference["frame_rgb_sha256"],
                    track["frame_rgb_sha256"],
                )
            if not eligible:
                self.equal(
                    split + f"/unscored_pair_outcomes/{seq}",
                    diagnostic["pair_reference_outcomes"],
                    [],
                )
                continue
            selected.append(seq)
            self.equal(
                split + f"/completeness/{seq}",
                diagnostic["complete_classes"],
                reference["complete_classes"],
            )
            matching = match_objects(predictions, reference["objects"])
            for name in CLASSES:
                objects = [obj for obj in reference["objects"] if obj["class_id"] == name]
                matched = sum(obj["object_id"] in matching.values() for obj in objects)
                known[name]["reference_objects"] += len(objects)
                known[name]["matched_objects"] += matched
                if name in reference["complete_classes"]:
                    predicted = sum(
                        obj["class_id"] == name and obj["confidence"] >= 0.25 for obj in predictions
                    )
                    counts[name]["complete_frames"] += 1
                    counts[name]["tp"] += matched
                    counts[name]["fp"] += predicted - matched
                    counts[name]["fn"] += len(objects) - matched
                else:
                    counts[name]["partial_frames"] += 1
            complete = reference["association_coverage"] == "complete" and set(
                reference["complete_classes"]
            ) == set(CLASSES)
            derived_outcomes = []
            if complete:
                pairs["complete_reference_frames"] += 1
                expected_pairs = {
                    (r["player_id"], r["caption_id"]) for r in reference["associations"]
                }
                pairs["reference_pairs"] += len(expected_pairs)
                for body, caption in geometry:
                    actual_pair = (matching.get(body), matching.get(caption))
                    correct = actual_pair in expected_pairs
                    pairs["proposed_pairs"] += 1
                    pairs["correct" if correct else "incorrect"] += 1
                    derived_outcomes.append(
                        {
                            "player_index": body,
                            "caption_index": caption,
                            "player_reference_id": actual_pair[0],
                            "caption_reference_id": actual_pair[1],
                            "correct": correct,
                        }
                    )
            else:
                pairs["partial_reference_frames"] += 1
            self.equal(
                split + f"/pair_outcomes/{seq}",
                diagnostic["pair_reference_outcomes"],
                derived_outcomes,
            )
        self.equal(split + "/actual_reviewed_count", len(selected), expected_reviewed)
        if split in self.expected_selected:
            self.equal(split + "/all_assigned_frames", selected, self.expected_selected[split])
        result = {
            "reviewed_source_sequences": selected,
            "frames_processed": len(rows),
            "classes": {},
        }
        for name in CLASSES:
            count = counts[name]
            value = count_metrics(count["tp"], count["fp"], count["fn"])
            published = report["class_metrics_on_complete_frames"][name]
            self.equal(split + "/" + name + "/micro_recomputed", published["micro"], value)
            self.equal(
                split + "/" + name + "/complete_denominator",
                published["images"],
                count["complete_frames"],
            )
            self.equal(
                split + "/" + name + "/coverage",
                report["class_coverage"][name],
                {key: count[key] for key in ("complete_frames", "partial_frames") if count[key]},
            )
            provided = known[name]
            self.equal(
                split + "/" + name + "/provided_references",
                report["known_reference_coverage"][name]["reference_objects"],
                provided["reference_objects"],
            )
            self.equal(
                split + "/" + name + "/provided_matches",
                report["known_reference_coverage"][name]["matched_objects"],
                provided["matched_objects"],
            )
            self.equal(
                split + "/" + name + "/provided_recall",
                report["known_reference_coverage"][name]["recall_of_provided_objects"],
                ratio(provided["matched_objects"], provided["reference_objects"]),
            )
            result["classes"][name] = {
                **value,
                "complete_frames": count["complete_frames"],
                "partial_frames": count["partial_frames"],
                "provided_references": provided["reference_objects"],
                "provided_matches": provided["matched_objects"],
            }
        pair_value = {
            key: pairs[key]
            for key in (
                "complete_reference_frames",
                "partial_reference_frames",
                "reference_pairs",
                "proposed_pairs",
                "correct",
                "incorrect",
            )
        }
        pair_value.update(
            precision=ratio(pairs["correct"], pairs["proposed_pairs"]),
            recall=ratio(pairs["correct"], pairs["reference_pairs"]),
        )
        self.equal(
            split + "/pair_metrics_recomputed",
            report["pair_metrics_on_complete_frames"],
            pair_value,
        )
        result["complete_pairs"] = pair_value
        return result

    def actor(self):
        labels_path = joined(self.root, self.protocol["legacy"]["actor_labels"]["path"])
        labels = self.document(labels_path)
        report = self.document(self.run / "evaluation/legacy-85/actor.json")
        self.equal("actor_fixed_match_iou", report["actor_iou_threshold"], 0.5)
        tracks = self.tracks["legacy"]
        refs = labels["frames"]
        self.equal("actor_diagnostic_count", len(report["diagnostics"]), 85)
        self.equal("actor_label_count", len(refs), 85)
        self.equal("actor_bound_labels", report["bindings"]["labels_sha256"], self.sha(labels_path))
        self.equal(
            "actor_bound_tracks",
            report["bindings"]["tracks_sha256"],
            self.track_reports["legacy"]["tracks_sha256"],
        )
        self.equal(
            "actor_bound_report",
            report["bindings"]["tracking_report_sha256"],
            self.sha(self.run / "evaluation/legacy-85/tracking/report.json"),
        )
        self.equal(
            "actor_bound_preview",
            report["bindings"]["preview_sha256"],
            self.track_reports["legacy"]["preview_sha256"],
        )
        self.equal("actor_saved_reinference_frames", report["verification"]["frames_verified"], 85)
        self.equal(
            "actor_saved_reinference", report["verification"]["actor_selection_recomputed"], True
        )
        visibility, statuses, outcomes = Counter(), Counter(), Counter()
        selected_visibility = Counter()
        post_visibility, post_outcomes = Counter(), Counter()
        correct_runs = []
        current = []
        previous_identity = None
        adjacent = switches = 0
        first_invalidation = None
        last_status = None
        for ref, row, diagnostic in zip(refs, tracks, report["diagnostics"]):
            seq = row["source_sequence"]
            review = ref["review"]
            state = row["actor_selection"]
            selected = state["status"] == "selected"
            tracks_by_id = [
                track
                for track in row["belief"]["tracks"]
                if track["track_id"] == state["actor_track_id"]
                and track["class_id"] == "player"
                and track["observed_this_frame"]
            ]
            self.equal(
                "actor_unique_selected_track/" + str(seq), len(tracks_by_id), 1 if selected else 0
            )
            box = tracks_by_id[0]["bbox"] if selected else None
            expected_selection = {
                "bbox": box,
                "reason": state["reason"],
                "status": state["status"],
                "track_id": state["actor_track_id"],
            }
            self.equal(
                "actor_selection_from_track/" + str(seq),
                diagnostic["selection"],
                expected_selection,
            )
            for key in (
                "sequence",
                "source_sequence",
                "timestamp_ms",
                "source_timestamp_ms",
                "pts",
            ):
                self.equal("actor_identity/" + str(seq) + "/" + key, diagnostic[key], ref[key])
                self.equal("actor_track_identity/" + str(seq) + "/" + key, row[key], ref[key])
            self.equal("actor_rgb/" + str(seq), diagnostic["rgb_sha256"], ref["rgb_sha256"])
            self.equal(
                "actor_reference_bbox/" + str(seq),
                diagnostic["review_actor_bbox"],
                review["actor_bbox"],
            )
            self.equal(
                "actor_reference_others/" + str(seq),
                diagnostic["review_other_actors"],
                review["other_actors"],
            )
            self.equal(
                "actor_reference_visibility/" + str(seq),
                diagnostic["reference_visibility"],
                review["visibility"],
            )
            visible = review["visibility"]
            actors = list(review["other_actors"])
            if visible == "visible":
                actors = [{"actor_id": "target", "bbox": review["actor_bbox"]}, *actors]
            matched = [
                actor["actor_id"]
                for actor in actors
                if box is not None and overlap(box, actor["bbox"]) >= 0.5
            ]
            if visible == "uncertain":
                outcome = "reference_uncertain"
                unique_identity = None
            elif visible == "not_visible":
                outcome = (
                    "selected_when_not_visible" if selected else "correct_abstention_not_visible"
                )
                unique_identity = matched[0] if len(matched) == 1 else None
            elif not selected:
                outcome, unique_identity = "missed_visible_target", None
            elif len(matched) > 1:
                outcome, unique_identity = "ambiguous_reference_match", None
            elif len(matched) == 1:
                unique_identity = matched[0]
                outcome = "correct_target" if unique_identity == "target" else "wrong_other_actor"
            else:
                outcome, unique_identity = "localization_mismatch", None
            self.equal("actor_recomputed_outcome/" + str(seq), diagnostic["outcome"], outcome)
            self.equal(
                "actor_recomputed_matches/" + str(seq),
                diagnostic["reference_match"]["matched_actor_ids"],
                matched,
            )
            visibility[visible] += 1
            if selected:
                selected_visibility[visible] += 1
            statuses[state["status"]] += 1
            outcomes[outcome] += 1
            if seq > 2231:
                post_visibility[visible] += 1
                post_outcomes[outcome] += 1
            if state["status"] == "invalidated" and first_invalidation is None:
                first_invalidation = {"source_sequence": seq, "reason": state["reason"]}
            if last_status == "invalidated":
                self.equal("terminal_invalidation/" + str(seq), state["status"], "invalidated")
            last_status = state["status"]
            if unique_identity is not None:
                if previous_identity is not None and previous_identity[0] + 1 == seq:
                    adjacent += 1
                    switches += int(previous_identity[1] != unique_identity)
                previous_identity = (seq, unique_identity)
            else:
                previous_identity = None
            if outcome == "correct_target":
                current.append(seq)
            elif current:
                correct_runs.append(current)
                current = []
        if current:
            correct_runs.append(current)
        self.equal("legacy_full_visible", visibility["visible"], 60)
        self.equal("legacy_full_uncertain", visibility["uncertain"], 25)
        for name, expected in {
            "reviewed": 85,
            "unreviewed": 0,
            "visible": 60,
            "not_visible": 0,
            "uncertain": 25,
        }.items():
            self.equal("actor_coverage/" + name, report["coverage"][name], expected)
        self.equal("legacy_post_anchor_visible", post_visibility["visible"], 48)
        self.equal("legacy_post_anchor_uncertain", post_visibility["uncertain"], 25)
        expected_outcomes = (
            "correct_target",
            "wrong_other_actor",
            "localization_mismatch",
            "ambiguous_reference_match",
            "missed_visible_target",
            "correct_abstention_not_visible",
            "selected_when_not_visible",
            "unreviewed",
            "reference_uncertain",
        )
        self.equal("all_actor_outcome_fields", set(report["outcomes"]), set(expected_outcomes))
        for name in expected_outcomes:
            self.equal("actor_outcome_count/" + name, report["outcomes"][name], outcomes[name])
        for name in ("waiting", "selected", "invalidated"):
            self.equal(
                "actor_status_count/" + name,
                report["selection_status_counts"][name],
                statuses[name],
            )
        self.equal(
            "actor_correct_matches",
            report["metrics"]["correct_target_frames"],
            outcomes["correct_target"],
        )
        self.equal(
            "actor_target_recall",
            report["metrics"]["target_recall"],
            ratio(outcomes["correct_target"], 60),
        )
        self.equal(
            "all_actor_metrics_from_reference_boxes",
            report["metrics"],
            {
                "visible_target_frames": 60,
                "correct_target_frames": outcomes["correct_target"],
                "selected_visible_target_frames": selected_visibility["visible"],
                "target_recall": ratio(outcomes["correct_target"], 60),
                "visible_selection_coverage": ratio(selected_visibility["visible"], 60),
                "not_visible_frames": 0,
                "selected_when_not_visible_frames": 0,
                "not_visible_selection_rate": None,
                "reviewed_decidable_frames": 60,
                "selected_decidable_frames": selected_visibility["visible"],
                "selection_coverage": ratio(selected_visibility["visible"], 60),
                "correct_abstention_not_visible_frames": 0,
            },
        )
        self.equal(
            "actor_continuity_adjacent",
            report["continuity"]["eligible_adjacent_identity_pairs"],
            adjacent,
        )
        self.equal(
            "actor_continuity_changes", report["continuity"]["reference_identity_changes"], switches
        )
        self.equal(
            "actor_longest_run",
            report["continuity"]["longest_correct_target_run_frames"],
            max(map(len, correct_runs), default=0),
        )
        expected_summary = {
            "visible_reference_frames": 48,
            "correct_reference_matches": post_outcomes["correct_target"],
            "uncertain_reference_frames": 25,
            "scope": "fresh-current-observation provisional visible-extent development reference",
            "initialization": INITIALIZATION,
            "saved_baseline_correct_reference_matches": 1,
            "saved_baseline_visible_reference_frames": 48,
            "full_window": {
                "visible_reference_frames": 60,
                "correct_reference_matches": outcomes["correct_target"],
                "uncertain_reference_frames": 25,
            },
            "report": "evaluation/legacy-85/actor.json",
        }
        self.equal("legacy_actor_summary", self.summary["legacy_actor"], expected_summary)
        self.result["legacy_actor"] = {
            "frames": 85,
            "visible": 60,
            "uncertain": 25,
            "full_window_correct": outcomes["correct_target"],
            "full_window_reference_match_fraction": ratio(outcomes["correct_target"], 60),
            "anchor_source_sequence": 2231,
            "post_anchor_frames": 73,
            "post_anchor_visible": 48,
            "post_anchor_uncertain": 25,
            "post_anchor_correct": post_outcomes["correct_target"],
            "post_anchor_reference_match_fraction": ratio(post_outcomes["correct_target"], 48),
            "all_frame_outcomes": dict(outcomes),
            "selection_status_counts": dict(statuses),
            "first_invalidation": first_invalidation,
            "eligible_adjacent_identity_pairs": adjacent,
            "reference_identity_changes": switches,
            "longest_correct_run_frames": max(map(len, correct_runs), default=0),
            "scope": "fresh_current_observation_provisional_visible_extent_not_identity_truth",
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", "--root", dest="root", required=True, type=Path)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--protocol", required=True, type=Path)
    parser.add_argument("--protocol-sha256", required=True)
    parser.add_argument("--notified-summary-sha256", required=True)
    parser.add_argument("--completed-result-notification-received", action="store_true")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    if not args.completed_result_notification_received:
        parser.error("Wait for explicit completion; original RUN was not inspected")
    for value in (args.protocol_sha256, args.notified_summary_sha256):
        if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            parser.error("Completion must bind exact lowercase SHA-256 values")
    root, run, output = args.root.resolve(), args.run.resolve(), args.output.resolve()
    if output.exists() or output.is_relative_to(root) or output.is_relative_to(run):
        parser.error("Audit output must be new and outside the frozen repository and RUN")
    with no_native_imports() as attempts:
        summary_path = run / "summary.json"
        if not summary_path.is_file() or raw_hash(summary_path) != args.notified_summary_sha256:
            parser.error("Completed summary is absent or differs from the completion notice")
        if strict_json(summary_path.read_bytes()).get("status") != "completed":
            parser.error("Failed or unfinished attempts cannot be reported as completed audits")
        auditor = Audit(
            root, run, args.protocol.resolve(), args.protocol_sha256, args.notified_summary_sha256
        )
        auditor.provenance()
        auditor.source_phases()
        auditor.inputs_and_training()
        auditor.model()
        auditor.training_extras()
        auditor.sources_and_tracks()
        auditor.scoring()
        auditor.fresh_anchor()
        auditor.actor()
        auditor.finish()
        auditor.result["forbidden_import_attempts"] = attempts
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as stream:
        stream.write(encoded(auditor.result) + b"\n")
    print(
        encoded(
            {
                "audit_passed": auditor.result["audit_passed"],
                "checks_performed": auditor.checks,
                "failure_count": len(auditor.failures),
                "audit_sha256": raw_hash(output),
                "protocol_sha256": auditor.protocol_sha,
                "summary_sha256": auditor.notified_summary_sha,
                "development_screen_passed": auditor.result["development_screening"]["passed"],
            }
        ).decode()
    )
    if auditor.failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
