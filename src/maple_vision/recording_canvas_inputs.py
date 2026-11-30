"""Source-bound collection materialization for the fixed native-pixel canvas.

The original collection and its integer annotations remain authoritative. A
validator regenerates all selected RGB, labels, geometry and metadata; changing
hashes alongside edited derivatives cannot turn them into valid inputs. This
module deliberately leaves the historical project-PIL implementation untouched.
"""

from __future__ import annotations

import io
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from .catalog import canonical_json
from .local_files import read_regular
from .recording_collection import (
    MAX_COLLECTION_REFERENCES,
    MAX_COLLECTION_SAMPLES,
    validate_recording_collection,
)
from .recording_dataset import (
    MAX_ANNOTATION_BYTES,
    RECORDING_DETECTION_CLASSES,
    _data_yaml,
    _document,
    _encoded,
    _new_destination,
    _no_symlinks,
    _sha,
    _write,
)
from .recording_input_contract import _check_duplicate, _derived_inventory, _source_inputs
from .recording_source_canvas import (
    MODEL_INPUT_SIZE,
    POSITION_SLOTS,
    PROJECT_CANVAS_CONTRACT,
    PROJECT_CANVAS_POSITION_CONTRACT,
    canvas_geometry,
    canvas_input_spec,
    canvas_model_rgb,
    position_canvas_geometry,
    position_canvas_input_spec,
    position_canvas_model_rgb,
    position_source_canvas_rgb,
    source_canvas_rgb,
)
from .recordings import MAX_FRAME_BYTES, _png
from .scene import ImageFrame

MAX_CANVAS_INPUT_PIXELS = 256_000_000
MAX_CANVAS_INPUT_BYTES = 1024 * 1024 * 1024
_MAX_TREE_ENTRIES = 3 * MAX_COLLECTION_SAMPLES + 4 * MAX_COLLECTION_REFERENCES + 16


def _size(value: object) -> int:
    if type(value) is not int or value != MODEL_INPUT_SIZE:
        raise ValueError("project_canvas320_v1 requires image_size=512")
    return value


def _no_links(path: Path) -> None:
    _no_symlinks(path)
    absolute = path.absolute()
    if any(item.is_junction() for item in (absolute, *absolute.parents)):
        raise ValueError("canvas input paths must not contain junctions")


def _tree_without_links(root: Path) -> None:
    """Reject Windows junctions before a recursive legacy validator can follow one."""
    _no_links(root)
    if not root.is_dir():
        raise ValueError("canvas input source or derived root must be a directory")
    pending = [root]
    entries = 0
    while pending:
        for child in pending.pop().iterdir():
            entries += 1
            if entries > _MAX_TREE_ENTRIES:
                raise ValueError("canvas input tree exceeds its inventory budget")
            if child.is_symlink() or child.is_junction():
                raise ValueError("canvas inputs must not contain symlinks or junctions")
            if child.is_dir():
                pending.append(child)
            elif not child.is_file():
                raise ValueError("canvas inputs must contain only regular files and directories")


def _inventory(root: Path) -> set[str]:
    _tree_without_links(root)
    return _derived_inventory(root)


def _read(path: Path, limit: int, label: str) -> bytes:
    _no_links(path)
    return read_regular(path, limit, label)


def _source(
    collection: Path,
) -> tuple[dict[str, Any], dict[str, Any], list[tuple[dict[str, Any], dict[str, Any], list[int]]]]:
    _tree_without_links(collection)
    summary, manifest, inputs = _source_inputs(collection, True)
    _budget(len(inputs))
    # Check the complete chosen set before creating a derived directory. No
    # sample may be silently skipped or fit/shrunk to make an oversize ROI work.
    for sample, _, region in inputs:
        geometry = canvas_geometry(sample["width"], sample["height"])
        if (geometry.width, geometry.height) != (region[2] - region[0], region[3] - region[1]):
            raise ValueError("source crop dimensions differ from the reviewed ROI")
    return summary, manifest, inputs


def _source_summary(collection: Path) -> dict[str, Any]:
    _tree_without_links(collection)
    return validate_recording_collection(collection)


def _budget(frames: int) -> None:
    if MODEL_INPUT_SIZE * MODEL_INPUT_SIZE * frames > MAX_CANVAS_INPUT_PIXELS:
        raise ValueError("canvas recording inputs exceed the total derived pixel budget")


def _implementation() -> dict[str, str]:
    # All new code and the reused source-validation/pixel helpers are honestly
    # bound. These are current files, never hashes copied from an old receipt.
    names = (
        "recording_canvas_inputs.py",
        "recording_source_canvas.py",
        "recording_input_contract.py",
        "recording_collection.py",
        "recording_dataset.py",
        "recordings.py",
        "onnx_detector.py",
    )
    return {
        name: _sha(_read(Path(__file__).with_name(name), 256 * 1024, "canvas implementation"))
        for name in names
    }


def _sample(
    collection: Path,
    source: dict[str, Any],
    review: dict[str, Any],
    region: list[int],
) -> tuple[dict[str, Any], bytes, bytes]:
    raw_crop = _read(collection / source["image"], MAX_FRAME_BYTES, "reviewed source crop")
    width, height, pixels = _png(raw_crop)
    if (
        _sha(raw_crop) != source["image_sha256"]
        or _sha(pixels) != source["image_rgb_sha256"]
        or (width, height) != (source["width"], source["height"])
    ):
        raise ValueError("source crop changed while deriving canvas inputs")
    frame = ImageFrame(source["source_sequence"], 0, width, height, pixels)
    geometry = canvas_geometry(width, height)
    canvas = source_canvas_rgb(frame)
    rgb = canvas_model_rgb(frame)
    encoded = io.BytesIO()
    Image.fromarray(rgb).save(encoded, format="PNG")
    raw_image = encoded.getvalue()
    targets = []
    lines = []
    left, top, _, _ = region
    for item in review["objects"]:
        x1, y1, x2, y2 = item["bbox"]
        canonical = [
            (x1 - left + geometry.pad_left) * geometry.scale_x,
            (y1 - top + geometry.pad_top) * geometry.scale_y,
            (x2 - left + geometry.pad_left) * geometry.scale_x,
            (y2 - top + geometry.pad_top) * geometry.scale_y,
        ]
        normalized = [
            (canonical[0] + canonical[2]) / (2 * MODEL_INPUT_SIZE),
            (canonical[1] + canonical[3]) / (2 * MODEL_INPUT_SIZE),
            (canonical[2] - canonical[0]) / MODEL_INPUT_SIZE,
            (canonical[3] - canonical[1]) / MODEL_INPUT_SIZE,
        ]
        class_index = RECORDING_DETECTION_CLASSES.index(item["class_id"])
        targets.append(
            {
                "object_id": item["object_id"],
                "class_id": item["class_id"],
                "class_index": class_index,
                "source_bbox": item["bbox"],
                "canonical_bbox": canonical,
                "normalized_xywh": normalized,
            }
        )
        lines.append(str(class_index) + " " + " ".join(f"{value:.17g}" for value in normalized))
    label = ("\n".join(lines) + ("\n" if lines else "")).encode()
    counts = Counter(item["class_id"] for item in review["objects"])
    return (
        {
            **{
                key: source[key]
                for key in (
                    "sample_id",
                    "reference_id",
                    "source_sha256",
                    "session_id",
                    "region",
                    "group_id",
                    "original_split",
                )
            },
            "source_sequence": source["source_sequence"],
            "split": source["split"],
            "source_image": source["source_image"],
            "source_image_sha256": source["source_image_sha256"],
            "source_rgb_sha256": source["source_rgb_sha256"],
            "source_crop": source["image"],
            "source_crop_sha256": source["image_sha256"],
            "source_crop_rgb_sha256": source["image_rgb_sha256"],
            "image": source["image"],
            "label": source["label"],
            "image_sha256": _sha(raw_image),
            "image_rgb_sha256": _sha(rgb.tobytes()),
            "canvas_rgb_sha256": _sha(canvas.tobytes()),
            "label_sha256": _sha(label),
            "width": MODEL_INPUT_SIZE,
            "height": MODEL_INPUT_SIZE,
            "objects": len(targets),
            "class_counts": {name: counts[name] for name in RECORDING_DETECTION_CLASSES},
            "transform": geometry.to_dict(),
            "targets": targets,
        },
        raw_image,
        label,
    )


def _manifest(
    source: dict[str, Any], summary: dict[str, Any], samples: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "kind": "recording_collection_canvas_inputs",
        "contract": PROJECT_CANVAS_CONTRACT,
        "input_spec": canvas_input_spec(),
        "scope": "development",
        "split_unit": "source_groups_development",
        "source_collection_manifest_sha256": summary["manifest_sha256"],
        "assignment_sha256": summary["assignment_sha256"],
        "references": source["references"],
        "source_groups": source["source_groups"],
        "statistics": source["statistics"],
        "classes": list(RECORDING_DETECTION_CLASSES),
        "image_size": MODEL_INPUT_SIZE,
        "data_yaml_sha256": _sha(_encoded(_data_yaml())),
        "implementation_sha256": _implementation(),
        "dependencies": {name: version(name) for name in ("numpy", "Pillow")},
        "samples": samples,
        "omitted_frames": source["omitted_frames"],
    }


def _receipt(manifest: dict[str, Any], raw_manifest: bytes) -> dict[str, Any]:
    samples = manifest["samples"]
    return {
        **manifest,
        "validated": True,
        "manifest_sha256": _sha(raw_manifest),
        "frames": len(samples),
        "split_frames": {
            split: sum(sample["split"] == split for sample in samples) for split in ("train", "val")
        },
        "class_counts": {
            split: {
                name: sum(
                    sample["class_counts"][name] for sample in samples if sample["split"] == split
                )
                for name in RECORDING_DETECTION_CLASSES
            }
            for split in ("train", "val")
        },
        "omitted_canonical_views_materialized": False,
        "independent_session_evaluation": False,
    }


def materialize_collection_canvas_inputs(
    collection: Path,
    output: Path,
    image_size: int = MODEL_INPUT_SIZE,
    *,
    input_contract: str = PROJECT_CANVAS_CONTRACT,
) -> dict[str, Any]:
    """Create native-pixel canvas inputs for exactly the chosen collection views."""
    if input_contract == PROJECT_CANVAS_POSITION_CONTRACT:
        return materialize_collection_position_inputs(collection, output, image_size)
    if input_contract != PROJECT_CANVAS_CONTRACT:
        raise ValueError("unknown collection canvas input contract")
    _size(image_size)
    collection = Path(collection)
    _no_links(Path(output))
    destination = _new_destination(Path(output), collection)
    source_summary, source, inputs = _source(collection)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir()
    samples = []
    seen: dict[str, str] = {}
    total_bytes = 0
    for item, review, region in inputs:
        sample, image, label = _sample(collection, item, review, region)
        _check_duplicate(sample, seen)
        total_bytes += len(image) + len(label)
        if total_bytes > MAX_CANVAS_INPUT_BYTES:
            raise ValueError("canvas recording inputs exceed the total derived byte budget")
        _write(destination / sample["image"], image)
        _write(destination / sample["label"], label)
        samples.append(sample)
    raw_data = _encoded(_data_yaml())
    _write(destination / "data.yaml", raw_data)
    manifest = _manifest(source, source_summary, samples)
    raw_manifest = _encoded(manifest)
    if (
        len(raw_manifest) > MAX_ANNOTATION_BYTES
        or total_bytes + len(raw_manifest) + len(raw_data) > MAX_CANVAS_INPUT_BYTES
    ):
        raise ValueError("canvas recording inputs exceed the metadata/byte budget")
    _write(destination / "manifest.json", raw_manifest)
    if _source_summary(collection) != source_summary:
        raise ValueError("source collection changed while deriving canvas inputs")
    return validate_collection_canvas_inputs(collection, destination)


def validate_collection_canvas_inputs(collection: Path, derived: Path) -> dict[str, Any]:
    """Rebuild all canonical pixels, labels and bindings from the full collection."""
    collection, derived = Path(collection), Path(derived)
    raw_header = _read(derived / "manifest.json", MAX_ANNOTATION_BYTES, "canvas input manifest")
    header = _document(raw_header, "canvas input manifest")
    if header.get("contract") == PROJECT_CANVAS_POSITION_CONTRACT:
        return validate_collection_position_inputs(collection, derived)
    actual = _inventory(derived)
    source_summary, source, inputs = _source(collection)
    raw_manifest = _read(derived / "manifest.json", MAX_ANNOTATION_BYTES, "canvas input manifest")
    manifest = _document(raw_manifest, "canvas input manifest")
    _size(manifest.get("image_size"))
    expected = {"manifest.json", "data.yaml"}
    hashes = {"manifest.json": _sha(raw_manifest)}
    seen: dict[str, str] = {}
    samples = []
    total_bytes = len(raw_manifest)
    data = _encoded(_data_yaml())
    if _read(derived / "data.yaml", 64 * 1024, "canvas input YAML") != data:
        raise ValueError("canvas input YAML differs")
    hashes["data.yaml"] = _sha(data)
    total_bytes += len(data)
    for item, review, region in inputs:
        sample, image, label = _sample(collection, item, review, region)
        _check_duplicate(sample, seen)
        for key, raw in (("image", image), ("label", label)):
            relative = sample[key]
            expected.add(relative)
            observed = _read(derived / relative, MAX_FRAME_BYTES, "canvas input file")
            if observed != raw:
                raise ValueError(f"canvas input {key} differs from source-derived pixels/targets")
            hashes[relative] = _sha(raw)
            total_bytes += len(raw)
        if total_bytes > MAX_CANVAS_INPUT_BYTES:
            raise ValueError("canvas recording inputs exceed the total derived byte budget")
        samples.append(sample)
    regenerated = _manifest(source, source_summary, samples)
    if canonical_json(manifest) != canonical_json(regenerated):
        raise ValueError("canvas input manifest differs from verified source derivation")
    if actual != expected:
        raise ValueError("canvas inputs contain extra or missing files")
    for relative, expected_hash in hashes.items():
        raw = _read(derived / relative, MAX_FRAME_BYTES, "validated canvas input")
        if _sha(raw) != expected_hash:
            raise ValueError("canvas input file changed during validation")
    if _inventory(derived) != expected or _source_summary(collection) != source_summary:
        raise ValueError("canvas input inventory or source changed during validation")
    return _receipt(manifest, raw_manifest)


def _position_source(
    collection: Path,
) -> tuple[dict[str, Any], dict[str, Any], list[tuple[dict[str, Any], dict[str, Any], list[int]]]]:
    summary, source, inputs = _source(collection)
    # The centered loader copies are storage, not extra training exposures.
    # Count every stored image before allocating any derivative directory.
    _budget(len(inputs) + sum(5 if item["split"] == "train" else 1 for item, _, _ in inputs))
    return summary, source, inputs


def _position_sample(
    collection: Path,
    base: dict[str, Any],
    review: dict[str, Any],
    source_annotation_sha256: str,
    slot_id: str,
) -> tuple[dict[str, Any], bytes, bytes]:
    raw_crop = _read(collection / base["source_crop"], MAX_FRAME_BYTES, "position source crop")
    width, height, pixels = _png(raw_crop)
    left, top, right, bottom = base["region"]
    if (
        _sha(raw_crop) != base["source_crop_sha256"]
        or _sha(pixels) != base["source_crop_rgb_sha256"]
        or (width, height) != (right - left, bottom - top)
    ):
        raise ValueError("source crop changed while deriving position inputs")
    frame = ImageFrame(base["source_sequence"], 0, width, height, pixels)
    geometry = position_canvas_geometry(width, height, slot_id)
    canvas = position_source_canvas_rgb(frame, slot_id)
    rgb = position_canvas_model_rgb(frame, slot_id)
    encoded = io.BytesIO()
    Image.fromarray(rgb).save(encoded, format="PNG")
    raw_image = encoded.getvalue()
    targets = []
    lines = []
    for item in review["objects"]:
        x1, y1, x2, y2 = item["bbox"]
        canonical = [
            (x1 - left + geometry.pad_left) * geometry.scale_x,
            (y1 - top + geometry.pad_top) * geometry.scale_y,
            (x2 - left + geometry.pad_left) * geometry.scale_x,
            (y2 - top + geometry.pad_top) * geometry.scale_y,
        ]
        normalized = [
            (canonical[0] + canonical[2]) / (2 * MODEL_INPUT_SIZE),
            (canonical[1] + canonical[3]) / (2 * MODEL_INPUT_SIZE),
            (canonical[2] - canonical[0]) / MODEL_INPUT_SIZE,
            (canonical[3] - canonical[1]) / MODEL_INPUT_SIZE,
        ]
        class_index = RECORDING_DETECTION_CLASSES.index(item["class_id"])
        targets.append(
            {
                "object_id": item["object_id"],
                "class_id": item["class_id"],
                "class_index": class_index,
                "source_bbox": item["bbox"],
                "canonical_bbox": canonical,
                "normalized_xywh": normalized,
            }
        )
        lines.append(str(class_index) + " " + " ".join(f"{value:.17g}" for value in normalized))
    label = ("\n".join(lines) + ("\n" if lines else "")).encode()
    variant_id = _sha(
        canonical_json(
            {
                "input_spec": position_canvas_input_spec(),
                "base_sample_id": base["sample_id"],
                "slot_id": slot_id,
                "transform": geometry.to_dict(),
            }
        ).encode()
    )
    tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=np.float32)
    tensor /= np.float32(255)
    return (
        {
            **base,
            "sample_id": variant_id,
            "variant_id": variant_id,
            "base_sample_id": base["sample_id"],
            "slot_id": slot_id,
            "source_annotation_sha256": source_annotation_sha256,
            "source_review_sha256": _sha(_encoded(review)),
            "image": f"variants/images/{base['split']}/{variant_id}.png",
            "label": f"variants/labels/{base['split']}/{variant_id}.txt",
            "image_sha256": _sha(raw_image),
            "image_rgb_sha256": _sha(rgb.tobytes()),
            "canvas_rgb_sha256": _sha(canvas.tobytes()),
            "float32_tensor_sha256": _sha(tensor.tobytes()),
            "label_sha256": _sha(label),
            "transform": geometry.to_dict(),
            "targets": targets,
        },
        raw_image,
        label,
    )


def _position_base(
    sample: dict[str, Any], review: dict[str, Any], variants: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "base_sample_id": sample["sample_id"],
        "split": sample["split"],
        "source_annotation_sha256": variants[0]["source_annotation_sha256"],
        "source_review_sha256": variants[0]["source_review_sha256"],
        "source_review": review,
        "slot_ids": [item["slot_id"] for item in variants],
        "variant_ids": [item["variant_id"] for item in variants],
        "distinct_transforms": len(
            {(item["transform"]["pad_left"], item["transform"]["pad_top"]) for item in variants}
        ),
        "distinct_rgb": len({item["image_rgb_sha256"] for item in variants}),
    }


def _position_manifest(
    source: dict[str, Any],
    summary: dict[str, Any],
    samples: list[dict[str, Any]],
    bases: list[dict[str, Any]],
    variants: list[dict[str, Any]],
) -> dict[str, Any]:
    loader_order = {
        split: [
            item["sample_id"]
            for item in sorted(samples, key=lambda value: value["image"])
            if item["split"] == split
        ]
        for split in ("train", "val")
    }
    return {
        **_manifest(source, summary, samples),
        "schema_version": 2,
        "contract": PROJECT_CANVAS_POSITION_CONTRACT,
        "input_spec": position_canvas_input_spec(),
        "base_samples": bases,
        "variants": variants,
        "base_loader_order": loader_order,
        "base_loader_order_sha256": _sha(canonical_json(loader_order).encode()),
        "variant_statistics": {
            "base_frames": len(samples),
            "variant_frames": len(variants),
            "split_variant_frames": {
                split: sum(item["split"] == split for item in variants)
                for split in ("train", "val")
            },
            "stored_image_frames": len(samples) + len(variants),
        },
    }


def _position_inventory(root: Path) -> tuple[set[str], set[str]]:
    _tree_without_links(root)
    return (
        {item.relative_to(root).as_posix() for item in root.rglob("*") if item.is_file()},
        {item.relative_to(root).as_posix() for item in root.rglob("*") if item.is_dir()},
    )


def materialize_collection_position_inputs(
    collection: Path, output: Path, image_size: int = MODEL_INPUT_SIZE
) -> dict[str, Any]:
    """Derive five train slots, center validation, and unchanged base loader files."""
    _size(image_size)
    collection = Path(collection)
    _no_links(Path(output))
    destination = _new_destination(Path(output), collection)
    summary, source, inputs = _position_source(collection)
    references = {item["reference_id"]: item for item in source["references"]}
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir()
    samples, bases, variants = [], [], []
    seen: dict[str, str] = {}
    total_bytes = 0
    for item, review, region in inputs:
        sample, image, label = _sample(collection, item, review, region)
        _check_duplicate(sample, seen)
        total_bytes += len(image) + len(label)
        if total_bytes > MAX_CANVAS_INPUT_BYTES:
            raise ValueError("position canvas inputs exceed the derived byte budget")
        _write(destination / sample["image"], image)
        _write(destination / sample["label"], label)
        samples.append(sample)
        base_variants = []
        for slot in POSITION_SLOTS if sample["split"] == "train" else ("center",):
            variant, image, label = _position_sample(
                collection,
                sample,
                review,
                references[sample["reference_id"]]["annotations_sha256"],
                slot,
            )
            _check_duplicate(variant, seen)
            total_bytes += len(image) + len(label)
            if total_bytes > MAX_CANVAS_INPUT_BYTES:
                raise ValueError("position canvas inputs exceed the derived byte budget")
            _write(destination / variant["image"], image)
            _write(destination / variant["label"], label)
            base_variants.append(variant)
        bases.append(_position_base(sample, review, base_variants))
        variants.extend(base_variants)
    raw_data = _encoded(_data_yaml())
    _write(destination / "data.yaml", raw_data)
    manifest = _position_manifest(source, summary, samples, bases, variants)
    raw_manifest = _encoded(manifest)
    if (
        len(raw_manifest) > MAX_ANNOTATION_BYTES
        or total_bytes + len(raw_manifest) + len(raw_data) > MAX_CANVAS_INPUT_BYTES
    ):
        raise ValueError("position canvas inputs exceed the metadata/byte budget")
    _write(destination / "manifest.json", raw_manifest)
    if _source_summary(collection) != summary:
        raise ValueError("source collection changed while deriving position inputs")
    return validate_collection_position_inputs(collection, destination)


def validate_collection_position_inputs(collection: Path, derived: Path) -> dict[str, Any]:
    """Regenerate every slot from original pixels/reviews and reconcile all aliases."""
    collection, derived = Path(collection), Path(derived)
    actual = _position_inventory(derived)
    summary, source, inputs = _position_source(collection)
    references = {item["reference_id"]: item for item in source["references"]}
    raw_manifest = _read(derived / "manifest.json", MAX_ANNOTATION_BYTES, "position manifest")
    manifest = _document(raw_manifest, "position manifest")
    expected = {"manifest.json", "data.yaml"}
    hashes = {"manifest.json": _sha(raw_manifest)}
    seen: dict[str, str] = {}
    samples, bases, variants = [], [], []
    data = _encoded(_data_yaml())
    if _read(derived / "data.yaml", 64 * 1024, "position input YAML") != data:
        raise ValueError("position canvas input YAML differs")
    hashes["data.yaml"] = _sha(data)
    total_bytes = len(raw_manifest) + len(data)

    def check_sample(sample: dict[str, Any], image: bytes, label: bytes) -> None:
        nonlocal total_bytes
        _check_duplicate(sample, seen)
        for key, raw in (("image", image), ("label", label)):
            relative = sample[key]
            if relative in expected:
                raise ValueError("position input repeats a derivative filename")
            expected.add(relative)
            observed = _read(derived / relative, MAX_FRAME_BYTES, "position input file")
            if observed != raw:
                raise ValueError(f"position input {key} differs from source-derived pixels/targets")
            hashes[relative] = _sha(raw)
            total_bytes += len(raw)
        if total_bytes > MAX_CANVAS_INPUT_BYTES:
            raise ValueError("position canvas inputs exceed the total derived byte budget")

    for item, review, region in inputs:
        sample, image, label = _sample(collection, item, review, region)
        check_sample(sample, image, label)
        samples.append(sample)
        base_variants = []
        for slot in POSITION_SLOTS if sample["split"] == "train" else ("center",):
            variant, image, label = _position_sample(
                collection,
                sample,
                review,
                references[sample["reference_id"]]["annotations_sha256"],
                slot,
            )
            check_sample(variant, image, label)
            base_variants.append(variant)
        bases.append(_position_base(sample, review, base_variants))
        variants.extend(base_variants)
    regenerated = _position_manifest(source, summary, samples, bases, variants)
    if canonical_json(manifest) != canonical_json(regenerated):
        raise ValueError("position canvas manifest differs from verified source derivation")
    directories = {
        parent.as_posix()
        for filename in expected
        for parent in Path(filename).parents
        if parent != Path(".")
    }
    if actual != (expected, directories):
        raise ValueError("position canvas inputs contain extra or missing files/directories")
    for relative, expected_hash in hashes.items():
        raw = _read(derived / relative, MAX_FRAME_BYTES, "validated position input")
        if _sha(raw) != expected_hash:
            raise ValueError("position canvas input changed during validation")
    if (
        _position_inventory(derived) != (expected, directories)
        or _source_summary(collection) != summary
    ):
        raise ValueError("position input inventory or source changed during validation")
    return _receipt(manifest, raw_manifest)


def cleanup_position_input_caches(derived: Path) -> None:
    """Remove only two native label caches after checking the entire derivative.

    This checks the saved source projection and all derivative hashes without
    requiring the source collection path. The training caller must separately
    perform source-bound full regeneration after cleanup, as before.
    """
    from .recording_canvas_model import _derived

    root = Path(derived)
    actual, directories = _position_inventory(root)
    raw_manifest = _read(root / "manifest.json", MAX_ANNOTATION_BYTES, "position cleanup manifest")
    manifest = _document(raw_manifest, "position cleanup manifest")
    if manifest.get("contract") != PROJECT_CANVAS_POSITION_CONTRACT:
        raise ValueError("position cache cleanup requires its explicit input contract")
    receipt = _derived(_receipt(manifest, raw_manifest))
    hashes = {
        "manifest.json": _sha(raw_manifest),
        "data.yaml": receipt["data_yaml_sha256"],
    }
    for sample in [*receipt["samples"], *receipt["variants"]]:
        for key in ("image", "label"):
            relative = sample[key]
            if relative in hashes:
                raise ValueError("position cache cleanup repeats a derivative file")
            hashes[relative] = sample[f"{key}_sha256"]
    expected = set(hashes)
    expected_directories = {
        parent.as_posix()
        for filename in expected
        for parent in Path(filename).parents
        if parent != Path(".")
    }
    allowed = {"labels/train.cache", "labels/val.cache"}
    caches = actual & allowed
    if actual != expected | caches or directories != expected_directories:
        raise ValueError("position cache cleanup found unexpected files or directories")
    for relative, digest in hashes.items():
        if _sha(_read(root / relative, MAX_FRAME_BYTES, "position cleanup input")) != digest:
            raise ValueError("position input changed before cache cleanup")
    if _position_inventory(root) != (actual, directories):
        raise ValueError("position input inventory changed before cache cleanup")
    if (
        _read(root / "manifest.json", MAX_ANNOTATION_BYTES, "position cleanup manifest")
        != raw_manifest
    ):
        raise ValueError("position input manifest changed before cache cleanup")
    for relative in sorted(caches):
        path = root / relative
        _no_links(path)
        if not path.is_file():
            raise ValueError("position input cache is not a regular file")
    for relative in sorted(caches):
        (root / relative).unlink()
