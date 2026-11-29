"""Pure v5 registration, refusal and execution-wiring probes; no native models.

Historical public metadata is read unchanged. New position inputs, architecture
callbacks and engineering receipts below are deliberately simulated JSON, and
integrity entry points are explicitly stubbed. These tests measure runner policy
and call accounting, never pixel correctness, learning or candidate quality.
"""

import copy
import hashlib
import importlib.util
import json
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from maple_vision.catalog import canonical_json
from maple_vision.recording_source_canvas import position_canvas_input_spec

SCRIPT = Path(__file__).parents[1] / "scripts/verify_recording_position_case.py"
SPEC = importlib.util.spec_from_file_location("registered_position_contract_probe", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
case = importlib.util.module_from_spec(SPEC)
sys.path.insert(0, str(SCRIPT.parent))
try:
    SPEC.loader.exec_module(case)
finally:
    sys.path.pop(0)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_bytes())


def mutate(document, path, value):
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value


def never(*args, **kwargs):
    pytest.fail("pure registration/check attempted a model or write operation")


@pytest.fixture(scope="module")
def history():
    baseline = case.closed_baselines()
    old = read(case.repo_file(case.BASELINE["canonical_inputs"]))
    return baseline, old


def simulated_inputs(history):
    """Use real base identities only as arithmetic input, with invented variants."""
    baseline, old = copy.deepcopy(history)
    actual = {key: baseline["collection"][key] for key in case.COLLECTION_KEYS}
    actual["source_groups"] = old["source_groups"]
    order = {
        split: [
            row["sample_id"]
            for row in sorted(old["samples"], key=lambda row: row["image"])
            if row["split"] == split
        ]
        for split in ("train", "val")
    }
    variants, bases = [], []
    for base in old["samples"]:
        slots = ("center", "nw", "ne", "sw", "se") if base["split"] == "train" else ("center",)
        metadata = {
            "base_sample_id": base["sample_id"],
            "source_review": {"simulated_complete_review": base["sample_id"]},
            "source_review_sha256": sha(("simulated-review-" + base["sample_id"]).encode()),
            "source_annotation_sha256": sha(("simulated-annotation-" + base["sample_id"]).encode()),
            "slot_ids": list(slots),
            "variant_ids": [],
            "distinct_transforms": len(slots),
            "distinct_rgb": len(slots),
        }
        bases.append(metadata)
        for slot in slots:
            variant_id = sha((base["sample_id"] + slot).encode())
            metadata["variant_ids"].append(variant_id)
            variants.append(
                {
                    **base,
                    "sample_id": variant_id,
                    "variant_id": variant_id,
                    "base_sample_id": base["sample_id"],
                    "slot_id": slot,
                    "float32_tensor_sha256": sha(b"simulated tensor, never model input"),
                    "source_review_sha256": metadata["source_review_sha256"],
                    "source_annotation_sha256": metadata["source_annotation_sha256"],
                }
            )
    canonical = {
        **old,
        "schema_version": 2,
        "contract": case.CONTRACT,
        "input_spec": position_canvas_input_spec(),
        "manifest_sha256": "3" * 64,
        "frames": 32,
        "split_frames": {"train": 22, "val": 10},
        "base_loader_order": order,
        "base_loader_order_sha256": sha(canonical_json(order).encode()),
        "variants": variants,
        "base_samples": bases,
        "variant_statistics": {
            "base_frames": 32,
            "variant_frames": 120,
            "split_variant_frames": {"train": 110, "val": 10},
            "stored_image_frames": 152,
        },
    }
    return baseline, actual, canonical


def simulated_callbacks(canonical):
    observations, records, callbacks = [], [], []
    for variant in canonical["variants"]:
        count = variant["objects"]
        observations.append(
            {
                **variant,
                "native_target_shape": [count, 6],
                "native_loss_shape": [count, 5],
                "independent_loss_targets_agree": True,
            }
        )
        callbacks.append(
            {"variant_id": variant["variant_id"], "object_id": None, "operation": "loss_preprocess"}
        )
        for target in variant["targets"]:
            identity = {"variant_id": variant["variant_id"], "object_id": target["object_id"]}
            records.append(identity)
            callbacks.append({**identity, "operation": "select_candidates_in_gts"})
            callbacks.extend([{**identity, "operation": "bbox2dist"} for _ in range(2)])
    return observations, records, callbacks


def simulated_input_audit(canonical, actual, old):
    """Explicit JSON contract fixture; no independent pixel audit is executed."""
    centers = {
        row["base_sample_id"]: row for row in canonical["variants"] if row["slot_id"] == "center"
    }
    base_rows = []
    for sample, metadata in zip(canonical["samples"], canonical["base_samples"], strict=True):
        base_rows.append(
            {
                **copy.deepcopy(metadata),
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
                "center_image_sha256": sample["image_sha256"],
                "center_label_sha256": sample["label_sha256"],
                "center_image_rgb_sha256": sample["image_rgb_sha256"],
                "center_float32_tensor_sha256": centers[sample["sample_id"]][
                    "float32_tensor_sha256"
                ],
                "full_review_preserved": True,
                "source_crop_matches_original": True,
            }
        )
    variants = []
    for variant in canonical["variants"]:
        variants.append(
            {
                **copy.deepcopy(variant),
                "rgb_matches": True,
                "png_matches": True,
                "tensor_matches": True,
                "full_targets_match": True,
                "targets": [
                    {
                        **target,
                        "canonical_bbox_rational": [
                            str(Fraction(value)) for value in target["canonical_bbox"]
                        ],
                        "normalized_xywh_rational": [
                            str(Fraction(value)) for value in target["normalized_xywh"]
                        ],
                        "max_abs_error_model_px": 0.0,
                        "max_abs_error_normalized": 0.0,
                    }
                    for target in variant["targets"]
                ],
            }
        )
    return {
        "schema_version": 1,
        "kind": "recording_position_inputs_independent_audit",
        "input_contract": case.CONTRACT,
        "input_spec": position_canvas_input_spec(),
        "input_spec_sha256": sha(canonical_json(position_canvas_input_spec()).encode()),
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
        "oracle_limits": {"max_abs_error_model_px": 1e-12, "max_abs_error_normalized": 2e-15},
        "implementation_sha256": {
            case.INPUT_AUDIT_SCRIPT: case._sha(case.ROOT / case.INPUT_AUDIT_SCRIPT),
            **{
                "maple_vision." + name: case._sha(case.ROOT / "src/maple_vision" / (name + ".py"))
                for name in case.INPUT_AUDIT_MODULES
            },
        },
        "dependencies": {
            "Python": case.platform.python_version(),
            "numpy": "contract-probe-version",
            "Pillow": "contract-probe-version",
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
            "manifest_sha256": case.BASELINE["canonical_inputs"]["sha256"],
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
            "bound_files_sha256": {
                "manifest.json": case.BASELINE["canonical_inputs"]["sha256"],
                "data.yaml": old["data_yaml_sha256"],
                **{
                    sample[key]: sample[key + "_sha256"]
                    for sample in old["samples"]
                    for key in ("image", "label")
                },
            },
            "historical_implementation_sha256": old["implementation_sha256"],
            "historical_dependencies": old["dependencies"],
            "manifest_comparison": (
                "source_samples_spec_equal_historical_implementation_and_dependencies_preserved"
            ),
        },
        "base_samples": base_rows,
        "variants": variants,
        "simulated_contract_probe_not_a_real_input_audit": True,
    }


@pytest.fixture
def registration_fixture(tmp_path, monkeypatch, history):
    original_root = case.ROOT
    baseline, actual, canonical = simulated_inputs(history)
    repository = tmp_path / "repository"
    repository.mkdir()
    monkeypatch.setattr(case, "ROOT", repository)
    protocol_path = tmp_path / "registration/protocol.json"
    monkeypatch.setattr(case, "PROTOCOL", protocol_path)
    fixed_implementation = {
        "clean": True,
        "commit": "1" * 40,
        "tree": "2" * 40,
        "files_sha256": {"explicitly-simulated-integrity-entrypoint": "5" * 64},
    }
    monkeypatch.setattr(case, "implementation", lambda: copy.deepcopy(fixed_implementation))
    monkeypatch.setattr(case, "version", lambda name: "contract-probe-version")
    monkeypatch.setattr(case, "native_source_hashes", lambda: {"simulated-native-source": "6" * 64})
    monkeypatch.setattr(case, "execution_sources", lambda: {"simulated-runtime-source": "7" * 64})
    monkeypatch.setattr(case, "closed_baselines", lambda: copy.deepcopy(baseline))
    config = repository / baseline["training"]["config"]["path"]
    config.parent.mkdir(parents=True)
    config.write_bytes((original_root / baseline["training"]["config"]["path"]).read_bytes())
    old_manifest = repository / case.BASELINE["canonical_inputs"]["path"]
    old_manifest.parent.mkdir(parents=True, exist_ok=True)
    old_manifest.write_bytes(
        (original_root / case.BASELINE["canonical_inputs"]["path"]).read_bytes()
    )
    before_training_source = (
        b"def train_yolo():\n    return 'unchanged training body'\n\n"
        b"def export_yolo():\n    return 'old export body'\n"
    )
    after_training_source = (
        b"from tempfile import TemporaryDirectory\n\n"
        b"def train_yolo():\n    return 'unchanged training body'\n\n"
        b"def export_yolo():\n    with TemporaryDirectory() as runtime:\n        return runtime\n"
    )
    implementations = {}
    architecture_modules = (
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
    for relative in (
        case.ARCHITECTURE_SCRIPT,
        case.INPUT_AUDIT_SCRIPT,
        case.FIXTURE_SCRIPT,
        "scripts/audit_recording_canvas_architecture.py",
        *[
            "src/maple_vision/" + name + ".py"
            for name in sorted(set(architecture_modules) | set(case.INPUT_AUDIT_MODULES))
        ],
    ):
        path = repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Simulated contract probe source: " + relative + "\n", encoding="utf-8")
        if relative == "src/maple_vision/training.py":
            path.write_bytes(after_training_source)
        key = path.name if relative.startswith("scripts/") else "maple_vision." + path.stem
        if (
            relative in {case.ARCHITECTURE_SCRIPT, "scripts/audit_recording_canvas_architecture.py"}
            or path.stem in architecture_modules
        ):
            implementations[key] = sha(path.read_bytes())
    collection, project_inputs = tmp_path / "collection", tmp_path / "position-inputs"
    collection.mkdir()
    project_inputs.mkdir()
    bindings = tmp_path / "bindings.json"
    write(bindings, {"simulated_binding": True, "legacy_recording": str(tmp_path / "legacy")})
    derived = case.derive_contract(baseline["references"], actual, canonical, baseline)
    resolved = [
        {
            **row,
            "recording": tmp_path / "recordings" / row["reference_id"],
            "annotation_path": tmp_path / "labels" / (row["reference_id"] + ".json"),
            "purpose": "development_diagnostic"
            if row["split"] == "train"
            else "development_validation",
        }
        for row in baseline["references"]
    ]
    inspections = []

    def inspect(*args):
        inspections.append(args)
        return copy.deepcopy(
            (baseline, actual, canonical, baseline["references"], resolved, derived)
        )

    monkeypatch.setattr(case, "inspect_inputs", inspect)
    observations, records, callbacks = simulated_callbacks(canonical)
    architecture = tmp_path / "architecture.json"
    architecture_document = {
        "schema_version": 2,
        "kind": "recording_position_candidate_architecture_audit",
        "input_contract": case.CONTRACT,
        "input_spec": position_canvas_input_spec(),
        "implementation_sha256": implementations,
        "primary_native_source_sha256": case.native_source_hashes(),
        "dependencies": {
            "python": case.platform.python_version(),
            **dict.fromkeys(("numpy", "torch", "ultralytics"), "contract-probe-version"),
        },
        "collection_manifest_sha256": actual["manifest_sha256"],
        "assignment_sha256": actual["assignment_sha256"],
        "canonical_input_manifest_sha256": canonical["manifest_sha256"],
        "model_config_sha256": baseline["training"]["config"]["sha256"],
        "image_size": 512,
        "base_frames": 32,
        "variant_frames": 120,
        "base_split_counts": {"train": 22, "val": 10},
        "variant_split_counts": {"train": 110, "val": 10},
        "base_loader_order_sha256": canonical["base_loader_order_sha256"],
        "references": canonical["references"],
        "source_groups": actual["source_groups"],
        "native_float32_and_independent_oracle_agree": True,
        "architecture": {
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
                    "phase": phase,
                    "shape": [1, 3, size, size],
                    "dtype": "torch.float32",
                    "all_zero": True,
                }
                for phase, size in (("constructor", 256), ("explicit_structure_probe", 512))
            ],
        },
        "overall": {"objects": 302, "with_training_unclipped_anchor": 302},
        "evidence_boundaries": {
            "real_image_model_forwards": 0,
            "training_attempts": 0,
            "optimizer_steps": 0,
            "model_candidates_constructed": 1,
        },
        "variants": observations,
        "records": records,
        "native_callbacks": callbacks,
        "simulated_contract_probe_not_an_actual_audit": True,
    }
    write(architecture, architecture_document)
    native_path, export_path, diagnosis = [
        tmp_path / name for name in ("native.json", "export.json", "diagnosis.json")
    ]
    write(
        native_path,
        {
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
            "simulated_contract_probe_not_native_execution": True,
        },
    )
    write(
        export_path,
        {
            "schema_version": 1,
            "kind": "independent_position_canvas_export_fixture_result",
            "passed": True,
            "export_operations": 1,
            "training_repeated": False,
            "actual_onnx_calls": {"export_zero": 1, "val_center": 2},
            "real_recording_quality_evaluated": False,
            "model_promoted": False,
            "simulated_contract_probe_not_native_execution": True,
        },
    )
    write(diagnosis, {"simulated_failed_attempt_diagnosis": True})
    before_source = tmp_path / "before-training.py"
    before_source.write_bytes(before_training_source)
    current_sources = case.production_sources()
    training_sources = {
        **current_sources,
        "src/maple_vision/training.py": sha(before_training_source),
    }
    before_inventory, after_inventory = (
        tmp_path / "before-inventory.json",
        tmp_path / "after-inventory.json",
    )
    write(before_inventory, {"source_files_sha256": training_sources})
    write(after_inventory, {"source_files_sha256": current_sources})
    export_repair = tmp_path / "export-repair.json"
    write(
        export_repair,
        {
            "schema_version": 1,
            "kind": "recording_position_export_only_source_change",
            "changed_production_files": ["src/maple_vision/training.py"],
            "changed_top_level_functions": ["export_yolo"],
            "added_imports": [{"module": "tempfile", "name": "TemporaryDirectory"}],
            "before_inventory": case.entry(before_inventory),
            "after_inventory": case.entry(after_inventory),
            "before_file": case.entry(before_source),
            "after_file": case.entry(repository / "src/maple_vision/training.py"),
        },
    )
    export_diagnosis = tmp_path / "export-diagnosis.json"
    write(export_diagnosis, {"simulated_failed_export_diagnosis": True})
    engineering = tmp_path / "engineering.json"
    write(
        engineering,
        {
            "schema_version": 1,
            "kind": "recording_position_engineering_acceptance",
            "passed": True,
            "input_contract": case.CONTRACT,
            "input_spec": position_canvas_input_spec(),
            "source_files_sha256": case.production_sources(),
            "training_source_files_sha256": training_sources,
            "export_only_source_change": case.entry(export_repair),
            "fixture_script_sha256": case._sha(repository / case.FIXTURE_SCRIPT),
            "native_verification": case.entry(native_path),
            "export_verification": case.entry(export_path),
            "failed_attempt": {
                "diagnosis": case.entry(diagnosis),
                "preserved": True,
                "training_invocations": 1,
                "actual_epochs": 5,
                "actual_optimizer_steps": 10,
                "outcome": "failed_postfit_cleanup",
            },
            "accepted_attempt": {
                "training_invocations": 1,
                "actual_epochs": 5,
                "actual_optimizer_steps": 10,
            },
            "total_synthetic_training_invocations": 2,
            "total_synthetic_optimizer_steps": 20,
            "real_recording_training_invocations": 0,
            "failed_export_attempt": {
                "diagnosis": case.entry(export_diagnosis),
                "preserved": True,
                "export_invocations": 1,
                "actual_onnx_calls": {"export_zero": 1, "val_center": 0},
                "outcome": "failed_cold_import_artifact_inventory",
            },
            "accepted_export_attempt": {
                "export_invocations": 1,
                "actual_onnx_calls": {"export_zero": 1, "val_center": 2},
            },
            "total_export_invocations": 2,
            "total_onnx_calls": {"export_zero": 2, "val_center": 2},
            "simulated_contract_probe_not_an_acceptance_report": True,
        },
    )
    args = collection, project_inputs, bindings
    input_audit = tmp_path / "independent-input-audit.json"
    write(input_audit, simulated_input_audit(canonical, actual, history[1]))
    document = case.build_registration(*args, input_audit, architecture, engineering)
    write(protocol_path, document)
    return SimpleNamespace(
        args=args,
        protocol_path=protocol_path,
        document=document,
        baseline=baseline,
        actual=actual,
        canonical=canonical,
        architecture=architecture,
        input_audit=input_audit,
        engineering=engineering,
        native=native_path,
        exported=export_path,
        export_repair=export_repair,
        output=tmp_path / case.OUTPUT,
        inspections=inspections,
        derived=derived,
        resolved=resolved,
    )


def test_original_history_is_bound_and_fresh_anchor_comparison_is_explicit(history):
    baseline, _ = history
    assert len(baseline["references"]) == 25
    assert baseline["training"]["seed"] == case.SETTINGS["seed"] == 20261129
    legacy = case._legacy(baseline)
    assert legacy["actor_selection"] == case.ANCHOR_BASELINE["actor_selection"]
    assert legacy["initialization"]["mode"] == "fresh_current_observation"
    assert legacy["post_anchor_visible_frames"] == 48
    assert legacy["post_anchor_uncertain_frames"] == 25
    assert legacy["saved_comparison"]["strictly_after_anchor"]["correct_target_frames"] == 1
    assert legacy["saved_comparison"]["old_model_rerun_planned"] is False


def test_derived_fixed_budget_covers_each_base_slot_and_exact_inference_windows(history):
    baseline, actual, canonical = simulated_inputs(history)
    result = case.derive_contract(baseline["references"], actual, canonical, baseline)
    assert result["stored_train_variants"] == 110 and result["stored_validation_variants"] == 10
    assert result["expected_native_stage_images"] == {
        "train": 4400,
        "epoch_validation": 2000,
        "final_validation": 10,
    }
    assert result["expected_optimizer_steps"] == 1200
    assert result["expected_batches_per_epoch"] == 6
    assert len(result["stage_detect_calls"]) == 53 and result["total_detect_calls"] == 911
    assert result["split_coverage"] == baseline["derived_contract"]["split_coverage"]
    assert (
        result["retained_omitted_references"]
        == baseline["derived_contract"]["retained_omitted_references"]
    )
    for base_id in canonical["base_loader_order"]["train"]:
        counts = Counter(case.position_slot(base_id, epoch) for epoch in range(200))
        assert counts == dict.fromkeys(("center", "nw", "ne", "sw", "se"), 40)


@pytest.mark.parametrize(
    "path,value",
    [
        (("schema_version",), 1),
        (("contract",), "project_canvas320_v1"),
        (("frames",), 120),
        (("split_frames", "train"), 110),
        (("variant_statistics", "variant_frames"), 160),
        (("variant_statistics", "stored_image_frames"), 120),
        (("base_loader_order_sha256",), "0" * 64),
        (("variants", 0, "slot_id"), "other"),
    ],
)
def test_derive_rejects_inventory_contract_and_exposure_confusion(history, path, value):
    baseline, actual, canonical = simulated_inputs(history)
    mutate(canonical, path, value)
    with pytest.raises(ValueError):
        case.derive_contract(baseline["references"], actual, canonical, baseline)


def test_derive_rejects_duplicate_base_variant_and_changed_source_window(history):
    baseline, actual, canonical = simulated_inputs(history)
    for change in ("base", "variant", "window", "count"):
        source, inputs, refs = copy.deepcopy((actual, canonical, baseline["references"]))
        if change == "base":
            inputs["base_loader_order"]["train"][0] = inputs["base_loader_order"]["train"][1]
            inputs["base_loader_order_sha256"] = sha(
                canonical_json(inputs["base_loader_order"]).encode()
            )
        elif change == "variant":
            inputs["variants"][0] = inputs["variants"][1]
        elif change == "window":
            refs[0]["frame_count"] += 1
        else:
            source["class_counts"]["train"]["player"] -= 1
        with pytest.raises(ValueError):
            case.derive_contract(refs, source, inputs, baseline)


def test_registration_and_check_never_construct_train_export_copy_or_infer(
    registration_fixture, monkeypatch
):
    f = registration_fixture
    for name in (
        "RecordingPositionCanvasDetector",
        "train_recording_collection_yolo",
        "export_canvas_yolo",
        "_copy_recording",
        "_write",
    ):
        monkeypatch.setattr(case, name, never)
    case.build_registration(*f.args, f.input_audit, f.architecture, f.engineering)
    result = case.run(*f.args, f.output, protocol_path=f.protocol_path, check_only=True)
    assert result["validated"] is True and result["registered_output_absent"] is True
    assert (
        result["training_attempts"]
        == result["model_constructors"]
        == result["real_frame_detect_calls"]
        == 0
    )
    assert result["proof"]["derived_contract"]["total_detect_calls"] == 911
    assert not f.output.exists()


@pytest.mark.parametrize(
    "path,value",
    [
        (("schema_version",), True),
        (("candidate_count",), 2),
        (("automatic_retry_permitted",), True),
        (("parameter_search_planned",), True),
        (("independent_session_evaluation",), 0),
        (("registered_output",), "collection-work/second-attempt"),
        (("training", "seed"), 0),
        (("training", "epochs"), 201),
        (("training", "nominal_batch_size"), 64),
        (("training", "warmup_epochs"), False),
        (("training", "input_contract"), "project_canvas320_v1"),
        (("training", "expected_optimizer_steps"), 6000),
        (("inference", "confidence"), 0.2),
        (("evaluation", "screening_minimum"), 0.8),
        (("actor_comparison_baseline", "strictly_after_anchor", "correct_target_frames"), 0),
        (("legacy", "initialization", "mode"), "legacy_replay_state"),
        (("legacy", "post_anchor_uncertain_frames"), 0),
        (("comparison_baseline", "single_factor_effect_identified"), True),
        (("implementation", "commit"), "0" * 40),
        (("frozen_before_real_training_utc",), "2026-11-29T12:00:00"),
        (("frozen_before_real_training_utc",), "not-a-date"),
        (("unknown_field",), True),
    ],
)
def test_fixed_protocol_refuses_changed_budget_history_threshold_or_implementation(
    registration_fixture, path, value
):
    f = registration_fixture
    mutate(f.document, path, value)
    with pytest.raises(ValueError):
        case._fixed_protocol(f.document, f.baseline)


def test_future_registration_refused(registration_fixture):
    f = registration_fixture
    f.document["frozen_before_real_training_utc"] = (
        datetime.now(UTC) + timedelta(days=1)
    ).isoformat()
    with pytest.raises(ValueError, match="nonfuture UTC"):
        case._fixed_protocol(f.document, f.baseline)


@pytest.mark.parametrize(
    "path,value",
    [
        (("derived_contract", "epoch_slot_schedule_sha256"), "0" * 64),
        (("derived_contract", "expected_native_stage_images", "train"), 22000),
        (("collection", "canonical_input_manifest_sha256"), "0" * 64),
        (("references", 0, "frame_count"), 1),
        (("bindings_sha256",), "0" * 64),
    ],
)
def test_preflight_rederives_schedule_denominators_and_bindings(registration_fixture, path, value):
    f = registration_fixture
    mutate(f.document, path, value)
    write(f.protocol_path, f.document)
    with pytest.raises(ValueError, match="re-derived"):
        case.preflight(*f.args, f.protocol_path)


@pytest.mark.parametrize(
    "fault",
    (
        "gate_failed",
        "old_source",
        "hide_first_fit",
        "extra_fit",
        "native_count",
        "export_count",
        "architecture_negative",
        "architecture_pixel",
        "architecture_callback",
        "architecture_real_forward",
    ),
)
def test_registration_requires_complete_bound_engineering_and_architecture(
    registration_fixture, fault
):
    f = registration_fixture
    gate = read(f.engineering)
    if fault == "gate_failed":
        gate["passed"] = False
    elif fault == "old_source":
        gate["source_files_sha256"]["src/maple_vision/training.py"] = "0" * 64
    elif fault == "hide_first_fit":
        gate["failed_attempt"]["preserved"] = False
    elif fault == "extra_fit":
        gate["total_synthetic_training_invocations"] = 3
    elif fault == "native_count":
        native = read(f.native)
        native["network_counts"]["train"] = 14
        write(f.native, native)
        gate["native_verification"] = case.entry(f.native)
    elif fault == "export_count":
        exported = read(f.exported)
        exported["actual_onnx_calls"]["val_center"] = 1
        write(f.exported, exported)
        gate["export_verification"] = case.entry(f.exported)
    else:
        architecture = read(f.architecture)
        if fault == "architecture_negative":
            index = next(i for i, row in enumerate(architecture["variants"]) if not row["objects"])
            architecture["variants"].pop(index)
        elif fault == "architecture_pixel":
            architecture["variants"][0]["image_sha256"] = "0" * 64
        elif fault == "architecture_callback":
            architecture["native_callbacks"].pop()
        else:
            architecture["evidence_boundaries"]["real_image_model_forwards"] = 1
        write(f.architecture, architecture)
    write(f.engineering, gate)
    with pytest.raises(ValueError):
        case.build_registration(*f.args, f.input_audit, f.architecture, f.engineering)


@pytest.mark.parametrize(
    "fault",
    (
        "claimed_66_byte_matches",
        "missing_negative_variant",
        "reordered_variant",
        "missing_target",
        "review_not_preserved",
        "wrong_target",
        "wrong_rational",
        "large_absolute_error",
        "unobserved_pixels",
        "changed_source",
        "extra_model_call",
        "wrong_old_manifest",
    ),
)
def test_independent_real_input_audit_requires_full_source_targets_and_honest_center_comparison(
    registration_fixture, fault
):
    f = registration_fixture
    audit = read(f.input_audit)
    positive = next(row for row in audit["variants"] if row["targets"])
    if fault == "claimed_66_byte_matches":
        audit["center_compatibility"]["byte_equal_file_count"] = 66
    elif fault == "missing_negative_variant":
        index = next(i for i, row in enumerate(audit["variants"]) if not row["objects"])
        audit["variants"].pop(index)
    elif fault == "reordered_variant":
        audit["variants"][0], audit["variants"][1] = audit["variants"][1], audit["variants"][0]
    elif fault == "missing_target":
        positive["targets"].pop()
    elif fault == "review_not_preserved":
        audit["base_samples"][0]["full_review_preserved"] = False
    elif fault == "wrong_target":
        positive["targets"][0]["class_index"] = 9
    elif fault == "wrong_rational":
        positive["targets"][0]["normalized_xywh_rational"][0] = "1/2"
    elif fault == "large_absolute_error":
        positive["targets"][0]["max_abs_error_normalized"] = 1e-10
    elif fault == "unobserved_pixels":
        audit["variants"][0]["rgb_matches"] = False
    elif fault == "changed_source":
        audit["source_unchanged"] = False
    elif fault == "extra_model_call":
        audit["evidence_boundaries"]["real_image_model_calls"] = 1
    else:
        audit["center_compatibility"]["bound_files_sha256"]["manifest.json"] = "0" * 64
    write(f.input_audit, audit)
    with pytest.raises(ValueError):
        case.build_registration(*f.args, f.input_audit, f.architecture, f.engineering)


def simulated_training(f):
    """Only the new runner's budget layer sees this deliberately fake receipt."""
    progress = {
        "complete": True,
        "epochs_completed": 200,
        "train_images": 22,
        "loader_batch_size": 4,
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
    }
    settings = {
        **{
            key: case.SETTINGS[key]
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
        "checkpoint_selection": case.SETTINGS["checkpoint"],
    }
    return {
        "settings": settings,
        "dataset_manifest_sha256": f.document["collection"]["manifest_sha256"],
        "assignment_sha256": f.document["collection"]["assignment_sha256"],
        "derived_inputs": copy.deepcopy(f.canonical),
        "training_progress": progress,
        "input_pipeline": {
            "contract": case.CONTRACT,
            "base_loader_order_sha256": f.canonical["base_loader_order_sha256"],
            "stages": {
                "train": {
                    "images": 4400,
                    "samples": {str(i): {"observations": 40} for i in range(110)},
                },
                "epoch_validation": {"images": 2000},
                "final_validation": {"images": 10},
            },
        },
    }


@pytest.mark.parametrize(
    "path,value",
    [
        (("settings", "seed"), 0),
        (("training_progress", "complete"), 1),
        (("training_progress", "optimizer_steps"), 1199),
        (("training_progress", "adamw_step_max"), 1201),
        (("training_progress", "accumulate"), 2),
        (("training_progress", "train_images"), 110),
        (("training_progress", "batches_per_epoch"), 28),
        (("input_pipeline", "stages", "train", "images"), 22000),
        (("input_pipeline", "stages", "epoch_validation", "images"), 1990),
        (("input_pipeline", "stages", "final_validation", "images"), 9),
        (("input_pipeline", "stages", "train", "samples", "0", "observations"), 39),
        (("input_pipeline", "base_loader_order_sha256"), "0" * 64),
        (("dataset_manifest_sha256",), "0" * 64),
        (("derived_inputs", "manifest_sha256"), "0" * 64),
    ],
)
def test_actual_budget_layer_requires_1200_updates_4400_images_and_40_per_slot(
    registration_fixture, monkeypatch, path, value
):
    f = registration_fixture
    strict_calls = []
    monkeypatch.setattr(case, "_training_report", lambda report: strict_calls.append(report))
    trained = simulated_training(f)
    case.verify_training(trained, f.document)
    mutate(trained, path, value)
    with pytest.raises(ValueError, match="registered budget"):
        case.verify_training(trained, f.document)
    assert len(strict_calls) == 2


def test_training_report_validator_is_always_the_first_gate(monkeypatch):
    def reject(value):
        raise ValueError("strict actual sample witness rejected")

    monkeypatch.setattr(case, "_training_report", reject)
    with pytest.raises(ValueError, match="strict actual sample"):
        case.verify_training({}, {})


def test_training_schedule_hash_is_bound_separately_from_total_counts(
    registration_fixture, monkeypatch
):
    f = registration_fixture
    monkeypatch.setattr(case, "_training_report", lambda report: None)
    trained = simulated_training(f)
    trained["derived_inputs"]["variants"][0]["variant_id"] = "f" * 64
    with pytest.raises(ValueError, match="variant schedule"):
        case.verify_training(trained, f.document)


def test_explicit_protocol_sha_and_unique_destination_precede_any_model_calls(
    registration_fixture, monkeypatch
):
    f = registration_fixture
    monkeypatch.setattr(case, "preflight", never)
    monkeypatch.setattr(case, "train_recording_collection_yolo", never)
    with pytest.raises(ValueError, match="exact frozen protocol SHA"):
        case.run(*f.args, f.output, protocol_path=f.protocol_path)
    with pytest.raises(ValueError, match="only registered attempt"):
        case.run(
            *f.args, f.output.with_name("second"), protocol_path=f.protocol_path, check_only=True
        )
    assert not f.output.exists()
    f.output.mkdir(parents=True)
    with pytest.raises(FileExistsError):
        case.run(*f.args, f.output, protocol_path=f.protocol_path, check_only=True)


def test_interrupted_attempt_preserved_and_never_reused(registration_fixture, monkeypatch):
    f = registration_fixture
    copies = []

    def stop(source, target):
        copies.append((source, target))
        raise RuntimeError("simulated copy interruption before all models")

    monkeypatch.setattr(case, "_copy_recording", stop)
    monkeypatch.setattr(case, "train_recording_collection_yolo", never)
    monkeypatch.setattr(case, "export_canvas_yolo", never)
    with pytest.raises(RuntimeError, match="simulated copy interruption"):
        case.run(
            *f.args,
            f.output,
            protocol_path=f.protocol_path,
            expected_protocol_sha256=case._sha(f.protocol_path),
        )
    failure = read(f.output / "attempt-failure.json")
    assert failure["phase"] == "prepare"
    assert failure["real_candidate_training_attempts"] == failure["export_attempts"] == 0
    assert (
        failure["partial_run_preserved"] is True and failure["automatic_retry_permitted"] is False
    )
    assert len(copies) == 1 and not (f.output / "summary.json").exists()
    for check in (True, False):
        with pytest.raises(FileExistsError):
            case.run(*f.args, f.output, protocol_path=f.protocol_path, check_only=check)
    assert len(copies) == 1


def test_export_interruption_retains_one_saved_fit_and_exact_new_contract_settings(
    registration_fixture, monkeypatch
):
    f = registration_fixture
    calls = {"train": 0, "export": 0}

    def copy_recording(source, destination):
        destination.mkdir(parents=True)
        write(destination / "manifest.json", {"simulated_copy": str(source)})

    def project(collection, reference_id, destination, *, purpose):
        destination.mkdir(parents=True)
        return {
            "manifest_sha256": next(
                row["projection_sha256"]
                for row in f.resolved
                if row["reference_id"] == reference_id
            )
        }

    def train(collection, destination, config, **settings):
        calls["train"] += 1
        assert settings == {
            "epochs": 200,
            "image_size": 512,
            "batch": 4,
            "nominal_batch_size": 4,
            "seed": 20261129,
            "threads": 2,
            "input_contract": case.CONTRACT,
        }
        report = simulated_training(f)
        write(destination / "training.json", report)
        weights = destination / "run/weights"
        weights.mkdir(parents=True)
        for name in ("best.pt", "last.pt"):
            (weights / name).write_bytes(b"simulated model file, never loaded")
        return {"not_the_saved_strict_report": True}

    def exporter(training, destination):
        calls["export"] += 1
        assert training == f.output / "training" and destination == f.output / "model"
        raise RuntimeError("simulated export interruption after the one saved fit")

    monkeypatch.setattr(case, "_copy_recording", copy_recording)
    monkeypatch.setattr(case, "validate_recording_annotations", lambda *args: None)
    monkeypatch.setattr(case, "create_recording_reference_projection", project)
    monkeypatch.setattr(case, "train_recording_collection_yolo", train)
    monkeypatch.setattr(case, "export_canvas_yolo", exporter)
    monkeypatch.setattr(case, "_training_report", lambda report: None)
    monkeypatch.setattr(case, "RecordingPositionCanvasDetector", never)
    with pytest.raises(RuntimeError, match="one saved fit"):
        case.run(
            *f.args,
            f.output,
            protocol_path=f.protocol_path,
            expected_protocol_sha256=case._sha(f.protocol_path),
        )
    failure = read(f.output / "attempt-failure.json")
    assert failure["completed_stages"] == ["prepare", "training"]
    assert failure["phase"] == "export"
    assert failure["real_candidate_training_attempts"] == failure["export_attempts"] == 1
    assert calls == {"train": 1, "export": 1}
    for name in ("best.pt", "last.pt"):
        relative = "training/run/weights/" + name
        assert failure["files_sha256"][relative] == sha((f.output / relative).read_bytes())
    with pytest.raises(FileExistsError):
        case.run(
            *f.args,
            f.output,
            protocol_path=f.protocol_path,
            expected_protocol_sha256=case._sha(f.protocol_path),
        )
    assert calls == {"train": 1, "export": 1}


@pytest.mark.parametrize(
    "fault",
    (
        "training_body",
        "other_import",
        "hide_first_export",
        "wrong_cumulative_calls",
        "pretend_current_fit",
    ),
)
def test_source_phase_gate_preserves_fit_and_limits_the_export_only_repair(
    registration_fixture, fault
):
    f = registration_fixture
    gate = read(f.engineering)
    if fault == "hide_first_export":
        gate["failed_export_attempt"]["preserved"] = False
    elif fault == "wrong_cumulative_calls":
        gate["total_onnx_calls"]["export_zero"] = 1
    elif fault == "pretend_current_fit":
        gate["training_source_files_sha256"] = gate["source_files_sha256"]
    else:
        repair = read(f.export_repair)
        source = Path(repair["after_file"]["path"])
        raw = source.read_text(encoding="utf-8")
        raw = (
            raw.replace("unchanged training body", "changed training body")
            if fault == "training_body"
            else "import os\n" + raw
        )
        source.write_text(raw, encoding="utf-8")
        current_sources = case.production_sources()
        gate["source_files_sha256"] = current_sources
        inventory_path = Path(repair["after_inventory"]["path"])
        write(inventory_path, {"source_files_sha256": current_sources})
        repair["after_inventory"] = case.entry(inventory_path)
        repair["after_file"] = case.entry(source)
        write(f.export_repair, repair)
        gate["export_only_source_change"] = case.entry(f.export_repair)
    write(f.engineering, gate)
    with pytest.raises(ValueError):
        case._validate_engineering(case.entry(f.engineering))


def test_cli_register_is_create_only_and_runs_complete_check_without_models(
    registration_fixture, monkeypatch, capsys
):
    f = registration_fixture
    f.protocol_path.unlink()
    for name in (
        "train_recording_collection_yolo",
        "RecordingPositionCanvasDetector",
        "export_canvas_yolo",
    ):
        monkeypatch.setattr(case, name, never)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(SCRIPT),
            "register",
            *[str(path) for path in f.args],
            str(f.input_audit),
            str(f.architecture),
            str(f.engineering),
            "--protocol",
            str(f.protocol_path),
        ],
    )
    case.main()
    result = json.loads(capsys.readouterr().out)
    assert result["kind"] == "position_candidate_registration_created"
    assert result["model_constructors"] == result["real_frame_detect_calls"] == 0
    assert result["protocol_sha256"] == sha(f.protocol_path.read_bytes())
    assert not f.output.exists()
    before = f.protocol_path.read_bytes()
    with pytest.raises(FileExistsError):
        case.main()
    assert f.protocol_path.read_bytes() == before


@pytest.fixture
def detector_stub(tmp_path, monkeypatch):
    """Authored Python detector; no images or ONNX model are loaded."""
    calls = []

    class Stub:
        def detect(self, frame):
            calls.append(frame.sequence)
            return []

    detector = Stub()
    manifest = {
        "frame_count": 3,
        "source_start_frame": 7,
        "source_sha256": "1" * 64,
        "session_id": "2" * 64,
    }
    frames = [SimpleNamespace(sequence=i, pixels=bytes([i] * 3)) for i in range(3)]
    monkeypatch.setattr(case, "_validated_manifest", lambda path: manifest)
    monkeypatch.setattr(case, "RecordingPositionCanvasDetector", lambda *args, **kwargs: detector)
    reference = {"recording": tmp_path, "region": [0, 0, 1, 1], "frame_count": 3}
    protocol = {"evaluation": {"stage_detect_calls": {"probe/track": 3}}}
    state = {"detector_calls": {}, "completed_stages": []}
    return SimpleNamespace(
        detector=detector,
        frames=frames,
        reference=reference,
        protocol=protocol,
        state=state,
        calls=calls,
        output=tmp_path,
    )


def test_stage_receipt_counts_exact_completed_calls_and_restores_detector(detector_stub):
    f = detector_stub

    def operation(detector):
        for frame in f.frames:
            detector.detect(frame)
        return "completed"

    assert (
        case._stage("probe/track", f.reference, f.output, f.protocol, f.state, operation)
        == "completed"
    )
    receipt = f.state["detector_calls"]["probe/track"]
    assert receipt["complete"] is True and receipt["completed_calls"] == 3
    assert receipt["global_model_forward_counter"] is False
    assert receipt["measurement"] == "RecordingPositionCanvasDetector.detect completed calls"
    assert "detect" not in vars(f.detector) and f.calls == [0, 1, 2]
    assert [row["source_sequence"] for row in receipt["frames"]] == [7, 8, 9]
    with pytest.raises(ValueError, match="repeated or not registered"):
        case._stage("probe/track", f.reference, f.output, f.protocol, f.state, operation)


def test_stage_partial_or_excess_calls_fail_closed_and_preserve_receipt(detector_stub):
    f = detector_stub

    def operation(detector):
        detector.detect(f.frames[0])
        detector.detect(f.frames[0])

    with pytest.raises(ValueError, match="budget or source sequence"):
        case._stage("probe/track", f.reference, f.output, f.protocol, f.state, operation)
    receipt = f.state["detector_calls"]["probe/track"]
    assert receipt["completed_calls"] == 1 and receipt["rejected_before_call"] == 1
    assert receipt["complete"] is False and f.state["completed_stages"] == []
    assert "detect" not in vars(f.detector) and f.calls == [0]


def test_unregistered_stage_and_source_window_mismatch_rejected_before_constructor(
    detector_stub, monkeypatch
):
    f = detector_stub
    monkeypatch.setattr(case, "RecordingPositionCanvasDetector", never)
    with pytest.raises(ValueError, match="not registered"):
        case._stage("probe/other", f.reference, f.output, f.protocol, f.state, never)
    f.reference["frame_count"] = 2
    with pytest.raises(ValueError, match="frame budget"):
        case._stage("probe/track", f.reference, f.output, f.protocol, f.state, never)


def test_source_snapshot_requires_clean_git_before_reading_model_dependencies(monkeypatch):
    commands = []

    def dirty(command, **kwargs):
        commands.append(command)
        return " M src/maple_vision/recording_canvas_runtime.py\n"

    monkeypatch.setattr(case.subprocess, "check_output", dirty)
    with pytest.raises(ValueError, match="clean committed"):
        case.implementation()
    assert len(commands) == 1 and commands[0][-3:] == [
        "status",
        "--porcelain",
        "--untracked-files=all",
    ]
