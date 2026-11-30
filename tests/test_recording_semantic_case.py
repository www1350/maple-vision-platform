"""Independent policy and failure probes for the single semantic candidate.

These tests deliberately use JSON stand-ins and stub the expensive provenance
entry points. They exercise mutation refusal, budget arithmetic and runner
wiring; no image, native training, inference or model quality is tested here.
"""

import copy
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from maple_vision.catalog import canonical_json

SCRIPT = Path(__file__).parents[1] / "scripts/verify_recording_semantic_case.py"
SPEC = importlib.util.spec_from_file_location("semantic_candidate_probe", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
case = importlib.util.module_from_spec(SPEC)
sys.path.insert(0, str(SCRIPT.parent))
try:
    SPEC.loader.exec_module(case)
finally:
    sys.path.pop(0)


def sha(value):
    return hashlib.sha256(value).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_bytes())


def mutate(value, path, replacement):
    target = value
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = replacement


def never(*args, **kwargs):
    pytest.fail("pure runner check attempted a model or forbidden operation")


@pytest.fixture(scope="module")
def history():
    return case.closed_baseline()


@pytest.fixture
def inputs(history):
    baseline, saved = copy.deepcopy(history)
    previous = {k: baseline["collection"][k] for k in case.SUMMARY_KEYS}
    before = {
        k: copy.deepcopy(saved[k])
        for k in ("samples", "references", "source_groups", "omitted_frames")
    }
    after, canonical = copy.deepcopy(before), copy.deepcopy(saved)
    example = next(x for x in saved["samples"] if x["split"] == "train")
    entries = []
    for number in range(10):
        rid, identity = f"new_semantic_{number}", sha(f"new-sample-{number}".encode())
        sample = {
            **copy.deepcopy(example),
            "sample_id": identity,
            "reference_id": rid,
            "source_sequence": 10_000 + number,
        }
        after["samples"].append(copy.deepcopy(sample))
        canonical["samples"].append(copy.deepcopy(sample))
        reference = {
            **copy.deepcopy(before["references"][0]),
            "reference_id": rid,
            "annotations_sha256": sha(f"new-review-{number}".encode()),
        }
        after["references"].append(reference)
        metadata = {"base_sample_id": identity, "deliberately_simulated_metadata": True}
        canonical["base_samples"].append(metadata)
        for slot in ("center", "nw", "ne", "sw", "se"):
            variant = {
                "base_sample_id": identity,
                "slot_id": slot,
                "variant_id": sha(f"variant-{identity}-{slot}".encode()),
            }
            canonical["variants"].append(variant)
        entries.append(
            {
                "sample_id": identity,
                "reference_id": rid,
                "source_sha256": sample["source_sha256"],
                "source_sequence": sample["source_sequence"],
                "region": sample["region"],
                "annotations_sha256": reference["annotations_sha256"],
                "reviewer": "test reviewer",
                "semantic_tags": ["damage_glyph_background"],
                "notes": "Simulated reference for runner policy, not actual pixel review.",
            }
        )
    order = {
        split: [x["sample_id"] for x in canonical["samples"] if x["split"] == split]
        for split in ("train", "val")
    }
    canonical.update(
        manifest_sha256="c" * 64,
        frames=42,
        split_frames={"train": 32, "val": 10},
        base_loader_order=order,
        base_loader_order_sha256=case._digest(order),
        variant_statistics={
            "base_frames": 42,
            "variant_frames": 170,
            "split_variant_frames": {"train": 160, "val": 10},
            "stored_image_frames": 212,
        },
    )
    actual = {
        **copy.deepcopy(previous),
        "manifest_sha256": "a" * 64,
        "assignment_sha256": "b" * 64,
        "frames": 42,
        "split_frames": {"train": 32, "val": 10},
    }
    review = {
        "schema_version": 1,
        "kind": "recording_semantic_counterexample_review",
        "baseline_collection_manifest_sha256": previous["manifest_sha256"],
        "entries": entries,
        "unchanged_validation": True,
        "independent_session_evaluation": False,
    }
    return SimpleNamespace(
        baseline=baseline,
        saved=saved,
        previous=previous,
        actual=actual,
        before=before,
        after=after,
        canonical=canonical,
        review=review,
    )


def validate(f):
    return case.validate_superset(
        f.previous, f.actual, f.before, f.after, f.canonical, f.saved, f.review
    )


def test_superset_and_budget_retain_originals_without_claiming_matched_compute(inputs):
    assert len(validate(inputs)) == 10
    budget = case.derive_budget(inputs.canonical)
    assert budget["expected_optimizer_steps"] == 1600
    assert budget["expected_batches_per_epoch"] == 8
    assert budget["expected_native_stage_images"] == {
        "train": 6400,
        "epoch_validation": 2000,
        "final_validation": 10,
    }
    assert budget["matched_compute"] is budget["single_factor_effect_identified"] is False
    assert len(inputs.canonical["variants"]) == 170


@pytest.mark.parametrize(
    "fault",
    [
        "original_body_label",
        "original_val_label",
        "original_reference",
        "original_omission",
        "source_group",
        "new_val_view",
        "new_wrong_source",
        "reuse_old_reference",
        "eleventh_sample",
        "unselected_reference",
        "canonical_base",
        "canonical_variant",
        "review_omitted",
        "review_alias",
        "review_wrong_roi",
        "review_wrong_annotation",
        "review_no_note",
        "review_no_tags",
        "claim_holdout",
        "claim_changed_validation",
    ],
)
def test_changed_baseline_reference_leaks_and_incomplete_review_rejected(inputs, fault):
    f = inputs
    if fault == "original_body_label":
        f.after["samples"][0]["objects"] += 1
    elif fault == "original_val_label":
        next(x for x in f.after["samples"] if x["split"] == "val")["label_sha256"] = "0" * 64
    elif fault == "original_reference":
        f.after["references"][0]["annotations_sha256"] = "0" * 64
    elif fault == "original_omission":
        assert f.after["omitted_frames"]
        f.after["omitted_frames"].pop()
    elif fault == "source_group":
        f.after["source_groups"][0]["split"] = "val"
    elif fault == "new_val_view":
        f.after["samples"][-1]["split"] = "val"
    elif fault == "new_wrong_source":
        f.after["samples"][-1]["source_sha256"] = next(
            s for s, purpose in case.SOURCE_SPLITS.items() if purpose == "val"
        )
    elif fault == "reuse_old_reference":
        f.after["samples"][-1]["reference_id"] = f.before["references"][0]["reference_id"]
    elif fault == "eleventh_sample":
        f.after["samples"].append({**f.after["samples"][-1], "sample_id": "e" * 64})
    elif fault == "unselected_reference":
        f.after["references"].append({**f.after["references"][-1], "reference_id": "unused"})
    elif fault == "canonical_base":
        f.canonical["base_samples"][0]["source_review_sha256"] = "0" * 64
    elif fault == "canonical_variant":
        f.canonical["variants"][0]["image_sha256"] = "0" * 64
    elif fault == "review_omitted":
        f.review["entries"].pop()
    elif fault == "review_alias":
        f.review["entries"][-1] = copy.deepcopy(f.review["entries"][0])
    elif fault == "review_wrong_roi":
        f.review["entries"][0]["region"] = [0, 0, 1, 1]
    elif fault == "review_wrong_annotation":
        f.review["entries"][0]["annotations_sha256"] = "0" * 64
    elif fault == "review_no_note":
        f.review["entries"][0]["notes"] = " "
    elif fault == "review_no_tags":
        f.review["entries"][0]["semantic_tags"] = []
    elif fault == "claim_holdout":
        f.review["independent_session_evaluation"] = True
    elif fault == "claim_changed_validation":
        f.review["unchanged_validation"] = False
    with pytest.raises(ValueError):
        validate(f)


@pytest.mark.parametrize(
    "fault", ["extra_slot", "missing_slot", "extra_base", "bad_order_digest", "old_budget"]
)
def test_actual_variant_and_base_inventory_is_exact(inputs, fault):
    canonical = inputs.canonical
    if fault == "extra_slot":
        canonical["variants"].append(copy.deepcopy(canonical["variants"][-1]))
    elif fault == "missing_slot":
        canonical["variants"].pop()
    elif fault == "extra_base":
        canonical["base_loader_order"]["train"].append("f" * 64)
    elif fault == "bad_order_digest":
        canonical["base_loader_order_sha256"] = "0" * 64
    elif fault == "old_budget":
        canonical["variant_statistics"]["stored_image_frames"] = 152
    with pytest.raises(ValueError):
        case.derive_budget(canonical)


@pytest.fixture
def registration(inputs, tmp_path, monkeypatch):
    f = inputs
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.setattr(case, "ROOT", checkout)
    audit_source = tmp_path / "independent-audit-source.py"
    audit_source.write_text("# Stand-in independent audit source\n", encoding="utf-8")
    audit_digest = sha(audit_source.read_bytes())
    real_repo_file = case.v5.repo_file

    def repo_file(item):
        if item["path"] == case.AUDIT_SCRIPT:
            if item["sha256"] != audit_digest:
                raise ValueError("independent audit source changed")
            return audit_source
        return real_repo_file(item)

    monkeypatch.setattr(case.v5, "repo_file", repo_file)
    monkeypatch.setattr(
        case,
        "implementation",
        lambda: {
            "clean": True,
            "commit": "1" * 40,
            "tree": "2" * 40,
            "files_sha256": {case.SCRIPT: "3" * 64},
        },
    )
    monkeypatch.setattr(case, "native_source_hashes", lambda: {"native": "4" * 64})
    monkeypatch.setattr(case.v5, "execution_sources", lambda: {"execution": "5" * 64})
    monkeypatch.setattr(case, "version", lambda name: "simulated-version")
    baseline_collection, collection, project_inputs = (
        tmp_path / x for x in ("baseline", "collection", "inputs")
    )
    for directory in (baseline_collection, collection, project_inputs):
        directory.mkdir()
    review_path, bindings_path, audit_path = (
        tmp_path / (x + ".json") for x in ("review", "bindings", "audit")
    )
    write(review_path, f.review)
    write(bindings_path, {"simulated_bindings": True})
    resolved = [
        {
            **copy.deepcopy(ref),
            "recording": tmp_path / "sources" / ref["reference_id"],
            "annotation_path": real_repo_file(ref["annotations"]),
            "purpose": "development_diagnostic"
            if ref["split"] == "train"
            else "development_validation",
        }
        for ref in f.baseline["references"]
    ]
    inspected = {
        "baseline": f.baseline,
        "baseline_collection": f.previous,
        "collection": f.actual,
        "canonical": f.canonical,
        "references": f.baseline["references"],
        "resolved": resolved,
        "legacy_recording": tmp_path / "legacy",
        "derived_contract": case.derive_budget(f.canonical),
    }
    monkeypatch.setattr(case, "inspect_inputs", lambda *args: copy.deepcopy(inspected))
    audit = {
        "schema_version": 1,
        "kind": "recording_semantic_input_audit",
        "passed": True,
        "input_contract": case.CONTRACT,
        "baseline_collection_manifest_sha256": f.previous["manifest_sha256"],
        "collection_manifest_sha256": f.actual["manifest_sha256"],
        "canonical_manifest_sha256": f.canonical["manifest_sha256"],
        "semantic_review_sha256": sha(review_path.read_bytes()),
        "checks": {"passed": 123, "failed": 0},
        "failures": [],
        "source_sha256": {case.AUDIT_SCRIPT: audit_digest},
        "samples": {"baseline": 32, "candidate": 42, "added_train": 10, "train": 32, "val": 10},
    }
    write(audit_path, audit)
    args = (baseline_collection, collection, project_inputs, review_path, bindings_path, audit_path)
    document = case.build_registration(*args)
    protocol = tmp_path / "protocol.json"
    write(protocol, document)
    output = checkout.parent / case.OUTPUT
    return SimpleNamespace(
        inputs=f,
        args=args,
        inspected=inspected,
        document=document,
        protocol=protocol,
        output=output,
        audit=audit,
        audit_path=audit_path,
        review_path=review_path,
        bindings_path=bindings_path,
    )


def test_registration_and_check_do_not_construct_or_call_a_model(registration, monkeypatch):
    f = registration
    monkeypatch.setattr(case, "train_recording_collection_yolo", never)
    monkeypatch.setattr(case, "export_canvas_yolo", never)
    monkeypatch.setattr(case.v5, "RecordingPositionCanvasDetector", never)
    result = case.run(f.protocol, f.output, check_only=True)
    assert result["validated"] is True
    assert (
        result["training_attempts"]
        == result["model_constructors"]
        == result["real_frame_detect_calls"]
        == 0
    )
    assert not f.output.exists()
    assert f.document["candidate_count"] == 1
    assert len(f.document["evaluation"]["stage_detect_calls"]) == 53
    assert f.document["evaluation"]["total_detect_calls"] == 911


@pytest.mark.parametrize(
    "path,value",
    [
        (("candidate_count",), 2),
        (("automatic_retry_permitted",), True),
        (("registered_output",), "collection-work/another"),
        (("registered_output_absolute",), "/tmp/another-semantic-attempt"),
        (("training", "epochs"), 201),
        (("training", "seed"), 1),
        (("training", "expected_optimizer_steps"), 1200),
        (("derived_contract", "matched_compute"), True),
        (("inference", "confidence"), 0.1),
        (("evaluation", "screening_minimum"), 0.8),
        (("evaluation", "total_detect_calls"), 912),
        (("legacy", "post_anchor_uncertain_frames"), 0),
        (("legacy", "post_anchor_visible_frames"), 47),
        (("model_promotion_planned",), True),
        (("comparison_baseline", "saved_only"), False),
        (("implementation", "commit"), "0" * 40),
        (("runtime_versions", "numpy"), "changed"),
        (("references", 0, "annotations", "sha256"), "0" * 64),
    ],
)
def test_protocol_changes_rejected_before_execution(registration, path, value):
    document = copy.deepcopy(registration.document)
    mutate(document, path, value)
    write(registration.protocol, document)
    with pytest.raises(ValueError):
        case.preflight(registration.protocol)
    assert not registration.output.exists()


@pytest.mark.parametrize(
    "fault",
    [
        "not_passed",
        "failed_check",
        "old_collection",
        "old_canvas",
        "wrong_review",
        "wrong_source",
        "missing_source",
        "failures",
        "bool_count",
        "missing_count",
    ],
)
def test_independent_audit_requires_actual_input_bindings_and_current_sources(registration, fault):
    f = registration
    audit = copy.deepcopy(f.audit)
    if fault == "not_passed":
        audit["passed"] = False
    elif fault == "failed_check":
        audit["checks"]["failed"] = 1
    elif fault == "old_collection":
        audit["collection_manifest_sha256"] = f.inputs.previous["manifest_sha256"]
    elif fault == "old_canvas":
        audit["canonical_manifest_sha256"] = "0" * 64
    elif fault == "wrong_review":
        audit["semantic_review_sha256"] = "0" * 64
    elif fault == "wrong_source":
        audit["source_sha256"][case.AUDIT_SCRIPT] = "0" * 64
    elif fault == "missing_source":
        audit["source_sha256"] = {}
    elif fault == "failures":
        audit["failures"] = ["retained raw failure"]
    elif fault == "bool_count":
        audit["checks"]["passed"] = True
    elif fault == "missing_count":
        audit["samples"]["added_train"] = 9
    write(f.audit_path, audit)
    with pytest.raises(ValueError):
        case.validate_audit(f.audit_path, f.inspected, f.review_path)


def simulated_training(f):
    settings = {
        **{
            k: case.SETTINGS[k]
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
        "checkpoint_selection": case.SETTINGS["checkpoint"],
    }
    progress = {
        "complete": True,
        "epochs_completed": 200,
        "train_images": 32,
        "loader_batch_size": 4,
        "accumulate": 1,
        "batches_per_epoch": 8,
        **dict.fromkeys(
            (
                "optimizer_steps",
                "microbatches_started",
                "microbatches_completed",
                "ema_updates",
                "adamw_step_min",
                "adamw_step_max",
            ),
            1600,
        ),
    }
    return {
        "settings": settings,
        "training_progress": progress,
        "dataset_manifest_sha256": f.document["collection"]["manifest_sha256"],
        "assignment_sha256": f.document["collection"]["assignment_sha256"],
        "derived_inputs": copy.deepcopy(f.inputs.canonical),
        "input_pipeline": {
            "base_loader_order_sha256": f.inputs.canonical["base_loader_order_sha256"],
            "stages": {
                "train": {
                    "images": 6400,
                    "samples": {str(i): {"observations": 40} for i in range(160)},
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
        (("training_progress", "optimizer_steps"), 1200),
        (("training_progress", "ema_updates"), 1599),
        (("training_progress", "adamw_step_max"), 1601),
        (("training_progress", "accumulate"), 2),
        (("training_progress", "train_images"), 160),
        (("training_progress", "batches_per_epoch"), 40),
        (("input_pipeline", "stages", "train", "images"), 32000),
        (("input_pipeline", "stages", "epoch_validation", "images"), 1999),
        (("input_pipeline", "stages", "final_validation", "images"), 11),
        (("input_pipeline", "stages", "train", "samples", "0", "observations"), 39),
        (("input_pipeline", "base_loader_order_sha256"), "0" * 64),
        (("dataset_manifest_sha256",), "0" * 64),
        (("derived_inputs", "manifest_sha256"), "0" * 64),
    ],
)
def test_actual_training_budget_requires_every_witness(registration, monkeypatch, path, value):
    calls = []
    monkeypatch.setattr(case, "_training_report", lambda report: calls.append(report))
    trained = simulated_training(registration)
    case.verify_training(trained, registration.document)
    mutate(trained, path, value)
    with pytest.raises(ValueError):
        case.verify_training(trained, registration.document)
    assert len(calls) == 2


def test_native_training_report_schema_is_always_validated_first(monkeypatch):
    def refuse(value):
        raise ValueError("native input witnesses rejected")

    monkeypatch.setattr(case, "_training_report", refuse)
    with pytest.raises(ValueError, match="native input witnesses"):
        case.verify_training({}, {})


def test_protocol_sha_and_single_unused_destination_precede_model_calls(registration, monkeypatch):
    f = registration
    monkeypatch.setattr(case, "preflight", never)
    monkeypatch.setattr(case, "train_recording_collection_yolo", never)
    with pytest.raises(ValueError, match="exact frozen protocol SHA"):
        case.run(f.protocol, f.output)
    with pytest.raises(ValueError, match="sole registered attempt"):
        case.run(f.protocol, f.output.with_name("extra-candidate"), check_only=True)
    assert not f.output.exists()
    f.output.mkdir(parents=True)
    with pytest.raises(FileExistsError):
        case.run(f.protocol, f.output, check_only=True)


def test_failure_keeps_evidence_and_cannot_resume(registration, monkeypatch):
    f = registration

    def stop(*args):
        raise RuntimeError("interrupted before any model")

    monkeypatch.setattr(case, "_copy_recording", stop)
    monkeypatch.setattr(case, "train_recording_collection_yolo", never)
    monkeypatch.setattr(case, "export_canvas_yolo", never)
    with pytest.raises(RuntimeError, match="interrupted before any model"):
        case.run(f.protocol, f.output, expected_protocol_sha256=sha(f.protocol.read_bytes()))
    failure = read(f.output / "attempt-failure.json")
    assert failure["phase"] == "prepare"
    assert failure["real_candidate_training_attempts"] == failure["export_attempts"] == 0
    assert failure["partial_run_preserved"] is True
    assert failure["automatic_retry_permitted"] is False
    assert not (f.output / "summary.json").exists()
    with pytest.raises(FileExistsError):
        case.run(f.protocol, f.output, expected_protocol_sha256=sha(f.protocol.read_bytes()))


def test_export_failure_preserves_the_single_fit(registration, monkeypatch):
    f = registration
    calls = {"fit": 0, "export": 0}

    def copy_recording(source, target):
        target.mkdir(parents=True)
        write(target / "manifest.json", {"simulated_source": str(source)})

    def projection(collection, rid, target, *, purpose):
        target.mkdir(parents=True)
        return {
            "manifest_sha256": next(
                r["projection_sha256"] for r in f.inspected["resolved"] if r["reference_id"] == rid
            )
        }

    def train(collection, target, config, **settings):
        calls["fit"] += 1
        assert settings == {
            "epochs": 200,
            "image_size": 512,
            "batch": 4,
            "nominal_batch_size": 4,
            "seed": 20261129,
            "threads": 2,
            "input_contract": case.CONTRACT,
        }
        write(target / "training.json", simulated_training(f))
        (target / "saved-weight.pt").write_bytes(b"fake weight, never loaded")

    def export(*args):
        calls["export"] += 1
        raise RuntimeError("export interrupted")

    monkeypatch.setattr(case, "_copy_recording", copy_recording)
    monkeypatch.setattr(case, "validate_recording_annotations", lambda *args: None)
    monkeypatch.setattr(case, "create_recording_reference_projection", projection)
    monkeypatch.setattr(case, "train_recording_collection_yolo", train)
    monkeypatch.setattr(case, "export_canvas_yolo", export)
    monkeypatch.setattr(case, "_training_report", lambda *args: None)
    with pytest.raises(RuntimeError, match="export interrupted"):
        case.run(f.protocol, f.output, expected_protocol_sha256=sha(f.protocol.read_bytes()))
    failure = read(f.output / "attempt-failure.json")
    assert failure["completed_stages"] == ["prepare", "training"]
    assert failure["phase"] == "export"
    assert failure["real_candidate_training_attempts"] == failure["export_attempts"] == 1
    assert failure["files_sha256"]["training/saved-weight.pt"] == sha(b"fake weight, never loaded")
    assert calls == {"fit": 1, "export": 1}
    with pytest.raises(FileExistsError):
        case.run(f.protocol, f.output, expected_protocol_sha256=sha(f.protocol.read_bytes()))


@pytest.mark.parametrize(
    "fault", [None, "missing_detect_call", "extra_stage", "changed_actor_denominator"]
)
def test_complete_runner_wiring_preserves_stage_budget_denominators_and_no_promotion(
    registration, monkeypatch, fault
):
    """Replay saved JSON as explicit stand-ins; no native detector/model is called."""
    f = registration
    calls = {"fit": 0, "export": 0, "stages": []}
    actual_root = SCRIPT.parents[1]
    evidence = actual_root / "reports/recording-reviews/2026-11-29-position-candidate"
    saved_model = {
        "contract": case.CONTRACT,
        "input_spec": case.position_canvas_input_spec(),
        "model": "model.onnx",
        "model_sha256": "9" * 64,
    }

    def copied(source, target):
        target.mkdir(parents=True)
        write(target / "manifest.json", {"simulated_source": str(source)})

    def projection(collection, rid, target, *, purpose):
        target.mkdir(parents=True)
        return {
            "manifest_sha256": next(
                r["projection_sha256"] for r in f.inspected["resolved"] if r["reference_id"] == rid
            )
        }

    def trained(collection, target, config, **settings):
        calls["fit"] += 1
        document = simulated_training(f)
        document["weights_sha256"] = "8" * 64
        write(target / "training.json", document)

    def exported(training, target):
        calls["export"] += 1
        target.mkdir(parents=True)
        write(target / "recording-model.json", saved_model)
        write(
            target / "export.json",
            {
                "scope": "authorized_recordings",
                "input_shape": [1, 3, 512, 512],
                "output_shape": [1, 6, 20480],
                "class_names": ["player", "actor_caption"],
                "weights_sha256": "8" * 64,
                "model_sha256": "9" * 64,
            },
        )
        # The real API has extra convenience fields and an absolute model path.
        return {
            **saved_model,
            "model": str(target / "model.onnx"),
            "status": "exported",
            "training_performed": False,
            "generic_export_calls": 1,
        }

    def tracking(recording, target, detector, **kwargs):
        target.mkdir(parents=True)
        return {"explicit_simulated_tracking": True}

    def candidates(
        recording, replay, annotations, collection, projection, target, detector, **kwargs
    ):
        report = read(evidence / "benchmarks" / (target.parent.name + ".json"))
        write(target, report)
        return report

    def legacy_candidates(recording, replay, annotations, target, detector, **kwargs):
        report = read(evidence / "evidence/legacy-candidate-benchmark.json")
        write(target, report)
        return report

    def actor(recording, replay, annotations, target, detector, **kwargs):
        report = read(evidence / "evidence/actor-benchmark.json")
        if fault == "changed_actor_denominator":
            row = next(
                r
                for r in report["diagnostics"]
                if r["source_sequence"] > 2231 and r["reference_visibility"] == "visible"
            )
            row["reference_visibility"] = "uncertain"
        write(target, report)
        return report

    def stage(name, reference, destination, protocol, state, operation):
        calls["stages"].append(name)
        count = protocol["evaluation"]["stage_detect_calls"][name]
        state["phase"] = name
        result = operation(object())
        if fault == "missing_detect_call" and name == "legacy/actor":
            count -= 1
        state["detector_calls"][name] = {"completed_calls": count}
        state["completed_stages"].append(name)
        if fault == "extra_stage" and name == "legacy/actor":
            state["detector_calls"]["extra/actor"] = {"completed_calls": 1}
        return result

    def passing_screening(report, minimum):
        return {
            "passed": True,
            "checks": {
                name: {"passed": True}
                for name in f.document["evaluation"]["aggregate_validation_required_metrics"]
            },
        }

    monkeypatch.setattr(case, "_copy_recording", copied)
    monkeypatch.setattr(case, "validate_recording_annotations", lambda *args: None)
    monkeypatch.setattr(case, "create_recording_reference_projection", projection)
    monkeypatch.setattr(case, "train_recording_collection_yolo", trained)
    monkeypatch.setattr(case, "_training_report", lambda *args: None)
    monkeypatch.setattr(case, "export_canvas_yolo", exported)
    monkeypatch.setattr(case, "load_canvas_model", lambda *args: copy.deepcopy(saved_model))
    monkeypatch.setattr(case, "track_recording", tracking)
    monkeypatch.setattr(case, "benchmark_recording_assigned_candidates", candidates)
    monkeypatch.setattr(case, "benchmark_recording_candidates", legacy_candidates)
    monkeypatch.setattr(case, "benchmark_actor_recording", actor)
    monkeypatch.setattr(case.v5, "_stage", stage)
    monkeypatch.setattr(case, "_screening", passing_screening)
    kwargs = {"expected_protocol_sha256": sha(f.protocol.read_bytes())}
    if fault:
        with pytest.raises(ValueError):
            case.run(f.protocol, f.output, **kwargs)
        assert not (f.output / "summary.json").exists()
        assert read(f.output / "attempt-failure.json")["automatic_retry_permitted"] is False
    else:
        result = case.run(f.protocol, f.output, **kwargs)
        assert result["status"] == "completed"
        assert result["development_screening"]["passed"] is True
        assert result["deployment_promoted"] is False
        assert result["development_screening"]["pair_reference_coverage"] == {
            "complete_reference_frames": 7,
            "partial_reference_frames": 3,
            "reference_pairs": 10,
        }
        assert (
            result["development_screening"]["pair_screening_scope"]
            == "complete_association_frames_only"
        )
        assert result["development_screening"]["unknown_pairings_counted_as_success"] is False
        assert result["post_export_real_frame_detect_calls"] == 911
        assert result["legacy_actor"]["visible_reference_frames"] == 48
        assert result["legacy_actor"]["uncertain_reference_frames"] == 25
        assert result["legacy_actor"]["full_window"]["visible_reference_frames"] == 60
        assert result["added_training_views_scored"] is False
    assert calls["fit"] == calls["export"] == 1
    assert len(calls["stages"]) == 53


@pytest.mark.parametrize("value", ["relative/path", "/tmp/../tmp/source", 123])
def test_ambiguous_local_paths_rejected(value):
    with pytest.raises(ValueError):
        case._path(value)
