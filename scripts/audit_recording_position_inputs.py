"""Independent pixels, rational targets and saved-center compatibility audit.

This entry reads validated collection images and annotations, but imports no
native model package and makes no model, training or inference call. Its oracle
uses literal contract dimensions, NumPy placement and one Pillow resize; it does
not call the production canvas geometry or projection helpers. A saved historical
center manifest is hash-bound as historical evidence, never rewritten to match
today's implementation hashes.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import math
import platform
import re
from collections import Counter
from contextlib import ExitStack
from datetime import UTC, datetime
from fractions import Fraction
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import numpy as np
from PIL import Image

from maple_vision import recording_canvas_inputs
from maple_vision.catalog import canonical_json
from maple_vision.local_files import publish_new, read_regular
from maple_vision.recording_canvas_inputs import (
    materialize_collection_canvas_inputs,
    validate_collection_position_inputs,
)
from maple_vision.recording_collection import validate_recording_collection
from maple_vision.recording_dataset import MAX_ANNOTATION_BYTES, _document, _new_destination
from maple_vision.recordings import MAX_FRAME_BYTES

CONTRACT = "project_canvas320_position_v1"
CENTER_CONTRACT = "project_canvas320_v1"
SLOTS = ("center", "nw", "ne", "sw", "se")
CLASSES = ("player", "actor_caption")
MAX_REPORT_BYTES = 32 * 1024 * 1024
ORACLE_LIMITS = {"max_abs_error_model_px": 1e-12, "max_abs_error_normalized": 2e-15}
SOURCE_MODULES = tuple(
    "maple_vision." + name
    for name in (
        "recording_canvas_inputs",
        "recording_collection",
        "recording_dataset",
        "recording_input_contract",
        "recording_source_canvas",
        "recordings",
        "catalog",
        "local_files",
        "onnx_detector",
        "scene",
        "training",
    )
)
TARGET_FIELDS = (
    "object_id",
    "class_id",
    "class_index",
    "source_bbox",
    "canonical_bbox",
    "normalized_xywh",
)
SOURCE_FIELDS = (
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
)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encoded(value: Any) -> bytes:
    return (canonical_json(value) + "\n").encode()


def require_equal(actual: Any, expected: Any, label: str) -> None:
    if canonical_json(actual) != canonical_json(expected):
        raise ValueError(f"independent position audit: {label} differs")


def read(path: Path, limit: int = MAX_FRAME_BYTES) -> bytes:
    absolute = path.absolute()
    if any(item.is_symlink() or item.is_junction() for item in (absolute, *absolute.parents)):
        raise ValueError("independent position audit paths must not contain links or junctions")
    return read_regular(path, limit, "independent position audit input")


def source_hashes() -> dict[str, str]:
    package = Path(recording_canvas_inputs.__file__).parent
    return {
        "scripts/audit_recording_position_inputs.py": sha(read(Path(__file__), 256 * 1024)),
        **{
            name: sha(read(package / (name.rsplit(".", 1)[1] + ".py"), 256 * 1024))
            for name in SOURCE_MODULES
        },
    }


def oracle_padding(width: int, height: int, slot: str) -> tuple[int, int]:
    if any(type(value) is not int or not 1 <= value <= 320 for value in (width, height)):
        raise ValueError("independent position oracle requires integer ROI dimensions 1..320")
    if not isinstance(slot, str) or slot not in SLOTS:
        raise ValueError("independent position oracle requires a registered slot")
    spare_x, spare_y = 320 - width, 320 - height
    center_x, center_y = spare_x // 2, spare_y // 2
    offsets = {"center": (0, 0), "nw": (-32, -32), "ne": (32, -32), "sw": (-32, 32), "se": (32, 32)}
    dx, dy = offsets[slot]
    return min(spare_x, max(0, center_x + dx)), min(spare_y, max(0, center_y + dy))


def oracle_pixels(crop: np.ndarray, slot: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if crop.ndim != 3 or crop.shape[2] != 3 or crop.dtype != np.uint8:
        raise ValueError("independent position oracle requires native RGB uint8 pixels")
    height, width, _ = crop.shape
    left, top = oracle_padding(width, height, slot)
    canvas = np.full((320, 320, 3), 114, dtype=np.uint8)
    canvas[top : top + height, left : left + width] = crop
    rgb = np.asarray(Image.fromarray(canvas).resize((512, 512), Image.Resampling.BILINEAR))
    tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=np.float32)
    tensor /= np.float32(255)
    return canvas, rgb, tensor


def oracle_transform(width: int, height: int, slot: str, *, variant: bool) -> dict[str, Any]:
    left, top = oracle_padding(width, height, slot)
    rectangle = [left, top, left + width, top + height]
    result = {
        "original_width": width,
        "original_height": height,
        "canvas_width": 320,
        "canvas_height": 320,
        "model_width": 512,
        "model_height": 512,
        "pad_left": left,
        "pad_top": top,
        "pad_right": 320 - left - width,
        "pad_bottom": 320 - top - height,
        "content_rect": rectangle,
        "model_content_rect": [value * (8 / 5) for value in rectangle],
        "effective_pad_x": left * (8 / 5),
        "effective_pad_y": top * (8 / 5),
        "scale_numerator": 8,
        "scale_denominator": 5,
        "scale_x": 8 / 5,
        "scale_y": 8 / 5,
        "outside_region_observed": False,
    }
    if variant:
        result["slot_id"] = slot
    return result


def oracle_targets(
    objects: list[dict[str, Any]], region: list[int], slot: str
) -> list[dict[str, Any]]:
    left, top, right, bottom = region
    px, py = oracle_padding(right - left, bottom - top, slot)
    result = []
    for item in objects:
        x1, y1, x2, y2 = item["bbox"]
        box = [
            Fraction(number * 8, 5)
            for number in (x1 - left + px, y1 - top + py, x2 - left + px, y2 - top + py)
        ]
        normalized = [
            (box[0] + box[2]) / 1024,
            (box[1] + box[3]) / 1024,
            (box[2] - box[0]) / 512,
            (box[3] - box[1]) / 512,
        ]
        result.append(
            {
                "object_id": item["object_id"],
                "class_id": item["class_id"],
                "class_index": CLASSES.index(item["class_id"]),
                "source_bbox": item["bbox"],
                "canonical_bbox": box,
                "normalized_xywh": normalized,
            }
        )
    return result


def check_targets(
    sample: dict[str, Any], review: dict[str, Any], slot: str, label: bytes
) -> list[dict[str, Any]]:
    wanted = oracle_targets(review["objects"], sample["region"], slot)
    if len(sample["targets"]) != len(wanted):
        raise ValueError("independent position audit omits a reviewed object")
    records, lines, saved_rows, expected_rows = [], [], [], []
    for actual, expected in zip(sample["targets"], wanted, strict=True):
        if set(actual) != set(TARGET_FIELDS):
            raise ValueError("independent position audit target fields differ")
        for key in ("object_id", "class_id", "class_index", "source_bbox"):
            require_equal(actual[key], expected[key], f"original object {key}")
        errors = {}
        for key, error_name in (
            ("canonical_bbox", "max_abs_error_model_px"),
            ("normalized_xywh", "max_abs_error_normalized"),
        ):
            values = actual[key]
            if (
                not isinstance(values, list)
                or len(values) != 4
                or any(type(value) is not float or not math.isfinite(value) for value in values)
            ):
                raise ValueError("independent position audit requires finite float coordinates")
            error = max(
                abs(value - float(exact))
                for value, exact in zip(values, expected[key], strict=True)
            )
            if error > ORACLE_LIMITS[error_name]:
                raise ValueError(f"independent position audit {key} differs from rational oracle")
            errors[error_name] = error
        lines.append(
            str(expected["class_index"])
            + " "
            + " ".join(f"{v:.17g}" for v in actual["normalized_xywh"])
        )
        saved_rows.append([actual["class_index"], *actual["normalized_xywh"]])
        expected_rows.append([expected["class_index"], *map(float, expected["normalized_xywh"])])
        records.append(
            {
                **actual,
                **errors,
                "canonical_bbox_rational": [str(v) for v in expected["canonical_bbox"]],
                "normalized_xywh_rational": [str(v) for v in expected["normalized_xywh"]],
            }
        )
    expected_label = ("\n".join(lines) + ("\n" if lines else "")).encode()
    if label != expected_label or not np.array_equal(
        np.asarray(saved_rows, dtype=np.float32).reshape(-1, 5),
        np.asarray(expected_rows, dtype=np.float32).reshape(-1, 5),
    ):
        raise ValueError("independent position audit saved labels/float32 targets differ")
    return records


def check_view(
    project_inputs: Path,
    sample: dict[str, Any],
    crop: np.ndarray,
    review: dict[str, Any],
    slot: str,
    *,
    variant: bool,
) -> dict[str, Any]:
    height, width, _ = crop.shape
    require_equal(
        sample["transform"],
        oracle_transform(width, height, slot, variant=variant),
        "canvas transform",
    )
    counts = Counter(item["class_id"] for item in review["objects"])
    require_equal(sample["objects"], len(review["objects"]), "complete object count")
    require_equal(
        sample["class_counts"], {name: counts[name] for name in CLASSES}, "complete class counts"
    )
    canvas, rgb, tensor = oracle_pixels(crop, slot)
    output = io.BytesIO()
    Image.fromarray(rgb).save(output, format="PNG")
    image = read(project_inputs / sample["image"])
    label = read(project_inputs / sample["label"])
    if image != output.getvalue():
        raise ValueError("independent position audit PNG differs from native source pixel oracle")
    hashes = {
        "image_sha256": sha(image),
        "image_rgb_sha256": sha(rgb.tobytes()),
        "canvas_rgb_sha256": sha(canvas.tobytes()),
        "label_sha256": sha(label),
        "float32_tensor_sha256": sha(tensor.tobytes()),
    }
    for key, value in hashes.items():
        if variant or key != "float32_tensor_sha256":
            require_equal(sample[key], value, key)
    return {
        **hashes,
        "targets": check_targets(sample, review, slot, label),
        "rgb_matches": True,
        "png_matches": True,
        "tensor_matches": True,
        "full_targets_match": True,
    }


def original_crop(collection: Path, source: dict[str, Any]) -> np.ndarray:
    original_raw = read(collection / source["source_image"])
    crop_raw = read(collection / source["image"])
    require_equal(sha(original_raw), source["source_image_sha256"], "original PNG hash")
    require_equal(sha(crop_raw), source["image_sha256"], "original crop PNG hash")
    with Image.open(io.BytesIO(original_raw)) as image:
        rgb = image.convert("RGB")
        require_equal(sha(rgb.tobytes()), source["source_rgb_sha256"], "original RGB hash")
        crop = np.array(rgb.crop(tuple(source["region"])), copy=True)
    with Image.open(io.BytesIO(crop_raw)) as saved:
        if saved.mode != "RGB" or not np.array_equal(np.asarray(saved), crop):
            raise ValueError("independent position audit crop differs from original reviewed ROI")
    require_equal(sha(crop.tobytes()), source["image_rgb_sha256"], "original crop RGB hash")
    return crop


def _center_inventory(root: Path, expected: set[str]) -> dict[str, str]:
    absolute = root.absolute()
    if any(path.is_symlink() or path.is_junction() for path in (absolute, *absolute.parents)):
        raise ValueError("saved center input root must not contain links")
    if not root.is_dir():
        raise ValueError("saved center input root must be a directory")
    files, directories, pending = {}, set(), [root]
    entries = 0
    while pending:
        for path in pending.pop().iterdir():
            entries += 1
            if entries > len(expected) + 6:
                raise ValueError("saved center inputs contain extra entries")
            if path.is_symlink() or path.is_junction():
                raise ValueError("saved center inputs must not contain links")
            relative = path.relative_to(root).as_posix()
            if path.is_dir():
                directories.add(relative)
                pending.append(path)
            elif path.is_file():
                files[relative] = sha(read(path))
            else:
                raise ValueError("saved center inputs must contain regular files")
    if set(files) != expected or directories != {
        "images",
        "images/train",
        "images/val",
        "labels",
        "labels/train",
        "labels/val",
    }:
        raise ValueError("saved center inputs contain extra or missing files/directories")
    return files


def compare_center(
    center: Path, project_inputs: Path, receipt: dict[str, Any], *, mode: str
) -> dict[str, Any]:
    expected_files = {"manifest.json", "data.yaml"}
    for sample in receipt["samples"]:
        expected_files.update((sample["image"], sample["label"]))
    hashes = _center_inventory(center, expected_files)
    historical = _document(
        read(center / "manifest.json", MAX_ANNOTATION_BYTES), "saved center manifest"
    )
    expected_keys = set(receipt) - {
        "base_samples",
        "variants",
        "base_loader_order",
        "base_loader_order_sha256",
        "variant_statistics",
        "validated",
        "manifest_sha256",
        "frames",
        "split_frames",
        "class_counts",
        "omitted_canonical_views_materialized",
        "independent_session_evaluation",
    }
    if set(historical) != expected_keys:
        raise ValueError("saved center manifest fields differ from the historical contract")
    require_equal(historical["schema_version"], 1, "saved center schema")
    require_equal(historical["contract"], CENTER_CONTRACT, "saved center contract")
    expected_spec = dict(receipt["input_spec"])
    for key in (
        "max_offset_source_px",
        "position_slots",
        "slot_order_version",
        "train_sampling",
        "slot_schedule",
        "validation_placement",
        "inference_placement",
        "base_loader_order",
        "duplicate_slots",
    ):
        expected_spec.pop(key)
    expected_spec.update(
        schema_version=1,
        contract=CENTER_CONTRACT,
        placement="center_floor_left_top_remainder_right_bottom",
    )
    require_equal(historical["input_spec"], expected_spec, "saved center fixed input spec")
    for key in expected_keys - {
        "schema_version",
        "contract",
        "input_spec",
        "implementation_sha256",
        "dependencies",
    }:
        require_equal(historical[key], receipt[key], f"saved center {key}")
    implementation = historical["implementation_sha256"]
    if (
        not isinstance(implementation, dict)
        or set(implementation) != set(receipt["implementation_sha256"])
        or any(
            not isinstance(v, str) or re.fullmatch(r"[0-9a-f]{64}", v) is None
            for v in implementation.values()
        )
    ):
        raise ValueError("saved center historical implementation bindings are invalid")
    dependencies = historical["dependencies"]
    if (
        not isinstance(dependencies, dict)
        or set(dependencies) != {"numpy", "Pillow"}
        or any(not isinstance(v, str) or not 1 <= len(v) <= 128 for v in dependencies.values())
    ):
        raise ValueError("saved center historical dependency bindings are invalid")
    for path in expected_files - {"manifest.json"}:
        if read(center / path) != read(project_inputs / path):
            raise ValueError("saved center PNG/label/YAML bytes changed")
    for sample in historical["samples"]:
        for key in ("image", "label"):
            require_equal(hashes[sample[key]], sample[key + "_sha256"], "saved center file binding")
    require_equal(hashes["data.yaml"], historical["data_yaml_sha256"], "saved center YAML binding")
    order = {
        split: [
            sample["sample_id"]
            for sample in sorted(historical["samples"], key=lambda s: s["image"])
            if sample["split"] == split
        ]
        for split in ("train", "val")
    }
    require_equal(order, receipt["base_loader_order"], "saved center loader order")
    bases = {sample["sample_id"]: sample for sample in receipt["samples"]}
    for variant in receipt["variants"]:
        if variant["slot_id"] == "center":
            base = bases[variant["base_sample_id"]]
            for key in ("image", "label"):
                if read(center / base[key]) != read(project_inputs / variant[key]):
                    raise ValueError(
                        "position center variant differs from saved legacy center bytes"
                    )
    count = len(receipt["samples"])
    return {
        "mode": mode,
        "manifest_sha256": hashes["manifest.json"],
        "contract": CENTER_CONTRACT,
        "bound_file_count": len(hashes),
        "byte_equal_file_count": len(hashes) - 1,
        "image_file_count": count,
        "label_file_count": count,
        "data_yaml_file_count": 1,
        "base_samples_equal": True,
        "base_ids_equal": True,
        "base_loader_order_equal": True,
        "center_variants_equal": True,
        "bound_files_sha256": hashes,
        "historical_implementation_sha256": implementation,
        "historical_dependencies": dependencies,
        "manifest_comparison": (
            "source_samples_spec_equal_historical_implementation_and_dependencies_preserved"
        ),
    }


def run(
    collection: Path, project_inputs: Path, output: Path, *, center_inputs: Path | None = None
) -> dict[str, Any]:
    collection, project_inputs, output = map(Path, (collection, project_inputs, output))
    if center_inputs is not None:
        center_inputs = Path(center_inputs)
    inputs = (collection, project_inputs) + (() if center_inputs is None else (center_inputs,))
    destination = _new_destination(output, *inputs)
    initial_implementations = source_hashes()
    dependencies = {
        "Python": platform.python_version(),
        **{name: version(name) for name in ("numpy", "Pillow")},
    }
    source_receipt = validate_recording_collection(collection)
    receipt = validate_collection_position_inputs(collection, project_inputs)
    if receipt.get("contract") != CONTRACT:
        raise ValueError("independent audit requires the explicit position input contract")
    raw_source = read(collection / "manifest.json", MAX_ANNOTATION_BYTES)
    source = _document(raw_source, "source collection manifest")
    require_equal(sha(raw_source), source_receipt["manifest_sha256"], "validated source manifest")
    require_equal(
        sha(raw_source), receipt["source_collection_manifest_sha256"], "derived source binding"
    )
    require_equal(
        receipt["assignment_sha256"], source_receipt["assignment_sha256"], "assignment binding"
    )
    require_equal(
        [s["sample_id"] for s in receipt["samples"]],
        [s["sample_id"] for s in source["samples"]],
        "original base ID order",
    )
    reviews, references = {}, {}
    for reference in source["references"]:
        reference_id = reference["reference_id"]
        raw = read(collection / reference["annotations"], MAX_ANNOTATION_BYTES)
        require_equal(sha(raw), reference["annotations_sha256"], "original annotation hash")
        annotation = _document(raw, "source reference annotations")
        reviews[reference_id] = {row["source_sequence"]: row for row in annotation["frames"]}
        references[reference_id] = reference
    order = {
        split: [
            s["sample_id"]
            for s in sorted(source["samples"], key=lambda s: s["image"])
            if s["split"] == split
        ]
        for split in ("train", "val")
    }
    require_equal(receipt["base_loader_order"], order, "unchanged original loader order")
    require_equal(
        receipt["base_loader_order_sha256"],
        sha(canonical_json(order).encode()),
        "loader order hash",
    )
    variants = {v["variant_id"]: v for v in receipt["variants"]}
    if len(variants) != len(receipt["variants"]):
        raise ValueError("independent position audit found duplicate variant IDs")
    require_equal(
        [identity for base in receipt["base_samples"] for identity in base["variant_ids"]],
        [item["variant_id"] for item in receipt["variants"]],
        "complete registered variant inventory",
    )
    base_records, variant_records = [], []
    for source_sample, base, metadata in zip(
        source["samples"], receipt["samples"], receipt["base_samples"], strict=True
    ):
        base_id = sha(
            canonical_json(
                {key: source_sample[key] for key in ("source_sha256", "source_sequence", "region")}
            ).encode()
        )
        require_equal(base["sample_id"], base_id, "independent original base identity")
        require_equal(metadata["base_sample_id"], base_id, "review base identity")
        for key in SOURCE_FIELDS:
            require_equal(base[key], source_sample[key], f"original source {key}")
        for key in ("image", "label"):
            require_equal(base[key], source_sample[key], f"original loader {key} filename")
        for key, source_key in (
            ("source_crop", "image"),
            ("source_crop_sha256", "image_sha256"),
            ("source_crop_rgb_sha256", "image_rgb_sha256"),
        ):
            require_equal(base[key], source_sample[source_key], key)
        review = reviews[base["reference_id"]][base["source_sequence"]]
        review_sha = sha(encoded(review))
        annotation_sha = references[base["reference_id"]]["annotations_sha256"]
        require_equal(
            metadata["source_review"], review, "complete original review including associations"
        )
        require_equal(metadata["source_review_sha256"], review_sha, "original review binding")
        require_equal(
            metadata["source_annotation_sha256"], annotation_sha, "original annotation binding"
        )
        slots = list(SLOTS) if base["split"] == "train" else ["center"]
        require_equal(metadata["slot_ids"], slots, "registered slot inventory")
        crop = original_crop(collection, source_sample)
        centered = check_view(project_inputs, base, crop, review, "center", variant=False)
        transforms, rgbs, base_variants = set(), set(), []
        for variant_id, slot in zip(metadata["variant_ids"], slots, strict=True):
            item = variants[variant_id]
            require_equal(item["base_sample_id"], base_id, "variant base identity")
            require_equal(item["slot_id"], slot, "variant slot")
            require_equal(item["sample_id"], variant_id, "variant sample identity")
            expected_id = sha(
                canonical_json(
                    {
                        "input_spec": receipt["input_spec"],
                        "base_sample_id": base_id,
                        "slot_id": slot,
                        "transform": item["transform"],
                    }
                ).encode()
            )
            if variant_id != expected_id or variant_id == base_id:
                raise ValueError("independent position audit variant is not contract-bound")
            for key in (
                *SOURCE_FIELDS,
                "source_crop",
                "source_crop_sha256",
                "source_crop_rgb_sha256",
            ):
                require_equal(item[key], base[key], f"variant original {key}")
            require_equal(item["source_review_sha256"], review_sha, "variant review binding")
            require_equal(
                item["source_annotation_sha256"], annotation_sha, "variant annotation binding"
            )
            checked = check_view(project_inputs, item, crop, review, slot, variant=True)
            base_variants.append(variant_id)
            transforms.add(oracle_padding(crop.shape[1], crop.shape[0], slot))
            rgbs.add(checked["image_rgb_sha256"])
            variant_records.append(
                {
                    **{
                        key: item[key]
                        for key in (
                            "variant_id",
                            "base_sample_id",
                            "slot_id",
                            "split",
                            "reference_id",
                            "source_sequence",
                            "objects",
                            "class_counts",
                            "source_review_sha256",
                            "source_annotation_sha256",
                        )
                    },
                    **checked,
                }
            )
        require_equal(metadata["distinct_transforms"], len(transforms), "distinct placement count")
        require_equal(metadata["distinct_rgb"], len(rgbs), "distinct RGB count")
        base_records.append(
            {
                "base_sample_id": base_id,
                **{
                    key: base[key]
                    for key in (
                        "split",
                        "reference_id",
                        "source_sequence",
                        "source_crop_sha256",
                        "source_crop_rgb_sha256",
                        "objects",
                        "class_counts",
                    )
                },
                "source_review_sha256": review_sha,
                "source_annotation_sha256": annotation_sha,
                "source_review": review,
                "slot_ids": slots,
                "variant_ids": base_variants,
                "distinct_transforms": len(transforms),
                "distinct_rgb": len(rgbs),
                "center_image_sha256": centered["image_sha256"],
                "center_label_sha256": centered["label_sha256"],
                "center_image_rgb_sha256": centered["image_rgb_sha256"],
                "center_float32_tensor_sha256": centered["float32_tensor_sha256"],
                "full_review_preserved": True,
                "source_crop_matches_original": True,
            }
        )
    require_equal(
        [v["variant_id"] for v in variant_records],
        [v["variant_id"] for v in receipt["variants"]],
        "complete ordered variants",
    )
    with ExitStack() as stack:
        if center_inputs is None:
            temporary = Path(
                stack.enter_context(TemporaryDirectory(prefix="maple-center-compatibility-"))
            )
            center_inputs = temporary / "center"
            materialize_collection_canvas_inputs(collection, center_inputs)
            mode = "current_default_materialization"
        else:
            mode = "saved_center_inputs"
        compatibility = compare_center(center_inputs, project_inputs, receipt, mode=mode)
        require_equal(
            validate_recording_collection(collection),
            source_receipt,
            "source unchanged during audit",
        )
        require_equal(
            validate_collection_position_inputs(collection, project_inputs),
            receipt,
            "derived unchanged during audit",
        )
        require_equal(
            _center_inventory(center_inputs, set(compatibility["bound_files_sha256"])),
            compatibility["bound_files_sha256"],
            "historical center files unchanged",
        )
        require_equal(source_hashes(), initial_implementations, "audit implementation unchanged")
        data_yaml = read(project_inputs / "data.yaml")
        require_equal(sha(data_yaml), receipt["data_yaml_sha256"], "input configuration YAML")

        def counts(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
            return {
                split: {
                    name: sum(row["class_counts"][name] for row in rows if row["split"] == split)
                    for name in CLASSES
                }
                for split in ("train", "val")
            }

        report = {
            "schema_version": 1,
            "kind": "recording_position_inputs_independent_audit",
            "created_at": datetime.now(UTC).isoformat(),
            "input_contract": CONTRACT,
            "input_spec": receipt["input_spec"],
            "input_spec_sha256": sha(canonical_json(receipt["input_spec"]).encode()),
            "collection_manifest_sha256": source_receipt["manifest_sha256"],
            "assignment_sha256": receipt["assignment_sha256"],
            "canonical_input_manifest_sha256": receipt["manifest_sha256"],
            "data_yaml_sha256": sha(data_yaml),
            "base_frames": len(base_records),
            "base_split_counts": {
                split: sum(row["split"] == split for row in base_records)
                for split in ("train", "val")
            },
            "variant_frames": len(variant_records),
            "variant_split_counts": {
                split: sum(row["split"] == split for row in variant_records)
                for split in ("train", "val")
            },
            "base_objects": sum(row["objects"] for row in base_records),
            "variant_objects": sum(row["objects"] for row in variant_records),
            "base_class_counts": counts(base_records),
            "variant_class_counts": counts(variant_records),
            "base_negative_frames": sum(row["objects"] == 0 for row in base_records),
            "variant_negative_frames": sum(row["objects"] == 0 for row in variant_records),
            "base_partial_association_frames": sum(
                row["source_review"]["association_coverage"] == "partial" for row in base_records
            ),
            "base_loader_order": order,
            "base_loader_order_sha256": receipt["base_loader_order_sha256"],
            "base_samples": base_records,
            "variants": variant_records,
            "center_compatibility": compatibility,
            "source_unchanged": True,
            "derived_unchanged": True,
            "oracle_limits": ORACLE_LIMITS,
            "implementation_sha256": initial_implementations,
            "dependencies": dependencies,
            "evidence_boundaries": {
                "model_constructions": 0,
                "model_forward_calls": 0,
                "training_calls": 0,
                "optimizer_steps": 0,
                "real_image_model_calls": 0,
                "independent_session_evaluation": False,
                "accuracy_claim": False,
            },
        }
        publish_new(
            destination, encoded(report), MAX_REPORT_BYTES, "independent position input audit"
        )
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("collection", type=Path)
    parser.add_argument("project_inputs", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--center-inputs",
        type=Path,
        help="saved historical center inputs to compare without rewriting",
    )
    args = parser.parse_args()
    report = run(
        args.collection, args.project_inputs, args.output, center_inputs=args.center_inputs
    )
    print(
        canonical_json(
            {
                key: report[key]
                for key in ("kind", "base_frames", "variant_frames", "variant_objects")
            }
        )
    )


if __name__ == "__main__":
    main()
