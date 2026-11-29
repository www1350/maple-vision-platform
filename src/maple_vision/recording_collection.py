"""Portable development collections with explicit, source-grouped assignments.

Original recording reviews keep their original split. A separate immutable
assignment chooses the complete reviews used by this development attempt. Hashes
establish internal consistency, not source authenticity or independent sessions.
"""

from __future__ import annotations

import re
import shutil
from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

from .catalog import canonical_json
from .local_files import read_regular
from .recording_dataset import (
    MAX_ANNOTATION_BYTES,
    RECORDING_DETECTION_CLASSES,
    _annotations,
    _complete_samples,
    _data_yaml,
    _document,
    _encoded,
    _hash,
    _integer,
    _label,
    _new_destination,
    _no_symlinks,
    _paths,
    _png_bytes,
    _recording_inputs,
    _sha,
    _source_metadata,
    _text,
    _write,
    validate_recording_dataset,
)
from .recordings import MAX_FRAME_BYTES, _png

MAX_COLLECTION_REFERENCES = 64
MAX_COLLECTION_SOURCES = 64
MAX_COLLECTION_SAMPLES = 5000
MAX_COLLECTION_METADATA_BYTES = 64 * 1024 * 1024
MAX_COLLECTION_BYTES = 1024 * 1024 * 1024
MAX_COLLECTION_PIXELS = 1_000_000_000
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z", re.ASCII)
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}
_REFERENCE_FIELDS = {
    "reference_id",
    "kind",
    "source_sha256",
    "session_id",
    "source_manifest_sha256",
    "source_manifest_file_sha256",
    "annotations_sha256",
    "dataset_manifest_sha256",
    "previous_use",
}
_ASSIGNMENT_FIELDS = {
    "schema_version",
    "kind",
    "scope",
    "split_unit",
    "classes",
    "reviewer",
    "references",
    "source_groups",
    "selections",
    "independent_session_evaluation",
}


def _identifier(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or _IDENTIFIER.fullmatch(value) is None
        or value.upper() in _RESERVED
    ):
        raise ValueError(f"{label} must be a portable short ASCII identifier")
    return value


def _assignment(raw: bytes) -> dict[str, Any]:
    value = _document(raw, "recording collection assignment")
    if (
        set(value) != _ASSIGNMENT_FIELDS
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or value["kind"] != "recording_collection_assignment"
        or value["scope"] != "development"
        or value["split_unit"] != "source_groups_development"
        or value["classes"] != list(RECORDING_DETECTION_CLASSES)
        or value["independent_session_evaluation"] is not False
    ):
        raise ValueError("unsupported recording collection assignment schema")
    _text(value["reviewer"], "assignment reviewer", maximum=128)
    references = value["references"]
    if not isinstance(references, list) or not 1 <= len(references) <= MAX_COLLECTION_REFERENCES:
        raise ValueError("collection requires a bounded nonempty reference inventory")
    names: set[str] = set()
    sources: set[str] = set()
    original_reviews: set[tuple[str, str]] = set()
    for reference in references:
        if not isinstance(reference, dict) or set(reference) != _REFERENCE_FIELDS:
            raise ValueError("invalid collection reference fields")
        name = _identifier(reference["reference_id"], "reference ID")
        if name.casefold() in names:
            raise ValueError("collection reference IDs must be unique including letter case")
        names.add(name.casefold())
        if reference["kind"] not in ("recording_reference", "recording_dataset_v1"):
            raise ValueError("unsupported collection reference kind")
        for key in (
            "source_sha256",
            "session_id",
            "source_manifest_sha256",
            "source_manifest_file_sha256",
            "annotations_sha256",
        ):
            _hash(reference[key], f"reference {key}")
        if reference["kind"] == "recording_reference":
            if reference["dataset_manifest_sha256"] is not None:
                raise ValueError("recording reference cannot declare a dataset manifest")
        else:
            _hash(reference["dataset_manifest_sha256"], "original dataset manifest hash")
        history = reference["previous_use"]
        if not isinstance(history, list) or not 1 <= len(history) <= 32:
            raise ValueError("reference previous_use needs a bounded declared history")
        for item in history:
            _text(item, "reference previous use", maximum=512)
        if len(set(history)) != len(history):
            raise ValueError("reference previous_use must not repeat entries")
        identity = (reference["source_sha256"], reference["annotations_sha256"])
        if identity in original_reviews:
            raise ValueError("duplicate original review aliases are not separate references")
        original_reviews.add(identity)
        sources.add(reference["source_sha256"])
    if len(sources) > MAX_COLLECTION_SOURCES:
        raise ValueError("collection exceeds its source count budget")
    groups = value["source_groups"]
    if not isinstance(groups, list) or not 1 <= len(groups) <= MAX_COLLECTION_SOURCES:
        raise ValueError("collection requires a bounded reviewed source-group inventory")
    assigned_sources: set[str] = set()
    group_names: set[str] = set()
    for group in groups:
        if not isinstance(group, dict) or set(group) != {
            "group_id",
            "source_sha256s",
            "split",
            "reason",
            "reviewer",
        }:
            raise ValueError("invalid collection source group fields")
        name = _identifier(group["group_id"], "source group ID")
        if name.casefold() in group_names:
            raise ValueError("collection source group IDs must be unique")
        group_names.add(name.casefold())
        if group["split"] not in ("train", "val"):
            raise ValueError("development source groups allow only train and val")
        _text(group["reason"], "source grouping reason")
        _text(group["reviewer"], "source group reviewer", maximum=128)
        members = group["source_sha256s"]
        if not isinstance(members, list) or not 1 <= len(members) <= MAX_COLLECTION_SOURCES:
            raise ValueError("source group needs a bounded nonempty source inventory")
        for member in members:
            _hash(member, "group source SHA256")
            if member in assigned_sources:
                raise ValueError("a source cannot appear in multiple groups or splits")
            assigned_sources.add(member)
    if assigned_sources != sources:
        raise ValueError("source groups must partition exactly all referenced sources")
    selections = value["selections"]
    if not isinstance(selections, list) or len(selections) != len(references):
        raise ValueError("assignment needs one explicit selection for every reference")
    selected_references: set[str] = set()
    sample_count = 0
    for selection in selections:
        if not isinstance(selection, dict) or set(selection) != {
            "reference_id",
            "source_sequences",
            "omission_reason",
        }:
            raise ValueError("invalid collection selection fields")
        name = _identifier(selection["reference_id"], "selection reference ID")
        if name in selected_references:
            raise ValueError("duplicate collection reference selection")
        selected_references.add(name)
        _text(selection["omission_reason"], "selection omission reason")
        sequences = selection["source_sequences"]
        if not isinstance(sequences, list) or len(sequences) > MAX_COLLECTION_SAMPLES:
            raise ValueError("collection selection exceeds the sample budget")
        previous = -1
        for sequence in sequences:
            _integer(sequence, "selected source sequence", 0, 2**53)
            if sequence <= previous:
                raise ValueError("selected source sequences must be unique and ordered")
            previous = sequence
        sample_count += len(sequences)
    if selected_references != {reference["reference_id"] for reference in references}:
        raise ValueError("collection selections differ from reference IDs")
    if not 1 <= sample_count <= MAX_COLLECTION_SAMPLES:
        raise ValueError("collection requires a bounded nonempty sample inventory")
    return value


@dataclass
class _Reference:
    specification: dict[str, Any]
    source: dict[str, Any]
    reviews: dict[str, Any]
    raw_source: bytes
    raw_reviews: bytes
    raw_dataset: bytes | None
    available: dict[int, str]
    original_crop_rgb: dict[int, str] = field(default_factory=dict)
    input_root: Path | None = None
    annotation_path: Path | None = None

    def paths(self) -> dict[str, Any]:
        prefix = f"references/{self.specification['reference_id']}"
        return {
            "source_manifest": f"{prefix}/source-manifest.json",
            "annotations": f"{prefix}/annotations.json",
            "dataset_manifest": f"{prefix}/dataset-manifest.json" if self.raw_dataset else None,
        }


def _dataset_available(
    raw: bytes,
    source: dict[str, Any],
    raw_source: bytes,
    reviews: dict[str, Any],
    raw_reviews: bytes,
) -> tuple[dict[int, str], dict[int, str]]:
    """Check the archived v1 metadata; never invent pixels for its omitted rows.

    The builder checks the complete original dataset. Portable revalidation checks
    all metadata against its original reviews and every selected full source PNG.
    It does not claim to revalidate unselected original dataset crop pixels.
    """
    from .recording_dataset import _DATASET_FIELDS, _SAMPLE_FIELDS

    dataset = _document(raw, "archived original recording dataset manifest")
    expected = {
        "schema_version": 1,
        "kind": "recording_detection_dataset",
        "scope": "authorized_recordings",
        "split_unit": "temporal_windows_development",
        "classes": list(RECORDING_DETECTION_CLASSES),
        "region": reviews["region"],
        "session_id": source["session_id"],
        "source_sha256": source["source_sha256"],
        "source_manifest_sha256": reviews["manifest_sha256"],
        "source_manifest_file_sha256": _sha(raw_source),
        "annotations_sha256": _sha(raw_reviews),
        "data_yaml_sha256": _sha(_encoded(_data_yaml())),
        "omitted_frames": [
            {"source_sequence": row["source_sequence"], "split": row["split"]}
            for row in reviews["frames"]
            if row["split"] not in ("train", "val")
        ],
    }
    if set(dataset) != _DATASET_FIELDS or any(
        canonical_json(dataset[key]) != canonical_json(value) for key, value in expected.items()
    ):
        raise ValueError("archived dataset metadata differs from original reviews/source")
    selected = _complete_samples(reviews)
    samples = dataset["samples"]
    if not isinstance(samples, list) or len(samples) != len(selected):
        raise ValueError("archived dataset sample inventory differs from original reviews")
    available = {}
    original_crop_rgb = {}
    region = reviews["region"]
    for sample, review in zip(samples, selected, strict=True):
        if not isinstance(sample, dict) or set(sample) != _SAMPLE_FIELDS:
            raise ValueError("invalid archived dataset sample fields")
        sequence = review["source_sequence"]
        source_frame = source["frames"][sequence - source.get("source_start_frame", 0)]
        counts = Counter(item["class_id"] for item in review["objects"])
        values = {
            "source_sequence": sequence,
            "split": review["split"],
            **_paths(sequence, review["split"]),
            "source_image_sha256": source_frame["sha256"],
            "source_rgb_sha256": source_frame["rgb_sha256"],
            "label_sha256": _sha(_label(review, region)),
            "width": region[2] - region[0],
            "height": region[3] - region[1],
            "objects": len(review["objects"]),
            "class_counts": {name: counts[name] for name in RECORDING_DETECTION_CLASSES},
        }
        if any(canonical_json(sample[key]) != canonical_json(v) for key, v in values.items()):
            raise ValueError("archived dataset sample identity differs from original reviews")
        _hash(sample["image_sha256"], "archived crop hash")
        _hash(sample["image_rgb_sha256"], "archived crop RGB hash")
        available[sequence] = sample["source_image"]
        original_crop_rgb[sequence] = sample["image_rgb_sha256"]
    return available, original_crop_rgb


def _reference(
    specification: dict[str, Any],
    raw_source: bytes,
    raw_reviews: bytes,
    raw_dataset: bytes | None,
) -> _Reference:
    source = _source_metadata(raw_source)
    reviews = _annotations(raw_reviews, source)
    if any(
        specification[key] != expected
        for key, expected in {
            "source_sha256": source["source_sha256"],
            "session_id": source["session_id"],
            "source_manifest_sha256": reviews["manifest_sha256"],
            "source_manifest_file_sha256": _sha(raw_source),
            "annotations_sha256": _sha(raw_reviews),
            "dataset_manifest_sha256": _sha(raw_dataset) if raw_dataset is not None else None,
        }.items()
    ):
        raise ValueError("reference source, review or dataset hash differs from assignment")
    if specification["kind"] == "recording_dataset_v1":
        if raw_dataset is None:
            raise ValueError("dataset reference is missing its original manifest")
        available, original_crop_rgb = _dataset_available(
            raw_dataset, source, raw_source, reviews, raw_reviews
        )
    else:
        if raw_dataset is not None:
            raise ValueError("recording reference contains an unexpected dataset manifest")
        available = {
            row["source_sequence"]: source["frames"][
                row["source_sequence"] - source.get("source_start_frame", 0)
            ]["file"]
            for row in reviews["frames"]
        }
        original_crop_rgb = {}
    return _Reference(
        specification,
        source,
        reviews,
        raw_source,
        raw_reviews,
        raw_dataset,
        available,
        original_crop_rgb,
    )


def _bindings(
    raw: bytes, assignment: dict[str, Any], parent: Path
) -> dict[str, tuple[Path, Path | None]]:
    value = _document(raw, "recording collection local bindings")
    if (
        set(value) != {"schema_version", "kind", "references"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["kind"] != "recording_collection_bindings"
        or not isinstance(value["references"], list)
        or len(value["references"]) != len(assignment["references"])
    ):
        raise ValueError("unsupported collection bindings schema")
    specifications = {item["reference_id"]: item for item in assignment["references"]}
    result: dict[str, tuple[Path, Path | None]] = {}
    for item in value["references"]:
        if not isinstance(item, dict) or set(item) != {"reference_id", "path", "annotations"}:
            raise ValueError("invalid collection binding fields")
        name = _identifier(item["reference_id"], "binding reference ID")
        if name not in specifications or name in result:
            raise ValueError("binding reference IDs differ from assignment")
        source = Path(_text(item["path"], "local reference path", maximum=4096))
        source = source if source.is_absolute() else parent / source
        _no_symlinks(source)
        annotations = None
        if specifications[name]["kind"] == "recording_reference":
            annotations = Path(_text(item["annotations"], "local review path", maximum=4096))
            annotations = annotations if annotations.is_absolute() else parent / annotations
            _no_symlinks(annotations)
        elif item["annotations"] is not None:
            raise ValueError("dataset bindings use their archived annotations only")
        result[name] = (source, annotations)
    return result


def _selected(
    assignment: dict[str, Any],
    references: list[_Reference],
) -> tuple[list[tuple[_Reference, dict[str, Any], dict[str, Any]]], list[dict[str, Any]]]:
    groups = {
        source: group for group in assignment["source_groups"] for source in group["source_sha256s"]
    }
    selections = {item["reference_id"]: item for item in assignment["selections"]}
    selected = []
    omitted = []
    reviewed_keys: set[tuple[str, int, tuple[int, ...]]] = set()
    physical_frames: dict[tuple[str, int], tuple[Any, ...]] = {}
    source_contracts: dict[str, tuple[Any, ...]] = {}
    source_lengths: dict[str, int] = {}
    pixels = 0
    for reference in references:
        specification, source, reviews = (
            reference.specification,
            reference.source,
            reference.reviews,
        )
        name, source_hash = specification["reference_id"], source["source_sha256"]
        clock = source.get("video_clock")
        clock_identity = (
            (clock["stream_index"], Fraction(clock["numerator"], clock["denominator"]))
            if clock is not None
            else source["fps"]
        )
        contract = (
            source["source_kind"],
            source["source_hash_basis"],
            source["width"],
            source["height"],
            source["timebase"],
            clock_identity,
        )
        if source_hash in source_contracts and source_contracts[source_hash] != contract:
            raise ValueError(
                "references disagree on the same source geometry or presentation clock"
            )
        source_contracts[source_hash] = contract
        length = source["total_source_frames"]
        if length is not None:
            if source_hash in source_lengths and source_lengths[source_hash] != length:
                raise ValueError("references disagree on the same source total frame count")
            source_lengths[source_hash] = length
        # Every archived manifest covers a source interval, including frames not
        # selected or reviewed in that reference. Those overlapping declarations
        # must agree before one reference can supply pixels for another's frame.
        # This checks metadata consistency, not omitted original pixel contents.
        for index, frame in enumerate(source["frames"]):
            frame_key = (source_hash, source.get("source_start_frame", 0) + index)
            identity = (frame["rgb_sha256"], frame.get("pts"))
            if frame_key in physical_frames and physical_frames[frame_key] != identity:
                raise ValueError("references disagree on the same physical source frame")
            physical_frames[frame_key] = identity
        group = groups[source_hash]
        selection = selections[name]
        requested = set(selection["source_sequences"])
        review_sequences = {row["source_sequence"] for row in reviews["frames"]}
        if not requested <= review_sequences or not requested <= set(reference.available):
            raise ValueError("selected source sequences must have reviewed, stored source pixels")
        region = reviews["region"]
        for row in reviews["frames"]:
            sequence = row["source_sequence"]
            key = (source_hash, sequence, tuple(region))
            if key in reviewed_keys:
                raise ValueError(
                    "duplicate/conflicting reference aliases cover the same source ROI"
                )
            reviewed_keys.add(key)
            if sequence in requested:
                if set(row["complete_classes"]) != set(RECORDING_DETECTION_CLASSES):
                    raise ValueError(
                        "selected train/val reviews need complete review of both classes"
                    )
                selected.append((reference, row, group))
                pixels += source["width"] * source["height"] + (region[2] - region[0]) * (
                    region[3] - region[1]
                )
                if pixels > MAX_COLLECTION_PIXELS:
                    raise ValueError("collection exceeds its total source/crop pixel budget")
            else:
                omitted.append(
                    {
                        "reference_id": name,
                        "source_sha256": source_hash,
                        "source_sequence": sequence,
                        "region": region,
                        "original_split": row["split"],
                        "complete_classes": row["complete_classes"],
                        "reason": selection["omission_reason"],
                    }
                )
    if {group["split"] for _, _, group in selected} != {"train", "val"}:
        raise ValueError("collection requires nonempty train and val source-group selections")
    return selected, omitted


def _sample(
    reference: _Reference,
    review: dict[str, Any],
    group: dict[str, Any],
    original: bytes,
) -> tuple[dict[str, Any], bytes, bytes]:
    source, region = reference.source, reference.reviews["region"]
    sequence, split = review["source_sequence"], group["split"]
    frame = source["frames"][sequence - source.get("source_start_frame", 0)]
    width, height, pixels = _png(original)
    source_hash, rgb_hash = _sha(original), _sha(pixels)
    if (
        source_hash != frame["sha256"]
        or rgb_hash != frame["rgb_sha256"]
        or (width, height) != (source["width"], source["height"])
    ):
        raise ValueError("collection source PNG differs from its original recording manifest")
    sample_id = _sha(
        canonical_json(
            {
                "source_sha256": source["source_sha256"],
                "source_sequence": sequence,
                "region": region,
            }
        ).encode()
    )
    crop, crop_pixels = _png_bytes(width, height, pixels, region)
    if reference.raw_dataset is not None and reference.original_crop_rgb[sequence] != _sha(
        crop_pixels
    ):
        raise ValueError("archived original dataset crop RGB differs from selected source pixels")
    label = _label(review, region)
    counts = Counter(item["class_id"] for item in review["objects"])
    return (
        {
            "sample_id": sample_id,
            "reference_id": reference.specification["reference_id"],
            "source_sha256": source["source_sha256"],
            "session_id": source["session_id"],
            "source_sequence": sequence,
            "region": region,
            "group_id": group["group_id"],
            "split": split,
            "original_split": review["split"],
            "source_image": f"sources/{source_hash}.png",
            "source_image_sha256": source_hash,
            "source_rgb_sha256": rgb_hash,
            "image": f"images/{split}/{sample_id}.png",
            "image_sha256": _sha(crop),
            "image_rgb_sha256": _sha(crop_pixels),
            "label": f"labels/{split}/{sample_id}.txt",
            "label_sha256": _sha(label),
            "width": region[2] - region[0],
            "height": region[3] - region[1],
            "objects": len(review["objects"]),
            "class_counts": {name: counts[name] for name in RECORDING_DETECTION_CLASSES},
        },
        crop,
        label,
    )


def _duplicates(sample: dict[str, Any], seen: dict[tuple[str, str], str]) -> None:
    for key in ("source_rgb_sha256", "image_rgb_sha256"):
        identity = (key, sample[key])
        if identity in seen and seen[identity] != sample["split"]:
            raise ValueError("identical full-frame or cropped RGB leaked across train/val groups")
        seen[identity] = sample["split"]


def _statistics(samples: list[dict[str, Any]], references: list[_Reference]) -> dict[str, Any]:
    return {
        "references": len(references),
        "sources": len({reference.source["source_sha256"] for reference in references}),
        "selected_source_groups": len({sample["group_id"] for sample in samples}),
        "physical_frames": len(
            {(sample["source_sha256"], sample["source_sequence"]) for sample in samples}
        ),
        "roi_views": len(samples),
        "unique_source_png_files": len({sample["source_image"] for sample in samples}),
        "split_sources": {
            split: len({sample["source_sha256"] for sample in samples if sample["split"] == split})
            for split in ("train", "val")
        },
        "split_source_groups": {
            split: len({sample["group_id"] for sample in samples if sample["split"] == split})
            for split in ("train", "val")
        },
    }


def _manifest(
    assignment: dict[str, Any],
    raw_assignment: bytes,
    references: list[_Reference],
    samples: list[dict[str, Any]],
    omitted: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "kind": "recording_detection_collection",
        "scope": "development",
        "split_unit": "source_groups_development",
        "classes": list(RECORDING_DETECTION_CLASSES),
        "assignment_sha256": _sha(raw_assignment),
        "data_yaml_sha256": _sha(_encoded(_data_yaml())),
        "references": [
            {**reference.specification, **reference.paths(), "region": reference.reviews["region"]}
            for reference in references
        ],
        "source_groups": assignment["source_groups"],
        "samples": samples,
        "omitted_frames": omitted,
        "statistics": _statistics(samples, references),
        "independent_session_evaluation": False,
    }


def _archive_metadata(references: list[_Reference]) -> dict[str, bytes]:
    result = {}
    total = 0
    for reference in references:
        paths = reference.paths()
        for key, raw in (
            ("source_manifest", reference.raw_source),
            ("annotations", reference.raw_reviews),
            ("dataset_manifest", reference.raw_dataset),
        ):
            if raw is not None:
                total += len(raw)
                if total > MAX_COLLECTION_METADATA_BYTES:
                    raise ValueError("collection exceeds its archived metadata byte budget")
                result[paths[key]] = raw
    return result


def _files(root: Path) -> tuple[set[str], set[str]]:
    _no_symlinks(root)
    if not root.is_dir():
        raise ValueError("recording collection must be a regular directory")
    files: set[str] = set()
    directories: set[str] = set()
    for path in root.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("recording collection contains a symlink or non-regular entry")
        (files if path.is_file() else directories).add(path.relative_to(root).as_posix())
        if (
            len(files) > 3 * MAX_COLLECTION_SAMPLES + 3 * MAX_COLLECTION_REFERENCES + 3
            or len(directories) > MAX_COLLECTION_REFERENCES + 8
        ):
            raise ValueError("recording collection exceeds its file/directory inventory budget")
    return files, directories


def _directories(files: set[str]) -> set[str]:
    return {
        parent.as_posix() for name in files for parent in Path(name).parents if parent != Path(".")
    }


def _recheck(root: Path, hashes: dict[str, str], expected: set[str]) -> None:
    for name, digest in hashes.items():
        _no_symlinks(root / name)
        if _sha(read_regular(root / name, MAX_FRAME_BYTES, "validated collection file")) != digest:
            raise ValueError("collection file changed during validation")
    if _files(root) != (expected, _directories(expected)):
        raise ValueError("collection file/directory inventory changed during validation")


def create_recording_collection(assignment: Path, bindings: Path, output: Path) -> dict[str, Any]:
    """Build one create-only, source-grouped development collection."""
    assignment, bindings = Path(assignment), Path(bindings)
    _no_symlinks(assignment)
    _no_symlinks(bindings)
    raw_assignment = read_regular(assignment, MAX_ANNOTATION_BYTES, "collection assignment")
    document = _assignment(raw_assignment)
    raw_bindings = read_regular(bindings, MAX_ANNOTATION_BYTES, "collection bindings")
    bound = _bindings(raw_bindings, document, bindings.absolute().parent)
    inputs = [assignment, bindings]
    for root, annotation_path in bound.values():
        inputs.append(root)
        if annotation_path is not None:
            inputs.append(annotation_path)
    destination = _new_destination(Path(output), *inputs)
    references = []
    metadata_bytes = 0
    for specification in document["references"]:
        root, annotations = bound[specification["reference_id"]]
        raw_dataset = None
        if annotations is None:
            validate_recording_dataset(root)
            raw_source = read_regular(
                root / "source-manifest.json", MAX_ANNOTATION_BYTES, "dataset source manifest"
            )
            raw_reviews = read_regular(
                root / "annotations.json", MAX_ANNOTATION_BYTES, "dataset annotations"
            )
            raw_dataset = read_regular(
                root / "manifest.json", MAX_ANNOTATION_BYTES, "dataset manifest"
            )
        else:
            _, raw_source, _, raw_reviews = _recording_inputs(root, annotations)
        metadata_bytes += len(raw_source) + len(raw_reviews) + len(raw_dataset or b"")
        if metadata_bytes > MAX_COLLECTION_METADATA_BYTES:
            raise ValueError("collection exceeds its archived metadata byte budget")
        reference = _reference(specification, raw_source, raw_reviews, raw_dataset)
        reference.input_root, reference.annotation_path = root, annotations
        references.append(reference)
    selected, omitted = _selected(document, references)
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(mkdtemp(prefix=f".{destination.name}-", dir=destination.parent))
    try:
        metadata = {
            "assignment.json": raw_assignment,
            "data.yaml": _encoded(_data_yaml()),
            **_archive_metadata(references),
        }
        total_bytes = sum(len(raw) for raw in metadata.values())
        for name, raw in metadata.items():
            _write(stage / name, raw)
        samples = []
        seen: dict[tuple[str, str], str] = {}
        written_sources: set[str] = set()
        original_hashes: dict[Path, str] = {}
        for reference, review, group in selected:
            assert reference.input_root is not None
            original_path = reference.input_root / reference.available[review["source_sequence"]]
            _no_symlinks(original_path)
            original = read_regular(original_path, MAX_FRAME_BYTES, "collection input source PNG")
            sample, crop, label = _sample(reference, review, group, original)
            _duplicates(sample, seen)
            original_hashes[original_path] = sample["source_image_sha256"]
            material = {sample["image"]: crop, sample["label"]: label}
            if sample["source_image"] not in written_sources:
                material[sample["source_image"]] = original
                written_sources.add(sample["source_image"])
            total_bytes += sum(len(raw) for raw in material.values())
            if total_bytes > MAX_COLLECTION_BYTES:
                raise ValueError("collection exceeds its total byte budget")
            for name, raw in material.items():
                _write(stage / name, raw)
            samples.append(sample)
        raw_manifest = _encoded(_manifest(document, raw_assignment, references, samples, omitted))
        if (
            len(raw_manifest) > MAX_ANNOTATION_BYTES
            or total_bytes + len(raw_manifest) > MAX_COLLECTION_BYTES
        ):
            raise ValueError("collection exceeds its manifest/total byte budget")
        _write(stage / "manifest.json", raw_manifest)
        summary = validate_recording_collection(stage)
        checks = {assignment: raw_assignment, bindings: raw_bindings}
        for reference in references:
            assert reference.input_root is not None
            if reference.annotation_path is None:
                checks[reference.input_root / "source-manifest.json"] = reference.raw_source
                checks[reference.input_root / "annotations.json"] = reference.raw_reviews
                assert reference.raw_dataset is not None
                checks[reference.input_root / "manifest.json"] = reference.raw_dataset
            else:
                checks[reference.input_root / "manifest.json"] = reference.raw_source
                checks[reference.annotation_path] = reference.raw_reviews
        for path, raw in checks.items():
            _no_symlinks(path)
            if (
                read_regular(path, MAX_ANNOTATION_BYTES, "original collection input metadata")
                != raw
            ):
                raise ValueError("collection input metadata changed during creation")
        for path, digest in original_hashes.items():
            _no_symlinks(path)
            if (
                _sha(read_regular(path, MAX_FRAME_BYTES, "original collection source PNG"))
                != digest
            ):
                raise ValueError("collection input source PNG changed during creation")
        destination.mkdir()
        try:
            for child in sorted(stage.iterdir(), key=lambda path: path.name == "manifest.json"):
                child.rename(destination / child.name)
        except BaseException:
            shutil.rmtree(destination)
            raise
        return {**summary, "output": str(destination)}
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def validate_recording_collection(path: Path) -> dict[str, Any]:
    """Re-derive assignment, source pixels, crops and labels without original paths."""
    root = Path(path)
    actual = _files(root)
    raw_assignment = read_regular(
        root / "assignment.json", MAX_ANNOTATION_BYTES, "archived assignment"
    )
    assignment = _assignment(raw_assignment)
    raw_manifest = read_regular(root / "manifest.json", MAX_ANNOTATION_BYTES, "collection manifest")
    manifest = _document(raw_manifest, "collection manifest")
    references = []
    metadata_bytes = 0
    for specification in assignment["references"]:
        prefix = root / "references" / specification["reference_id"]
        raw_source = read_regular(
            prefix / "source-manifest.json", MAX_ANNOTATION_BYTES, "archived source manifest"
        )
        raw_reviews = read_regular(
            prefix / "annotations.json", MAX_ANNOTATION_BYTES, "archived source annotations"
        )
        raw_dataset = None
        if specification["kind"] == "recording_dataset_v1":
            raw_dataset = read_regular(
                prefix / "dataset-manifest.json",
                MAX_ANNOTATION_BYTES,
                "archived original dataset manifest",
            )
        metadata_bytes += len(raw_source) + len(raw_reviews) + len(raw_dataset or b"")
        if metadata_bytes > MAX_COLLECTION_METADATA_BYTES:
            raise ValueError("collection exceeds its archived metadata byte budget")
        references.append(_reference(specification, raw_source, raw_reviews, raw_dataset))
    selected, omitted = _selected(assignment, references)
    raw_data = read_regular(root / "data.yaml", 64 * 1024, "collection data YAML")
    if raw_data != _encoded(_data_yaml()):
        raise ValueError("collection training configuration differs")
    metadata = {
        "assignment.json": raw_assignment,
        "manifest.json": raw_manifest,
        "data.yaml": raw_data,
        **_archive_metadata(references),
    }
    expected_files = set(metadata)
    hashes = {name: _sha(raw) for name, raw in metadata.items()}
    total_bytes = sum(len(raw) for raw in metadata.values())
    samples = []
    seen: dict[tuple[str, str], str] = {}
    for reference, review, group in selected:
        source_frame = reference.source["frames"][
            review["source_sequence"] - reference.source.get("source_start_frame", 0)
        ]
        original_path = f"sources/{source_frame['sha256']}.png"
        original = read_regular(root / original_path, MAX_FRAME_BYTES, "archived source PNG")
        sample, crop, label = _sample(reference, review, group, original)
        _duplicates(sample, seen)
        # The crop's RGB and geometry are canonical; its PNG compression is not.
        # Accept equivalent encodings across supported Pillow versions while
        # binding the exact stored encoding in the collection manifest.
        stored_crop = read_regular(root / sample["image"], MAX_FRAME_BYTES, "archived crop PNG")
        crop_width, crop_height, crop_pixels = _png(stored_crop)
        if (crop_width, crop_height) != (sample["width"], sample["height"]) or _sha(
            crop_pixels
        ) != sample["image_rgb_sha256"]:
            raise ValueError("collection crop RGB differs from the original source region")
        sample["image_sha256"] = _sha(stored_crop)
        for name, expected_bytes in (
            (sample["source_image"], original),
            (sample["image"], stored_crop),
            (sample["label"], label),
        ):
            actual_bytes = read_regular(root / name, MAX_FRAME_BYTES, "archived collection sample")
            if actual_bytes != expected_bytes:
                raise ValueError(
                    "collection sample differs from original source pixels or review geometry"
                )
            if name not in expected_files:
                total_bytes += len(actual_bytes)
                expected_files.add(name)
                hashes[name] = _sha(actual_bytes)
            if total_bytes > MAX_COLLECTION_BYTES:
                raise ValueError("collection exceeds its total byte budget")
        samples.append(sample)
    expected_manifest = _manifest(assignment, raw_assignment, references, samples, omitted)
    if canonical_json(manifest) != canonical_json(expected_manifest):
        raise ValueError(
            "collection manifest differs from re-derived assignment, provenance or samples"
        )
    if actual != (expected_files, _directories(expected_files)):
        raise ValueError("collection contains extra or missing files/directories")
    _recheck(root, hashes, expected_files)
    split_frames = Counter(sample["split"] for sample in samples)
    counts: dict[str, Counter[str]] = {split: Counter() for split in ("train", "val")}
    for sample in samples:
        counts[sample["split"]].update(sample["class_counts"])
    selected_physical = {(sample["source_sha256"], sample["source_sequence"]) for sample in samples}
    shared_omissions = [
        row
        for row in omitted
        if (row["source_sha256"], row["source_sequence"]) in selected_physical
    ]
    return {
        "schema_version": 1,
        "validated": True,
        "scope": "development",
        "split_unit": "source_groups_development",
        "classes": list(RECORDING_DETECTION_CLASSES),
        "frames": len(samples),
        "split_frames": dict(split_frames),
        "class_counts": {
            split: {name: counts[split][name] for name in RECORDING_DETECTION_CLASSES}
            for split in ("train", "val")
        },
        "manifest_sha256": _sha(raw_manifest),
        "assignment_sha256": _sha(raw_assignment),
        "source_groups": assignment["source_groups"],
        "statistics": expected_manifest["statistics"],
        "omitted_frames": omitted,
        "omitted_crops_materialized": False,
        "omitted_views_sharing_selected_source_frames": shared_omissions,
        "independent_session_evaluation": False,
    }
