"""Register, check and run one bounded semantic-counterexample candidate.

The completed v5 experiment is immutable. This candidate adds ten independently
reviewed source-I training views while retaining the original ten development
validation views and all 53 evaluation stages. Its larger 1,600-update budget is
explicit: neither a matched-compute comparison nor a causal effect is claimed.
Registration/checking load no model. A used destination is never resumed.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import math
import subprocess
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import verify_recording_position_case as v5
from verify_recording_canvas_case import (
    PACKAGES,
    SOURCE_SPLITS,
    _copy_recording,
    aggregate,
    artifacts,
    native_source_hashes,
)
from verify_recording_collection_case import _read, _screening, _sha, _write
from verify_recording_coverage_case import reference_counts, verify_report_denominators

from maple_vision.catalog import canonical_json
from maple_vision.recording_actor_evaluation import benchmark_actor_recording
from maple_vision.recording_candidate_evaluation import benchmark_recording_candidates
from maple_vision.recording_candidates import CandidatePairingConfig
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
from maple_vision.recording_tracking import MAX_PREVIEW_FRAMES, track_recording
from maple_vision.recording_training import train_recording_collection_yolo
from maple_vision.recordings import _validated_manifest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/verify_recording_semantic_case.py"
AUDIT_SCRIPT = "scripts/audit_recording_semantic_inputs.py"
OUTPUT = "collection-work/semantic-candidate-v6-run"
PROTOCOL = ROOT.parent / "collection-work/semantic-candidate-v6/registered-protocol.json"
CONTRACT = PROJECT_CANVAS_POSITION_CONTRACT
SETTINGS = copy.deepcopy(v5.SETTINGS)
CLASSES = ("player", "actor_caption")
SUMMARY_KEYS = ("manifest_sha256", "assignment_sha256", "frames", "split_frames", "class_counts")
BASELINE = {
    "protocol": {
        "path": (
            "reports/recording-collections/2026-11-29-position-canvas-v5/candidate-protocol.json"
        ),
        "sha256": "f427f1c7f982e7200e582f07d055c9b8a9bbcee874522b1fe97d1d5b08f26dc5",
    },
    "canonical_inputs": {
        "path": (
            "reports/recording-collections/2026-11-29-position-canvas-v5/"
            "canonical-input-manifest.json"
        ),
        "sha256": "648e7b3dc3b79dd093ad040ba3ccef8b16e6a82d8961759d978870c9c830c0e0",
    },
    "summary": {
        "path": "reports/recording-reviews/2026-11-29-position-candidate/summary.json",
        "sha256": "e55d45a813c0af7d911acbe7c2cb78e57c630ef0630ae7bdc013a6d35f63db2b",
    },
    "saved_only": True,
    "old_model_rerun_planned": False,
    "strictly_after_anchor": {"visible": 48, "correct_target_frames": 14, "uncertain": 25},
    "full_window": {"visible": 60, "correct_target_frames": 15, "uncertain": 25},
}
LIMITATIONS = [
    "Both videos and validation frames are previously exposed development material, not a holdout.",
    "Ten added source-I training views increase exposure from 4400 to 6400 and updates from "
    "1200 to 1600. Compute is not matched and no single-factor causal effect is identified.",
    "The saved v5 model is not rerun. All original validation and legacy actor denominators stay.",
    "Added training views are not added to primary evaluation. No threshold search, retry, "
    "resume, extra seed, new test score or model promotion is permitted in this attempt.",
    "Two-class complete annotations treat damage/interface glyphs as background. They do not "
    "provide a third-class detector, player ownership or automatic identity recovery.",
    "Engineering and development screening do not establish production or real-client acceptance.",
]


def _same(actual: Any, expected: Any, label: str) -> None:
    if isinstance(actual, set) or isinstance(expected, set):
        equal = type(actual) is type(expected) and actual == expected
    else:
        equal = canonical_json(actual) == canonical_json(expected)
    if not equal:
        raise ValueError(f"semantic candidate {label} differs")


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _index(rows: list[dict[str, Any]], key: str, label: str) -> dict[str, dict[str, Any]]:
    result = {row[key]: row for row in rows}
    if len(result) != len(rows):
        raise ValueError(f"semantic candidate repeats {label}")
    return result


def _path(value: Any) -> Path:
    if not isinstance(value, str):
        raise ValueError("semantic input path must be text")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or path.resolve() != path:
        raise ValueError("semantic input path must be absolute and unambiguous")
    return path


def implementation() -> dict[str, Any]:
    """Freeze all production and helper sources from a clean committed checkout."""

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()

    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("semantic registration/run requires a clean committed implementation")
    import maple_vision

    if (
        Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT
        or Path(maple_vision.__file__).resolve().parent != ROOT / "src/maple_vision"
    ):
        raise ValueError("semantic imported implementation is outside the frozen checkout")
    files = set(git("ls-files", "src/maple_vision", "scripts", "pyproject.toml").splitlines())
    required = {SCRIPT, AUDIT_SCRIPT, "scripts/verify_recording_position_case.py", "pyproject.toml"}
    if not required <= files:
        raise ValueError("semantic runner or independent audit is not committed")
    paths = {p for p in files if p.endswith(".py")} | {"pyproject.toml"}
    return {
        "clean": True,
        "commit": git("rev-parse", "HEAD"),
        "tree": git("rev-parse", "HEAD^{tree}"),
        "files_sha256": {p: _sha(ROOT / p) for p in sorted(paths)},
    }


def closed_baseline() -> tuple[dict[str, Any], dict[str, Any]]:
    baseline = _read(v5.repo_file(BASELINE["protocol"]))
    canonical = _read(v5.repo_file(BASELINE["canonical_inputs"]))
    summary = _read(v5.repo_file(BASELINE["summary"]))
    _same(summary["status"], "completed", "closed v5 status")
    _same(summary["deployment_promoted"], False, "closed v5 promotion")
    _same(summary["legacy_actor"]["correct_reference_matches"], 14, "saved post-anchor matches")
    _same(summary["legacy_actor"]["visible_reference_frames"], 48, "saved post-anchor denominator")
    _same(summary["legacy_actor"]["uncertain_reference_frames"], 25, "saved uncertain denominator")
    for item in (
        baseline["training"]["config"],
        *[ref[key] for ref in baseline["references"] for key in ("annotations", "source_manifest")],
    ):
        v5.repo_file(item)
    return baseline, canonical


def validate_superset(
    baseline_summary: dict[str, Any],
    actual: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
    canonical: dict[str, Any],
    saved: dict[str, Any],
    review: dict[str, Any],
) -> list[dict[str, Any]]:
    """Prove unchanged original samples/reviews and exactly ten new train views."""
    _same(baseline_summary["split_frames"], {"train": 22, "val": 10}, "baseline splits")
    _same(actual["split_frames"], {"train": 32, "val": 10}, "new splits")
    _same(actual["frames"], 42, "new base count")
    _same(after["source_groups"], before["source_groups"], "source groups")
    original = _index(before["samples"], "sample_id", "baseline sample")
    current = _index(after["samples"], "sample_id", "candidate sample")
    if len(original) != 32 or len(current) != 42 or not original.keys() <= current.keys():
        raise ValueError("semantic candidate must retain all 32 original samples")
    for key, sample in original.items():
        _same(current[key], sample, "original sample snapshot")
    refs = _index(after["references"], "reference_id", "reference")
    old_refs = _index(before["references"], "reference_id", "baseline reference")
    for key, value in old_refs.items():
        _same(refs.get(key), value, "original reference snapshot")
    old_omissions = {canonical_json(x) for x in before["omitted_frames"]}
    if not old_omissions <= {canonical_json(x) for x in after["omitted_frames"]}:
        raise ValueError("semantic candidate changed original omitted reviews")
    added = [row for row in after["samples"] if row["sample_id"] not in original]
    for row in added:
        if (
            row["split"] != "train"
            or SOURCE_SPLITS.get(row["source_sha256"]) != "train"
            or row["reference_id"] in old_refs
        ):
            raise ValueError("semantic added views must use new source-I training references")
    _same({x["reference_id"] for x in added}, set(refs) - set(old_refs), "new reference coverage")
    _same(canonical["schema_version"], 2, "input schema")
    _same(canonical["contract"], CONTRACT, "input contract")
    _same(canonical["input_spec"], position_canvas_input_spec(), "input specification")
    _same(canonical["split_frames"], actual["split_frames"], "canonical split counts")
    for key, field in (
        ("samples", "sample_id"),
        ("base_samples", "base_sample_id"),
        ("variants", "variant_id"),
    ):
        new_rows = _index(canonical[key], field, key)
        for old in saved[key]:
            _same(new_rows.get(old[field]), old, "preserved canonical " + key)
    _same(review.get("schema_version"), 1, "semantic review schema")
    _same(review.get("kind"), "recording_semantic_counterexample_review", "semantic review kind")
    _same(
        review.get("baseline_collection_manifest_sha256"),
        baseline_summary["manifest_sha256"],
        "review baseline binding",
    )
    _same(review.get("unchanged_validation"), True, "review validation preservation")
    _same(review.get("independent_session_evaluation"), False, "review scope")
    entries = review.get("entries")
    if not isinstance(entries, list) or len(entries) != 10:
        raise ValueError("semantic review requires exactly ten entries")
    reviewed = _index(entries, "sample_id", "semantic review")
    _same(set(reviewed), {x["sample_id"] for x in added}, "reviewed added sample inventory")
    for sample in added:
        item = reviewed[sample["sample_id"]]
        for key in ("reference_id", "source_sha256", "source_sequence", "region"):
            _same(item.get(key), sample[key], "review " + key)
        _same(
            item.get("annotations_sha256"),
            refs[sample["reference_id"]]["annotations_sha256"],
            "review annotation binding",
        )
        for key, limit in (("reviewer", 128), ("notes", 4096)):
            value = item.get(key)
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
                raise ValueError("semantic review needs bounded reviewer and notes")
        tags = item.get("semantic_tags")
        if (
            not isinstance(tags, list)
            or not 1 <= len(tags) <= 16
            or any(not isinstance(t, str) or not 1 <= len(t.strip()) <= 128 for t in tags)
            or len(set(tags)) != len(tags)
        ):
            raise ValueError("semantic review needs bounded distinct semantic tags")
    return added


def derive_budget(canonical: dict[str, Any]) -> dict[str, Any]:
    order = canonical["base_loader_order"]
    _same(set(order), {"train", "val"}, "loader splits")
    if (len(order["train"]), len(order["val"]), len(set(order["train"] + order["val"]))) != (
        32,
        10,
        42,
    ):
        raise ValueError("semantic candidate loader needs 32 train and ten validation bases")
    _same(canonical["base_loader_order_sha256"], _digest(order), "loader order digest")
    _same(
        canonical["variant_statistics"],
        {
            "base_frames": 42,
            "variant_frames": 170,
            "split_variant_frames": {"train": 160, "val": 10},
            "stored_image_frames": 212,
        },
        "finite variants",
    )
    variants = {(v["base_sample_id"], v["slot_id"]): v for v in canonical["variants"]}
    expected = {
        (b, s)
        for split, ids in order.items()
        for b in ids
        for s in (("center", "nw", "ne", "sw", "se") if split == "train" else ("center",))
    }
    if len(canonical["variants"]) != 170 or set(variants) != expected:
        raise ValueError("semantic candidate complete variant inventory differs")
    schedule = [
        {
            "epoch_index": epoch,
            "selections": [
                {
                    "base_sample_id": b,
                    "slot_id": position_slot(b, epoch),
                    "variant_id": variants[b, position_slot(b, epoch)]["variant_id"],
                }
                for b in order["train"]
            ],
        }
        for epoch in range(200)
    ]
    return {
        "base_frames": 42,
        "train_base_frames": 32,
        "validation_base_frames": 10,
        "added_training_views": 10,
        "expected_optimizer_steps": 1600,
        "expected_batches_per_epoch": 8,
        "epochs": 200,
        "expected_native_stage_images": {
            "train": 6400,
            "epoch_validation": 2000,
            "final_validation": 10,
        },
        "stored_train_variants": 160,
        "train_exposures_per_base_slot": 40,
        "base_loader_order_sha256": canonical["base_loader_order_sha256"],
        "epoch_slot_schedule_sha256": _digest(schedule),
        "baseline_optimizer_steps": 1200,
        "matched_compute": False,
        "single_factor_effect_identified": False,
    }


def inspect_inputs(
    baseline_collection: Path,
    collection: Path,
    project_inputs: Path,
    review_path: Path,
    bindings_path: Path,
) -> dict[str, Any]:
    baseline, saved = closed_baseline()
    previous = validate_recording_collection(baseline_collection)
    _same(
        {k: previous[k] for k in SUMMARY_KEYS},
        {k: baseline["collection"][k] for k in SUMMARY_KEYS},
        "immutable baseline collection",
    )
    actual = validate_recording_collection(collection)
    canonical = validate_collection_canvas_inputs(collection, project_inputs)
    before, after = (
        _read(baseline_collection / "manifest.json"),
        _read(collection / "manifest.json"),
    )
    added = validate_superset(previous, actual, before, after, canonical, saved, _read(review_path))
    retained = artifacts(baseline_collection)
    for relative, digest in retained.items():
        if relative not in {"manifest.json", "assignment.json"}:
            _same(_sha(collection / relative), digest, "retained file " + relative)
    for sample in added:
        annotation = _read(collection / "references" / sample["reference_id"] / "annotations.json")
        reference_counts(annotation, [sample])
    bindings = _read(bindings_path)
    if (
        set(bindings) != {"schema_version", "kind", "references", "legacy_recording"}
        or type(bindings["schema_version"]) is not int
        or bindings["schema_version"] != 1
        or bindings["kind"] != "recording_semantic_candidate_bindings"
        or not isinstance(bindings["references"], list)
        or any(
            not isinstance(x, dict) or set(x) != {"reference_id", "recording"}
            for x in bindings["references"]
        )
    ):
        raise ValueError("semantic candidate local binding schema differs")
    paths = _index(bindings["references"], "reference_id", "bound reference")
    _same(
        set(paths),
        {r["reference_id"] for r in baseline["references"]},
        "fixed evaluation references",
    )
    registered, resolved = [], []
    for frozen in baseline["references"]:
        rid = frozen["reference_id"]
        recording = _path(paths[rid]["recording"])
        source = _validated_manifest(recording)
        annotation = v5.repo_file(frozen["annotations"])
        validate_recording_annotations(recording, annotation)
        _same(
            _sha(recording / "manifest.json"),
            frozen["source_manifest"]["sha256"],
            "fixed evaluation recording",
        )
        _same(
            _sha(collection / "references" / rid / "annotations.json"),
            frozen["annotations"]["sha256"],
            "fixed evaluation annotations",
        )
        selected = sorted(
            [s for s in after["samples"] if s["reference_id"] == rid],
            key=lambda s: s["source_sequence"],
        )
        purpose = (
            "development_diagnostic" if frozen["split"] == "train" else "development_validation"
        )
        projection, _ = _expected_projection(collection, rid, purpose)
        _scoring_source(recording, annotation, projection)
        row = {
            **copy.deepcopy(frozen),
            "source_sha256": source["source_sha256"],
            "frame_count": source["frame_count"],
            "selected_sequences": [s["source_sequence"] for s in selected],
            "derived_counts": reference_counts(_read(annotation), selected),
            "projection_sha256": hashlib.sha256(
                (canonical_json(projection) + "\n").encode()
            ).hexdigest(),
        }
        _same(
            {k: x for k, x in row.items() if k != "projection_sha256"},
            {k: x for k, x in frozen.items() if k != "projection_sha256"},
            "preserved primary evaluation reference",
        )
        registered.append(row)
        resolved.append(
            {**row, "recording": recording, "annotation_path": annotation, "purpose": purpose}
        )
    legacy_recording = _path(bindings["legacy_recording"])
    v5._validate_legacy(legacy_recording, baseline["legacy"])
    calls = {
        r["reference_id"] + "/" + stage: r["frame_count"]
        for r in registered
        for stage in ("track", "benchmark")
    }
    calls.update({"legacy/" + stage: 85 for stage in ("track", "candidates", "actor")})
    _same(calls, baseline["evaluation"]["stage_detect_calls"], "fixed evaluation calls")
    if len(calls) != 53 or sum(calls.values()) != 911:
        raise ValueError("semantic primary evaluation requires exactly 53 stages and 911 calls")
    return {
        "baseline": baseline,
        "baseline_collection": previous,
        "collection": actual,
        "canonical": canonical,
        "references": registered,
        "resolved": resolved,
        "legacy_recording": legacy_recording,
        "derived_contract": derive_budget(canonical),
    }


def validate_audit(path: Path, inspected: dict[str, Any], review_path: Path) -> None:
    audit = _read(path)
    expected = {
        "schema_version": 1,
        "kind": "recording_semantic_input_audit",
        "passed": True,
        "input_contract": CONTRACT,
        "baseline_collection_manifest_sha256": inspected["baseline_collection"]["manifest_sha256"],
        "collection_manifest_sha256": inspected["collection"]["manifest_sha256"],
        "canonical_manifest_sha256": inspected["canonical"]["manifest_sha256"],
        "semantic_review_sha256": _sha(review_path),
        "failures": [],
        "samples": {"baseline": 32, "candidate": 42, "added_train": 10, "train": 32, "val": 10},
    }
    for key, value in expected.items():
        _same(audit.get(key), value, "input audit " + key)
    checks = audit.get("checks")
    if (
        not isinstance(checks, dict)
        or set(checks) != {"passed", "failed"}
        or type(checks["passed"]) is not int
        or checks["passed"] < 1
        or type(checks["failed"]) is not int
        or checks["failed"] != 0
    ):
        raise ValueError("semantic input audit has no successful independent checks")
    sources = audit.get("source_sha256")
    if not isinstance(sources, dict) or AUDIT_SCRIPT not in sources:
        raise ValueError("semantic input audit does not bind its current script")
    for name, digest in sources.items():
        v5.repo_file({"path": name, "sha256": digest})


def build_registration(
    baseline_collection: Path,
    collection: Path,
    project_inputs: Path,
    review_path: Path,
    bindings_path: Path,
    input_audit: Path,
) -> dict[str, Any]:
    inspected = inspect_inputs(
        baseline_collection, collection, project_inputs, review_path, bindings_path
    )
    validate_audit(input_audit, inspected, review_path)
    baseline = inspected["baseline"]
    return {
        "schema_version": 1,
        "kind": "recording_semantic_candidate_protocol",
        "frozen_before_real_training_utc": datetime.now(UTC).isoformat(),
        "candidate_count": 1,
        "parameter_search_planned": False,
        "automatic_retry_permitted": False,
        "post_result_reference_changes_allowed": False,
        "independent_session_evaluation": False,
        "test_set_scoring_planned": False,
        "model_promotion_planned": False,
        "registered_output": OUTPUT,
        "registered_output_absolute": str((ROOT.parent / OUTPUT).resolve()),
        "comparison_baseline": copy.deepcopy(BASELINE),
        "limitations": list(LIMITATIONS),
        "input_spec": position_canvas_input_spec(),
        "training": {
            **SETTINGS,
            "config": baseline["training"]["config"],
            "expected_optimizer_steps": 1600,
        },
        "runtime_versions": {name: version(name) for name in sorted(PACKAGES)},
        "implementation": implementation(),
        "primary_native_source_sha256": native_source_hashes(),
        "native_execution_source_sha256": v5.execution_sources(),
        "input_paths": {
            "baseline_collection": str(baseline_collection.resolve()),
            "collection": str(collection.resolve()),
            "project_inputs": str(project_inputs.resolve()),
        },
        "semantic_review": v5.entry(review_path),
        "bindings": v5.entry(bindings_path),
        "input_audit": v5.entry(input_audit),
        "baseline_collection": {k: inspected["baseline_collection"][k] for k in SUMMARY_KEYS},
        "collection": {
            **{k: inspected["collection"][k] for k in SUMMARY_KEYS},
            "canonical_input_manifest_sha256": inspected["canonical"]["manifest_sha256"],
        },
        "references": inspected["references"],
        "derived_contract": inspected["derived_contract"],
        "inference": copy.deepcopy(baseline["inference"]),
        "evaluation": copy.deepcopy(baseline["evaluation"]),
        "legacy": copy.deepcopy(baseline["legacy"]),
    }


def preflight(protocol_path: Path = PROTOCOL) -> tuple[dict[str, Any], dict[str, Any]]:
    """Re-derive every frozen gate; registering a pass flag alone is insufficient."""
    protocol = _read(protocol_path)
    paths = protocol["input_paths"]
    _same(
        set(paths), {"baseline_collection", "collection", "project_inputs"}, "input path inventory"
    )
    arguments = [_path(paths[k]) for k in ("baseline_collection", "collection", "project_inputs")]
    arguments.extend(
        v5.local_file(protocol[k]) for k in ("semantic_review", "bindings", "input_audit")
    )
    rebuilt = build_registration(*arguments)
    frozen_time = protocol.get("frozen_before_real_training_utc")
    if not isinstance(frozen_time, str):
        raise ValueError("semantic protocol must retain its registration time")
    try:
        timestamp = datetime.fromisoformat(frozen_time)
    except ValueError as exc:
        raise ValueError("invalid semantic registration timestamp") from exc
    if timestamp.tzinfo is None or timestamp > datetime.now(UTC):
        raise ValueError("semantic registration timestamp must be an elapsed UTC instant")
    rebuilt["frozen_before_real_training_utc"] = frozen_time
    _same(protocol, rebuilt, "frozen protocol, sources, audit, versions or budget")
    inspected = inspect_inputs(*arguments[:5])
    return protocol, inspected


def verify_training(trained: dict[str, Any], protocol: dict[str, Any]) -> None:
    """Validate real native observations and strict input/model-entry witnesses."""
    _training_report(trained)
    settings = {
        **{
            k: SETTINGS[k]
            for k in (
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
    _same(trained["settings"], settings, "actual training settings")
    progress = trained["training_progress"]
    expected = {
        "complete": True,
        "epochs_completed": 200,
        "train_images": 32,
        "loader_batch_size": 4,
        "accumulate": 1,
        "batches_per_epoch": 8,
    }
    expected.update(
        {
            k: 1600
            for k in (
                "optimizer_steps",
                "microbatches_started",
                "microbatches_completed",
                "ema_updates",
                "adamw_step_min",
                "adamw_step_max",
            )
        }
    )
    for key, value in expected.items():
        _same(progress.get(key), value, "actual training progress " + key)
    collection, derived, pipeline = (
        protocol["collection"],
        trained["derived_inputs"],
        trained["input_pipeline"],
    )
    _same(trained["dataset_manifest_sha256"], collection["manifest_sha256"], "trained collection")
    _same(trained["assignment_sha256"], collection["assignment_sha256"], "trained assignment")
    _same(
        derived["manifest_sha256"], collection["canonical_input_manifest_sha256"], "trained canvas"
    )
    _same(derive_budget(derived), protocol["derived_contract"], "actual input budget")
    for stage, count in protocol["derived_contract"]["expected_native_stage_images"].items():
        _same(pipeline["stages"][stage]["images"], count, "actual exposures " + stage)
    samples = pipeline["stages"]["train"]["samples"]
    if len(samples) != 160 or any(row["observations"] != 40 for row in samples.values()):
        raise ValueError(
            "semantic actual slot coverage differs from 160 variants observed 40 times"
        )
    _same(
        pipeline["base_loader_order_sha256"],
        derived["base_loader_order_sha256"],
        "actual base order",
    )


def run(
    protocol_path: Path,
    output: Path,
    *,
    check_only: bool = False,
    expected_protocol_sha256: str | None = None,
) -> dict[str, Any]:
    destination = _new_destination(output, protocol_path)
    if destination.resolve() != (ROOT.parent / OUTPUT).resolve():
        raise ValueError("semantic output differs from its sole registered attempt")
    if not check_only and expected_protocol_sha256 != _sha(protocol_path):
        raise ValueError("semantic run requires the exact frozen protocol SHA-256")
    protocol, inspected = preflight(protocol_path)
    proof = {
        "protocol_sha256": _sha(protocol_path),
        "implementation": protocol["implementation"],
        "collection": protocol["collection"],
        "input_audit": protocol["input_audit"],
        "semantic_review": protocol["semantic_review"],
    }
    if check_only:
        return {
            "schema_version": 1,
            "kind": "semantic_candidate_preflight",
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
        "kind": "semantic_candidate_attempt",
        "status": "started",
        "started_at": datetime.now(UTC).isoformat(),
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
    collection = _path(protocol["input_paths"]["collection"])
    references = inspected["resolved"]

    def recheck() -> None:
        current, _ = preflight(protocol_path)
        _same(current, protocol, "inputs changed during the single attempt")

    try:
        for reference in references:
            rid = reference["reference_id"]
            copied = destination / "recordings" / rid
            _copy_recording(reference["recording"], copied)
            validate_recording_annotations(copied, reference["annotation_path"])
            reference["recording"] = copied
            projection = destination / "projections" / rid
            result = create_recording_reference_projection(
                collection, rid, projection, purpose=reference["purpose"]
            )
            _same(result["manifest_sha256"], reference["projection_sha256"], "created projection")
            reference["projection"] = projection
        legacy = protocol["legacy"]
        legacy_recording = destination / "recordings/legacy-85"
        _copy_recording(inspected["legacy_recording"], legacy_recording)
        legacy_reference = {**legacy, "recording": legacy_recording}
        state["completed_stages"].append("prepare")
        recheck()
        state.update(phase="training", real_candidate_training_attempts=1)
        train_recording_collection_yolo(
            collection,
            destination / "training",
            v5.repo_file(protocol["training"]["config"]),
            **{
                k: SETTINGS[k]
                for k in (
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
        trained = _read(destination / "training/training.json")
        verify_training(trained, protocol)
        state["completed_stages"].append("training")
        recheck()
        state.update(phase="export", export_attempts=1)
        envelope = export_canvas_yolo(destination / "training", destination / "model")
        exported = _read(destination / "model/export.json")
        _same(
            load_canvas_model(
                destination / "model/model.onnx", destination / "model/recording-model.json"
            ),
            _read(destination / "model/recording-model.json"),
            "exported model envelope",
        )
        for key, value in {
            "scope": "authorized_recordings",
            "input_shape": [1, 3, 512, 512],
            "output_shape": [1, 6, 20480],
            "class_names": list(CLASSES),
            "weights_sha256": trained["weights_sha256"],
        }.items():
            _same(exported[key], value, "export " + key)
        _same(envelope["contract"], CONTRACT, "model contract")
        _same(envelope["input_spec"], position_canvas_input_spec(), "model input specification")
        _same(envelope["generic_export_calls"], 1, "single export")
        _same(envelope["training_performed"], False, "export without fit")
        _same(envelope["model_sha256"], exported["model_sha256"], "export model binding")
        state["completed_stages"].append("export")
        recheck()
        training_files = artifacts(destination)
        reports: dict[str, list[dict[str, Any]]] = {"train": [], "val": []}
        individual: dict[str, Any] = {}
        for reference in references:
            rid, count = reference["reference_id"], reference["frame_count"]
            target = destination / "evaluation" / rid
            target.mkdir(parents=True)
            replay = target / "tracking"
            v5._stage(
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
            report = v5._stage(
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
        legacy_target = destination / "evaluation/legacy-85"
        legacy_target.mkdir(parents=True)
        legacy_replay = legacy_target / "tracking"
        _write(
            legacy_target / "actor-selection.json", _read(v5.repo_file(legacy["actor_selection"]))
        )
        v5._stage(
            "legacy/track",
            legacy_reference,
            destination,
            protocol,
            state,
            lambda detector: track_recording(
                legacy_recording,
                legacy_replay,
                detector,
                actor_selection=_read(v5.repo_file(legacy["actor_selection"])),
                preview_stride=1,
                preview_max_frames=85,
            ),
        )
        legacy_candidates = v5._stage(
            "legacy/candidates",
            legacy_reference,
            destination,
            protocol,
            state,
            lambda detector: benchmark_recording_candidates(
                legacy_recording,
                legacy_replay,
                v5.repo_file(legacy["candidate_labels"]),
                legacy_target / "candidates.json",
                detector,
                iou_threshold=0.5,
                pairing_config=CandidatePairingConfig(),
            ),
        )
        actor = v5._stage(
            "legacy/actor",
            legacy_reference,
            destination,
            protocol,
            state,
            lambda detector: benchmark_actor_recording(
                legacy_recording,
                legacy_replay,
                v5.repo_file(legacy["actor_labels"]),
                legacy_target / "actor.json",
                detector,
                actor_iou_threshold=0.5,
            ),
        )
        diagnostics = actor["diagnostics"]
        after = [r for r in diagnostics if r["source_sequence"] > 2231]
        visible = [r for r in after if r["reference_visibility"] == "visible"]
        uncertain = sum(r["reference_visibility"] == "uncertain" for r in after)
        full_visible = sum(r["reference_visibility"] == "visible" for r in diagnostics)
        full_uncertain = sum(r["reference_visibility"] == "uncertain" for r in diagnostics)
        _same(
            (len(visible), uncertain, full_visible, full_uncertain),
            (48, 25, 60, 25),
            "actor denominators",
        )
        measured = {k: r["completed_calls"] for k, r in state["detector_calls"].items()}
        _same(measured, protocol["evaluation"]["stage_detect_calls"], "complete detect budget")
        state["phase"] = "final_verification"
        recheck()
        for relative, digest in training_files.items():
            _same(
                _sha(destination / relative),
                digest,
                "trained artifacts unchanged during evaluation",
            )
        aggregated = {split: aggregate(rows) for split, rows in reports.items()}
        screening = _screening(aggregated["val"], 0.9)
        screening["each_validation_reference_detection_checks_passed"] = all(
            all(
                r["screening"]["checks"][k]["passed"]
                for k in protocol["evaluation"]["per_reference_required_metrics"]
            )
            for r in individual.values()
            if r["split"] == "val"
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
            "kind": "semantic_candidate_result",
            "references": individual,
            "train_diagnostic": aggregated["train"],
            "train_diagnostic_scope": "original_22_views_only",
            "added_training_views_scored": False,
            "development_validation": aggregated["val"],
            "development_screening": screening,
            "legacy_partial_candidates": legacy_candidates,
            "legacy_actor": {
                "visible_reference_frames": len(visible),
                "correct_reference_matches": sum(r["outcome"] == "correct_target" for r in visible),
                "uncertain_reference_frames": uncertain,
                "initialization": legacy["initialization"],
                "full_window": {
                    "visible_reference_frames": full_visible,
                    "uncertain_reference_frames": full_uncertain,
                    "correct_reference_matches": sum(
                        r["outcome"] == "correct_target" for r in diagnostics
                    ),
                },
                "report": "evaluation/legacy-85/actor.json",
            },
            "post_export_real_frame_detect_calls": sum(measured.values()),
            "measurement": (
                "completed RecordingPositionCanvasDetector.detect calls, not global model forwards"
            ),
            "model_sha256": exported["model_sha256"],
            "input_contract": CONTRACT,
            "comparison_baseline": copy.deepcopy(BASELINE),
            "derived_contract": protocol["derived_contract"],
            "files_sha256": artifacts(destination),
            "identity_acceptance_established": False,
            "full_scene_accuracy_established": False,
            "limitations": list(LIMITATIONS),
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
    register = commands.add_parser("register", help="freeze one candidate; no model calls")
    for name in (
        "baseline_collection",
        "collection",
        "project_inputs",
        "semantic_review",
        "bindings",
    ):
        register.add_argument(name, type=Path)
    register.add_argument("--input-audit", required=True, type=Path)
    register.add_argument("--protocol", type=Path, default=PROTOCOL)
    for name in ("check", "run"):
        command = commands.add_parser(
            name, help="validate" if name == "check" else "execute the sole frozen attempt"
        )
        command.add_argument("output", type=Path)
        command.add_argument("--protocol", type=Path, default=PROTOCOL)
        if name == "run":
            command.add_argument("--protocol-sha256", required=True)
    args = parser.parse_args()
    if args.command == "register":
        if args.protocol.absolute() != PROTOCOL or (ROOT.parent / OUTPUT).exists():
            raise ValueError("register only the unused fixed semantic protocol and destination")
        path = _new_destination(
            args.protocol,
            args.baseline_collection,
            args.collection,
            args.project_inputs,
            args.semantic_review,
            args.bindings,
            args.input_audit,
        )
        document = build_registration(
            args.baseline_collection,
            args.collection,
            args.project_inputs,
            args.semantic_review,
            args.bindings,
            args.input_audit,
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, document)
        preflight(path)
        result = {
            "kind": "semantic_candidate_registration_created",
            "protocol_sha256": _sha(path),
            "training_attempts": 0,
            "model_constructors": 0,
            "real_frame_detect_calls": 0,
        }
    else:
        result = run(
            args.protocol,
            args.output,
            check_only=args.command == "check",
            expected_protocol_sha256=getattr(args, "protocol_sha256", None),
        )
    print(canonical_json(result))


if __name__ == "__main__":
    main()
