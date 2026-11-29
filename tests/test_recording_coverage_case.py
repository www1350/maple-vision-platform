"""Pure coverage-registration probes; no native model or real-video calls.

Simulated integrity receipts exercise wiring and refusal paths only. They are not
real completed reviews or experiments. The native empty-batch proof is separate.
"""

import copy
import hashlib
import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from maple_vision.catalog import canonical_json

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify_recording_coverage_case.py"
REAL_ROOT = SCRIPT.parents[1]
SPEC = importlib.util.spec_from_file_location("coverage_contract_probe", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
case = importlib.util.module_from_spec(SPEC)
sys.path.insert(0, str(SCRIPT.parent))
try:
    SPEC.loader.exec_module(case)
finally:
    sys.path.pop(0)


def read(path):
    return json.loads(path.read_bytes())


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def selected_sample(reference, frame):
    counts = Counter(obj["class_id"] for obj in frame["objects"])
    return {
        "reference_id": reference["reference_id"],
        "source_sequence": frame["source_sequence"],
        "source_sha256": reference["source_sha256"],
        "split": reference["split"],
        "region": reference["region"],
        "objects": len(frame["objects"]),
        "class_counts": {name: counts[name] for name in case.CLASSES},
    }


def contract_inventory():
    baseline = read(REAL_ROOT / case.BASELINE["protocol"]["path"])
    references = copy.deepcopy(baseline["references"])
    annotations, samples = {}, []
    for reference in references:
        rid = reference["reference_id"]
        document = read(REAL_ROOT / reference["annotations"]["path"])
        selected = [
            selected_sample(reference, frame)
            for frame in document["frames"]
            if frame["source_sequence"] in reference["selected_sequences"]
        ]
        annotations[rid] = document
        samples.extend(selected)
        reference["derived_counts"] = case.reference_counts(document, selected)
    source_i = next(key for key, value in case.SOURCE_SPLITS.items() if value == "train")
    for index, names in enumerate((("player",), (), ("player", "actor_caption"))):
        rid, sequence = f"pure_probe_{index}", 7000 + index // 2
        frame = {
            "source_sequence": sequence,
            "complete_classes": list(case.CLASSES),
            "objects": [
                {"object_id": name, "class_id": name, "bbox": [5, 5, 9, 9]} for name in names
            ],
            "associations": [{"player_id": "player", "caption_id": "actor_caption"}]
            if len(names) == 2
            else [],
            "association_coverage": "partial" if index == 0 else "complete",
        }
        reference = {
            "reference_id": rid,
            "split": "train",
            "source_sha256": source_i,
            "annotations": {"path": f"probe/{rid}/annotations.json", "sha256": "a" * 64},
            "source_manifest": {"path": f"probe/{rid}/source.json", "sha256": "b" * 64},
            "frame_count": index + 1,
            "region": [index + 1, 2, 80, 100],
            "selected_sequences": [sequence],
            "projection_sha256": "c" * 64,
        }
        document = {"region": reference["region"], "frames": [frame], "pure_contract_fixture": True}
        selected = [selected_sample(reference, frame)]
        reference["derived_counts"] = case.reference_counts(document, selected)
        references.append(reference)
        samples.extend(selected)
        annotations[rid] = document
    actual = {
        "manifest_sha256": "1" * 64,
        "assignment_sha256": "2" * 64,
        "frames": 27,
        "split_frames": {"train": 17, "val": 10},
        "class_counts": {
            "train": {"player": 23, "actor_caption": 22},
            "val": {"player": 20, "actor_caption": 22},
        },
    }
    return baseline, references, actual, annotations, samples


def test_closed_v3_protocol_summary_and_two_runner_bytes_remain_bound():
    baseline = case.closed_baseline()
    assert baseline["collection"]["split_frames"] == {"train": 14, "val": 10}
    assert baseline["training"]["expected_optimizer_steps"] == 800
    assert len(baseline["references"]) == 17


def test_new_counts_are_derived_and_budget_change_is_explicit():
    baseline, references, actual, _, _ = contract_inventory()
    derived = case.derive_contract(references, actual, baseline)
    assert derived["reference_counts"] == {
        "selected_total": 20,
        "baseline": 17,
        "added": 3,
        "train": 15,
        "val": 5,
    }
    assert derived["expected_optimizer_steps"] == 1000
    assert derived["expected_native_stage_images"] == {
        "train": 3400,
        "epoch_validation": 2000,
        "final_validation": 10,
    }
    assert derived["total_detect_calls"] == 907  # 895 old + 2*(1+2+3) new source-window calls.
    assert derived["stage_detect_calls"]["pure_probe_1/track"] == 2
    assert derived["split_coverage"]["train"]["empty_roi_views"] == 1
    assert derived["split_coverage"]["train"]["body_only_views"] == 1
    assert derived["split_coverage"]["train"]["pair_coverage"] == {
        "complete_pair_frames": 16,
        "partial_pair_frames": 1,
        "complete_reference_pairs": 22,
    }
    assert derived["split_coverage"]["val"]["pair_coverage"] == {
        "complete_pair_frames": 7,
        "partial_pair_frames": 3,
        "complete_reference_pairs": 10,
    }
    assert derived["budget_comparison"]["baseline_optimizer_steps"] == 800
    assert derived["budget_comparison"]["optimizer_steps_changed"] is True
    assert derived["budget_comparison"]["single_factor_effect_identified"] is False


@pytest.mark.parametrize(
    "mutation",
    [
        "drop-old",
        "rename-old",
        "old-labels",
        "old-roi",
        "old-selected",
        "old-window",
        "new-val",
        "new-source",
        "duplicate-id",
        "duplicate-sequence",
        "float-window",
        "boolean-category",
        "float-views",
        "wrong-classes",
        "wrong-pair-coverage",
        "collection-frames",
        "collection-split",
    ],
)
def test_inventory_rejects_scope_or_denominator_changes(mutation):
    baseline, references, actual, _, _ = contract_inventory()
    if mutation == "drop-old":
        references.pop(0)
    elif mutation == "rename-old":
        references[0]["reference_id"] = "new_name_cannot_hide_old_reference"
    elif mutation == "old-labels":
        references[0]["annotations"]["sha256"] = "0" * 64
    elif mutation == "old-roi":
        references[0]["region"][0] += 1
    elif mutation == "old-selected":
        references[0]["selected_sequences"].pop()
    elif mutation == "old-window":
        references[0]["frame_count"] -= 1
    elif mutation == "new-val":
        references[-1]["split"] = "val"
    elif mutation == "new-source":
        references[-1]["source_sha256"] = next(
            key for key, value in case.SOURCE_SPLITS.items() if value == "val"
        )
    elif mutation == "duplicate-id":
        references[-1]["reference_id"] = references[-2]["reference_id"]
    elif mutation == "duplicate-sequence":
        references[-1]["selected_sequences"] *= 2
    elif mutation == "float-window":
        references[-1]["frame_count"] = 3.0
    elif mutation == "boolean-category":
        references[-1]["derived_counts"]["both_class_views"] = True
    elif mutation == "float-views":
        references[-1]["derived_counts"]["reviewed_views"] = 1.0
    elif mutation == "wrong-classes":
        references[-1]["derived_counts"]["class_counts"]["actor_caption"] = 0
    elif mutation == "wrong-pair-coverage":
        references[-1]["derived_counts"]["pair_coverage"]["partial_pair_frames"] = 1
    elif mutation == "collection-frames":
        actual["frames"] = 27.0
    elif mutation == "collection-split":
        actual["split_frames"] = {"train": 18, "val": 9}
    with pytest.raises(ValueError):
        case.derive_contract(references, actual, baseline)


def test_empty_and_caption_only_are_different_and_partial_pairs_stay_partial():
    _, refs, _, annotations, samples = contract_inventory()
    negative = refs[-2]
    document = annotations[negative["reference_id"]]
    selected = [row for row in samples if row["reference_id"] == negative["reference_id"]]
    counts = case.reference_counts(document, selected)
    assert counts["empty_roi_views"] == 1 and counts["class_counts"] == {
        "player": 0,
        "actor_caption": 0,
    }
    document["frames"][0]["objects"] = [{"class_id": "actor_caption"}]
    selected[0]["objects"] = selected[0]["class_counts"]["actor_caption"] = 1
    document["frames"][0]["association_coverage"] = "partial"
    counts = case.reference_counts(document, selected)
    assert counts["empty_roi_views"] == 0 and counts["caption_only_views"] == 1
    assert counts["pair_coverage"] == {
        "complete_pair_frames": 0,
        "partial_pair_frames": 1,
        "complete_reference_pairs": 0,
    }
    document["frames"][0]["complete_classes"] = []
    with pytest.raises(ValueError, match="completely reviewed"):
        case.reference_counts(document, selected)


@pytest.fixture
def registration_fixture(tmp_path, monkeypatch):
    baseline, references, actual, annotations, samples = contract_inventory()
    omitted = case.baseline_omissions(baseline)
    old_reference_root = Path(omitted["baseline_assignment"]["path"]).parent / "references"
    repository = tmp_path / "repository"
    repository.mkdir()
    paths = {
        case.BASELINE["protocol"]["path"],
        case.BASELINE["summary"]["path"],
        baseline["training"]["config"]["path"],
        baseline["architecture_script"]["path"],
        "scripts/verify_recording_canvas_case.py",
        "scripts/verify_recording_collection_case.py",
        omitted["baseline_assignment"]["path"],
    }
    for record in omitted["references"]:
        rid = record["reference"]["reference_id"]
        paths.update(
            (old_reference_root / rid / name).as_posix()
            for name in ("annotations.json", "source-manifest.json")
        )
    for reference in baseline["references"]:
        paths.update(reference[key]["path"] for key in ("annotations", "source_manifest"))
    paths.update(
        baseline["legacy"][key]["path"]
        for key in ("source_manifest", "candidate_labels", "actor_labels", "actor_selection")
    )
    modules = (
        "recording_collection",
        "recording_canvas_inputs",
        "recording_source_canvas",
        "recording_canvas_runtime",
        "onnx_detector",
        "training",
    )
    paths.update(f"src/maple_vision/{name}.py" for name in modules)
    for relative in paths:
        target = repository / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((REAL_ROOT / relative).read_bytes())
    monkeypatch.setattr(case, "ROOT", repository)
    monkeypatch.setattr(case, "version", lambda name: "pure-contract-version")
    monkeypatch.setattr(case, "implementation", lambda: {"pure-contract-stub": "5" * 64})
    native_sources = {"pure-contract-native": "6" * 64}
    monkeypatch.setattr(case, "native_source_hashes", lambda: dict(native_sources))
    collection, inputs = repository / "collection", repository / "canonical"
    inputs.mkdir()
    declarations, inventory = [], []
    for reference in references:
        rid = reference["reference_id"]
        source_path = repository / reference["source_manifest"]["path"]
        annotation_path = repository / reference["annotations"]["path"]
        if rid.startswith("pure_probe_"):
            write(annotation_path, annotations[rid])
            write(
                source_path,
                {
                    "source_sha256": reference["source_sha256"],
                    "frame_count": reference["frame_count"],
                    "pure_contract_fixture": True,
                },
            )
        recording = repository / "sources" / rid
        recording.mkdir(parents=True)
        (recording / "manifest.json").write_bytes(source_path.read_bytes())
        archive = collection / "references" / rid
        archive.mkdir(parents=True)
        (archive / "source-manifest.json").write_bytes(source_path.read_bytes())
        (archive / "annotations.json").write_bytes(annotation_path.read_bytes())
        declarations.append(
            {
                "reference_id": rid,
                "annotations": case.entry(annotation_path),
                "source_manifest": case.entry(source_path),
            }
        )
        inventory.append({"reference_id": rid, "recording": str(recording)})
    for record in omitted["references"]:
        rid = record["reference"]["reference_id"]
        for name in ("annotations.json", "source-manifest.json"):
            target = collection / "references" / rid / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((repository / old_reference_root / rid / name).read_bytes())
    write(
        collection / "assignment.json",
        {
            "references": [row["assignment_reference"] for row in omitted["references"]],
            "selections": [row["selection"] for row in omitted["references"]],
            "pure_contract_fixture": True,
        },
    )
    write(
        collection / "manifest.json",
        {
            "samples": samples,
            "references": [{"reference_id": row["reference_id"]} for row in references]
            + [row["reference"] for row in omitted["references"]],
            "omitted_frames": [
                frame for row in omitted["references"] for frame in row["omitted_frames"]
            ],
            "pure_contract_fixture": True,
        },
    )
    legacy_recording = repository / "sources/legacy"
    legacy_recording.mkdir()
    (legacy_recording / "manifest.json").write_bytes(
        (repository / baseline["legacy"]["source_manifest"]["path"]).read_bytes()
    )
    bindings = repository / "bindings.json"
    write(
        bindings,
        {
            "schema_version": 1,
            "kind": "coverage_candidate_bindings",
            "references": inventory,
            "legacy_recording": str(legacy_recording),
        },
    )
    canonical = {"manifest_sha256": "3" * 64, "image_size": 512}
    checked_sources = []
    monkeypatch.setattr(case, "validate_recording_collection", lambda path: copy.deepcopy(actual))
    monkeypatch.setattr(
        case, "validate_collection_canvas_inputs", lambda *args: copy.deepcopy(canonical)
    )
    monkeypatch.setattr(case, "_validated_manifest", lambda path: read(path / "manifest.json"))
    monkeypatch.setattr(case, "validate_recording_annotations", lambda *args: None)
    monkeypatch.setattr(
        case,
        "_expected_projection",
        lambda collection, rid, purpose: (
            {"reference_id": rid, "purpose": purpose, "pure_contract_fixture": True},
            b"",
        ),
    )
    monkeypatch.setattr(case, "_scoring_source", lambda *args: checked_sources.append(args))
    architecture = {
        "kind": "recording_canvas_candidate_architecture_audit",
        "input_contract": "project_canvas320_v1",
        "input_spec": case.canvas_input_spec(),
        "pure_contract_fixture": True,
        "implementation_sha256": {
            "audit_recording_canvas_architecture.py": baseline["architecture_script"]["sha256"],
            **{
                "maple_vision." + name: sha(
                    (repository / f"src/maple_vision/{name}.py").read_bytes()
                )
                for name in modules
            },
        },
        "primary_native_source_sha256": native_sources,
        "dependencies": {
            "python": case.platform.python_version(),
            **{name: "pure-contract-version" for name in ("numpy", "torch", "ultralytics")},
        },
        "collection_manifest_sha256": actual["manifest_sha256"],
        "assignment_sha256": actual["assignment_sha256"],
        "canonical_input_manifest_sha256": canonical["manifest_sha256"],
        "model_config_sha256": baseline["training"]["config"]["sha256"],
        "image_size": 512,
        "frames": 27,
        "frame_split_counts": actual["split_frames"],
        "native_float32_and_independent_oracle_agree": True,
        "architecture": {
            "reg_max": 16,
            "nc": 2,
            "output_shape": [1, 6, 20480],
            "anchor_count": 20480,
            "strides": [4.0, 8.0],
            "native_target_formatting_calls": 27,
            "native_loss_preprocess_calls": 27,
        },
        "overall": {"objects": 87, "with_training_unclipped_anchor": 87},
        "evidence_boundaries": {"real_image_model_forwards": 0, "training_attempts": 0},
    }
    architecture_path = repository / "pure-architecture.json"
    write(architecture_path, architecture)
    review = repository / "pure-review.json"
    write(review, {"kind": "pure_contract_fixture_not_real_review"})
    declaration_path = repository / "declarations.json"
    write(
        declaration_path,
        {
            "schema_version": 1,
            "kind": "recording_coverage_reference_declarations",
            "references": declarations,
            "review_files": [case.entry(review)],
            "architecture_audit": case.entry(architecture_path),
        },
    )
    return SimpleNamespace(
        repository=repository,
        baseline=baseline,
        actual=actual,
        canonical=canonical,
        args=(collection, inputs, bindings),
        declarations=declaration_path,
        protocol=repository / "pure-contract-protocol.json",
        architecture_path=architecture_path,
        architecture=architecture,
        output=repository.parent / case.OUTPUT,
        checked_sources=checked_sources,
    )


def test_builder_and_check_rederive_every_reference_without_models_or_output(
    registration_fixture, monkeypatch
):
    fixture = registration_fixture

    def forbidden(*args, **kwargs):
        pytest.fail("pure registration/check attempted a model, train, export or copy")

    for name in (
        "train_recording_collection_yolo",
        "export_canvas_yolo",
        "load_canvas_model",
        "_copy_recording",
        "_stage",
    ):
        monkeypatch.setattr(case, name, forbidden)
    document = case.build_registration(*fixture.args, fixture.declarations)
    assert document["training"]["expected_optimizer_steps"] == 1000
    assert document["collection"]["frames"] == 27
    assert len(document["references"]) == 20
    assert not fixture.protocol.exists() and not fixture.output.exists()
    write(fixture.protocol, document)
    result = case.run(
        *fixture.args, fixture.output, protocol_path=fixture.protocol, check_only=True
    )
    assert result["validated"] is True
    assert (
        result["training_attempts"]
        == result["model_constructors"]
        == result["real_frame_detect_calls"]
        == 0
    )
    assert result["proof"]["derived_contract"]["total_detect_calls"] == 907
    assert len(fixture.checked_sources) == 40  # Build + check, each complete inventory.
    assert not fixture.output.exists()


@pytest.mark.parametrize(
    "path,value",
    [
        (("candidate_count",), 2),
        (("candidate_count",), True),
        (("training", "epochs"), 201),
        (("training", "batch"), 8),
        (("training", "seed"), 1),
        (("training", "expected_optimizer_steps"), 800),
        (("training", "expected_optimizer_steps"), 1000.0),
        (("training", "color_augmentation"), True),
        (("inference", "confidence"), 0.2),
        (("evaluation", "screening_minimum"), 0.8),
        (("evaluation", "stage_detect_calls", "pure_probe_1/track"), 1),
        (("evaluation", "total_detect_calls"), 895),
        (("derived_contract", "expected_native_stage_images", "train"), 2800),
        (("derived_contract", "budget_comparison", "single_factor_effect_identified"), True),
        (("collection", "frames"), 24),
        (("legacy", "post_anchor_uncertain_frames"), 0),
        (("automatic_retry_permitted",), True),
        (("test_set_scoring_planned",), True),
        (("model_promotion_planned",), True),
        (("frozen_before_real_training_utc",), "2099-01-01T00:00:00+00:00"),
    ],
)
def test_frozen_registration_rejects_rebinding_budget_calls_thresholds_or_claims(
    registration_fixture, path, value
):
    fixture = registration_fixture
    document = case.build_registration(*fixture.args, fixture.declarations)
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    write(fixture.protocol, document)
    with pytest.raises(ValueError):
        case.preflight(*fixture.args, fixture.protocol)
    assert not fixture.output.exists()


@pytest.mark.parametrize(
    "mutation",
    [
        "stale-frames",
        "empty-view-not-formatted",
        "changed-native-source",
        "missing-target",
        "real-image-forward",
    ],
)
def test_architecture_audit_must_include_empty_views_and_exact_actual_sources(
    registration_fixture, mutation
):
    fixture = registration_fixture
    document = case.build_registration(*fixture.args, fixture.declarations)
    report = copy.deepcopy(fixture.architecture)
    if mutation == "stale-frames":
        report["frames"] = 24
    elif mutation == "empty-view-not-formatted":
        report["architecture"]["native_target_formatting_calls"] = 26
    elif mutation == "changed-native-source":
        report["primary_native_source_sha256"]["pure-contract-native"] = "0" * 64
    elif mutation == "missing-target":
        report["overall"]["with_training_unclipped_anchor"] = 86
    elif mutation == "real-image-forward":
        report["evidence_boundaries"]["real_image_model_forwards"] = 1
    write(fixture.architecture_path, report)
    document["architecture_audit"] = case.entry(fixture.architecture_path)
    with pytest.raises(ValueError, match="architecture audit"):
        case._validate_architecture(document, fixture.actual, fixture.canonical)


def test_incomplete_new_annotation_cannot_be_registered(registration_fixture):
    fixture = registration_fixture
    declarations = read(fixture.declarations)
    row = declarations["references"][-2]
    path = fixture.repository / row["annotations"]["path"]
    document = read(path)
    document["frames"][0]["complete_classes"] = []
    write(path, document)
    row["annotations"] = case.entry(path)
    (fixture.args[0] / "references" / row["reference_id"] / "annotations.json").write_bytes(
        path.read_bytes()
    )
    write(fixture.declarations, declarations)
    with pytest.raises(ValueError, match="completely reviewed"):
        case.build_registration(*fixture.args, fixture.declarations)


def test_explicit_run_requires_hash_and_refuses_existing_attempt_before_models(
    registration_fixture, monkeypatch
):
    fixture = registration_fixture
    document = case.build_registration(*fixture.args, fixture.declarations)
    write(fixture.protocol, document)
    monkeypatch.setattr(
        case,
        "train_recording_collection_yolo",
        lambda *args, **kwargs: pytest.fail("no model permitted"),
    )
    with pytest.raises(ValueError, match="exact frozen protocol"):
        case.run(*fixture.args, fixture.output, protocol_path=fixture.protocol)
    assert not fixture.output.exists()
    fixture.output.mkdir(parents=True)
    with pytest.raises(FileExistsError):
        case.run(
            *fixture.args,
            fixture.output,
            protocol_path=fixture.protocol,
            expected_protocol_sha256=sha(fixture.protocol.read_bytes()),
        )


def test_prepare_failure_is_preserved_and_output_cannot_be_reused(
    registration_fixture, monkeypatch
):
    fixture = registration_fixture
    document = case.build_registration(*fixture.args, fixture.declarations)
    write(fixture.protocol, document)
    calls = []

    def fail_copy(source, target):
        calls.append(source)
        raise ValueError("simulated preparation failure; no model executed")

    monkeypatch.setattr(case, "_copy_recording", fail_copy)
    with pytest.raises(ValueError, match="simulated preparation failure"):
        case.run(
            *fixture.args,
            fixture.output,
            protocol_path=fixture.protocol,
            expected_protocol_sha256=sha(fixture.protocol.read_bytes()),
        )
    failure = read(fixture.output / "attempt-failure.json")
    assert (
        failure["partial_run_preserved"] is True and failure["automatic_retry_permitted"] is False
    )
    assert failure["real_candidate_training_attempts"] == failure["export_attempts"] == 0
    assert len(calls) == 1 and (fixture.output / "attempt-start.json").exists()
    with pytest.raises(FileExistsError):
        case.run(
            *fixture.args,
            fixture.output,
            protocol_path=fixture.protocol,
            expected_protocol_sha256=sha(fixture.protocol.read_bytes()),
        )
    assert len(calls) == 1


def test_negative_diagnostic_keeps_null_metrics_and_fixed_ground_truth_denominators():
    _, references, _, _, _ = contract_inventory()
    reference = references[-2]
    report = {
        "reviewed_frames": 1,
        "class_metrics_on_complete_frames": {
            name: {"micro": {"tp": 0, "fp": 0, "fn": 0, "precision": None, "recall": None}}
            for name in case.CLASSES
        },
        "pair_metrics_on_complete_frames": {
            "complete_reference_frames": 1,
            "partial_reference_frames": 0,
            "reference_pairs": 0,
            "proposed_pairs": 0,
            "correct": 0,
            "incorrect": 0,
            "precision": None,
            "recall": None,
        },
    }
    case.verify_report_denominators(report, reference)
    screen = case._screening(report, 0.9)
    assert screen["passed"] is False and all(
        row["value"] is None for row in screen["checks"].values()
    )
    report["class_metrics_on_complete_frames"]["player"]["micro"]["fn"] = 1
    with pytest.raises(ValueError, match="denominator"):
        case.verify_report_denominators(report, reference)


def test_two_original_omitted_metadata_references_are_retained_without_scoring(
    registration_fixture,
):
    fixture = registration_fixture
    document = case.build_registration(*fixture.args, fixture.declarations)
    counts = document["derived_contract"]["reference_counts"]
    assert counts["selected_total"] == 20 and counts["omitted_metadata"] == 2
    assert counts["collection_total"] == 22
    retained = document["derived_contract"]["retained_omitted_references"]
    assert {row["reference"]["reference_id"] for row in retained["references"]} == {
        "forest_i_000480",
        "forest_i_001200",
    }
    assert all(row["selection"]["source_sequences"] == [] for row in retained["references"])
    assert not any(
        "000480" in name or "001200" in name
        for name in document["evaluation"]["stage_detect_calls"]
    )
    assert document["evaluation"]["total_detect_calls"] == 907


@pytest.mark.parametrize(
    "mutation",
    [
        "delete",
        "change-annotation-hash",
        "change-source-hash",
        "change-selection",
        "change-reason",
        "change-omitted-state",
        "unknown-omitted-alias",
    ],
)
def test_original_omitted_metadata_cannot_disappear_change_or_become_training(
    registration_fixture, mutation
):
    fixture = registration_fixture
    manifest_path = fixture.args[0] / "manifest.json"
    assignment_path = fixture.args[0] / "assignment.json"
    manifest, assignment = read(manifest_path), read(assignment_path)
    row = next(item for item in manifest["references"] if item["reference_id"] == "forest_i_000480")
    if mutation == "delete":
        manifest["references"].remove(row)
    elif mutation == "change-annotation-hash":
        row["annotations_sha256"] = "0" * 64
    elif mutation == "change-source-hash":
        row["source_manifest_file_sha256"] = "0" * 64
    elif mutation == "change-selection":
        assignment["selections"][0]["source_sequences"] = [480]
    elif mutation == "change-reason":
        assignment["selections"][0]["omission_reason"] = "silently considered background"
    elif mutation == "change-omitted-state":
        manifest["omitted_frames"][0]["complete_classes"] = list(case.CLASSES)
    elif mutation == "unknown-omitted-alias":
        manifest["references"].append({**row, "reference_id": "unknown_excluded_alias"})
    write(manifest_path, manifest)
    write(assignment_path, assignment)
    with pytest.raises(ValueError, match="omitted"):
        case.build_registration(*fixture.args, fixture.declarations)


@pytest.mark.parametrize("mutation", ["duplicate-roi", "reserved-legacy"])
def test_new_reference_aliases_cannot_duplicate_views_or_reserved_stage_names(mutation):
    baseline, references, actual, _, _ = contract_inventory()
    if mutation == "duplicate-roi":
        references[-1]["selected_sequences"] = references[-2]["selected_sequences"]
        references[-1]["region"] = references[-2]["region"]
    else:
        references[-1]["reference_id"] = "legacy"
    with pytest.raises(ValueError):
        case.derive_contract(references, actual, baseline)


def test_dynamic_training_gate_retains_strict_validator_and_checks_saved_settings(monkeypatch):
    calls = []
    monkeypatch.setattr(case, "verify_canvas_training", lambda *args: calls.append(args))
    settings = {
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
    }
    settings.update(
        cpu_threads=2,
        device="cpu",
        learning_rate=0.001,
        checkpoint_selection=case.SETTINGS["checkpoint"],
    )
    counts = {"train": 3400, "epoch_validation": 2000, "final_validation": 10}
    trained = {
        "settings": settings,
        "input_pipeline": {"stages": {name: {"images": count} for name, count in counts.items()}},
    }
    protocol = {"derived_contract": {"expected_native_stage_images": counts}}
    case.verify_training(trained, protocol)
    assert len(calls) == 1
    trained["settings"]["seed"] = 123
    with pytest.raises(ValueError, match="settings"):
        case.verify_training(trained, protocol)
    assert len(calls) == 2
