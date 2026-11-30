"""Register/check/run one fixed-budget finite-position development candidate.

The v4 collection, reference windows and thresholds are immutable inputs. Only
the explicit run command fits a new model. The legacy 85-frame diagnostic uses
the separately accepted fresh-current-observation initialization and compares
with its saved 1/48 result, never a retroactive rescore of either old attempt.
"""

from __future__ import annotations

import argparse
import ast
import copy
import hashlib
import math
import platform
import struct
import subprocess
from datetime import UTC, datetime
from fractions import Fraction
from importlib.metadata import distribution, version
from pathlib import Path
from typing import Any

from audit_recording_position_architecture import validate_native_inventory
from verify_recording_canvas_case import (
    PACKAGES,
    SOURCE_SPLITS,
    _copy_recording,
    aggregate,
    artifacts,
    native_source_hashes,
)
from verify_recording_canvas_case import (
    SETTINGS as OLD_SETTINGS,
)
from verify_recording_collection_case import DetectCounter, _read, _screening, _sha, _write
from verify_recording_coverage_case import reference_counts, verify_report_denominators

from maple_vision.catalog import canonical_json
from maple_vision.local_files import read_regular
from maple_vision.recording_actor_evaluation import _labels, benchmark_actor_recording
from maple_vision.recording_candidate_evaluation import benchmark_recording_candidates
from maple_vision.recording_candidates import CandidatePairingConfig
from maple_vision.recording_canvas_detector import RecordingPositionCanvasDetector
from maple_vision.recording_canvas_inputs import validate_collection_canvas_inputs
from maple_vision.recording_canvas_model import (
    _training_report,
    export_canvas_yolo,
    load_canvas_model,
)
from maple_vision.recording_collection import validate_recording_collection
from maple_vision.recording_dataset import _new_destination, validate_recording_annotations
from maple_vision.recording_reference_projection import (
    _expected_projection,
    _scoring_source,
    benchmark_recording_assigned_candidates,
    create_recording_reference_projection,
)
from maple_vision.recording_source_canvas import (
    PROJECT_CANVAS_POSITION_CONTRACT,
    position_canvas_input_spec,
    position_slot,
)
from maple_vision.recording_tracking import (
    MAX_PREVIEW_FRAMES,
    _actor_selection_spec,
    track_recording,
)
from maple_vision.recording_training import train_recording_collection_yolo
from maple_vision.recordings import MAX_FRAME_BYTES, _validated_manifest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/verify_recording_position_case.py"
INPUT_AUDIT_SCRIPT = "scripts/audit_recording_position_inputs.py"
ARCHITECTURE_SCRIPT = "scripts/audit_recording_position_architecture.py"
FIXTURE_SCRIPT = "scripts/verify_recording_canvas_position_fixture.py"
OUTPUT = "collection-work/position-candidate-v5-run"
PROTOCOL = ROOT.parent / "collection-work/position-candidate-v5/registered-protocol.json"
CONTRACT = PROJECT_CANVAS_POSITION_CONTRACT
SETTINGS = {**OLD_SETTINGS, "input_contract": CONTRACT}
CLASSES = ("player", "actor_caption")
COLLECTION_KEYS = ("manifest_sha256", "assignment_sha256", "frames", "split_frames", "class_counts")
BASELINE = {
    "implementation_commit": "7aeea8260cbccac89e9d2c84be1d1eda802ae107",
    "protocol": {
        "path": (
            "reports/recording-collections/2026-11-29-coverage-expansion-v4/candidate-protocol.json"
        ),
        "sha256": "2b68acf4d05965291084e086091c81e6ba9b1c7377c3253729805a018fef330c",
    },
    "summary": {
        "path": "reports/recording-reviews/2026-11-29-coverage-candidate/summary.json",
        "sha256": "00db4eced71c69679df4d0bcecae96562fa2d5e9d62a15ad97494741323c0f2a",
    },
    "canonical_inputs": {
        "path": (
            "reports/recording-collections/2026-11-29-coverage-expansion-v4/"
            "canonical-input-manifest.json"
        ),
        "sha256": "39fd6d6b794869fe2e4e42f4b832de5421214e177594db6d660b92697e78b773",
    },
    "previously_exposed_development_comparison": True,
    "independent_holdout": False,
    "single_factor_effect_identified": False,
}
ANCHOR_BASELINE = {
    "implementation_commit": "6d76214460d078c53a28a5f35ec7d5c331702bea",
    "protocol": {
        "path": "reports/recording-reviews/2026-11-29-fresh-actor-anchor/protocol.json",
        "sha256": "36fba77e14ee3483603494296eaf4da2058537f2fdd807717561dd433333d07a",
    },
    "summary": {
        "path": "reports/recording-reviews/2026-11-29-fresh-actor-anchor/result-summary.json",
        "sha256": "7ae1f6eeb1cade6c5ee29fc281641f9bf65e1fa96368ab1b60fbc840db00a10e",
    },
    "actor_selection": {
        "path": "reports/recording-reviews/2026-11-29-fresh-actor-anchor/actor-selection.json",
        "sha256": "0e64d83b3f20b55571d3b747064c1e4fe601ae77622e5bf02fb0db9fdec8fe35",
    },
    "strictly_after_anchor": {"visible": 48, "correct_target_frames": 1, "uncertain": 25},
    "full_window": {"visible": 60, "correct_target_frames": 2, "uncertain": 25},
    "saved_result_only": True,
    "old_model_rerun_planned": False,
    "single_factor_effect_identified": False,
}
LIMITATIONS = [
    "The unchanged 22 training bases produce 110 stored placements, but only one placement per "
    "base per epoch: 4400 train exposures and 1200 optimizer updates, not 22000 exposures.",
    "Placement varies only within synthetic gray padding around the entire already reviewed ROI; "
    "this adds neither real background pixels nor reviewed poses or labels.",
    "Both videos and development references were previously exposed; source II is not an "
    "independent-session or untouched holdout.",
    "Val, export and deployment preprocessing stay centered. There is no multi-position TTA.",
    "The old v4 detector output and fresh-anchor 1/48 result are saved historical comparisons. "
    "No old candidate is rerun and no isolated causal improvement is established.",
    "Empty, body-only, partial and omitted references retain their original semantics; "
    "undefined metrics and 25 uncertain actor frames never become automatic successes.",
    "One candidate, one seed and a fixed checkpoint rule; no retry, resume, added epochs, "
    "threshold search, test scoring or deployment promotion.",
    "Development-screening or engineering success does not establish full-scene accuracy, "
    "verified player identity, continuous client tasks or overall product acceptance.",
]
EXECUTION_MODULES = (
    "ultralytics.engine.trainer",
    "ultralytics.engine.validator",
    "ultralytics.models.yolo.detect.train",
    "ultralytics.models.yolo.detect.val",
    "ultralytics.data.build",
    "ultralytics.nn.autobackend",
    "ultralytics.utils.torch_utils",
)
INPUT_AUDIT_MODULES = (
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


def _equal(left: Any, right: Any) -> bool:
    return canonical_json(left) == canonical_json(right)


def repo_file(item: dict[str, str]) -> Path:
    if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
        raise ValueError("registered file requires exactly path and SHA-256")
    if not isinstance(item["path"], str):
        raise ValueError("registered repository path must be text")
    relative = Path(item["path"])
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("registered public evidence must stay inside the repository")
    result = ROOT / relative
    if _sha(result) != item["sha256"]:
        raise ValueError(f"registered public evidence changed: {relative}")
    return result


def local_file(item: dict[str, str]) -> Path:
    if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
        raise ValueError("local evidence requires exactly path and SHA-256")
    if not isinstance(item["path"], str):
        raise ValueError("local evidence path must be text")
    path = Path(item["path"])
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("local evidence requires an absolute unambiguous path")
    if _sha(path) != item["sha256"]:
        raise ValueError("registered local evidence changed")
    return path


def entry(path: Path) -> dict[str, str]:
    path = path.absolute()
    result = {"path": str(path), "sha256": _sha(path)}
    local_file(result)
    return result


def production_sources() -> dict[str, str]:
    return {
        path.relative_to(ROOT).as_posix(): _sha(path)
        for path in sorted((ROOT / "src/maple_vision").glob("*.py"))
    }


def implementation() -> dict[str, Any]:
    """Bind a clean committed checkout; registration lives outside this tree."""

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()

    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("position registration/run requires a clean committed implementation")
    if Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT:
        raise ValueError("position runner is outside its implementation checkout")
    import maple_vision

    if Path(maple_vision.__file__).resolve().parent != ROOT / "src/maple_vision":
        raise ValueError("imported production package is outside the frozen checkout")
    required = {
        SCRIPT,
        INPUT_AUDIT_SCRIPT,
        ARCHITECTURE_SCRIPT,
        FIXTURE_SCRIPT,
        "pyproject.toml",
        "scripts/verify_recording_canvas_case.py",
        "scripts/verify_recording_collection_case.py",
        "scripts/verify_recording_coverage_case.py",
        "scripts/audit_recording_canvas_architecture.py",
    }
    files = set(git("ls-files", "src/maple_vision", "scripts", "pyproject.toml").splitlines())
    paths = {p for p in files if p.startswith("src/maple_vision/") and p.endswith(".py")} | required
    if not paths <= files or SCRIPT not in files or not paths - required:
        raise ValueError("position implementation or imported helper is not committed")
    return {
        "clean": True,
        "commit": git("rev-parse", "HEAD"),
        "tree": git("rev-parse", "HEAD^{tree}"),
        "files_sha256": {name: _sha(ROOT / name) for name in sorted(paths)},
    }


def execution_sources() -> dict[str, str]:
    package = distribution("ultralytics")
    return {
        name: _sha(Path(package.locate_file(name.replace(".", "/") + ".py")))
        for name in EXECUTION_MODULES
    }


def closed_baselines() -> dict[str, Any]:
    baseline = _read(repo_file(BASELINE["protocol"]))
    repo_file(BASELINE["summary"])
    repo_file(BASELINE["canonical_inputs"])
    anchor_protocol = _read(repo_file(ANCHOR_BASELINE["protocol"]))
    anchor_summary = _read(repo_file(ANCHOR_BASELINE["summary"]))
    repo_file(ANCHOR_BASELINE["actor_selection"])
    for item in [
        baseline["architecture_audit"],
        baseline["architecture_script"],
        *baseline["review_files"],
    ]:
        repo_file(item)
    for name in (
        "verify_recording_canvas_case.py",
        "verify_recording_collection_case.py",
        "verify_recording_coverage_case.py",
    ):
        relative = "scripts/" + name
        if _sha(ROOT / relative) != baseline["implementation_files_sha256"][relative]:
            raise ValueError("a closed runner changed; preserve its original bytes")
    if anchor_protocol["case"]["original_protocol_sha256"] != BASELINE["protocol"]["sha256"]:
        raise ValueError("saved fresh-anchor baseline does not bind the closed v4 model case")
    for scope in ("full_window", "strictly_after_anchor"):
        if not _equal(
            {k: anchor_summary[scope][k] for k in ANCHOR_BASELINE[scope]}, ANCHOR_BASELINE[scope]
        ):
            raise ValueError("saved fresh-anchor baseline arithmetic differs")
    return baseline


def derive_contract(
    references: list[dict[str, Any]],
    actual: dict[str, Any],
    canonical: dict[str, Any],
    baseline: dict[str, Any],
) -> dict[str, Any]:
    """Pure exact-inventory arithmetic; stored variants are not epoch exposures."""
    if (
        not _equal(references, baseline["references"])
        or not _equal(
            {k: actual[k] for k in COLLECTION_KEYS},
            {k: baseline["collection"][k] for k in COLLECTION_KEYS},
        )
        or actual["frames"] != 32
        or actual["split_frames"] != {"train": 22, "val": 10}
        or canonical["contract"] != CONTRACT
        or canonical["schema_version"] != 2
        or canonical["input_spec"] != position_canvas_input_spec()
        or canonical["frames"] != 32
        or canonical["split_frames"] != actual["split_frames"]
    ):
        raise ValueError("position inputs must preserve all exact v4 base views and references")
    ids = canonical["base_loader_order"]
    if not _equal(
        canonical["variant_statistics"],
        {
            "base_frames": 32,
            "variant_frames": 120,
            "split_variant_frames": {"train": 110, "val": 10},
            "stored_image_frames": 152,
        },
    ):
        raise ValueError("position stored variant inventory differs from the fixed five slots")
    variants = {(v["base_sample_id"], v["slot_id"]): v for v in canonical["variants"]}
    expected_variants = {
        (base_id, slot)
        for split, base_ids in ids.items()
        for base_id in base_ids
        for slot in (("center", "nw", "ne", "sw", "se") if split == "train" else ("center",))
    }
    if (
        set(ids) != {"train", "val"}
        or len(ids["train"]) != 22
        or len(ids["val"]) != 10
        or len(set(ids["train"] + ids["val"])) != 32
        or canonical["base_loader_order_sha256"]
        != hashlib.sha256(canonical_json(ids).encode()).hexdigest()
        or set(variants) != expected_variants
        or len(canonical["variants"]) != 120
        or len({v["variant_id"] for v in canonical["variants"]}) != 120
    ):
        raise ValueError("position base order or complete distinct variant inventory differs")
    schedule = [
        {
            "epoch_index": epoch,
            "selections": [
                {
                    "base_sample_id": base_id,
                    "slot_id": position_slot(base_id, epoch),
                    "variant_id": variants[(base_id, position_slot(base_id, epoch))]["variant_id"],
                }
                for base_id in ids["train"]
            ],
        }
        for epoch in range(200)
    ]
    calls = {
        row["reference_id"] + "/" + stage: row["frame_count"]
        for row in references
        for stage in ("track", "benchmark")
    }
    calls.update({"legacy/" + stage: 85 for stage in ("track", "candidates", "actor")})
    if (
        len(calls) != 53
        or sum(calls.values()) != 911
        or not _equal(calls, baseline["evaluation"]["stage_detect_calls"])
    ):
        raise ValueError("the unchanged evaluation windows must derive 53 stages and 911 calls")
    return {
        "reference_counts": copy.deepcopy(baseline["derived_contract"]["reference_counts"]),
        "split_coverage": copy.deepcopy(baseline["derived_contract"]["split_coverage"]),
        "retained_omitted_references": copy.deepcopy(
            baseline["derived_contract"]["retained_omitted_references"]
        ),
        "base_frames": 32,
        "train_base_frames": 22,
        "validation_base_frames": 10,
        "stored_variants": 120,
        "stored_train_variants": 110,
        "stored_validation_variants": 10,
        "base_loader_order_sha256": canonical["base_loader_order_sha256"],
        "epoch_slot_schedule_sha256": hashlib.sha256(canonical_json(schedule).encode()).hexdigest(),
        "epochs": 200,
        "train_exposures_per_base": 200,
        "train_exposures_per_base_slot": 40,
        "expected_optimizer_steps": 1200,
        "expected_batches_per_epoch": 6,
        "expected_native_stage_images": {
            "train": 4400,
            "epoch_validation": 2000,
            "final_validation": 10,
        },
        "stage_detect_calls": calls,
        "total_detect_calls": sum(calls.values()),
        "budget_comparison": {
            "baseline_train_views": 22,
            "candidate_train_views": 22,
            "epochs_each": 200,
            "batch_each": 4,
            "nominal_batch_size_each": 4,
            "seed_each": 20261129,
            "baseline_optimizer_steps": 1200,
            "candidate_optimizer_steps": 1200,
            "optimizer_steps_changed": False,
            "single_factor_effect_identified": False,
            "source_labels_or_views_changed": False,
            "new_same_implementation_center_control_trained": False,
        },
    }


def _legacy(baseline: dict[str, Any]) -> dict[str, Any]:
    return {
        **copy.deepcopy(baseline["legacy"]),
        "actor_selection": copy.deepcopy(ANCHOR_BASELINE["actor_selection"]),
        "initialization": {
            "mode": "fresh_current_observation",
            "algorithm_version": "manual-anchor-fresh-state-v1",
        },
        "saved_comparison": copy.deepcopy(ANCHOR_BASELINE),
    }


def _validate_legacy(recording: Path, legacy: dict[str, Any]) -> None:
    manifest = _validated_manifest(recording)
    files = {
        key: repo_file(legacy[key])
        for key in ("source_manifest", "candidate_labels", "actor_labels", "actor_selection")
    }
    validate_recording_annotations(recording, files["candidate_labels"])
    labels = _labels(
        read_regular(files["actor_labels"], MAX_FRAME_BYTES, "legacy actor labels"), manifest
    )
    selection = _actor_selection_spec(manifest, _read(files["actor_selection"]))
    full = labels["frames"]
    after = [row for row in full if row["source_sequence"] > 2231]
    if (
        _sha(recording / "manifest.json") != _sha(files["source_manifest"])
        or manifest["source_sha256"] != legacy["source_sha256"]
        or manifest.get("source_start_frame") != 2220
        or manifest["frame_count"] != 85
        or selection["schema_version"] != 2
        or selection["anchor"]["source_sequence"] != 2231
        or selection["initialization"] != legacy["initialization"]
        or selection["config"]["min_confidence"] != 0.7
        or _read(files["candidate_labels"])["region"] != legacy["region"]
        or sum(
            row["review"] is not None and row["review"]["visibility"] == "visible" for row in full
        )
        != 60
        or sum(
            row["review"] is not None and row["review"]["visibility"] == "visible" for row in after
        )
        != 48
        or sum(
            row["review"] is not None and row["review"]["visibility"] == "uncertain"
            for row in after
        )
        != 25
    ):
        raise ValueError(
            "fresh anchor source, fixed threshold or complete 60/48/25 denominators changed"
        )


def inspect_inputs(collection: Path, project_inputs: Path, bindings: Path) -> tuple[Any, ...]:
    baseline = closed_baselines()
    actual = validate_recording_collection(collection)
    canonical = validate_collection_canvas_inputs(collection, project_inputs)
    previous = _read(repo_file(BASELINE["canonical_inputs"]))
    if not _equal(canonical["samples"], previous["samples"]):
        raise ValueError("position loader bases differ from the original centered v4 inputs")
    local = _read(bindings)
    if (
        set(local) != {"schema_version", "kind", "references", "legacy_recording"}
        or type(local["schema_version"]) is not int
        or local["schema_version"] != 1
        or local["kind"] != "position_candidate_bindings"
        or not isinstance(local["references"], list)
        or any(
            not isinstance(row, dict) or set(row) != {"reference_id", "recording"}
            for row in local["references"]
        )
    ):
        raise ValueError("invalid position candidate local binding schema")
    paths = {row["reference_id"]: Path(row["recording"]) for row in local["references"]}
    expected_ids = {row["reference_id"] for row in baseline["references"]}
    if len(paths) != len(local["references"]) or set(paths) != expected_ids:
        raise ValueError("position recording windows must cover exactly the frozen v4 references")
    manifest = _read(collection / "manifest.json")
    registered, resolved = [], []
    for frozen in baseline["references"]:
        rid = frozen["reference_id"]
        recording = paths[rid]
        source = _validated_manifest(recording)
        annotation_path = repo_file(frozen["annotations"])
        source_path = repo_file(frozen["source_manifest"])
        validate_recording_annotations(recording, annotation_path)
        document = _read(annotation_path)
        if (
            _sha(recording / "manifest.json") != _sha(source_path)
            or _sha(collection / "references" / rid / "source-manifest.json") != _sha(source_path)
            or _sha(collection / "references" / rid / "annotations.json") != _sha(annotation_path)
        ):
            raise ValueError("position reference differs from immutable source snapshots")
        selected = sorted(
            [row for row in manifest["samples"] if row["reference_id"] == rid],
            key=lambda row: row["source_sequence"],
        )
        split = SOURCE_SPLITS.get(source["source_sha256"])
        if split is None or any(
            row["split"] != split
            or row["source_sha256"] != source["source_sha256"]
            or row["region"] != document["region"]
            for row in selected
        ):
            raise ValueError("position source groups, original ROI or assigned split differs")
        purpose = "development_diagnostic" if split == "train" else "development_validation"
        projection, _ = _expected_projection(collection, rid, purpose)
        _scoring_source(recording, annotation_path, projection)
        row = {
            "reference_id": rid,
            "annotations": frozen["annotations"],
            "source_manifest": frozen["source_manifest"],
            "split": split,
            "source_sha256": source["source_sha256"],
            "frame_count": source["frame_count"],
            "region": document["region"],
            "selected_sequences": [s["source_sequence"] for s in selected],
            "projection_sha256": hashlib.sha256(
                (canonical_json(projection) + "\n").encode()
            ).hexdigest(),
            "derived_counts": reference_counts(document, selected),
        }
        registered.append(row)
        resolved.append(
            {**row, "recording": recording, "annotation_path": annotation_path, "purpose": purpose}
        )
    derived = derive_contract(registered, actual, canonical, baseline)
    _validate_legacy(Path(local["legacy_recording"]), _legacy(baseline))
    return baseline, actual, canonical, registered, resolved, derived


def _validate_engineering(item: dict[str, str]) -> None:
    gate = _read(local_file(item))
    required = {
        "schema_version": 1,
        "kind": "recording_position_engineering_acceptance",
        "passed": True,
        "input_contract": CONTRACT,
        "input_spec": position_canvas_input_spec(),
        "source_files_sha256": production_sources(),
        "fixture_script_sha256": _sha(ROOT / FIXTURE_SCRIPT),
        "accepted_attempt": {
            "training_invocations": 1,
            "actual_epochs": 5,
            "actual_optimizer_steps": 10,
        },
        "total_synthetic_training_invocations": 2,
        "total_synthetic_optimizer_steps": 20,
        "real_recording_training_invocations": 0,
        "accepted_export_attempt": {
            "export_invocations": 1,
            "actual_onnx_calls": {"export_zero": 1, "val_center": 2},
        },
        "total_export_invocations": 2,
        "total_onnx_calls": {"export_zero": 2, "val_center": 2},
    }
    if any(not _equal(gate.get(k), v) for k, v in required.items()):
        raise ValueError("position engineering acceptance is incomplete or source-unbound")
    failed = gate["failed_attempt"]
    if not _equal(
        {k: v for k, v in failed.items() if k != "diagnosis"},
        {
            "preserved": True,
            "training_invocations": 1,
            "actual_epochs": 5,
            "actual_optimizer_steps": 10,
            "outcome": "failed_postfit_cleanup",
        },
    ):
        raise ValueError("failed synthetic engineering attempt must remain explicit")
    local_file(failed["diagnosis"])
    failed_export = gate["failed_export_attempt"]
    if not _equal(
        {key: value for key, value in failed_export.items() if key != "diagnosis"},
        {
            "preserved": True,
            "export_invocations": 1,
            "actual_onnx_calls": {"export_zero": 1, "val_center": 0},
            "outcome": "failed_cold_import_artifact_inventory",
        },
    ):
        raise ValueError("failed cold export and its actual calls must remain explicit")
    local_file(failed_export["diagnosis"])
    _validate_export_only_change(gate)
    native = _read(local_file(gate["native_verification"]))
    exported = _read(local_file(gate["export_verification"]))
    native_required = {
        "schema_version": 1,
        "kind": "independent_position_canvas_native_fixture_result",
        "passed": True,
        "training_invocations": 1,
        "epochs": 5,
        "optimizer_updates": 10,
        "network_counts": {"train": 15, "epoch_validation": 10, "final_validation": 2},
        "loss_batches": 10,
        "implementation_unchanged_during_training": True,
        "real_recording_quality_evaluated": False,
        "model_promoted": False,
    }
    export_required = {
        "schema_version": 1,
        "kind": "independent_position_canvas_export_fixture_result",
        "passed": True,
        "export_operations": 1,
        "training_repeated": False,
        "actual_onnx_calls": {"export_zero": 1, "val_center": 2},
        "real_recording_quality_evaluated": False,
        "model_promoted": False,
    }
    if any(not _equal(native.get(k), v) for k, v in native_required.items()) or any(
        not _equal(exported.get(k), v) for k, v in export_required.items()
    ):
        raise ValueError("independent native/export fixture evidence did not pass")


def _validate_export_only_change(gate: dict[str, Any]) -> None:
    """Reconcile fit and export source phases without retroactively refreezing fit."""
    receipt = _read(local_file(gate["export_only_source_change"]))
    fixed = {
        "schema_version": 1,
        "kind": "recording_position_export_only_source_change",
        "changed_production_files": ["src/maple_vision/training.py"],
        "changed_top_level_functions": ["export_yolo"],
        "added_imports": [{"module": "tempfile", "name": "TemporaryDirectory"}],
    }
    if set(receipt) != set(fixed) | {
        "before_inventory",
        "after_inventory",
        "before_file",
        "after_file",
    } or any(not _equal(receipt.get(key), value) for key, value in fixed.items()):
        raise ValueError("export repair must bind its exact source phase and bounded edit")
    before = _read(local_file(receipt["before_inventory"]))["source_files_sha256"]
    after = _read(local_file(receipt["after_inventory"]))["source_files_sha256"]
    source = "src/maple_vision/training.py"
    if (
        not _equal(before, gate["training_source_files_sha256"])
        or not _equal(after, gate["source_files_sha256"])
        or set(before) != set(after)
        or sorted(key for key in before if before[key] != after[key]) != [source]
        or receipt["before_file"]["sha256"] != before[source]
        or receipt["after_file"]["sha256"] != after[source]
        or after[source] != _sha(ROOT / source)
    ):
        raise ValueError("fit/export source inventories differ beyond the declared export repair")
    before_tree, after_tree = [
        ast.parse(
            read_regular(local_file(receipt[key]), 1024 * 1024, "export repair source").decode()
        )
        for key in ("before_file", "after_file")
    ]
    exports = []
    for tree in (before_tree, after_tree):
        functions = [
            node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "export_yolo"
        ]
        if len(functions) != 1:
            raise ValueError("export repair requires exactly the original export_yolo entry point")
        exports.append(ast.dump(functions[0], include_attributes=False))
        tree.body.remove(functions[0])
    if exports[0] == exports[1]:
        raise ValueError("export repair receipt does not contain the declared export change")
    removed = 0
    for node in list(after_tree.body):
        if isinstance(node, ast.ImportFrom) and node.module == "tempfile" and node.level == 0:
            matching = [
                alias
                for alias in node.names
                if alias.name == "TemporaryDirectory" and alias.asname is None
            ]
            removed += len(matching)
            node.names = [alias for alias in node.names if alias not in matching]
            if not node.names:
                after_tree.body.remove(node)
    if removed != 1 or ast.dump(before_tree, include_attributes=False) != ast.dump(
        after_tree, include_attributes=False
    ):
        raise ValueError("export source repair changed training or another top-level definition")


def _validate_input_audit(
    protocol: dict[str, Any], actual: dict[str, Any], canonical: dict[str, Any]
) -> None:
    """Require the separate real-input oracle before fitting the candidate."""
    report = _read(local_file(protocol["input_audit"]))
    script = repo_file(protocol["input_audit_script"])
    old = _read(repo_file(BASELINE["canonical_inputs"]))
    old_files = {
        "manifest.json": BASELINE["canonical_inputs"]["sha256"],
        "data.yaml": old["data_yaml_sha256"],
        **{
            sample[key]: sample[key + "_sha256"]
            for sample in old["samples"]
            for key in ("image", "label")
        },
    }
    required = {
        "schema_version": 1,
        "kind": "recording_position_inputs_independent_audit",
        "input_contract": CONTRACT,
        "input_spec": position_canvas_input_spec(),
        "input_spec_sha256": hashlib.sha256(
            canonical_json(position_canvas_input_spec()).encode()
        ).hexdigest(),
        "collection_manifest_sha256": actual["manifest_sha256"],
        "assignment_sha256": actual["assignment_sha256"],
        "canonical_input_manifest_sha256": canonical["manifest_sha256"],
        "data_yaml_sha256": canonical["data_yaml_sha256"],
        "base_frames": 32,
        "base_split_counts": {"train": 22, "val": 10},
        "variant_frames": 120,
        "variant_split_counts": {"train": 110, "val": 10},
        "base_objects": 94,
        "variant_objects": 302,
        "base_loader_order": canonical["base_loader_order"],
        "base_loader_order_sha256": canonical["base_loader_order_sha256"],
        "source_unchanged": True,
        "derived_unchanged": True,
        "oracle_limits": {
            "max_abs_error_model_px": 1e-12,
            "max_abs_error_normalized": 2e-15,
        },
        "implementation_sha256": {
            INPUT_AUDIT_SCRIPT: _sha(script),
            **{
                "maple_vision." + name: _sha(ROOT / "src/maple_vision" / (name + ".py"))
                for name in INPUT_AUDIT_MODULES
            },
        },
        "dependencies": {
            "Python": platform.python_version(),
            **{name: protocol["runtime_versions"][name] for name in ("numpy", "Pillow")},
        },
        "evidence_boundaries": {
            "model_constructions": 0,
            "model_forward_calls": 0,
            "training_calls": 0,
            "optimizer_steps": 0,
            "real_image_model_calls": 0,
            "independent_session_evaluation": False,
            "accuracy_claim": False,
        },
        "center_compatibility": {
            "mode": "saved_center_inputs",
            "manifest_sha256": BASELINE["canonical_inputs"]["sha256"],
            "contract": "project_canvas320_v1",
            "bound_file_count": 66,
            "byte_equal_file_count": 65,
            "image_file_count": 32,
            "label_file_count": 32,
            "data_yaml_file_count": 1,
            "base_samples_equal": True,
            "base_ids_equal": True,
            "base_loader_order_equal": True,
            "center_variants_equal": True,
            "bound_files_sha256": old_files,
            "historical_implementation_sha256": old["implementation_sha256"],
            "historical_dependencies": old["dependencies"],
            "manifest_comparison": (
                "source_samples_spec_equal_historical_implementation_and_dependencies_preserved"
            ),
        },
    }
    if len(old_files) != 66 or any(
        not _equal(report.get(key), value) for key, value in required.items()
    ):
        raise ValueError(
            "independent input audit differs from fixed source, pixels or exposure inventory"
        )
    if (
        len(report["base_samples"]) != 32
        or len(report["variants"]) != 120
        or sum(sample["objects"] for sample in canonical["samples"]) != 94
        or sum(variant["objects"] for variant in canonical["variants"]) != 302
    ):
        raise ValueError("independent position input audit omits base/variant views or targets")
    metadata = {row["base_sample_id"]: row for row in canonical["base_samples"]}
    centers = {
        row["base_sample_id"]: row for row in canonical["variants"] if row["slot_id"] == "center"
    }
    for observed, sample in zip(report["base_samples"], canonical["samples"], strict=True):
        base_id = sample["sample_id"]
        expected = {
            **{
                key: sample[key]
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
            **{
                key: metadata[base_id][key]
                for key in (
                    "source_review_sha256",
                    "source_review",
                    "source_annotation_sha256",
                    "slot_ids",
                    "variant_ids",
                    "distinct_transforms",
                    "distinct_rgb",
                )
            },
            "base_sample_id": base_id,
            "center_image_sha256": sample["image_sha256"],
            "center_label_sha256": sample["label_sha256"],
            "center_image_rgb_sha256": sample["image_rgb_sha256"],
            "center_float32_tensor_sha256": centers[base_id]["float32_tensor_sha256"],
            "full_review_preserved": True,
            "source_crop_matches_original": True,
        }
        if any(not _equal(observed.get(key), value) for key, value in expected.items()):
            raise ValueError(
                "independent input base audit differs from original complete reviewed view"
            )
    for observed, variant in zip(report["variants"], canonical["variants"], strict=True):
        expected = {
            **{
                key: variant[key]
                for key in (
                    "variant_id",
                    "base_sample_id",
                    "slot_id",
                    "split",
                    "reference_id",
                    "source_sequence",
                    "objects",
                    "class_counts",
                    "image_sha256",
                    "image_rgb_sha256",
                    "canvas_rgb_sha256",
                    "label_sha256",
                    "float32_tensor_sha256",
                    "source_review_sha256",
                    "source_annotation_sha256",
                )
            },
            "rgb_matches": True,
            "png_matches": True,
            "tensor_matches": True,
            "full_targets_match": True,
        }
        if any(not _equal(observed.get(key), value) for key, value in expected.items()):
            raise ValueError(
                "independent input variant audit differs from full source RGB or targets"
            )
        if len(observed["targets"]) != len(variant["targets"]):
            raise ValueError("independent input variant audit omits complete target rows")
        for witness, target in zip(observed["targets"], variant["targets"], strict=True):
            extra = {
                "canonical_bbox_rational",
                "normalized_xywh_rational",
                "max_abs_error_model_px",
                "max_abs_error_normalized",
            }
            if set(witness) != set(target) | extra or any(
                not _equal(witness.get(key), value) for key, value in target.items()
            ):
                raise ValueError("independent input target provenance or rational witness differs")
            for coordinates, rational, error, maximum in (
                ("canonical_bbox", "canonical_bbox_rational", "max_abs_error_model_px", 1e-12),
                ("normalized_xywh", "normalized_xywh_rational", "max_abs_error_normalized", 2e-15),
            ):
                values = witness[rational]
                if (
                    not isinstance(values, list)
                    or len(values) != 4
                    or any(not isinstance(value, str) for value in values)
                    or type(witness[error]) not in (int, float)
                    or not math.isfinite(witness[error])
                    or not 0 <= witness[error] <= maximum
                ):
                    raise ValueError("independent rational target error exceeds its absolute bound")
                try:
                    exact = [float(Fraction(value)) for value in values]
                except (ValueError, ZeroDivisionError, OverflowError) as exc:
                    raise ValueError("invalid independent rational target witness") from exc
                if (
                    max(abs(a - b) for a, b in zip(exact, target[coordinates], strict=True))
                    > maximum
                ):
                    raise ValueError("independent rational target differs from stored target")
                if coordinates == "normalized_xywh" and struct.pack("<4f", *exact) != struct.pack(
                    "<4f", *target[coordinates]
                ):
                    raise ValueError(
                        "independent rational oracle changes actual loss float32 targets"
                    )


def _validate_architecture(
    protocol: dict[str, Any], actual: dict[str, Any], canonical: dict[str, Any]
) -> None:
    report = _read(local_file(protocol["architecture_audit"]))
    script = repo_file(protocol["architecture_script"])
    implementations = {
        Path(ARCHITECTURE_SCRIPT).name: _sha(script),
        "audit_recording_canvas_architecture.py": _sha(
            ROOT / "scripts/audit_recording_canvas_architecture.py"
        ),
        **{
            "maple_vision." + name: _sha(ROOT / "src/maple_vision" / (name + ".py"))
            for name in (
                "recording_collection",
                "recording_canvas_inputs",
                "recording_source_canvas",
                "recording_canvas_runtime",
                "onnx_detector",
                "training",
                "recording_canvas_model",
                "recording_canvas_position_model",
                "recording_dataset",
            )
        },
    }
    required = {
        "schema_version": 2,
        "kind": "recording_position_candidate_architecture_audit",
        "input_contract": CONTRACT,
        "input_spec": position_canvas_input_spec(),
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
        "base_frames": 32,
        "variant_frames": 120,
        "base_split_counts": {"train": 22, "val": 10},
        "variant_split_counts": {"train": 110, "val": 10},
        "base_loader_order_sha256": canonical["base_loader_order_sha256"],
        "references": canonical["references"],
        "source_groups": actual["source_groups"],
        "native_float32_and_independent_oracle_agree": True,
    }
    arch = {
        "reg_max": 16,
        "nc": 2,
        "output_shape": [1, 6, 20480],
        "anchor_count": 20480,
        "strides": [4.0, 8.0],
        "native_target_formatting_calls": 0,
        "native_variant_target_construction_calls": 120,
        "native_loss_preprocess_calls": 120,
        "native_candidate_geometry_calls": 302,
        "native_bbox2dist_calls": 604,
        "observed_model_constructors": 1,
        "observed_zero_model_forwards": [
            {
                "phase": "constructor",
                "shape": [1, 3, 256, 256],
                "dtype": "torch.float32",
                "all_zero": True,
            },
            {
                "phase": "explicit_structure_probe",
                "shape": [1, 3, 512, 512],
                "dtype": "torch.float32",
                "all_zero": True,
            },
        ],
    }
    objects = 5 * sum(actual["class_counts"]["train"].values()) + sum(
        actual["class_counts"]["val"].values()
    )
    if (
        any(not _equal(report.get(k), v) for k, v in required.items())
        or any(not _equal(report.get("architecture", {}).get(k), v) for k, v in arch.items())
        or objects != 302
        or not _equal(report["overall"]["objects"], objects)
        or not _equal(report["overall"]["with_training_unclipped_anchor"], objects)
        or any(
            not _equal(report["evidence_boundaries"].get(key), expected)
            for key, expected in {
                "real_image_model_forwards": 0,
                "training_attempts": 0,
                "optimizer_steps": 0,
                "model_candidates_constructed": 1,
            }.items()
        )
    ):
        raise ValueError(
            "position architecture audit does not bind all 120 variants and 302 targets"
        )
    validate_native_inventory(
        canonical, report["variants"], report["records"], report["native_callbacks"]
    )
    for observed, variant in zip(report["variants"], canonical["variants"], strict=True):
        for key in (
            "reference_id",
            "source_sha256",
            "source_sequence",
            "region",
            "image_sha256",
            "label_sha256",
            "float32_tensor_sha256",
        ):
            if not _equal(observed[key], variant[key]):
                raise ValueError("position architecture variant provenance differs")


def _fixed_protocol(protocol: dict[str, Any], baseline: dict[str, Any]) -> None:
    fixed = {
        "schema_version": 1,
        "kind": "recording_position_candidate_protocol",
        "candidate_count": 1,
        "parameter_search_planned": False,
        "post_result_reference_changes_allowed": False,
        "independent_session_evaluation": False,
        "automatic_retry_permitted": False,
        "test_set_scoring_planned": False,
        "model_promotion_planned": False,
        "registered_output": OUTPUT,
        "comparison_baseline": BASELINE,
        "actor_comparison_baseline": ANCHOR_BASELINE,
        "input_spec": position_canvas_input_spec(),
        "inference": baseline["inference"],
        "legacy": _legacy(baseline),
        "runtime_versions": {name: version(name) for name in sorted(PACKAGES)},
        "implementation": implementation(),
        "primary_native_source_sha256": native_source_hashes(),
        "native_execution_source_sha256": execution_sources(),
        "limitations": LIMITATIONS,
        "training": {
            **SETTINGS,
            "config": baseline["training"]["config"],
            "expected_optimizer_steps": 1200,
        },
        "architecture_script": {
            "path": ARCHITECTURE_SCRIPT,
            "sha256": _sha(ROOT / ARCHITECTURE_SCRIPT),
        },
        "input_audit_script": {
            "path": INPUT_AUDIT_SCRIPT,
            "sha256": _sha(ROOT / INPUT_AUDIT_SCRIPT),
        },
        "evaluation": baseline["evaluation"],
    }
    rest = {
        "frozen_before_real_training_utc",
        "architecture_audit",
        "input_audit",
        "engineering_acceptance",
        "bindings_sha256",
        "references",
        "collection",
        "derived_contract",
    }
    if set(protocol) != set(fixed) | rest or any(
        not _equal(protocol.get(k), v) for k, v in fixed.items()
    ):
        raise ValueError(
            "fixed position candidate implementation, budget, history or thresholds differ"
        )
    try:
        frozen = datetime.fromisoformat(protocol["frozen_before_real_training_utc"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("an actual UTC registration timestamp is required") from exc
    if (
        frozen.tzinfo is None
        or frozen.utcoffset().total_seconds() != 0
        or frozen > datetime.now(UTC)
    ):
        raise ValueError("registration requires an actual nonfuture UTC timestamp")
    repo_file(protocol["training"]["config"])
    repo_file(protocol["architecture_script"])
    repo_file(protocol["input_audit_script"])
    _validate_engineering(protocol["engineering_acceptance"])


def build_registration(
    collection: Path,
    project_inputs: Path,
    bindings: Path,
    input_audit: Path,
    architecture: Path,
    engineering: Path,
) -> dict[str, Any]:
    baseline, actual, canonical, registered, _, derived = inspect_inputs(
        collection, project_inputs, bindings
    )
    document = {
        "schema_version": 1,
        "kind": "recording_position_candidate_protocol",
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
        "actor_comparison_baseline": copy.deepcopy(ANCHOR_BASELINE),
        "input_spec": position_canvas_input_spec(),
        "training": {
            **SETTINGS,
            "config": baseline["training"]["config"],
            "expected_optimizer_steps": 1200,
        },
        "runtime_versions": {name: version(name) for name in sorted(PACKAGES)},
        "implementation": implementation(),
        "primary_native_source_sha256": native_source_hashes(),
        "native_execution_source_sha256": execution_sources(),
        "architecture_audit": entry(architecture),
        "input_audit": entry(input_audit),
        "architecture_script": {
            "path": ARCHITECTURE_SCRIPT,
            "sha256": _sha(ROOT / ARCHITECTURE_SCRIPT),
        },
        "input_audit_script": {
            "path": INPUT_AUDIT_SCRIPT,
            "sha256": _sha(ROOT / INPUT_AUDIT_SCRIPT),
        },
        "engineering_acceptance": entry(engineering),
        "bindings_sha256": _sha(bindings),
        "references": registered,
        "collection": {
            **{key: actual[key] for key in COLLECTION_KEYS},
            "canonical_input_manifest_sha256": canonical["manifest_sha256"],
        },
        "derived_contract": derived,
        "inference": baseline["inference"],
        "evaluation": baseline["evaluation"],
        "legacy": _legacy(baseline),
        "limitations": list(LIMITATIONS),
    }
    _fixed_protocol(document, baseline)
    _validate_input_audit(document, actual, canonical)
    _validate_architecture(document, actual, canonical)
    return document


def preflight(
    collection: Path, project_inputs: Path, bindings: Path, protocol_path: Path = PROTOCOL
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    document = _read(protocol_path)
    baseline = closed_baselines()
    _fixed_protocol(document, baseline)
    _, actual, canonical, registered, resolved, derived = inspect_inputs(
        collection, project_inputs, bindings
    )
    expected_collection = {
        **{key: actual[key] for key in COLLECTION_KEYS},
        "canonical_input_manifest_sha256": canonical["manifest_sha256"],
    }
    if (
        not _equal(document["collection"], expected_collection)
        or not _equal(document["references"], registered)
        or not _equal(document["derived_contract"], derived)
        or document["bindings_sha256"] != _sha(bindings)
    ):
        raise ValueError(
            "frozen position protocol differs from re-derived data, budget or bindings"
        )
    _validate_input_audit(document, actual, canonical)
    _validate_architecture(document, actual, canonical)
    proof = {
        "protocol_sha256": _sha(protocol_path),
        "bindings_sha256": _sha(bindings),
        "implementation": document["implementation"],
        "collection_manifest_sha256": actual["manifest_sha256"],
        "assignment_sha256": actual["assignment_sha256"],
        "canonical_input_manifest_sha256": canonical["manifest_sha256"],
        "runtime_versions": document["runtime_versions"],
        "input_spec": position_canvas_input_spec(),
        "comparison_baseline": copy.deepcopy(BASELINE),
        "actor_comparison_baseline": copy.deepcopy(ANCHOR_BASELINE),
        "references": registered,
        "legacy": document["legacy"],
        "derived_contract": derived,
        "architecture_audit": document["architecture_audit"],
        "input_audit": document["input_audit"],
        "engineering_acceptance": document["engineering_acceptance"],
    }
    return document, resolved, proof


def verify_training(trained: dict[str, Any], protocol: dict[str, Any]) -> None:
    """Validate actual strict schema2 reports and the fixed native exposure budget."""
    _training_report(trained)
    settings = {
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
        "cpu_threads": 2,
        "device": "cpu",
        "learning_rate": 0.001,
        "checkpoint_selection": SETTINGS["checkpoint"],
    }
    progress = trained["training_progress"]
    expected = {
        "complete": True,
        "epochs_completed": 200,
        "train_images": 22,
        "loader_batch_size": 4,
        "accumulate": 1,
        "batches_per_epoch": 6,
    }
    expected.update(
        {
            key: 1200
            for key in (
                "optimizer_steps",
                "microbatches_started",
                "microbatches_completed",
                "ema_updates",
                "adamw_step_min",
                "adamw_step_max",
            )
        }
    )
    pipeline = trained["input_pipeline"]
    derived = trained["derived_inputs"]
    if (
        not _equal(trained["settings"], settings)
        or any(not _equal(progress.get(key), value) for key, value in expected.items())
        or trained["dataset_manifest_sha256"] != protocol["collection"]["manifest_sha256"]
        or trained["assignment_sha256"] != protocol["collection"]["assignment_sha256"]
        or derived["manifest_sha256"] != protocol["collection"]["canonical_input_manifest_sha256"]
        or derived["contract"] != CONTRACT
        or pipeline["contract"] != CONTRACT
        or pipeline["base_loader_order_sha256"]
        != protocol["derived_contract"]["base_loader_order_sha256"]
        or any(
            pipeline["stages"][name]["images"] != count
            for name, count in {
                "train": 4400,
                "epoch_validation": 2000,
                "final_validation": 10,
            }.items()
        )
        or any(row["observations"] != 40 for row in pipeline["stages"]["train"]["samples"].values())
        or len(pipeline["stages"]["train"]["samples"]) != 110
    ):
        raise ValueError("actual position training does not match the exact registered budget")
    schedule = [
        {
            "epoch_index": epoch,
            "selections": [
                {
                    "base_sample_id": b,
                    "slot_id": position_slot(b, epoch),
                    "variant_id": next(
                        v["variant_id"]
                        for v in derived["variants"]
                        if v["base_sample_id"] == b and v["slot_id"] == position_slot(b, epoch)
                    ),
                }
                for b in derived["base_loader_order"]["train"]
            ],
        }
        for epoch in range(200)
    ]
    if (
        hashlib.sha256(canonical_json(schedule).encode()).hexdigest()
        != protocol["derived_contract"]["epoch_slot_schedule_sha256"]
    ):
        raise ValueError("actual position variant schedule differs from preregistration")


class PositionDetectCounter(DetectCounter):
    def receipt(self) -> dict[str, Any]:
        return {
            **super().receipt(),
            "measurement": "RecordingPositionCanvasDetector.detect completed calls",
        }


def _stage(
    name: str,
    reference: dict[str, Any],
    output: Path,
    protocol: dict[str, Any],
    state: dict[str, Any],
    operation: Any,
) -> Any:
    if name in state["detector_calls"] or name not in protocol["evaluation"]["stage_detect_calls"]:
        raise ValueError("position inference stage is repeated or not registered")
    state["phase"] = name
    manifest = _validated_manifest(reference["recording"])
    count = protocol["evaluation"]["stage_detect_calls"][name]
    if manifest["frame_count"] != count or reference["frame_count"] != count:
        raise ValueError("position detector stage frame budget differs")
    detector = RecordingPositionCanvasDetector(
        reference["recording"],
        output / "model/model.onnx",
        output / "model/recording-model.json",
        region=tuple(reference["region"]),
        confidence_threshold=0.25,
        iou_threshold=0.45,
    )
    counter = PositionDetectCounter(detector, manifest, count)
    try:
        with counter:
            result = operation(detector)
    finally:
        state["detector_calls"][name] = counter.receipt()
    if not state["detector_calls"][name]["complete"]:
        raise ValueError("position inference did not consume its entire bound source window")
    state["completed_stages"].append(name)
    return result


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
            "kind": "position_candidate_preflight",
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
        "kind": "position_candidate_attempt",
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
            envelope["contract"] != CONTRACT
            or envelope["generic_export_calls"] != 1
            or envelope["training_performed"] is not False
            or envelope["model_sha256"] != exported["model_sha256"]
            or canonical_json(envelope["input_spec"])
            != canonical_json(position_canvas_input_spec())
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
                "kind": "position_candidate_training_receipt",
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
        _write(legacy_target / "actor-selection.json", _read(repo_file(legacy["actor_selection"])))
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
            "kind": "position_candidate_result",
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
                "scope": (
                    "fresh-current-observation provisional visible-extent development reference"
                ),
                "initialization": copy.deepcopy(legacy["initialization"]),
                "saved_baseline_correct_reference_matches": 1,
                "saved_baseline_visible_reference_frames": 48,
                "full_window": {
                    "visible_reference_frames": sum(
                        r["reference_visibility"] == "visible" for r in legacy_actor["diagnostics"]
                    ),
                    "correct_reference_matches": sum(
                        r["outcome"] == "correct_target" for r in legacy_actor["diagnostics"]
                    ),
                    "uncertain_reference_frames": sum(
                        r["reference_visibility"] == "uncertain"
                        for r in legacy_actor["diagnostics"]
                    ),
                },
                "report": "evaluation/legacy-85/actor.json",
            },
            "post_export_real_frame_detect_calls": measured,
            "measurement": (
                "completed RecordingPositionCanvasDetector.detect calls, not global model forwards"
            ),
            "model_sha256": exported["model_sha256"],
            "recording_model_contract_sha256": _sha(destination / "model/recording-model.json"),
            "input_contract": CONTRACT,
            "comparison_baseline": copy.deepcopy(BASELINE),
            "actor_comparison_baseline": copy.deepcopy(ANCHOR_BASELINE),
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
    check = commands.add_parser("check", help="recheck a frozen registration; no writes or models")
    execute = commands.add_parser("run", help="execute the one frozen attempt; never resume/retry")
    for command in (register, check, execute):
        command.add_argument("collection", type=Path)
        command.add_argument("project_inputs", type=Path)
        command.add_argument("bindings", type=Path)
        command.add_argument("--protocol", type=Path, default=PROTOCOL)
    register.add_argument("input_audit", type=Path)
    register.add_argument("architecture_audit", type=Path)
    register.add_argument("engineering_acceptance", type=Path)
    for command in (check, execute):
        command.add_argument("output", type=Path)
    execute.add_argument("--protocol-sha256", required=True)
    args = parser.parse_args()
    if args.command == "register":
        if args.protocol.absolute() != PROTOCOL or (ROOT.parent / OUTPUT).exists():
            raise ValueError("register only the unused fixed protocol and candidate destination")
        path = _new_destination(
            args.protocol,
            args.collection,
            args.project_inputs,
            args.bindings,
            args.input_audit,
            args.architecture_audit,
            args.engineering_acceptance,
        )
        document = build_registration(
            args.collection,
            args.project_inputs,
            args.bindings,
            args.input_audit,
            args.architecture_audit,
            args.engineering_acceptance,
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, document)
        _, _, proof = preflight(args.collection, args.project_inputs, args.bindings, path)
        result = {
            "kind": "position_candidate_registration_created",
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
