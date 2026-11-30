"""Pure contract probes for the one-attempt canvas runner; no native model calls.

Registration fixtures below are simulated JSON and stubbed integrity receipts.
They test runner wiring and refusal paths, not real pixels, training, or quality.
The production validators and actual canvas path have separate independent tests.
"""

import copy
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from maple_vision.catalog import canonical_json
from maple_vision.evaluation import _detector_metadata
from maple_vision.onnx_detector import ModelManifest
from maple_vision.recording_canvas_detector import RecordingCanvasDetector
from maple_vision.recording_source_canvas import canvas_input_spec
from maple_vision.recordings import import_recording, iter_recording

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify_recording_canvas_case.py"
SPEC = importlib.util.spec_from_file_location("registered_canvas_contract_probe", SCRIPT)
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


def protocol():
    return {
        "schema_version": 1,
        "kind": "recording_canvas_candidate_protocol",
        "candidate_count": 1,
        "parameter_search_planned": False,
        "post_result_reference_changes_allowed": False,
        "independent_session_evaluation": False,
        "registered_output": case.OUTPUT,
        "comparison_baseline": copy.deepcopy(case.BASELINE),
        "input_spec": canvas_input_spec(),
        "training": {
            **copy.deepcopy(case.SETTINGS),
            "config": {"path": "config.yaml", "sha256": "4" * 64},
            "expected_optimizer_steps": 800,
        },
        "collection": {
            "manifest_sha256": case.BASELINE["collection_manifest_sha256"],
            "assignment_sha256": case.BASELINE["assignment_sha256"],
            "canonical_input_manifest_sha256": "3" * 64,
            "frames": 24,
            "split_frames": {"train": 14, "val": 10},
            "class_counts": {
                "train": {"player": 21, "actor_caption": 21},
                "val": {"player": 20, "actor_caption": 22},
            },
        },
        "inference": {
            "confidence": 0.25,
            "nms_iou": 0.45,
            "match_iou": 0.5,
            "pairing_config": case.CandidatePairingConfig().to_dict(),
        },
        "evaluation": {
            "screening_minimum": 0.9,
            "total_detect_calls": 895,
            "per_reference_required_metrics": [
                "player/precision",
                "player/recall",
                "actor_caption/precision",
                "actor_caption/recall",
            ],
            "pair_screening_scope": "complete_association_frames_only",
        },
        "runtime_versions": {name: "contract-probe-version" for name in case.PACKAGES},
        "implementation_files_sha256": {"contract-probe.py": "5" * 64},
    }


@pytest.fixture
def fixed_values(monkeypatch):
    monkeypatch.setattr(case, "version", lambda name: "contract-probe-version")
    monkeypatch.setattr(case, "implementation", lambda: {"contract-probe.py": "5" * 64})
    monkeypatch.setattr(case, "repo_file", lambda entry: Path(entry["path"]))
    return protocol()


@pytest.mark.parametrize(
    "path,value",
    [
        (("schema_version",), True),
        (("candidate_count",), True),
        (("candidate_count",), 2),
        (("kind",), "recording_spread_candidate_protocol"),
        (("parameter_search_planned",), True),
        (("post_result_reference_changes_allowed",), True),
        (("independent_session_evaluation",), 0),
        (("registered_output",), "collection-work/another-attempt"),
        (("comparison_baseline", "implementation_commit"), "0" * 40),
        (("comparison_baseline", "collection_manifest_sha256"), "0" * 64),
        (("comparison_baseline", "protocol", "sha256"), "0" * 64),
        (("comparison_baseline", "independent_holdout"), True),
        (("input_spec", "outside_region_observed"), True),
        (("training", "epochs"), 200.0),
        (("training", "epochs"), 201),
        (("training", "nominal_batch_size"), 64),
        (("training", "pretrained"), 0),
        (("training", "warmup_epochs"), False),
        (("training", "input_contract"), "project_pil_v1"),
        (("inference", "confidence"), 0.2),
        (("inference", "nms_iou"), 0.5),
        (("inference", "match_iou"), 0.4),
        (("inference", "pairing_config", "schema_version"), True),
        (("evaluation", "screening_minimum"), 0.8),
        (("evaluation", "pair_screening_scope"), "all_frames_unknown_as_success"),
    ],
)
def test_fixed_registration_rejects_changed_budget_source_contract_or_thresholds(
    fixed_values, path, value
):
    assert fixed_values["training"]["epochs"] == 200
    assert fixed_values["training"]["batch"] == fixed_values["training"]["nominal_batch_size"] == 4
    case._fixed_protocol(fixed_values)
    target = fixed_values
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        case._fixed_protocol(fixed_values)


def trained_report(document):
    """A deliberately simulated receipt for isolating fixed-budget assertions."""
    progress = {
        "complete": True,
        "epochs_completed": 200,
        "train_images": 14,
        "loader_batch_size": 4,
        "accumulate": 1,
        **{
            key: 800
            for key in (
                "optimizer_steps",
                "microbatches_started",
                "microbatches_completed",
                "ema_updates",
                "adamw_step_min",
                "adamw_step_max",
            )
        },
    }
    stages = {
        name: {"images": count}
        for name, count in (("train", 2800), ("epoch_validation", 2000), ("final_validation", 10))
    }
    return {
        "status": "trained",
        "dataset_kind": "recording_detection_collection",
        "dataset_manifest_sha256": document["collection"]["manifest_sha256"],
        "assignment_sha256": document["collection"]["assignment_sha256"],
        "derived_inputs": {"manifest_sha256": "3" * 64, "contract": "project_canvas320_v1"},
        "settings": {"input_contract": "project_canvas320_v1"},
        "independent_session_evaluation": False,
        "weights_sha256": sha(b"contract-only placeholder, not model weights"),
        "metrics_validation_split": {"not_a_quality_measurement": True},
        "training_progress": progress,
        "input_pipeline": {
            "complete": True,
            "contract": "project_canvas320_v1",
            "input_spec": canvas_input_spec(),
            "derived_manifest_sha256": "3" * 64,
            "stages": stages,
            "model_entry_stages": copy.deepcopy(stages),
            "validation_target_stages": {
                name: copy.deepcopy(stages[name])
                for name in ("epoch_validation", "final_validation")
            },
            "model_entry_pending": False,
            "model_entry_error": None,
            "train_target_measurement": "native_forward_batch_dictionary",
            "validation_target_measurement": "native_metric_batch",
        },
    }


@pytest.mark.parametrize(
    "path,value",
    [
        (("training_progress", "complete"), 1),
        (("training_progress", "accumulate"), True),
        (("training_progress", "epochs_completed"), 199),
        (("training_progress", "optimizer_steps"), 799),
        (("training_progress", "adamw_step_min"), 799),
        (("training_progress", "ema_updates"), 801),
        (("input_pipeline", "model_entry_pending"), True),
        (("input_pipeline", "validation_target_measurement"), "native_forward_batch_dictionary"),
        (("input_pipeline", "stages", "train", "images"), 2799),
        (("input_pipeline", "stages", "epoch_validation", "images"), 1999),
        (("input_pipeline", "validation_target_stages", "final_validation", "images"), 9),
        (("dataset_manifest_sha256",), "0" * 64),
        (("assignment_sha256",), "0" * 64),
        (("settings", "input_contract"), "project_pil_v1"),
    ],
)
def test_fixed_training_budget_and_three_actual_stage_counts(monkeypatch, path, value):
    # Strict saved-report semantics are exercised by their own validator. This
    # isolates the additional 200-epoch/800-update experiment gate only.
    strict_calls = []
    monkeypatch.setattr(case, "_training_report", lambda report: strict_calls.append(report))
    document = protocol()
    trained = trained_report(document)
    case.verify_training(trained, document)
    target = trained
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        case.verify_training(trained, document)
    assert len(strict_calls) == 2 and strict_calls[-1] is trained


def test_training_gate_invokes_strict_saved_sample_validator_first(monkeypatch):
    def incomplete(report):
        raise ValueError("independent missing native per-sample evidence")

    monkeypatch.setattr(case, "_training_report", incomplete)
    with pytest.raises(ValueError, match="missing native per-sample"):
        case.verify_training({}, protocol())


@pytest.fixture
def preflight_fixture(tmp_path, monkeypatch):
    """Simulate 17 reviewed refs/24 chosen views; all integrity validators are explicit stubs."""
    repository = tmp_path / "repository"
    repository.mkdir()
    original_root, original_repo_file = case.ROOT, case.repo_file
    monkeypatch.setattr(case, "ROOT", repository)
    monkeypatch.setattr(case, "version", lambda name: "contract-probe-version")
    monkeypatch.setattr(case, "implementation", lambda: {"contract-probe.py": "5" * 64})
    native = {name: sha(name.encode()) for name in case.NATIVE_MODULES}
    monkeypatch.setattr(case, "native_source_hashes", lambda: dict(native))

    def repository_file(entry):
        # The closed baseline remains real and read-only; all new test inputs are fake.
        for key in ("protocol", "summary"):
            if entry == case.BASELINE[key]:
                path = original_root / entry["path"]
                assert sha(path.read_bytes()) == entry["sha256"]
                return path
        return original_repo_file(entry)

    monkeypatch.setattr(case, "repo_file", repository_file)
    document = protocol()

    def bound(name, value):
        path = repository / name
        write(path, value)
        return {"path": name, "sha256": sha(path.read_bytes())}

    document["training"]["config"] = bound("config.yaml", {"simulated_config": True})
    document["review_files"] = []
    script = bound("audit.py", {"simulated_audit_code": True})
    document["architecture_script"] = script
    implementations = {"audit_recording_canvas_architecture.py": script["sha256"]}
    for name in (
        "recording_collection",
        "recording_canvas_inputs",
        "recording_source_canvas",
        "recording_canvas_runtime",
        "onnx_detector",
        "training",
    ):
        entry = bound(f"src/maple_vision/{name}.py", {"contract_probe_module": name})
        implementations["maple_vision." + name] = entry["sha256"]
    actual = {
        key: copy.deepcopy(document["collection"][key])
        for key in (
            "manifest_sha256",
            "assignment_sha256",
            "frames",
            "split_frames",
            "class_counts",
        )
    }
    canonical = {"manifest_sha256": "3" * 64, "image_size": 512}
    architecture = {
        "kind": "recording_canvas_candidate_architecture_audit",
        "input_contract": "project_canvas320_v1",
        "input_spec": canvas_input_spec(),
        "implementation_sha256": implementations,
        "primary_native_source_sha256": dict(native),
        "dependencies": {
            "python": case.platform.python_version(),
            **{
                name: document["runtime_versions"][name]
                for name in ("numpy", "torch", "ultralytics")
            },
        },
        "collection_manifest_sha256": actual["manifest_sha256"],
        "assignment_sha256": actual["assignment_sha256"],
        "canonical_input_manifest_sha256": "3" * 64,
        "model_config_sha256": document["training"]["config"]["sha256"],
        "image_size": 512,
        "architecture": {
            "reg_max": 16,
            "nc": 2,
            "output_shape": [1, 6, 20480],
            "anchor_count": 20480,
            "strides": [4.0, 8.0],
        },
        "overall": {"objects": 84, "with_training_unclipped_anchor": 84},
        "evidence_boundaries": {"real_image_model_forwards": 0, "training_attempts": 0},
    }
    document["architecture_audit"] = bound("architecture.json", architecture)
    selected, inventory, references, projections = [], [], [], {}
    for index in range(17):
        rid, split = f"probe_{index:02}", "train" if index < 12 else "val"
        source_hash = next(key for key, value in case.SOURCE_SPLITS.items() if value == split)
        sequences = [0, 1] if index < 2 or index >= 12 else [0]
        frame_count = 10 if split == "train" else 40
        manifest = {
            "source_sha256": source_hash,
            "frame_count": frame_count,
            "session_id": sha(rid.encode()),
            "source_start_frame": 0,
        }
        source = bound(f"sources/{rid}/manifest.json", manifest)
        annotation = bound(f"labels/{rid}.json", {"region": [7, 9, 192, 244]})
        projection = {"reference_id": rid, "contract_only": True}
        projections[rid] = projection
        inventory.append({"reference_id": rid, "recording": str(repository / f"sources/{rid}")})
        selected.extend(
            {
                "reference_id": rid,
                "source_sequence": seq,
                "split": split,
                "region": [7, 9, 192, 244],
            }
            for seq in sequences
        )
        references.append(
            {
                "reference_id": rid,
                "split": split,
                "source_sha256": source_hash,
                "source_manifest": source,
                "annotations": annotation,
                "region": [7, 9, 192, 244],
                "selected_sequences": sequences,
                "frame_count": frame_count,
                "projection_sha256": sha((canonical_json(projection) + "\n").encode()),
            }
        )
    document["references"] = references
    legacy_source = next(key for key, value in case.SOURCE_SPLITS.items() if value == "val")
    legacy_manifest = {
        "source_sha256": legacy_source,
        "source_start_frame": 2220,
        "frame_count": 85,
        "session_id": "a" * 64,
    }
    document["legacy"] = {
        "source_sha256": legacy_source,
        "source_start_frame": 2220,
        "frame_count": 85,
        "anchor": 2231,
        "post_anchor_visible_frames": 48,
        "post_anchor_uncertain_frames": 25,
        "region": [7, 9, 192, 244],
        "source_manifest": bound("sources/legacy/manifest.json", legacy_manifest),
        "candidate_labels": bound("legacy-candidates.json", {"region": [7, 9, 192, 244]}),
        "actor_labels": bound("legacy-actor.json", {"contract_probe": True}),
        "actor_selection": bound("selection.json", {"anchor": {"source_sequence": 2231}}),
    }
    bindings = repository / "bindings.json"
    write(
        bindings,
        {
            "schema_version": 1,
            "kind": "spread_candidate_bindings",
            "references": inventory,
            "legacy_recording": str(repository / "sources/legacy"),
        },
    )
    document["bindings_sha256"] = sha(bindings.read_bytes())
    collection, inputs = repository / "collection", repository / "canonical"
    write(collection / "manifest.json", {"samples": selected})
    inputs.mkdir()
    protocol_path = repository / "contract-probe.json"
    write(protocol_path, document)
    monkeypatch.setattr(case, "validate_recording_collection", lambda path: copy.deepcopy(actual))
    monkeypatch.setattr(
        case, "validate_collection_canvas_inputs", lambda *args: copy.deepcopy(canonical)
    )
    monkeypatch.setattr(case, "_validated_manifest", lambda path: read(path / "manifest.json"))
    monkeypatch.setattr(case, "validate_recording_annotations", lambda *args: None)
    monkeypatch.setattr(
        case,
        "_expected_projection",
        lambda source, rid, purpose: (copy.deepcopy(projections[rid]), {}),
    )
    scoring_sources = []
    monkeypatch.setattr(case, "_scoring_source", lambda *args: scoring_sources.append(args))
    actor_rows = [
        {
            "source_sequence": 2232 + index,
            "review": {"visibility": "visible" if index < 48 else "uncertain"},
        }
        for index in range(73)
    ]
    monkeypatch.setattr(case, "_labels", lambda *args: {"frames": copy.deepcopy(actor_rows)})
    monkeypatch.setattr(case, "_actor_selection_spec", lambda manifest, value: value)
    return SimpleNamespace(
        document=document,
        actual=actual,
        canonical=canonical,
        architecture=architecture,
        native=native,
        args=(collection, inputs, bindings),
        protocol_path=protocol_path,
        repository=repository,
        output=repository.parent / case.OUTPUT,
        scoring_sources=scoring_sources,
    )


def test_check_only_validates_all_registered_windows_without_creating_output_or_models(
    preflight_fixture, monkeypatch
):
    fixture = preflight_fixture

    def forbidden(*args, **kwargs):
        pytest.fail("pure preflight attempted a model, train, export, or input copy")

    for name in (
        "RecordingCanvasDetector",
        "train_recording_collection_yolo",
        "export_canvas_yolo",
        "_copy_recording",
    ):
        monkeypatch.setattr(case, name, forbidden)
    result = case.run(
        *fixture.args, fixture.output, protocol_path=fixture.protocol_path, check_only=True
    )
    assert result["validated"] is True and result["registered_output_absent"] is True
    assert (
        result["model_constructors"]
        == result["training_attempts"]
        == result["real_frame_detect_calls"]
        == 0
    )
    assert len(result["proof"]["references"]) == len(fixture.scoring_sources) == 17
    assert sum(len(row["selected_sequences"]) for row in result["proof"]["references"]) == 24
    assert sum(row["frame_count"] * 2 for row in result["proof"]["references"]) + 85 * 3 == 895
    assert not fixture.output.parent.exists()


@pytest.mark.parametrize(
    "mutation",
    [
        "collection",
        "assignment",
        "declared-count-type",
        "canvas",
        "optimizer-type",
        "native-source",
        "native-key",
        "old-audit",
        "missing-reference",
        "projection",
        "bindings-schema",
        "legacy",
    ],
)
def test_preflight_rejects_rebound_sources_denominators_and_architecture(
    preflight_fixture, mutation
):
    fixture = preflight_fixture
    if mutation == "collection":
        fixture.actual["manifest_sha256"] = "0" * 64
    elif mutation == "assignment":
        fixture.actual["assignment_sha256"] = "0" * 64
    elif mutation == "declared-count-type":
        fixture.document["collection"]["frames"] = 24.0
    elif mutation == "canvas":
        fixture.canonical["manifest_sha256"] = "0" * 64
    elif mutation == "optimizer-type":
        fixture.document["training"]["expected_optimizer_steps"] = 800.0
    elif mutation in {"native-source", "native-key", "old-audit"}:
        if mutation == "native-source":
            fixture.native[next(iter(fixture.native))] = "0" * 64
        elif mutation == "native-key":
            fixture.architecture["primary_native_source_sha256"]["unreviewed.extra"] = "0" * 64
        else:
            fixture.architecture["kind"] = "recording_spread_candidate_architecture_audit"
        path = fixture.repository / "architecture.json"
        write(path, fixture.architecture)
        fixture.document["architecture_audit"]["sha256"] = sha(path.read_bytes())
    elif mutation == "missing-reference":
        fixture.document["references"].pop()
    elif mutation == "projection":
        fixture.document["references"][0]["projection_sha256"] = "0" * 64
    elif mutation == "bindings-schema":
        value = read(fixture.args[2])
        value["schema_version"] = True
        write(fixture.args[2], value)
        fixture.document["bindings_sha256"] = sha(fixture.args[2].read_bytes())
    else:
        fixture.document["legacy"]["post_anchor_visible_frames"] = 60
    write(fixture.protocol_path, fixture.document)
    with pytest.raises(ValueError):
        case.preflight(*fixture.args, fixture.protocol_path)
    assert not fixture.output.parent.exists()


def test_native_audit_hashes_read_exact_files_without_importing_native_code(tmp_path, monkeypatch):
    located = []

    class Distribution:
        def locate_file(self, name):
            located.append(name)
            return tmp_path / name

    expected = {}
    for name in case.NATIVE_MODULES:
        path = tmp_path / (name.replace(".", "/") + ".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = ("raise AssertionError('native code must not be imported') # " + name).encode()
        path.write_bytes(raw)
        expected[name] = sha(raw)
    monkeypatch.setattr(case, "distribution", lambda name: Distribution())
    assert case.native_source_hashes() == expected
    assert set(located) == {name.replace(".", "/") + ".py" for name in case.NATIVE_MODULES}
    assert len(located) == 9
    (tmp_path / located[0]).write_bytes(b"x" * (1024 * 1024 + 1))
    with pytest.raises(ValueError):
        case.native_source_hashes()


@pytest.fixture
def attempt_fixture(tmp_path, monkeypatch):
    repository = tmp_path / "repository"
    repository.mkdir()
    monkeypatch.setattr(case, "ROOT", repository)
    inputs = tuple(tmp_path / name for name in ("collection", "canonical", "bindings.json"))
    for path in inputs[:2]:
        path.mkdir()
    write(inputs[2], {"legacy_recording": str(tmp_path / "legacy")})
    document = protocol()
    document["legacy"] = {"frame_count": 85, "region": [7, 9, 192, 244]}
    protocol_path = repository / "contract-probe.json"
    write(protocol_path, document)
    output = tmp_path / case.OUTPUT
    proof = {"protocol_sha256": "7" * 64, "contract_only": True}
    calls = {"preflight": 0, "train": 0, "export": 0}

    def preflight(*args):
        calls["preflight"] += 1
        return copy.deepcopy(document), [], copy.deepcopy(proof)

    def copied(source, destination):
        destination.mkdir(parents=True)
        (destination / "probe-copy.txt").write_bytes(b"contract probe, not recording pixels")

    def train(collection, destination, config, **settings):
        calls["train"] += 1
        assert settings == {
            name: case.SETTINGS[name]
            for name in (
                "epochs",
                "image_size",
                "batch",
                "nominal_batch_size",
                "seed",
                "threads",
                "input_contract",
            )
        }
        weights = destination / "run/weights"
        weights.mkdir(parents=True)
        for name in ("best", "last"):
            (weights / f"{name}.pt").write_bytes(b"contract-only placeholder, not model weights")
        report = trained_report(document)
        write(destination / "training.json", report)
        return {"must_not_be_used_instead_of_saved_report": True}

    def export(training, destination):
        calls["export"] += 1
        assert training == output / "training"
        raise RuntimeError("independent simulated exporter interruption")

    monkeypatch.setattr(case, "preflight", preflight)
    monkeypatch.setattr(case, "repo_file", lambda entry: repository / "config.yaml")
    monkeypatch.setattr(case, "_copy_recording", copied)
    monkeypatch.setattr(case, "_training_report", lambda report: None)
    monkeypatch.setattr(case, "train_recording_collection_yolo", train)
    monkeypatch.setattr(case, "export_canvas_yolo", export)
    return SimpleNamespace(
        args=(*inputs, output), output=output, protocol_path=protocol_path, proof=proof, calls=calls
    )


def test_export_failure_preserves_saved_training_and_never_allows_second_attempt(attempt_fixture):
    fixture = attempt_fixture
    with pytest.raises(RuntimeError, match="simulated exporter interruption"):
        case.run(*fixture.args, protocol_path=fixture.protocol_path)
    failure = read(fixture.output / "attempt-failure.json")
    assert failure["phase"] == "export"
    assert failure["completed_stages"] == ["prepare", "training"]
    assert failure["real_candidate_training_attempts"] == failure["export_attempts"] == 1
    assert (
        failure["partial_run_preserved"] is True and failure["automatic_retry_permitted"] is False
    )
    for name in ("best", "last"):
        relative = f"training/run/weights/{name}.pt"
        assert failure["files_sha256"][relative] == sha((fixture.output / relative).read_bytes())
    assert not (fixture.output / "summary.json").exists()
    before = dict(fixture.calls)
    for check in (False, True):
        with pytest.raises(FileExistsError):
            case.run(*fixture.args, protocol_path=fixture.protocol_path, check_only=check)
    assert fixture.calls == before


def test_changed_inputs_after_training_stop_before_export(attempt_fixture, monkeypatch):
    fixture, original = attempt_fixture, case.preflight

    def changed(*args):
        result = original(*args)
        if fixture.calls["preflight"] == 3:
            result[2]["protocol_sha256"] = "8" * 64
        return result

    monkeypatch.setattr(case, "preflight", changed)
    with pytest.raises(ValueError, match="changed during the attempt"):
        case.run(*fixture.args, protocol_path=fixture.protocol_path)
    failure = read(fixture.output / "attempt-failure.json")
    assert failure["phase"] == "training" and fixture.calls["export"] == 0
    assert "training/training.json" in failure["files_sha256"]


def test_output_path_cannot_be_changed_to_start_another_attempt(attempt_fixture):
    fixture = attempt_fixture
    with pytest.raises(ValueError, match="only registered attempt"):
        case.run(
            *fixture.args[:-1],
            fixture.output.with_name("second"),
            protocol_path=fixture.protocol_path,
            check_only=True,
        )
    assert fixture.calls == {"preflight": 0, "train": 0, "export": 0}


@pytest.fixture
def canvas_stub(tmp_path, monkeypatch):
    """Run the actual canvas subclass using a Python raw-output stub, never ONNX/YOLO."""
    images = tmp_path / "authored"
    images.mkdir()
    for sequence in range(3):
        Image.new("RGB", (40, 36), (30 + sequence, 70, 110)).save(images / f"{sequence}.png")
    recording = tmp_path / "recording"
    import_recording(
        images,
        recording,
        source_uri="urn:test:canvas-counter-contract",
        permission="self_authored",
        license="self-authored test pixels",
        fps=20,
    )
    envelope = {"model_sha256": "a" * 64, "contract": "project_canvas320_v1"}
    write(tmp_path / "recording-model.json", envelope)
    raw_calls = []

    class RawSession:
        def get_inputs(self):
            return [SimpleNamespace(shape=[1, 3, 512, 512])]

        def run(self, names, feeds):
            raw_calls.append(next(iter(feeds.values())).copy())
            return [np.zeros((1, 6, 1), dtype=np.float32)]

    class AuthoredInterface:
        def __init__(self, *args, confidence_threshold, iou_threshold):
            self.manifest = ModelManifest(
                "a" * 64, ("player", "actor_caption"), 512, 512, "raw_xywh", "authorized_recordings"
            )
            self.loaded_model_sha256 = "a" * 64
            self.confidence_threshold, self.iou_threshold = confidence_threshold, iou_threshold
            self.runtime_settings = {"providers": ["python_contract_stub_no_native_model"]}
            self._session, self._input_name = RawSession(), "images"

    monkeypatch.setattr(
        "maple_vision.recording_canvas_detector.load_canvas_model", lambda *args: envelope
    )
    monkeypatch.setattr("maple_vision.recording_canvas_detector.OnnxDetector", AuthoredInterface)
    detector = RecordingCanvasDetector(
        recording,
        tmp_path / "not-a-model.onnx",
        tmp_path / "recording-model.json",
        region=(3, 4, 23, 24),
    )
    return SimpleNamespace(
        detector=detector,
        frames=list(iter_recording(recording)),
        manifest=read(recording / "manifest.json"),
        raw_calls=raw_calls,
    )


def test_canvas_counter_observes_actual_subclass_once_per_frame_without_changing_identity(
    canvas_stub,
):
    fixture = canvas_stub
    detector = fixture.detector
    assert detector.detect.__func__ is RecordingCanvasDetector.detect
    before = _detector_metadata(detector, include_runtime=True)
    with case.CanvasDetectCounter(detector, fixture.manifest, 3) as counter:
        assert _detector_metadata(detector, include_runtime=True) == before
        for frame in fixture.frames:
            assert detector.detect(frame) == ()
    assert "detect" not in vars(detector)
    assert _detector_metadata(detector, include_runtime=True) == before
    receipt = counter.receipt()
    assert receipt["complete"] is True and receipt["completed_calls"] == len(fixture.raw_calls) == 3
    assert receipt["measurement"] == "RecordingCanvasDetector.detect completed calls"
    assert receipt["global_model_forward_counter"] is False
    assert receipt["training_and_export_zero_probes_included"] is False
    assert [row["frame_rgb_sha256"] for row in receipt["frames"]] == [
        sha(frame.pixels) for frame in fixture.frames
    ]


def test_counter_rejects_repeated_or_excess_call_before_canvas_raw_output(canvas_stub):
    fixture = canvas_stub
    with case.CanvasDetectCounter(fixture.detector, fixture.manifest, 2) as counter:
        for frame in fixture.frames[:2]:
            fixture.detector.detect(frame)
        with pytest.raises(ValueError, match="budget or source sequence"):
            fixture.detector.detect(fixture.frames[2])
    assert len(fixture.raw_calls) == 2
    receipt = counter.receipt()
    assert receipt["complete"] is False and receipt["rejected_before_call"] == 1
    assert receipt["started_calls"] == receipt["completed_calls"] == 2


def test_stage_failure_retains_partial_call_receipt_and_restores_actual_method(
    canvas_stub, monkeypatch, tmp_path
):
    fixture = canvas_stub
    monkeypatch.setattr(case, "_validated_manifest", lambda path: fixture.manifest)
    monkeypatch.setattr(case, "RecordingCanvasDetector", lambda *args, **kwargs: fixture.detector)
    reference = {"recording": tmp_path, "region": [3, 4, 23, 24], "frame_count": 3}
    state = {"detector_calls": {}, "completed_stages": []}

    def interrupted(detector):
        detector.detect(fixture.frames[0])
        raise RuntimeError("independent stage interruption")

    with pytest.raises(RuntimeError, match="independent stage interruption"):
        case._stage("probe/track", reference, tmp_path, protocol(), state, interrupted)
    assert state["detector_calls"]["probe/track"]["completed_calls"] == 1
    assert state["completed_stages"] == [] and "detect" not in vars(fixture.detector)
    with pytest.raises(ValueError, match="cannot be repeated"):
        case._stage("probe/track", reference, tmp_path, protocol(), state, interrupted)
    assert len(fixture.raw_calls) == 1


def test_aggregation_keeps_partial_association_denominators_and_undefined_precision():
    reports = []
    for reviewed, complete, partial, body_fn, caption_fn, pairs in (
        (3, 3, 0, 4, 5, 4),
        (2, 0, 2, 2, 2, 0),
    ):
        reports.append(
            {
                "reviewed_frames": reviewed,
                "class_metrics_on_complete_frames": {
                    name: {"micro": {"tp": 0, "fp": 0, "fn": misses}}
                    for name, misses in (("player", body_fn), ("actor_caption", caption_fn))
                },
                "pair_metrics_on_complete_frames": {
                    "complete_reference_frames": complete,
                    "partial_reference_frames": partial,
                    "reference_pairs": pairs,
                    "proposed_pairs": 0,
                    "correct": 0,
                    "incorrect": 0,
                },
            }
        )
    aggregate = case.aggregate(reports)
    assert aggregate["reviewed_roi_views"] == 5
    assert aggregate["class_metrics_on_complete_frames"]["player"]["micro"] == {
        "tp": 0,
        "fp": 0,
        "fn": 6,
        "precision": None,
        "recall": 0,
    }
    pairs = aggregate["pair_metrics_on_complete_frames"]
    assert (
        pairs["complete_reference_frames"],
        pairs["partial_reference_frames"],
        pairs["reference_pairs"],
    ) == (3, 2, 4)
    assert pairs["precision"] is None and pairs["recall"] == 0
    assert aggregate["identity_verified"] is aggregate["independent_session_evaluation"] is False
    assert case._screening(aggregate, 0.9)["passed"] is False
