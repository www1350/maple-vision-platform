"""Explicit development scoring views of immutable recording annotations.

An assignment can give a previously excluded reference a new development use.
That does not rewrite its historical annotation file. This module creates a
separate, verified split-only view, and binds scoring to both identities. Each
projection covers all assigned samples of one reference and therefore one ROI.
"""

from __future__ import annotations

import shutil
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from typing import Any

from .catalog import canonical_json
from .local_files import publish_new, read_regular
from .recording_candidate_evaluation import benchmark_recording_candidates
from .recording_candidates import CandidatePairingConfig
from .recording_collection import validate_recording_collection
from .recording_dataset import (
    MAX_ANNOTATION_BYTES,
    _annotations,
    _document,
    _encoded,
    _inventory,
    _new_destination,
    _no_symlinks,
    _sha,
    _source_metadata,
    _write,
    validate_recording_annotations,
)
from .recording_movement_evaluation import MAX_BENCHMARK_BYTES
from .vision import Detector

PROJECTION_VERSION = "recording-reference-projection-v1"
ASSIGNED_BENCHMARK_VERSION = "recording-assigned-candidates-v1"
_FILES = {"projection.json", "projected-annotations.json"}
_PURPOSES = {"val": "development_validation", "train": "development_diagnostic"}


def _projection_inventory(root: Path) -> None:
    if _inventory(root) != _FILES or any(path.is_dir() for path in root.iterdir()):
        raise ValueError("reference projection contains extra or missing entries")


def _expected_projection(
    collection: Path,
    reference_id: str,
    purpose: str,
    source_sequences: tuple[int, ...] | None = None,
) -> tuple[dict[str, Any], bytes]:
    summary = validate_recording_collection(collection)
    raw_manifest = read_regular(
        collection / "manifest.json", MAX_ANNOTATION_BYTES, "recording collection manifest"
    )
    raw_assignment = read_regular(
        collection / "assignment.json", MAX_ANNOTATION_BYTES, "recording collection assignment"
    )
    if (
        _sha(raw_manifest) != summary["manifest_sha256"]
        or _sha(raw_assignment) != summary["assignment_sha256"]
    ):
        raise ValueError("collection changed after projection source validation")
    manifest = _document(raw_manifest, "recording collection manifest")
    reference = next(
        (item for item in manifest["references"] if item["reference_id"] == reference_id), None
    )
    if reference is None:
        raise ValueError("projection reference is not present in the verified collection")
    selected = [item for item in manifest["samples"] if item["reference_id"] == reference_id]
    if not selected:
        raise ValueError("projection requires explicitly assigned collection samples")
    selected.sort(key=lambda item: item["source_sequence"])
    split = selected[0]["split"]
    if (
        any(item["split"] != split for item in selected)
        or not isinstance(purpose, str)
        or purpose != _PURPOSES[split]
    ):
        raise ValueError("projection purpose must agree with the assigned development split")
    sequences = [item["source_sequence"] for item in selected]
    if source_sequences is not None and (
        not isinstance(source_sequences, tuple)
        or any(type(item) is not int for item in source_sequences)
        or list(source_sequences) != sequences
    ):
        raise ValueError("projection must include all and only assigned reference sequences")
    source_path = collection / "references" / reference_id / "source-manifest.json"
    annotations_path = collection / "references" / reference_id / "annotations.json"
    raw_source = read_regular(source_path, MAX_ANNOTATION_BYTES, "original reference source")
    raw_annotations = read_regular(
        annotations_path, MAX_ANNOTATION_BYTES, "original reference annotations"
    )
    if (
        _sha(raw_source) != reference["source_manifest_file_sha256"]
        or _sha(raw_annotations) != reference["annotations_sha256"]
    ):
        raise ValueError("original reference changed after collection validation")
    source = _source_metadata(raw_source)
    document = _annotations(raw_annotations, source)
    reviews = {item["source_sequence"]: item for item in document["frames"]}
    uses = []
    for sample in selected:
        review = reviews[sample["source_sequence"]]
        if sample["original_split"] != review["split"]:
            raise ValueError("collection original use differs from the frozen annotation")
        uses.append(
            {
                "source_sequence": sample["source_sequence"],
                "original_split": review["split"],
                "experiment_split": split,
            }
        )
    projected = deepcopy(document)
    selected_set = set(sequences)
    for frame in projected["frames"]:
        frame["split"] = "evaluation" if frame["source_sequence"] in selected_set else "excluded"
    raw_projected = _encoded(projected)
    if len(raw_projected) > MAX_ANNOTATION_BYTES:
        raise ValueError("projected annotations exceed the byte budget")
    _annotations(raw_projected, source)
    expected = {
        "schema_version": 1,
        "kind": "recording_reference_projection",
        "algorithm_version": PROJECTION_VERSION,
        "scope": "development",
        "purpose": purpose,
        "reference_id": reference_id,
        "reference_kind": reference["kind"],
        "source_sha256": source["source_sha256"],
        "session_id": source["session_id"],
        "region": document["region"],
        "source_manifest_sha256": document["manifest_sha256"],
        "source_manifest_file_sha256": _sha(raw_source),
        "original_annotations_sha256": _sha(raw_annotations),
        "projected_annotations": "projected-annotations.json",
        "projected_annotations_sha256": _sha(raw_projected),
        "collection_manifest_sha256": _sha(raw_manifest),
        "assignment_sha256": _sha(raw_assignment),
        "previous_use": reference["previous_use"],
        "group_id": selected[0]["group_id"],
        "experiment_split": split,
        "selected_source_sequences": sequences,
        "frame_uses": uses,
        "independent_session_evaluation": False,
    }
    if any(
        read_regular(path, MAX_ANNOTATION_BYTES, "projection source snapshot") != raw
        for path, raw in (
            (collection / "manifest.json", raw_manifest),
            (collection / "assignment.json", raw_assignment),
            (source_path, raw_source),
            (annotations_path, raw_annotations),
        )
    ):
        raise ValueError("projection sources changed during derivation")
    return expected, raw_projected


def create_recording_reference_projection(
    collection: Path,
    reference_id: str,
    output: Path,
    *,
    purpose: str = "development_validation",
    source_sequences: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """Create a split-only view of all assigned samples of one source reference.

    Validation requires a val assignment. Training-fit diagnostics require a
    train assignment. A sequence argument is an assertion of the full selection,
    never a way to omit difficult samples or promote unassigned references.
    """
    collection = Path(collection)
    destination = _new_destination(Path(output), collection)
    manifest, raw_projected = _expected_projection(
        collection, reference_id, purpose, source_sequences
    )
    raw_manifest = _encoded(manifest)
    if len(raw_manifest) > MAX_ANNOTATION_BYTES:
        raise ValueError("reference projection manifest exceeds the byte budget")
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(mkdtemp(prefix=f".{destination.name}-", dir=destination.parent))
    try:
        _write(stage / "projected-annotations.json", raw_projected)
        _write(stage / "projection.json", raw_manifest)
        receipt = validate_recording_reference_projection(collection, stage)
        destination.mkdir()
        try:
            for name in ("projected-annotations.json", "projection.json"):
                (stage / name).rename(destination / name)
        except BaseException:
            shutil.rmtree(destination)
            raise
        return {**receipt, "output": str(destination)}
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def validate_recording_reference_projection(collection: Path, projection: Path) -> dict[str, Any]:
    """Re-derive the exact view from its independently validated collection."""
    collection, projection = Path(collection), Path(projection)
    _no_symlinks(collection)
    _projection_inventory(projection)
    raw_manifest = read_regular(
        projection / "projection.json", MAX_ANNOTATION_BYTES, "reference projection manifest"
    )
    manifest = _document(raw_manifest, "reference projection manifest")
    reference_id, purpose = manifest.get("reference_id"), manifest.get("purpose")
    if not isinstance(reference_id, str) or not isinstance(purpose, str):
        raise ValueError("reference projection requires a reference identity and purpose")
    expected, raw_projected = _expected_projection(collection, reference_id, purpose)
    if raw_manifest != _encoded(expected):
        raise ValueError("projection manifest differs from its assigned original reference")
    if (
        read_regular(
            projection / "projected-annotations.json", MAX_ANNOTATION_BYTES, "projected annotations"
        )
        != raw_projected
    ):
        raise ValueError("projected annotations differ from the original split-only view")
    if (
        read_regular(
            projection / "projection.json", MAX_ANNOTATION_BYTES, "reference projection manifest"
        )
        != raw_manifest
    ):
        raise ValueError("projection manifest changed during validation")
    _projection_inventory(projection)
    return {**expected, "validated": True, "manifest_sha256": _sha(raw_manifest)}


def _scoring_source(
    recording: Path, source_annotations: Path, projection: dict[str, Any]
) -> tuple[bytes, bytes]:
    _no_symlinks(recording)
    _no_symlinks(source_annotations)
    raw_source = read_regular(
        recording / "manifest.json", MAX_ANNOTATION_BYTES, "scoring recording manifest"
    )
    raw_annotations = read_regular(
        source_annotations, MAX_ANNOTATION_BYTES, "scoring original annotations"
    )
    if (
        _sha(raw_source) != projection["source_manifest_file_sha256"]
        or _sha(raw_annotations) != projection["original_annotations_sha256"]
    ):
        raise ValueError("scoring source differs from the projection's frozen original reference")
    document = validate_recording_annotations(recording, source_annotations)
    if (
        document["source_sha256"] != projection["source_sha256"]
        or document["session_id"] != projection["session_id"]
        or document["manifest_sha256"] != projection["source_manifest_sha256"]
        or document["region"] != projection["region"]
        or read_regular(recording / "manifest.json", MAX_ANNOTATION_BYTES, "scoring manifest")
        != raw_source
        or read_regular(source_annotations, MAX_ANNOTATION_BYTES, "scoring annotations")
        != raw_annotations
    ):
        raise ValueError("scoring original source identity changed during validation")
    return raw_source, raw_annotations


def benchmark_recording_assigned_candidates(
    recording: Path,
    replay: Path,
    source_annotations: Path,
    collection: Path,
    projection: Path,
    output: Path,
    detector: Detector | None = None,
    *,
    iou_threshold: float = 0.5,
    pairing_config: CandidatePairingConfig | None = None,
) -> dict[str, Any]:
    """Re-infer and score one assigned ROI while retaining its historical use."""
    recording, replay, source_annotations, collection, projection = map(
        Path, (recording, replay, source_annotations, collection, projection)
    )
    output = _new_destination(
        Path(output), recording, replay, source_annotations, collection, projection
    )
    _no_symlinks(replay)
    receipt = validate_recording_reference_projection(collection, projection)
    snapshot = _scoring_source(recording, source_annotations, receipt)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".maple-assigned-benchmark-", dir=output.parent) as temporary:
        result = benchmark_recording_candidates(
            recording,
            replay,
            projection / "projected-annotations.json",
            Path(temporary) / "candidate-benchmark.json",
            detector,
            iou_threshold=iou_threshold,
            pairing_config=pairing_config,
        )
        if (
            canonical_json(validate_recording_reference_projection(collection, projection))
            != canonical_json(receipt)
            or _scoring_source(recording, source_annotations, receipt) != snapshot
        ):
            raise ValueError("assigned benchmark sources changed during scoring")
        if (
            result["reviewed_frames"] != len(receipt["selected_source_sequences"])
            or result["labels_sha256"] != receipt["projected_annotations_sha256"]
            or result["source_sha256"] != receipt["source_sha256"]
            or result["session_id"] != receipt["session_id"]
            or result["region"] != receipt["region"]
        ):
            raise ValueError("candidate scoring did not cover the complete assigned projection")
        result = {
            **result,
            "kind": "recording_assigned_candidate_benchmark",
            "algorithm_version": ASSIGNED_BENCHMARK_VERSION,
            "candidate_benchmark_algorithm_version": result["algorithm_version"],
            "reference_projection": receipt,
            "original_annotations_sha256": receipt["original_annotations_sha256"],
            "projected_annotations_sha256": receipt["projected_annotations_sha256"],
            "collection_manifest_sha256": receipt["collection_manifest_sha256"],
            "assignment_sha256": receipt["assignment_sha256"],
            "independent_session_evaluation": False,
        }
        publish_new(
            output,
            _encoded(result),
            MAX_BENCHMARK_BYTES,
            "assigned recording candidate benchmark",
        )
    return result
