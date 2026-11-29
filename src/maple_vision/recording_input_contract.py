"""Explicit project-PIL recording inputs, derived from immutable reviewed crops.

This is a private training representation, not another recording dataset schema.
The source snapshot remains authoritative. Revalidation reproduces every pixel and
target from that snapshot; hashes alone cannot turn an edited target into a valid
one. Only explicitly selected train/val views are materialized. Collections
preserve the original annotation uses while applying their separate assignment.
"""

from __future__ import annotations

import io
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from typing import Any

from PIL import Image

from . import onnx_detector
from .catalog import canonical_json
from .local_files import read_regular
from .onnx_detector import _letterbox_rgb
from .recording_dataset import (
    MAX_ANNOTATION_BYTES,
    RECORDING_DETECTION_CLASSES,
    _data_yaml,
    _document,
    _encoded,
    _inventory,
    _new_destination,
    _no_symlinks,
    _sha,
    _write,
    validate_recording_dataset,
)
from .recordings import MAX_FRAME_BYTES, _png
from .scene import ImageFrame
from .training import _image_size

PROJECT_INPUT_CONTRACT = "project_pil_v1"
MAX_PROJECT_INPUT_PIXELS = 256_000_000
MAX_PROJECT_INPUT_BYTES = 1024 * 1024 * 1024
_CACHE_PATHS = {"labels/train.cache", "labels/val.cache"}
_DIRECTORIES = {"images", "images/train", "images/val", "labels", "labels/train", "labels/val"}


def _derived_inventory(root: Path) -> set[str]:
    files = _inventory(root)
    directories = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_dir()}
    if directories != _DIRECTORIES:
        raise ValueError("project inputs contain extra or missing directories")
    return files


def _source_documents(
    dataset: Path, summary: dict[str, object]
) -> tuple[dict[str, Any], dict[str, Any]]:
    raw_manifest = read_regular(
        dataset / "manifest.json", MAX_ANNOTATION_BYTES, "source dataset manifest"
    )
    raw_annotations = read_regular(
        dataset / "annotations.json", MAX_ANNOTATION_BYTES, "source annotations"
    )
    if (
        _sha(raw_manifest) != summary["manifest_sha256"]
        or _sha(raw_annotations) != summary["annotations_sha256"]
    ):
        raise ValueError("source manifest or annotations changed after validation")
    return _document(raw_manifest, "source dataset manifest"), _document(
        raw_annotations, "source annotations"
    )


def _validated_source(dataset: Path, collection: bool) -> dict[str, Any]:
    if collection:
        from .recording_collection import validate_recording_collection

        return validate_recording_collection(dataset)
    return validate_recording_dataset(dataset)


def _source_inputs(
    dataset: Path, collection: bool
) -> tuple[
    dict[str, Any],
    dict[str, Any],
    list[tuple[dict[str, Any], dict[str, Any], list[int]]],
]:
    """Resolve original integer annotations without assuming one sequence namespace."""
    summary = _validated_source(dataset, collection)
    if not collection:
        source, annotations = _source_documents(dataset, summary)
        reviews = {frame["source_sequence"]: frame for frame in annotations["frames"]}
        return (
            summary,
            source,
            [
                (sample, reviews[sample["source_sequence"]], source["region"])
                for sample in source["samples"]
            ],
        )
    raw_manifest = read_regular(
        dataset / "manifest.json", MAX_ANNOTATION_BYTES, "source collection manifest"
    )
    if _sha(raw_manifest) != summary["manifest_sha256"]:
        raise ValueError("source collection manifest changed after validation")
    source = _document(raw_manifest, "source collection manifest")
    reference_reviews = {}
    for reference in source["references"]:
        raw = read_regular(
            dataset / reference["annotations"], MAX_ANNOTATION_BYTES, "reference annotations"
        )
        if _sha(raw) != reference["annotations_sha256"]:
            raise ValueError("source collection annotations changed after validation")
        annotation = _document(raw, "reference annotations")
        reference_reviews[reference["reference_id"]] = {
            frame["source_sequence"]: frame for frame in annotation["frames"]
        }
    return (
        summary,
        source,
        [
            (
                sample,
                reference_reviews[sample["reference_id"]][sample["source_sequence"]],
                sample["region"],
            )
            for sample in source["samples"]
        ],
    )


def _budget(image_size: int, frames: int) -> None:
    if image_size * image_size * frames > MAX_PROJECT_INPUT_PIXELS:
        raise ValueError("project recording inputs exceed the total derived pixel budget")


def _implementation() -> dict[str, str]:
    return {
        "recording_input_contract.py": _sha(
            read_regular(Path(__file__), 256 * 1024, "input contract implementation")
        ),
        "onnx_detector.py": _sha(
            read_regular(Path(onnx_detector.__file__), 256 * 1024, "project preprocessing")
        ),
    }


def _sample(
    dataset: Path,
    source: dict[str, Any],
    review: dict[str, Any],
    region: list[int],
    image_size: int,
    *,
    collection: bool = False,
) -> tuple[dict[str, Any], bytes, bytes]:
    raw_crop = read_regular(dataset / source["image"], MAX_FRAME_BYTES, "reviewed source crop")
    width, height, pixels = _png(raw_crop)
    if (
        _sha(raw_crop) != source["image_sha256"]
        or _sha(pixels) != source["image_rgb_sha256"]
        or (width, height) != (source["width"], source["height"])
    ):
        raise ValueError("source crop changed while deriving project inputs")
    rgb, transform = _letterbox_rgb(
        ImageFrame(source["source_sequence"], 0, width, height, pixels), image_size, image_size
    )
    png = io.BytesIO()
    Image.fromarray(rgb).save(png, format="PNG")
    raw_image = png.getvalue()
    targets = []
    lines = []
    left, top, _, _ = region
    for item in review["objects"]:
        x1, y1, x2, y2 = item["bbox"]
        canonical = [
            (x1 - left) * transform.scale_x + transform.pad_x,
            (y1 - top) * transform.scale_y + transform.pad_y,
            (x2 - left) * transform.scale_x + transform.pad_x,
            (y2 - top) * transform.scale_y + transform.pad_y,
        ]
        normalized = [
            (canonical[0] + canonical[2]) / (2 * image_size),
            (canonical[1] + canonical[3]) / (2 * image_size),
            (canonical[2] - canonical[0]) / image_size,
            (canonical[3] - canonical[1]) / image_size,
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
        # Round-trip Python's float64 target exactly, rather than copying the
        # original dataset's already formatted normalized YOLO label text.
        lines.append(str(class_index) + " " + " ".join(f"{value:.17g}" for value in normalized))
    label = ("\n".join(lines) + ("\n" if lines else "")).encode()
    counts = Counter(item["class_id"] for item in review["objects"])
    return (
        {
            **(
                {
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
                }
                if collection
                else {}
            ),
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
            "label_sha256": _sha(label),
            "width": image_size,
            "height": image_size,
            "objects": len(targets),
            "class_counts": {name: counts[name] for name in RECORDING_DETECTION_CLASSES},
            "transform": {
                "scale_x": transform.scale_x,
                "scale_y": transform.scale_y,
                "pad_x": transform.pad_x,
                "pad_y": transform.pad_y,
                "resized_width": round(width * transform.scale_x),
                "resized_height": round(height * transform.scale_y),
                "original_width": width,
                "original_height": height,
            },
            "targets": targets,
        },
        raw_image,
        label,
    )


def _manifest(
    source: dict[str, Any],
    source_summary: dict[str, object],
    samples: list[dict[str, Any]],
    image_size: int,
    *,
    collection: bool = False,
) -> dict[str, Any]:
    provenance = (
        {
            "kind": "recording_collection_project_inputs",
            "scope": "development",
            "split_unit": "source_groups_development",
            "source_collection_manifest_sha256": source_summary["manifest_sha256"],
            "assignment_sha256": source_summary["assignment_sha256"],
            "references": source["references"],
            "source_groups": source["source_groups"],
            "statistics": source["statistics"],
        }
        if collection
        else {
            "kind": "recording_project_inputs",
            "scope": "authorized_recordings",
            "split_unit": "temporal_windows_development",
            "source_dataset_manifest_sha256": source_summary["manifest_sha256"],
            "annotations_sha256": source_summary["annotations_sha256"],
            "region": source["region"],
            "session_id": source["session_id"],
            "source_sha256": source["source_sha256"],
            "source_manifest_sha256": source["source_manifest_sha256"],
            "source_manifest_file_sha256": source["source_manifest_file_sha256"],
        }
    )
    return {
        "schema_version": 1,
        "contract": PROJECT_INPUT_CONTRACT,
        **provenance,
        "classes": list(RECORDING_DETECTION_CLASSES),
        "image_size": image_size,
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
        **(
            {"omitted_canonical_views_materialized": False}
            if manifest["kind"] == "recording_collection_project_inputs"
            else {"omitted_pixels_materialized": False}
        ),
        "independent_session_evaluation": False,
    }


def _check_duplicate(sample: dict[str, Any], seen: dict[str, str]) -> None:
    rgb_hash, split = sample["image_rgb_sha256"], sample["split"]
    if rgb_hash in seen and seen[rgb_hash] != split:
        raise ValueError("identical canonical RGB leaked across train/val splits")
    seen[rgb_hash] = split


def materialize_project_inputs(dataset: Path, output: Path, image_size: int) -> dict[str, Any]:
    """Create a separate, bounded project-PIL representation of reviewed train/val."""
    return _materialize_inputs(dataset, output, image_size, collection=False)


def materialize_collection_project_inputs(
    collection: Path, output: Path, image_size: int
) -> dict[str, Any]:
    """Derive canonical train/val pixels from an explicit multi-source assignment."""
    return _materialize_inputs(collection, output, image_size, collection=True)


def _materialize_inputs(
    dataset: Path, output: Path, image_size: int, *, collection: bool
) -> dict[str, Any]:
    size = _image_size(image_size)
    dataset = Path(dataset)
    destination = _new_destination(Path(output), dataset)
    source_summary, source, source_inputs = _source_inputs(dataset, collection)
    _budget(size, len(source["samples"]))
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir()
    samples = []
    seen: dict[str, str] = {}
    total_bytes = 0
    for item, review, region in source_inputs:
        sample, image, label = _sample(dataset, item, review, region, size, collection=collection)
        _check_duplicate(sample, seen)
        total_bytes += len(image) + len(label)
        if total_bytes > MAX_PROJECT_INPUT_BYTES:
            raise ValueError("project recording inputs exceed the total derived byte budget")
        _write(destination / sample["image"], image)
        _write(destination / sample["label"], label)
        samples.append(sample)
    raw_data = _encoded(_data_yaml())
    _write(destination / "data.yaml", raw_data)
    manifest = _manifest(source, source_summary, samples, size, collection=collection)
    raw_manifest = _encoded(manifest)
    if (
        len(raw_manifest) > MAX_ANNOTATION_BYTES
        or total_bytes + len(raw_manifest) + len(raw_data) > MAX_PROJECT_INPUT_BYTES
    ):
        raise ValueError("project recording inputs exceed the metadata/byte budget")
    _write(destination / "manifest.json", raw_manifest)
    if _validated_source(dataset, collection) != source_summary:
        raise ValueError("source dataset changed while deriving project inputs")
    return _validate_inputs(dataset, destination, collection=collection)


def validate_project_inputs(dataset: Path, derived: Path) -> dict[str, Any]:
    """Recompute the complete derived representation from the verified raw snapshot."""
    return _validate_inputs(dataset, derived, collection=False)


def validate_collection_project_inputs(collection: Path, derived: Path) -> dict[str, Any]:
    """Re-derive every canonical sample and target from the complete collection proof."""
    return _validate_inputs(collection, derived, collection=True)


def _validate_inputs(dataset: Path, derived: Path, *, collection: bool) -> dict[str, Any]:
    dataset, derived = Path(dataset), Path(derived)
    actual = _derived_inventory(derived)
    source_summary, source, source_inputs = _source_inputs(dataset, collection)
    raw_manifest = read_regular(
        derived / "manifest.json", MAX_ANNOTATION_BYTES, "project input manifest"
    )
    manifest = _document(raw_manifest, "project input manifest")
    size = _image_size(manifest.get("image_size"))
    _budget(size, len(source["samples"]))
    expected = {"manifest.json", "data.yaml"}
    hashes = {"manifest.json": _sha(raw_manifest)}
    seen: dict[str, str] = {}
    samples = []
    total_bytes = len(raw_manifest)
    data = _encoded(_data_yaml())
    if read_regular(derived / "data.yaml", 64 * 1024, "project input YAML") != data:
        raise ValueError("project input YAML differs")
    hashes["data.yaml"] = _sha(data)
    total_bytes += len(data)
    for item, review, region in source_inputs:
        sample, image, label = _sample(dataset, item, review, region, size, collection=collection)
        _check_duplicate(sample, seen)
        for key, raw in (("image", image), ("label", label)):
            relative = sample[key]
            expected.add(relative)
            observed = read_regular(derived / relative, MAX_FRAME_BYTES, "project input file")
            if observed != raw:
                raise ValueError(f"project input {key} differs from source-derived pixels/targets")
            hashes[relative] = _sha(raw)
            total_bytes += len(raw)
        if total_bytes > MAX_PROJECT_INPUT_BYTES:
            raise ValueError("project recording inputs exceed the total derived byte budget")
        samples.append(sample)
    regenerated = _manifest(source, source_summary, samples, size, collection=collection)
    if canonical_json(manifest) != canonical_json(regenerated):
        raise ValueError("project input manifest differs from verified source derivation")
    if actual != expected:
        raise ValueError("project inputs contain extra or missing files")
    for relative, expected_hash in hashes.items():
        raw = read_regular(derived / relative, MAX_FRAME_BYTES, "validated project input")
        if _sha(raw) != expected_hash:
            raise ValueError("project input file changed during validation")
    if (
        _derived_inventory(derived) != expected
        or _validated_source(dataset, collection) != source_summary
    ):
        raise ValueError("project input inventory or source changed during validation")
    return _receipt(manifest, raw_manifest)


def cleanup_project_input_caches(derived: Path) -> None:
    """Remove only native train/val label caches; never tolerate hidden image caches."""
    root = Path(derived)
    actual = _derived_inventory(root)
    caches = {path for path in actual if path.endswith(".cache")}
    if not caches <= _CACHE_PATHS:
        raise ValueError("project inputs contain an unexpected native cache file")
    for relative in sorted(caches):
        path = root / relative
        _no_symlinks(path)
        if not path.is_file():
            raise ValueError("project inputs contain a non-regular native label cache")
        path.unlink()
