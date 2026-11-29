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
    PROJECT_CANVAS_CONTRACT,
    canvas_geometry,
    canvas_input_spec,
    canvas_model_rgb,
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
    collection: Path, output: Path, image_size: int = MODEL_INPUT_SIZE
) -> dict[str, Any]:
    """Create native-pixel canvas inputs for exactly the chosen collection views."""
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
