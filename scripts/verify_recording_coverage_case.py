"""Freeze/check/run one source-I coverage candidate against unchanged v3 evaluation.

The registration command consumes completed production annotations, a validated
collection/canvas and a separately executed architecture audit. It does not make
labels complete, build a model, or manufacture missing review/audit evidence.
Only the explicit run command trains. A started output is never reused.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import math
import platform
from collections import Counter
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from verify_recording_canvas_case import (
    PACKAGES,
    SETTINGS,
    SOURCE_SPLITS,
    _copy_recording,
    _stage,
    aggregate,
    artifacts,
    native_source_hashes,
)
from verify_recording_canvas_case import (
    verify_training as verify_canvas_training,
)
from verify_recording_collection_case import _read, _screening, _sha, _write

from maple_vision.catalog import canonical_json
from maple_vision.local_files import read_regular
from maple_vision.recording_actor_evaluation import _labels, benchmark_actor_recording
from maple_vision.recording_candidate_evaluation import benchmark_recording_candidates
from maple_vision.recording_candidates import CandidatePairingConfig
from maple_vision.recording_canvas_inputs import (
    MAX_CANVAS_INPUT_PIXELS,
    validate_collection_canvas_inputs,
)
from maple_vision.recording_canvas_model import export_canvas_yolo, load_canvas_model
from maple_vision.recording_collection import (
    MAX_COLLECTION_REFERENCES,
    validate_recording_collection,
)
from maple_vision.recording_dataset import _new_destination, validate_recording_annotations
from maple_vision.recording_reference_projection import (
    _expected_projection,
    _scoring_source,
    benchmark_recording_assigned_candidates,
    create_recording_reference_projection,
)
from maple_vision.recording_source_canvas import canvas_input_spec
from maple_vision.recording_tracking import (
    MAX_PREVIEW_FRAMES,
    _actor_selection_spec,
    track_recording,
)
from maple_vision.recording_training import train_recording_collection_yolo
from maple_vision.recordings import MAX_FRAME_BYTES, _validated_manifest

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "reports/recording-collections/2026-11-29-coverage-expansion-v4"
PROTOCOL = CASE / "candidate-protocol.json"
OUTPUT = "collection-work/coverage-candidate-v4-run"
CLASSES = ("player", "actor_caption")
COLLECTION_KEYS = ("manifest_sha256", "assignment_sha256", "frames", "split_frames", "class_counts")
BASELINE = {
    "implementation_commit": "b1a5bbe8ccc504756d7f3ac976460e86b3c0d259",
    "protocol": {
        "path": (
            "reports/recording-collections/2026-11-29-fixed-source-canvas-v3/candidate-protocol.json"
        ),
        "sha256": "6cf09476f4281c6090c807441361868531e3b8d067e29eda50a4affe5e70f725",
    },
    "summary": {
        "path": "reports/recording-reviews/2026-11-29-fixed-canvas-candidate/summary.json",
        "sha256": "7668d982d569966132627d432da593a72cce5fec847dec147e812e7d8cdef689",
    },
    "previously_exposed_development_comparison": True,
    "independent_holdout": False,
    "single_factor_effect_identified": False,
}
LIMITATIONS = [
    "Only new reviewed source-I training ROIs are added; all old references and source-II "
    "validation denominators remain unchanged.",
    "More training views change sampling exposure and can increase optimizer updates at fixed "
    "200 epochs; this is not an isolated single-factor effect.",
    "Both original videos were already exposed in development; source II is not an "
    "independent-session or untouched holdout.",
    "Complete classes refer only to the reviewed ROI; padding is synthetic and outside-ROI "
    "pixels remain unobserved.",
    "Empty and body-only training references remain diagnostic; undefined metrics are null, "
    "never automatic passes.",
    "Association coverage is retained exactly as reviewed; partial/unknown pairings are "
    "not promoted to success.",
    "One candidate, one seed, fixed thresholds and checkpoint rule; no resume, retry, "
    "extra epochs, test scoring or promotion.",
    "Training completion and the 0.90 development screen do not establish full-scene accuracy, "
    "verified identity or product acceptance.",
]


def _equal(left: Any, right: Any) -> bool:
    return canonical_json(left) == canonical_json(right)


def repo_file(entry: dict[str, str]) -> Path:
    if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
        raise ValueError("registered file requires exactly path and SHA-256")
    if not isinstance(entry["path"], str):
        raise ValueError("registered path must be text")
    relative = Path(entry["path"])
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("registered file must stay inside this repository")
    path = ROOT / relative
    if _sha(path) != entry["sha256"]:
        raise ValueError(f"registered file changed: {relative}")
    return path


def entry(path: Path) -> dict[str, str]:
    try:
        relative = path.absolute().relative_to(ROOT)
    except ValueError as exc:
        raise ValueError("public registration evidence must be inside this repository") from exc
    result = {"path": relative.as_posix(), "sha256": _sha(path)}
    repo_file(result)
    return result


def implementation() -> dict[str, str]:
    paths = [
        Path(__file__).resolve(),
        ROOT / "scripts/verify_recording_canvas_case.py",
        ROOT / "scripts/verify_recording_collection_case.py",
        *sorted((ROOT / "src/maple_vision").glob("*.py")),
    ]
    return {path.relative_to(ROOT).as_posix(): _sha(path) for path in paths}


def closed_baseline() -> dict[str, Any]:
    baseline = _read(repo_file(BASELINE["protocol"]))
    repo_file(BASELINE["summary"])
    for name in ("verify_recording_canvas_case.py", "verify_recording_collection_case.py"):
        relative = "scripts/" + name
        if _sha(ROOT / relative) != baseline["implementation_files_sha256"][relative]:
            raise ValueError("an archived runner changed; preserve its original bytes")
    return baseline


def reference_counts(document: dict[str, Any], samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Derive labels/pairs for all assigned views, without completing any review."""
    frames = {row["source_sequence"]: row for row in document["frames"]}
    counts = Counter({name: 0 for name in CLASSES})
    kinds = Counter(
        {
            name: 0
            for name in (
                "empty_roi_views",
                "body_only_views",
                "caption_only_views",
                "both_class_views",
            )
        }
    )
    pairs = {"complete_pair_frames": 0, "partial_pair_frames": 0, "complete_reference_pairs": 0}
    for sample in samples:
        frame = frames[sample["source_sequence"]]
        if set(frame["complete_classes"]) != set(CLASSES):
            raise ValueError("selected ROI is not completely reviewed for both classes")
        actual = {
            name: sum(obj["class_id"] == name for obj in frame["objects"]) for name in CLASSES
        }
        if not _equal(actual, sample["class_counts"]) or len(frame["objects"]) != sample["objects"]:
            raise ValueError("selected object counts differ from original reviewed annotations")
        counts.update(actual)
        player, caption = (actual[name] > 0 for name in CLASSES)
        category = (
            "both_class_views"
            if player and caption
            else "body_only_views"
            if player
            else "caption_only_views"
            if caption
            else "empty_roi_views"
        )
        kinds[category] += 1
        if frame["association_coverage"] == "complete":
            pairs["complete_pair_frames"] += 1
            pairs["complete_reference_pairs"] += len(frame["associations"])
        else:
            pairs["partial_pair_frames"] += 1
    return {
        "reviewed_views": len(samples),
        "class_counts": dict(counts),
        **dict(kinds),
        "pair_coverage": pairs,
    }


def derive_contract(
    references: list[dict[str, Any]], actual: dict[str, Any], baseline: dict[str, Any]
) -> dict[str, Any]:
    """Pure inventory arithmetic and unchanged-evaluation checks; no model calls."""
    if not 18 <= len(references) <= MAX_COLLECTION_REFERENCES:
        raise ValueError(
            "coverage requires the 17 old references plus bounded new source-I references"
        )
    ids = [row["reference_id"] for row in references]
    if len(set(ids)) != len(ids) or set(ids) & {"legacy", "legacy-85"}:
        raise ValueError("duplicate or reserved reference IDs")
    old = {row["reference_id"]: row for row in baseline["references"]}
    current = {row["reference_id"]: row for row in references}
    if not set(old) < set(current):
        raise ValueError(
            "coverage must retain every closed baseline reference and add new references"
        )
    for rid, previous in old.items():
        if not _equal(
            {key: current[rid][key] for key in previous if key != "projection_sha256"},
            {key: value for key, value in previous.items() if key != "projection_sha256"},
        ):
            raise ValueError(f"old reference labels, source, selected frames or ROI changed: {rid}")
    source_i = next(key for key, value in SOURCE_SPLITS.items() if value == "train")
    new_ids = [rid for rid in ids if rid not in old]
    for rid in new_ids:
        if current[rid]["split"] != "train" or current[rid]["source_sha256"] != source_i:
            raise ValueError("new references must remain source I/train")
    totals = {
        split: {
            "views": 0,
            "class_counts": {name: 0 for name in CLASSES},
            "empty_roi_views": 0,
            "body_only_views": 0,
            "caption_only_views": 0,
            "both_class_views": 0,
            "pair_coverage": {
                "complete_pair_frames": 0,
                "partial_pair_frames": 0,
                "complete_reference_pairs": 0,
            },
        }
        for split in ("train", "val")
    }
    stage_calls = {}
    observed_views = set()
    for row in references:
        if row["split"] != SOURCE_SPLITS.get(row["source_sha256"]):
            raise ValueError("source groups must not cross development splits")
        sequences, count = row["selected_sequences"], row["frame_count"]
        if (
            not isinstance(sequences, list)
            or not sequences
            or any(type(seq) is not int or seq < 0 for seq in sequences)
            or sorted(set(sequences)) != sequences
            or type(count) is not int
            or not 1 <= count <= 10000
            or len(sequences) > count
        ):
            raise ValueError("invalid selected-view or source-window count")
        for sequence in sequences:
            identity = (row["source_sha256"], sequence, tuple(row["region"]))
            if identity in observed_views:
                raise ValueError("duplicate source-frame ROI alias cannot change sampling weight")
            observed_views.add(identity)
        derived = row["derived_counts"]
        if type(derived["reviewed_views"]) is not int or derived["reviewed_views"] != len(
            sequences
        ):
            raise ValueError("declared per-reference views differ")
        total = totals[row["split"]]
        total["views"] += len(sequences)
        for key in ("empty_roi_views", "body_only_views", "caption_only_views", "both_class_views"):
            value = derived[key]
            if type(value) is not int or value < 0:
                raise ValueError("invalid reviewed-view category count")
            total[key] += value
        if sum(
            derived[key]
            for key in (
                "empty_roi_views",
                "body_only_views",
                "caption_only_views",
                "both_class_views",
            )
        ) != len(sequences):
            raise ValueError("reviewed-view categories do not cover every view")
        for key in CLASSES:
            value = derived["class_counts"][key]
            if type(value) is not int or value < 0:
                raise ValueError("invalid class count")
            total["class_counts"][key] += value
        for key in total["pair_coverage"]:
            value = derived["pair_coverage"][key]
            if type(value) is not int or value < 0:
                raise ValueError("invalid pair coverage count")
            total["pair_coverage"][key] += value
        if derived["pair_coverage"]["complete_pair_frames"] + derived["pair_coverage"][
            "partial_pair_frames"
        ] != len(sequences):
            raise ValueError("pair coverage does not retain every complete and partial view")
        for stage in ("track", "benchmark"):
            stage_calls[row["reference_id"] + "/" + stage] = count
    if (
        not _equal({split: row["views"] for split, row in totals.items()}, actual["split_frames"])
        or not _equal(
            {split: row["class_counts"] for split, row in totals.items()}, actual["class_counts"]
        )
        or type(actual["frames"]) is not int
        or actual["frames"] != sum(row["views"] for row in totals.values())
        or actual["frames"] * 512 * 512 > MAX_CANVAS_INPUT_PIXELS
    ):
        raise ValueError(
            "collection totals differ from the complete reference inventory or pixel bound"
        )
    validation = totals["val"]
    if (
        sum(row["split"] == "val" for row in references) != 5
        or validation["views"] != 10
        or not _equal(validation["class_counts"], baseline["collection"]["class_counts"]["val"])
        or not _equal(
            validation["pair_coverage"], baseline["evaluation"]["reference_pair_coverage"]["val"]
        )
    ):
        raise ValueError("source-II validation denominators must remain exactly unchanged")
    train_views = totals["train"]["views"]
    if train_views <= baseline["collection"]["split_frames"]["train"]:
        raise ValueError("coverage must add reviewed training views")
    updates = ((train_views + SETTINGS["batch"] - 1) // SETTINGS["batch"]) * SETTINGS["epochs"]
    stage_calls.update(
        {
            "legacy/" + name: baseline["legacy"]["frame_count"]
            for name in ("track", "candidates", "actor")
        }
    )
    return {
        "reference_counts": {
            "selected_total": len(references),
            "baseline": len(old),
            "added": len(new_ids),
            "train": len(references) - 5,
            "val": 5,
        },
        "added_reference_ids": new_ids,
        "split_coverage": totals,
        "expected_optimizer_steps": updates,
        "expected_native_stage_images": {
            "train": train_views * 200,
            "epoch_validation": 2000,
            "final_validation": 10,
        },
        "stage_detect_calls": stage_calls,
        "total_detect_calls": sum(stage_calls.values()),
        "budget_comparison": {
            "baseline_train_views": baseline["collection"]["split_frames"]["train"],
            "candidate_train_views": train_views,
            "epochs_each": 200,
            "batch_each": 4,
            "nominal_batch_size_each": 4,
            "baseline_optimizer_steps": baseline["training"]["expected_optimizer_steps"],
            "candidate_optimizer_steps": updates,
            "optimizer_steps_changed": updates != baseline["training"]["expected_optimizer_steps"],
            "single_factor_effect_identified": False,
            "changed_training_reference_coverage_and_sampling_exposure": True,
        },
    }


def baseline_omissions(baseline: dict[str, Any]) -> dict[str, Any]:
    """Read the two original excluded references from the SHA-bound assignment."""
    candidates = [
        row
        for row in baseline["review_files"]
        if row["sha256"] == baseline["collection"]["assignment_sha256"]
    ]
    if len(candidates) != 1:
        raise ValueError("closed baseline must bind its exact original assignment")
    assignment_path = repo_file(candidates[0])
    assignment = _read(assignment_path)
    specifications = {row["reference_id"]: row for row in assignment["references"]}
    excluded = [row for row in assignment["selections"] if not row["source_sequences"]]
    if {row["reference_id"] for row in excluded} != {"forest_i_000480", "forest_i_001200"}:
        raise ValueError("closed baseline omitted-reference inventory differs")
    records = []
    for selection in excluded:
        rid = selection["reference_id"]
        specification = specifications[rid]
        raw_root = assignment_path.parent / "references" / rid
        annotation_path, source_path = (
            raw_root / "annotations.json",
            raw_root / "source-manifest.json",
        )
        if (
            _sha(annotation_path) != specification["annotations_sha256"]
            or _sha(source_path) != specification["source_manifest_file_sha256"]
        ):
            raise ValueError("original omitted reference raw bytes changed")
        document = _read(annotation_path)
        metadata = {
            **specification,
            "annotations": f"references/{rid}/annotations.json",
            "source_manifest": f"references/{rid}/source-manifest.json",
            "dataset_manifest": None,
            "region": document["region"],
        }
        omitted_frames = [
            {
                "reference_id": rid,
                "source_sha256": specification["source_sha256"],
                "source_sequence": row["source_sequence"],
                "region": document["region"],
                "original_split": row["split"],
                "complete_classes": row["complete_classes"],
                "reason": selection["omission_reason"],
            }
            for row in document["frames"]
        ]
        records.append(
            {
                "reference": metadata,
                "assignment_reference": specification,
                "selection": selection,
                "omitted_frames": omitted_frames,
            }
        )
    return {"baseline_assignment": candidates[0], "references": records}


def retained_omissions(
    collection: Path, manifest: dict[str, Any], baseline: dict[str, Any]
) -> dict[str, Any]:
    expected = baseline_omissions(baseline)
    assignment = _read(collection / "assignment.json")
    for record in expected["references"]:
        reference, selection = record["reference"], record["selection"]
        rid = reference["reference_id"]
        current = [row for row in manifest["references"] if row["reference_id"] == rid]
        current_spec = [row for row in assignment["references"] if row["reference_id"] == rid]
        current_selection = [row for row in assignment["selections"] if row["reference_id"] == rid]
        frames = [row for row in manifest["omitted_frames"] if row["reference_id"] == rid]
        if (
            not _equal(current, [reference])
            or not _equal(current_spec, [record["assignment_reference"]])
            or not _equal(current_selection, [selection])
            or not _equal(frames, record["omitted_frames"])
            or any(row["reference_id"] == rid for row in manifest["samples"])
            or _sha(collection / reference["annotations"]) != reference["annotations_sha256"]
            or _sha(collection / reference["source_manifest"])
            != reference["source_manifest_file_sha256"]
        ):
            raise ValueError(
                "old omitted references, exact raw metadata and exclusion reasons "
                "must remain unchanged"
            )
    return expected


def _inspect_references(
    collection: Path, bindings: Path, declarations: dict[str, Any], baseline: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Path, dict[str, Any]]:
    if (
        set(declarations)
        != {"schema_version", "kind", "references", "review_files", "architecture_audit"}
        or type(declarations["schema_version"]) is not int
        or declarations["schema_version"] != 1
        or declarations["kind"] != "recording_coverage_reference_declarations"
    ):
        raise ValueError("unsupported coverage reference declarations")
    if not isinstance(declarations["review_files"], list) or not declarations["review_files"]:
        raise ValueError("completed reference review evidence must be explicitly bound")
    for item in declarations["review_files"]:
        repo_file(item)
    local = _read(bindings)
    if (
        set(local) != {"schema_version", "kind", "references", "legacy_recording"}
        or type(local["schema_version"]) is not int
        or local["schema_version"] != 1
        or local["kind"] != "coverage_candidate_bindings"
    ):
        raise ValueError("invalid coverage local binding schema")
    rows = local["references"]
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or set(row) != {"reference_id", "recording"} for row in rows
    ):
        raise ValueError("invalid coverage local binding fields")
    paths = {row["reference_id"]: Path(row["recording"]) for row in rows}
    declared = declarations["references"]
    if not isinstance(declared, list) or any(
        not isinstance(row, dict) or set(row) != {"reference_id", "annotations", "source_manifest"}
        for row in declared
    ):
        raise ValueError("declare only reference ID and actual annotation/source files")
    ids = [row["reference_id"] for row in declared]
    manifest = _read(collection / "manifest.json")
    samples = manifest["samples"]
    omitted = retained_omissions(collection, manifest, baseline)
    omitted_ids = {row["reference"]["reference_id"] for row in omitted["references"]}
    if (
        len(paths) != len(rows)
        or len(ids) != len(set(ids))
        or set(ids) != set(paths)
        or set(ids) != {row["reference_id"] for row in samples}
        or set(ids) & omitted_ids
        or set(ids) | omitted_ids != {row["reference_id"] for row in manifest["references"]}
        or len(manifest["references"]) != len(ids) + len(omitted_ids)
        or len(manifest["references"]) > MAX_COLLECTION_REFERENCES
    ):
        raise ValueError(
            "selected reference inventory or retained omitted metadata is incomplete or duplicated"
        )
    registered, resolved = [], []
    for declaration in declared:
        rid = declaration["reference_id"]
        recording = paths[rid]
        source = _validated_manifest(recording)
        annotation_path = repo_file(declaration["annotations"])
        source_path = repo_file(declaration["source_manifest"])
        validate_recording_annotations(recording, annotation_path)
        document = _read(annotation_path)
        if (
            _sha(recording / "manifest.json") != _sha(source_path)
            or _sha(collection / "references" / rid / "source-manifest.json") != _sha(source_path)
            or _sha(collection / "references" / rid / "annotations.json") != _sha(annotation_path)
        ):
            raise ValueError("bound reference differs from collection's frozen source snapshots")
        selected = sorted(
            [row for row in samples if row["reference_id"] == rid],
            key=lambda row: row["source_sequence"],
        )
        split = SOURCE_SPLITS.get(source["source_sha256"])
        if split is None or any(
            row["split"] != split
            or row["source_sha256"] != source["source_sha256"]
            or row["region"] != document["region"]
            for row in selected
        ):
            raise ValueError("reference source group, selected ROI or split differs")
        purpose = "development_diagnostic" if split == "train" else "development_validation"
        projection, _ = _expected_projection(collection, rid, purpose)
        _scoring_source(recording, annotation_path, projection)
        row = {
            **declaration,
            "split": split,
            "source_sha256": source["source_sha256"],
            "frame_count": source["frame_count"],
            "region": document["region"],
            "selected_sequences": [sample["source_sequence"] for sample in selected],
            "projection_sha256": hashlib.sha256(
                (canonical_json(projection) + "\n").encode()
            ).hexdigest(),
            "derived_counts": reference_counts(document, selected),
        }
        registered.append(row)
        resolved.append(
            {**row, "recording": recording, "annotation_path": annotation_path, "purpose": purpose}
        )
    return registered, resolved, Path(local["legacy_recording"]), omitted


def _validate_legacy(recording: Path, legacy: dict[str, Any]) -> None:
    manifest = _validated_manifest(recording)
    files = {
        key: repo_file(legacy[key])
        for key in ("source_manifest", "candidate_labels", "actor_labels", "actor_selection")
    }
    validate_recording_annotations(recording, files["candidate_labels"])
    actors = _labels(
        read_regular(files["actor_labels"], MAX_FRAME_BYTES, "legacy actor labels"), manifest
    )
    selection = _actor_selection_spec(manifest, _read(files["actor_selection"]))
    rows = [row for row in actors["frames"] if row["source_sequence"] > legacy["anchor"]]
    if (
        _sha(recording / "manifest.json") != _sha(files["source_manifest"])
        or manifest["source_sha256"] != legacy["source_sha256"]
        or manifest.get("source_start_frame") != 2220
        or manifest["frame_count"] != 85
        or selection["anchor"]["source_sequence"] != 2231
        or _read(files["candidate_labels"])["region"] != legacy["region"]
        or sum(
            row["review"] is not None and row["review"]["visibility"] == "visible" for row in rows
        )
        != 48
        or sum(
            row["review"] is not None and row["review"]["visibility"] == "uncertain" for row in rows
        )
        != 25
    ):
        raise ValueError(
            "legacy source, anchor, ROI or 48-visible/25-uncertain denominators changed"
        )


def _validate_architecture(
    protocol: dict[str, Any], actual: dict[str, Any], canonical: dict[str, Any]
) -> None:
    report = _read(repo_file(protocol["architecture_audit"]))
    script = repo_file(protocol["architecture_script"])
    implementations = {
        "audit_recording_canvas_architecture.py": _sha(script),
        **{
            "maple_vision." + name: _sha(ROOT / "src/maple_vision" / (name + ".py"))
            for name in (
                "recording_collection",
                "recording_canvas_inputs",
                "recording_source_canvas",
                "recording_canvas_runtime",
                "onnx_detector",
                "training",
            )
        },
    }
    objects = sum(sum(counts.values()) for counts in actual["class_counts"].values())
    required = {
        "kind": "recording_canvas_candidate_architecture_audit",
        "input_contract": "project_canvas320_v1",
        "input_spec": canvas_input_spec(),
        "implementation_sha256": implementations,
        "primary_native_source_sha256": native_source_hashes(),
        "dependencies": {
            "python": platform.python_version(),
            **{
                name: protocol["runtime_versions"][name]
                for name in ("numpy", "torch", "ultralytics")
            },
        },
        "collection_manifest_sha256": actual["manifest_sha256"],
        "assignment_sha256": actual["assignment_sha256"],
        "canonical_input_manifest_sha256": canonical["manifest_sha256"],
        "model_config_sha256": protocol["training"]["config"]["sha256"],
        "image_size": 512,
        "frames": actual["frames"],
        "frame_split_counts": actual["split_frames"],
        "native_float32_and_independent_oracle_agree": True,
    }
    required_architecture = {
        "reg_max": 16,
        "nc": 2,
        "output_shape": [1, 6, 20480],
        "anchor_count": 20480,
        "strides": [4.0, 8.0],
        "native_target_formatting_calls": actual["frames"],
        "native_loss_preprocess_calls": actual["frames"],
    }
    if (
        any(not _equal(report.get(key), value) for key, value in required.items())
        or any(
            not _equal(report["architecture"].get(key), value)
            for key, value in required_architecture.items()
        )
        or not 1 <= objects <= 1024
        or report["overall"]["objects"] != objects
        or report["overall"]["with_training_unclipped_anchor"] != objects
        or report["evidence_boundaries"]["real_image_model_forwards"] != 0
        or report["evidence_boundaries"]["training_attempts"] != 0
    ):
        raise ValueError(
            "architecture audit does not bind every selected view/target and fixed native source"
        )


def _fixed_protocol(protocol: dict[str, Any], baseline: dict[str, Any]) -> None:
    fixed = {
        "schema_version": 1,
        "kind": "recording_coverage_candidate_protocol",
        "candidate_count": 1,
        "parameter_search_planned": False,
        "post_result_reference_changes_allowed": False,
        "independent_session_evaluation": False,
        "automatic_retry_permitted": False,
        "test_set_scoring_planned": False,
        "model_promotion_planned": False,
        "registered_output": OUTPUT,
        "comparison_baseline": copy.deepcopy(BASELINE),
        "input_spec": canvas_input_spec(),
        "inference": baseline["inference"],
        "legacy": baseline["legacy"],
        "runtime_versions": {name: version(name) for name in sorted(PACKAGES)},
        "implementation_files_sha256": implementation(),
        "limitations": list(LIMITATIONS),
    }
    if any(not _equal(protocol.get(key), value) for key, value in fixed.items()):
        raise ValueError(
            "fixed coverage scope, source implementation, runtime or thresholds differ"
        )
    try:
        frozen = datetime.fromisoformat(protocol["frozen_before_real_training_utc"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("a real UTC registration timestamp is required") from exc
    if (
        frozen.tzinfo is None
        or frozen.utcoffset().total_seconds() != 0
        or frozen > datetime.now(UTC)
    ):
        raise ValueError("registration must have an actual, nonfuture UTC timestamp")
    training = protocol["training"]
    if (
        set(training) != set(SETTINGS) | {"config", "expected_optimizer_steps"}
        or any(not _equal(training[key], value) for key, value in SETTINGS.items())
        or not _equal(training["config"], baseline["training"]["config"])
    ):
        raise ValueError(
            "only one fixed 200-epoch, batch=nbs4, no-augmentation candidate is supported"
        )
    repo_file(training["config"])
    evaluation = protocol["evaluation"]
    for key in (
        "screening_minimum",
        "per_reference_required_metrics",
        "aggregate_validation_required_metrics",
        "pair_screening_scope",
    ):
        if not _equal(evaluation[key], baseline["evaluation"][key]):
            raise ValueError("the closed validation screening thresholds/scopes cannot change")
    if not _equal(
        protocol["architecture_script"],
        {
            "path": "scripts/audit_recording_canvas_architecture.py",
            "sha256": baseline["architecture_script"]["sha256"],
        },
    ):
        raise ValueError("the architecture and its audit implementation must remain unchanged")


def inspect_inputs(
    collection: Path, project_inputs: Path, bindings: Path, declaration_path: Path
) -> tuple[
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, Any],
]:
    baseline = closed_baseline()
    actual = validate_recording_collection(collection)
    canonical = validate_collection_canvas_inputs(collection, project_inputs)
    if canonical["image_size"] != 512:
        raise ValueError("fixed-canvas inputs must remain 512-square")
    declaration = _read(declaration_path)
    registered, resolved, legacy_recording, omitted = _inspect_references(
        collection, bindings, declaration, baseline
    )
    derived = derive_contract(registered, actual, baseline)
    derived["retained_omitted_references"] = omitted
    derived["reference_counts"].update(
        omitted_metadata=len(omitted["references"]),
        collection_total=len(registered) + len(omitted["references"]),
    )
    _validate_legacy(legacy_recording, baseline["legacy"])
    return baseline, actual, canonical, registered, resolved, derived


def _evaluation(baseline: dict[str, Any], derived: dict[str, Any]) -> dict[str, Any]:
    return {
        **{
            key: copy.deepcopy(baseline["evaluation"][key])
            for key in (
                "screening_minimum",
                "per_reference_required_metrics",
                "aggregate_validation_required_metrics",
                "pair_screening_scope",
            )
        },
        "total_detect_calls": derived["total_detect_calls"],
        "stage_detect_calls": derived["stage_detect_calls"],
        "reference_pair_coverage": {
            split: row["pair_coverage"] for split, row in derived["split_coverage"].items()
        },
    }


def build_registration(
    collection: Path, project_inputs: Path, bindings: Path, declaration_path: Path
) -> dict[str, Any]:
    """Compute a registration only from real validated inputs; never train or write."""
    baseline, actual, canonical, registered, _, derived = inspect_inputs(
        collection, project_inputs, bindings, declaration_path
    )
    declaration = _read(declaration_path)
    document = {
        "schema_version": 1,
        "kind": "recording_coverage_candidate_protocol",
        "frozen_before_real_training_utc": datetime.now(UTC).isoformat(),
        "candidate_count": 1,
        "parameter_search_planned": False,
        "post_result_reference_changes_allowed": False,
        "independent_session_evaluation": False,
        "automatic_retry_permitted": False,
        "test_set_scoring_planned": False,
        "model_promotion_planned": False,
        "registered_output": OUTPUT,
        "comparison_baseline": copy.deepcopy(BASELINE),
        "input_spec": canvas_input_spec(),
        "training": {
            **SETTINGS,
            "config": baseline["training"]["config"],
            "expected_optimizer_steps": derived["expected_optimizer_steps"],
        },
        "runtime_versions": {name: version(name) for name in sorted(PACKAGES)},
        "implementation_files_sha256": implementation(),
        "reference_declarations": entry(declaration_path),
        "review_files": declaration["review_files"],
        "architecture_audit": declaration["architecture_audit"],
        "architecture_script": baseline["architecture_script"],
        "bindings_sha256": _sha(bindings),
        "references": registered,
        "collection": {
            **{key: actual[key] for key in COLLECTION_KEYS},
            "canonical_input_manifest_sha256": canonical["manifest_sha256"],
        },
        "derived_contract": derived,
        "inference": baseline["inference"],
        "evaluation": _evaluation(baseline, derived),
        "legacy": baseline["legacy"],
        "limitations": list(LIMITATIONS),
    }
    _fixed_protocol(document, baseline)
    _validate_architecture(document, actual, canonical)
    return document


def preflight(
    collection: Path, project_inputs: Path, bindings: Path, protocol_path: Path = PROTOCOL
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    document = _read(protocol_path)
    baseline = closed_baseline()
    _fixed_protocol(document, baseline)
    declarations = repo_file(document["reference_declarations"])
    _, actual, canonical, registered, resolved, derived = inspect_inputs(
        collection, project_inputs, bindings, declarations
    )
    declaration = _read(declarations)
    expected_collection = {
        **{key: actual[key] for key in COLLECTION_KEYS},
        "canonical_input_manifest_sha256": canonical["manifest_sha256"],
    }
    if (
        not _equal(document["collection"], expected_collection)
        or not _equal(document["references"], registered)
        or not _equal(document["derived_contract"], derived)
        or not _equal(document["evaluation"], _evaluation(baseline, derived))
        or not _equal(document["review_files"], declaration["review_files"])
        or not _equal(document["architecture_audit"], declaration["architecture_audit"])
        or not _equal(
            document["training"]["expected_optimizer_steps"], derived["expected_optimizer_steps"]
        )
        or document["bindings_sha256"] != _sha(bindings)
    ):
        raise ValueError(
            "frozen registration differs from re-derived references, labels, budgets "
            "or local bindings"
        )
    _validate_architecture(document, actual, canonical)
    proof = {
        "protocol_sha256": _sha(protocol_path),
        "bindings_sha256": _sha(bindings),
        "implementation_files_sha256": implementation(),
        "collection_manifest_sha256": actual["manifest_sha256"],
        "assignment_sha256": actual["assignment_sha256"],
        "canonical_input_manifest_sha256": canonical["manifest_sha256"],
        "runtime_versions": document["runtime_versions"],
        "input_spec": canvas_input_spec(),
        "comparison_baseline": copy.deepcopy(BASELINE),
        "references": registered,
        "legacy": document["legacy"],
        "derived_contract": derived,
    }
    return document, resolved, proof


def verify_training(trained: dict[str, Any], protocol: dict[str, Any]) -> None:
    verify_canvas_training(trained, protocol)
    settings = trained["settings"]
    expected = {
        **{
            key: SETTINGS[key]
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
        },
        "cpu_threads": SETTINGS["threads"],
        "device": "cpu",
        "learning_rate": SETTINGS["lr0"],
        "checkpoint_selection": SETTINGS["checkpoint"],
    }
    if not _equal(settings, expected):
        raise ValueError("saved native training settings differ from the frozen coverage candidate")
    for stage, images in protocol["derived_contract"]["expected_native_stage_images"].items():
        if trained["input_pipeline"]["stages"][stage]["images"] != images:
            raise ValueError(
                "measured native stage count differs from the derived coverage inventory"
            )


def verify_report_denominators(report: dict[str, Any], reference: dict[str, Any]) -> None:
    expected = reference["derived_counts"]
    pairs = report["pair_metrics_on_complete_frames"]
    if (
        report["reviewed_frames"] != expected["reviewed_views"]
        or any(
            report["class_metrics_on_complete_frames"][name]["micro"]["tp"]
            + report["class_metrics_on_complete_frames"][name]["micro"]["fn"]
            != expected["class_counts"][name]
            for name in CLASSES
        )
        or any(
            pairs[key] != expected["pair_coverage"][registered]
            for key, registered in (
                ("complete_reference_frames", "complete_pair_frames"),
                ("partial_reference_frames", "partial_pair_frames"),
                ("reference_pairs", "complete_reference_pairs"),
            )
        )
    ):
        raise ValueError(
            "scored reference denominator differs from frozen views, classes or pair coverage"
        )


def run(
    collection: Path,
    project_inputs: Path,
    bindings: Path,
    output: Path,
    *,
    protocol_path: Path = PROTOCOL,
    check_only: bool = False,
    expected_protocol_sha256: str | None = None,
) -> dict[str, Any]:
    destination = _new_destination(output, collection, project_inputs, bindings, protocol_path)
    if destination.resolve() != (ROOT.parent / OUTPUT).resolve():
        raise ValueError("output differs from the only registered attempt path")
    if not check_only and expected_protocol_sha256 != _sha(protocol_path):
        raise ValueError("explicit run requires the exact frozen protocol SHA-256")
    protocol, references, proof = preflight(collection, project_inputs, bindings, protocol_path)
    if check_only:
        return {
            "schema_version": 1,
            "kind": "coverage_candidate_preflight",
            "validated": True,
            "registered_output_absent": True,
            "training_attempts": 0,
            "model_constructors": 0,
            "real_frame_detect_calls": 0,
            "proof": proof,
        }
    destination.mkdir(parents=True)
    state: dict[str, Any] = {
        "schema_version": 1,
        "kind": "coverage_candidate_attempt",
        "started_at": datetime.now(UTC).isoformat(),
        "status": "started",
        "phase": "prepare",
        "completed_stages": [],
        "real_candidate_training_attempts": 0,
        "export_attempts": 0,
        "detector_calls": {},
        "proof": proof,
        "deployment_promoted": False,
        "real_client_execution": "none",
        "independent_session_evaluation": False,
    }
    _write(destination / "attempt-start.json", state)

    def recheck() -> None:
        if preflight(collection, project_inputs, bindings, protocol_path)[2] != proof:
            raise ValueError("registered inputs changed during the attempt")

    try:
        for reference in references:
            copied = destination / "recordings" / reference["reference_id"]
            _copy_recording(reference["recording"], copied)
            validate_recording_annotations(copied, reference["annotation_path"])
            reference["recording"] = copied
            projection = destination / "projections" / reference["reference_id"]
            projected = create_recording_reference_projection(
                collection, reference["reference_id"], projection, purpose=reference["purpose"]
            )
            if projected["manifest_sha256"] != reference["projection_sha256"]:
                raise ValueError("created projection differs from preregistration")
            reference["projection"] = projection
        legacy = protocol["legacy"]
        legacy_recording = destination / "recordings" / "legacy-85"
        _copy_recording(Path(_read(bindings)["legacy_recording"]), legacy_recording)
        legacy_reference = {**legacy, "recording": legacy_recording}
        state["completed_stages"].append("prepare")
        recheck()
        state["phase"] = "training"
        state["real_candidate_training_attempts"] = 1
        train_recording_collection_yolo(
            collection,
            destination / "training",
            repo_file(protocol["training"]["config"]),
            **{
                name: SETTINGS[name]
                for name in (
                    "epochs",
                    "image_size",
                    "batch",
                    "nominal_batch_size",
                    "seed",
                    "threads",
                    "input_contract",
                )
            },
        )
        # The API additionally returns absolute convenience paths. The saved
        # relative-path report is the durable artifact checked and exported.
        trained = _read(destination / "training/training.json")
        verify_training(trained, protocol)
        state["completed_stages"].append("training")
        recheck()
        state["phase"] = "export"
        state["export_attempts"] = 1
        envelope = export_canvas_yolo(destination / "training", destination / "model")
        exported = _read(destination / "model/export.json")
        if (
            envelope["contract"] != "project_canvas320_v1"
            or envelope["generic_export_calls"] != 1
            or envelope["training_performed"] is not False
            or envelope["model_sha256"] != exported["model_sha256"]
            or canonical_json(envelope["input_spec"]) != canonical_json(canvas_input_spec())
            or canonical_json(
                load_canvas_model(
                    destination / "model/model.onnx", destination / "model/recording-model.json"
                )
            )
            != canonical_json(_read(destination / "model/recording-model.json"))
        ):
            raise ValueError("exported canvas envelope or fixed input contract differs")
        if (
            exported["scope"] != "authorized_recordings"
            or exported["input_shape"] != [1, 3, 512, 512]
            or exported["output_shape"] != [1, 6, 20480]
            or exported["class_names"] != ["player", "actor_caption"]
            or exported["weights_sha256"] != trained["weights_sha256"]
        ):
            raise ValueError("exported model contract or checkpoint binding differs")
        state["completed_stages"].append("export")
        recheck()
        training_files = artifacts(destination)
        _write(
            destination / "training-receipt.json",
            {
                "schema_version": 1,
                "kind": "coverage_candidate_training_receipt",
                "proof": proof,
                "training_progress": trained["training_progress"],
                "input_pipeline": trained["input_pipeline"],
                "native_validation_metrics": trained["metrics_validation_split"],
                "model_sha256": exported["model_sha256"],
                "files_sha256": training_files,
                "native_validation_is_project_screening": False,
                "real_candidate_training_attempts": 1,
                "quality_acceptance_claimed": False,
            },
        )
        reports: dict[str, list[dict[str, Any]]] = {"train": [], "val": []}
        individual = {}
        for reference in references:
            rid = reference["reference_id"]
            target = destination / "evaluation" / rid
            target.mkdir(parents=True)
            replay = target / "tracking"
            count = reference["frame_count"]
            _stage(
                rid + "/track",
                reference,
                destination,
                protocol,
                state,
                lambda detector: track_recording(
                    reference["recording"],
                    replay,
                    detector,
                    preview_stride=math.ceil(count / MAX_PREVIEW_FRAMES),
                    preview_max_frames=max(2, min(count, MAX_PREVIEW_FRAMES)),
                ),
            )
            report = _stage(
                rid + "/benchmark",
                reference,
                destination,
                protocol,
                state,
                lambda detector: benchmark_recording_assigned_candidates(
                    reference["recording"],
                    replay,
                    reference["annotation_path"],
                    collection,
                    reference["projection"],
                    target / "benchmark.json",
                    detector,
                    iou_threshold=0.5,
                    pairing_config=CandidatePairingConfig(),
                ),
            )
            verify_report_denominators(report, reference)
            reports[reference["split"]].append(report)
            individual[rid] = {
                "split": reference["split"],
                "report": str((target / "benchmark.json").relative_to(destination)),
                "report_sha256": _sha(target / "benchmark.json"),
                "screening": _screening(report, 0.9),
                "candidate_gate_reference": reference["split"] == "val",
            }
        legacy_target = destination / "evaluation" / "legacy-85"
        legacy_target.mkdir(parents=True)
        legacy_replay = legacy_target / "tracking"
        _stage(
            "legacy/track",
            legacy_reference,
            destination,
            protocol,
            state,
            lambda detector: track_recording(
                legacy_recording,
                legacy_replay,
                detector,
                actor_selection=_read(repo_file(legacy["actor_selection"])),
                preview_stride=1,
                preview_max_frames=85,
            ),
        )
        legacy_candidates = _stage(
            "legacy/candidates",
            legacy_reference,
            destination,
            protocol,
            state,
            lambda detector: benchmark_recording_candidates(
                legacy_recording,
                legacy_replay,
                repo_file(legacy["candidate_labels"]),
                legacy_target / "candidates.json",
                detector,
                iou_threshold=0.5,
                pairing_config=CandidatePairingConfig(),
            ),
        )
        legacy_actor = _stage(
            "legacy/actor",
            legacy_reference,
            destination,
            protocol,
            state,
            lambda detector: benchmark_actor_recording(
                legacy_recording,
                legacy_replay,
                repo_file(legacy["actor_labels"]),
                legacy_target / "actor.json",
                detector,
                actor_iou_threshold=0.5,
            ),
        )
        after_anchor = [
            row for row in legacy_actor["diagnostics"] if row["source_sequence"] > legacy["anchor"]
        ]
        visible = [row for row in after_anchor if row["reference_visibility"] == "visible"]
        uncertain = sum(row["reference_visibility"] == "uncertain" for row in after_anchor)
        if (
            len(visible) != legacy["post_anchor_visible_frames"]
            or uncertain != legacy["post_anchor_uncertain_frames"]
        ):
            raise ValueError("legacy post-anchor denominators changed")
        measured = sum(row["completed_calls"] for row in state["detector_calls"].values())
        if (
            len(state["detector_calls"]) != len(references) * 2 + 3
            or measured != protocol["evaluation"]["total_detect_calls"]
            or not _equal(
                {name: row["completed_calls"] for name, row in state["detector_calls"].items()},
                protocol["evaluation"]["stage_detect_calls"],
            )
        ):
            raise ValueError("total real-frame detect-call budget differs")
        state["phase"] = "final_verification"
        recheck()
        if any(_sha(destination / path) != digest for path, digest in training_files.items()):
            raise ValueError("prepared/trained artifacts changed during evaluation")
        aggregated = {split: aggregate(rows) for split, rows in reports.items()}
        screening = _screening(aggregated["val"], 0.9)
        screening["each_validation_reference_detection_checks_passed"] = all(
            all(
                row["screening"]["checks"][key]["passed"]
                for key in protocol["evaluation"]["per_reference_required_metrics"]
            )
            for row in individual.values()
            if row["split"] == "val"
        )
        screening["pair_reference_coverage"] = {
            key: aggregated["val"]["pair_metrics_on_complete_frames"][key]
            for key in ("complete_reference_frames", "partial_reference_frames", "reference_pairs")
        }
        screening["pair_screening_scope"] = "complete_association_frames_only"
        screening["unknown_pairings_counted_as_success"] = False
        screening["passed"] = (
            screening["passed"] and screening["each_validation_reference_detection_checks_passed"]
        )
        state.update(status="completed", completed_at=datetime.now(UTC).isoformat())
        summary = {
            **state,
            "kind": "coverage_candidate_result",
            "references": individual,
            "train_diagnostic": aggregated["train"],
            "development_validation": aggregated["val"],
            "development_screening": screening,
            "legacy_partial_candidates": legacy_candidates,
            "legacy_actor": {
                "visible_reference_frames": len(visible),
                "correct_reference_matches": sum(
                    row["outcome"] == "correct_target" for row in visible
                ),
                "uncertain_reference_frames": uncertain,
                "scope": "unchanged provisional visible-extent compatibility, not identity truth",
                "report": "evaluation/legacy-85/actor.json",
            },
            "post_export_real_frame_detect_calls": measured,
            "measurement": (
                "completed RecordingCanvasDetector.detect calls, not global model forwards"
            ),
            "model_sha256": exported["model_sha256"],
            "recording_model_contract_sha256": _sha(destination / "model/recording-model.json"),
            "input_contract": "project_canvas320_v1",
            "comparison_baseline": copy.deepcopy(BASELINE),
            "derived_contract": protocol["derived_contract"],
            "native_validation_metrics": trained["metrics_validation_split"],
            "native_validation_is_project_screening": False,
            "files_sha256": artifacts(destination),
            "identity_acceptance_established": False,
            "full_scene_accuracy_established": False,
            "accuracy_scope": "previously viewed source-group development ROI references only",
        }
        _write(destination / "summary.json", summary)
        return summary
    except BaseException as exc:
        _write(
            destination / "attempt-failure.json",
            {
                **state,
                "status": "failed",
                "failed_at": datetime.now(UTC).isoformat(),
                "error_type": type(exc).__name__,
                "error": str(exc)[:8192],
                "partial_run_preserved": True,
                "automatic_retry_permitted": False,
                "files_sha256": artifacts(destination),
            },
        )
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register", help="freeze actual reviewed inputs; no model calls")
    check = commands.add_parser("check", help="re-derive a frozen registration; no writes/models")
    execute = commands.add_parser("run", help="execute the one frozen attempt; never resume/retry")
    for command in (register, check, execute):
        command.add_argument("collection", type=Path)
        command.add_argument("project_inputs", type=Path)
        command.add_argument("bindings", type=Path)
        command.add_argument("--protocol", type=Path, default=PROTOCOL)
    register.add_argument("declarations", type=Path)
    for command in (check, execute):
        command.add_argument("output", type=Path)
    execute.add_argument("--protocol-sha256", required=True)
    args = parser.parse_args()
    if args.command == "register":
        if args.protocol.absolute() != PROTOCOL or (ROOT.parent / OUTPUT).exists():
            raise ValueError("register only the unused fixed protocol and candidate destination")
        path = _new_destination(
            args.protocol, args.collection, args.project_inputs, args.bindings, args.declarations
        )
        document = build_registration(
            args.collection, args.project_inputs, args.bindings, args.declarations
        )
        _write(path, document)
        _, _, proof = preflight(args.collection, args.project_inputs, args.bindings, path)
        result = {
            "kind": "coverage_candidate_registration_created",
            "protocol_sha256": _sha(path),
            "training_attempts": 0,
            "model_constructors": 0,
            "real_frame_detect_calls": 0,
            "proof": proof,
        }
    else:
        result = run(
            args.collection,
            args.project_inputs,
            args.bindings,
            args.output,
            protocol_path=args.protocol,
            check_only=args.command == "check",
            expected_protocol_sha256=getattr(args, "protocol_sha256", None),
        )
    import json

    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
