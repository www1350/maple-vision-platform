"""Registration, source-bound call accounting, and single-attempt failure oracles."""

import copy
import hashlib
import importlib.util
import json
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from maple_vision.catalog import canonical_json
from maple_vision.contracts import Detection
from maple_vision.evaluation import _detector_metadata
from maple_vision.onnx_detector import ModelManifest
from maple_vision.recording_candidates import RecordingRegionDetector
from maple_vision.recording_tracking import track_recording, verify_recording_tracking
from maple_vision.recordings import import_recording, iter_recording

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify_recording_collection_case.py"
SPEC = importlib.util.spec_from_file_location("registered_collection_case", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
case = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(case)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def protocol():
    return {
        "schema_version": 1,
        "kind": "recording_collection_candidate_protocol",
        "candidate_count": 1,
        "parameter_search_planned": False,
        "post_result_reference_changes_allowed": False,
        "registered_output": "collection-work/source-group-candidate-run",
        "collection": {
            "manifest_sha256": "1" * 64,
            "assignment_sha256": "2" * 64,
            "canonical_input_manifest_sha256": "3" * 64,
            "train_reference_id": "independent_i",
            "val_reference_id": "independent_ii",
            "frames": 36,
            "split_frames": {"train": 30, "val": 6},
            "class_counts": {
                "train": {"player": 60, "actor_caption": 60},
                "val": {"player": 6, "actor_caption": 6},
            },
        },
        "training": {
            "config": "registered-model.yaml",
            "config_sha256": "4" * 64,
            "epochs": 200,
            "image_size": 512,
            "batch": 4,
            "nominal_batch_size": 4,
            "seed": 20261129,
            "threads": 2,
            "input_contract": "project_pil_v1",
            "pretrained": False,
            "optimizer": "AdamW",
            "lr0": 0.001,
            "warmup_epochs": 0,
            "geometric_augmentation": False,
            "color_augmentation": False,
            "checkpoint": "best_validation_fitness_within_fixed_epoch_budget",
            "expected_optimizer_steps": 1600,
        },
        "files": {name: {"path": f"{name}.json", "sha256": "5" * 64} for name in case.FILE_KEYS},
        "projections": {"train_manifest_sha256": "6" * 64, "val_manifest_sha256": "7" * 64},
        "inference": {
            "confidence": 0.25,
            "nms_iou": 0.45,
            "match_iou": 0.5,
            "pairing_config": {
                "schema_version": 1,
                "min_confidence": 0.25,
                "min_vertical_gap": -2.0,
                "max_vertical_gap": 32.0,
                "max_horizontal_center_offset_ratio": 0.75,
            },
            "legacy_anchor": 2231,
        },
        "evaluation": {
            "stage_calls": {
                "train_track": 30,
                "train_benchmark": 30,
                "val_track": 211,
                "val_benchmark": 211,
                "legacy_track": 85,
                "legacy_candidates": 85,
                "legacy_actor": 85,
            },
            "total_calls": 737,
            "screening_minimum": 0.9,
        },
    }


@pytest.mark.parametrize(
    "path,value",
    [
        (("candidate_count",), 2),
        (("parameter_search_planned",), True),
        (("post_result_reference_changes_allowed",), True),
        (("training", "nominal_batch_size"), 64),
        (("training", "epochs"), 201),
        (("training", "pretrained"), 0),
        (("inference", "confidence"), 0.2),
        (("evaluation", "stage_calls", "val_benchmark"), 6),
        (("evaluation", "total_calls"), 532),
        (("collection", "class_counts", "train", "player"), 59),
    ],
)
def test_registration_rejects_changed_budget_selection_or_denominator(path, value):
    document = protocol()
    case._fixed_contract(document)
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        case._fixed_contract(document)


def trained_report(output):
    return {
        "status": "trained",
        "dataset_kind": "recording_detection_collection",
        "dataset_manifest_sha256": "1" * 64,
        "assignment_sha256": "2" * 64,
        "derived_inputs": {"manifest_sha256": "3" * 64},
        "independent_session_evaluation": False,
        "weights": str(output / "run/weights/best.pt"),
        "weights_sha256": hashlib.sha256(b"best synthetic checkpoint").hexdigest(),
        "metrics_validation_split": {"native_fixture_metric": 0.1},
        "training_progress": {
            "complete": True,
            "epochs_completed": 200,
            "optimizer_steps": 1600,
            "microbatches_started": 1600,
            "microbatches_completed": 1600,
            "ema_updates": 1600,
            "adamw_step_min": 1600,
            "adamw_step_max": 1600,
            "train_images": 30,
            "loader_batch_size": 4,
            "accumulate": 1,
        },
        "input_pipeline": {
            "complete": True,
            "derived_manifest_sha256": "3" * 64,
            "stages": {
                "train": {"images": 6000},
                "epoch_validation": {"images": 1200},
                "final_validation": {"images": 6},
            },
        },
    }


@pytest.mark.parametrize("changed", ["optimizer", "derived", "final_validation"])
def test_training_receipt_checks_actual_updates_and_canonical_coverage(tmp_path, changed):
    trained = trained_report(tmp_path)
    case._verify_training(trained, protocol())
    if changed == "optimizer":
        trained["training_progress"]["adamw_step_min"] = 1599
    elif changed == "derived":
        trained["derived_inputs"]["manifest_sha256"] = "a" * 64
    else:
        trained["input_pipeline"]["stages"]["final_validation"]["images"] = 0
    with pytest.raises(ValueError):
        case._verify_training(trained, protocol())


@pytest.fixture
def registered_attempt(tmp_path, monkeypatch):
    repository = tmp_path / "repository"
    repository.mkdir()
    monkeypatch.setattr(case, "ROOT", repository)
    inputs = [tmp_path / name for name in ("collection", "canonical", "raw-i", "raw-ii.mp4")]
    for path in inputs[:3]:
        path.mkdir()
    inputs[-1].write_bytes(b"independent private source placeholder")
    protocol_path = repository / "protocol.json"
    document = protocol()
    write(protocol_path, document)
    output = tmp_path / "collection-work/source-group-candidate-run"
    proof = {"protocol_sha256": "8" * 64, "source_ii_video_sha256": "9" * 64}
    calls = {"preflight": 0, "train": 0, "export": 0, "evaluate": 0}

    def preflight(*args):
        calls["preflight"] += 1
        return copy.deepcopy(document), {}, copy.deepcopy(proof)

    def train(collection, destination, config, **settings):
        calls["train"] += 1
        assert read(output / "attempt-start.json")["real_candidate_training_attempts"] == 0
        assert collection == inputs[0]
        assert config == repository / "registered-model.yaml"
        assert settings == {
            "epochs": 200,
            "image_size": 512,
            "batch": 4,
            "seed": 20261129,
            "threads": 2,
            "nominal_batch_size": 4,
        }
        weights = destination / "run/weights"
        weights.mkdir(parents=True)
        (weights / "best.pt").write_bytes(b"best synthetic checkpoint")
        (weights / "last.pt").write_bytes(b"last synthetic checkpoint")
        result = trained_report(destination)
        write(destination / "training.json", result)
        return result

    monkeypatch.setattr(case, "_preflight", preflight)
    monkeypatch.setattr(case, "_prepare", lambda *args: {})
    monkeypatch.setattr(case, "train_recording_collection_yolo", train)
    return SimpleNamespace(
        args=(*inputs, output),
        protocol_path=protocol_path,
        output=output,
        calls=calls,
        proof=proof,
    )


def test_read_only_preflight_does_not_claim_or_start_attempt(registered_attempt, monkeypatch):
    attempt = registered_attempt

    def forbidden(*args, **kwargs):
        pytest.fail("read-only preflight reached a model, training, or output preparation")

    for name in ("_prepare", "RecordingRegionDetector", "train_recording_collection_yolo"):
        monkeypatch.setattr(case, name, forbidden)
    result = case.check(*attempt.args, protocol_path=attempt.protocol_path)
    assert result["validated"] is True
    assert result["registered_output_absent"] is True
    assert result["proof"] == attempt.proof
    assert result["model_constructors"] == result["training_attempts"] == 0
    assert result["real_frame_detect_calls"] == 0
    assert not attempt.output.parent.exists()


def test_output_path_cannot_be_changed_to_retry(registered_attempt):
    attempt = registered_attempt
    with pytest.raises(ValueError, match="single registered attempt"):
        case.check(
            *attempt.args[:-1],
            attempt.output.with_name("second-attempt"),
            protocol_path=attempt.protocol_path,
        )
    assert attempt.calls["preflight"] == 0
    assert not attempt.output.exists()


def test_export_failure_preserves_training_and_blocks_second_attempt(
    registered_attempt, monkeypatch
):
    attempt = registered_attempt

    def fail_export(weights, output, **settings):
        attempt.calls["export"] += 1
        assert weights == attempt.output / "training/run/weights/best.pt"
        assert settings == {"image_size": 512, "scope": "authorized_recordings"}
        raise RuntimeError("independent exporter interruption")

    monkeypatch.setattr(case, "export_yolo", fail_export)
    with pytest.raises(RuntimeError, match="independent exporter interruption"):
        case.run(*attempt.args, protocol_path=attempt.protocol_path)
    failure = read(attempt.output / "attempt-failure.json")
    assert failure["phase"] == "export"
    assert failure["completed_stages"] == ["prepare", "training"]
    assert failure["real_candidate_training_attempts"] == failure["export_attempts"] == 1
    assert failure["detector_calls"] == {}
    assert failure["partial_run_preserved"] is True
    assert failure["automatic_retry_permitted"] is False
    assert failure["proof"] == attempt.proof
    for name in ("best", "last"):
        relative = f"training/run/weights/{name}.pt"
        assert (attempt.output / relative).read_bytes() == f"{name} synthetic checkpoint".encode()
        assert (
            failure["files_sha256"][relative]
            == hashlib.sha256((attempt.output / relative).read_bytes()).hexdigest()
        )
    assert not (attempt.output / "summary.json").exists()
    assert not (attempt.output / "training-receipt.json").exists()
    before = dict(attempt.calls)
    with pytest.raises(FileExistsError):
        case.run(*attempt.args, protocol_path=attempt.protocol_path)
    with pytest.raises(FileExistsError):
        case.check(*attempt.args, protocol_path=attempt.protocol_path)
    assert attempt.calls == before


def test_changed_input_after_training_stops_before_export(registered_attempt, monkeypatch):
    attempt = registered_attempt
    original = case._preflight

    def changed_preflight(*args):
        document, files, proof = original(*args)
        if attempt.calls["preflight"] >= 3:
            proof["source_ii_video_sha256"] = "a" * 64
        return document, files, proof

    def forbidden_export(*args, **kwargs):
        pytest.fail("changed source reached export")

    monkeypatch.setattr(case, "_preflight", changed_preflight)
    monkeypatch.setattr(case, "export_yolo", forbidden_export)
    with pytest.raises(ValueError, match="changed during attempt"):
        case.run(*attempt.args, protocol_path=attempt.protocol_path)
    failure = read(attempt.output / "attempt-failure.json")
    assert failure["phase"] == "training"
    assert failure["completed_stages"] == ["prepare", "training"]
    assert failure["real_candidate_training_attempts"] == 1
    assert failure["export_attempts"] == 0
    assert "training/run/weights/best.pt" in failure["files_sha256"]


def test_completed_attempt_keeps_native_metric_separate_and_never_promotes(
    registered_attempt, monkeypatch
):
    attempt = registered_attempt

    def export(weights, output, **settings):
        attempt.calls["export"] += 1
        output.mkdir()
        (output / "model.onnx").write_bytes(b"synthetic exported graph")
        return {
            "scope": "authorized_recordings",
            "input_shape": [1, 3, 512, 512],
            "output_shape": [1, 6, 20480],
            "class_names": ["player", "actor_caption"],
            "weights_sha256": hashlib.sha256(weights.read_bytes()).hexdigest(),
            "model_sha256": hashlib.sha256((output / "model.onnx").read_bytes()).hexdigest(),
        }

    def evaluate(document, files, collection, paths, output, state):
        attempt.calls["evaluate"] += 1
        assert (output / "training-receipt.json").is_file()
        assert state["completed_stages"] == ["prepare", "training", "export"]
        return {"development_screening": {"passed": False}}

    monkeypatch.setattr(case, "export_yolo", export)
    monkeypatch.setattr(case, "_evaluate", evaluate)
    result = case.run(*attempt.args, protocol_path=attempt.protocol_path)
    assert result["status"] == "completed"
    assert result["development_screening"]["passed"] is False
    assert result["deployment_promoted"] is False
    assert result["independent_session_evaluation"] is False
    assert result["native_validation_is_project_screening"] is False
    assert result["native_validation_metrics"] == {"native_fixture_metric": 0.1}
    assert attempt.calls["train"] == attempt.calls["export"] == attempt.calls["evaluate"] == 1
    assert read(attempt.output / "summary.json") == result
    assert not (attempt.output / "attempt-failure.json").exists()


@pytest.fixture
def recording(tmp_path):
    images = tmp_path / "authored-pixels"
    images.mkdir()
    for index in range(3):
        Image.new("RGB", (48, 40), (80 + index * 20, 30, 90)).save(images / f"{index}.png")
    path = tmp_path / "recording"
    import_recording(
        images,
        path,
        source_uri="urn:test:single-attempt-call-counter",
        permission="self_authored",
        license="CC0 authored pixels",
        fps=20,
    )
    return SimpleNamespace(
        path=path, manifest=read(path / "manifest.json"), frames=list(iter_recording(path))
    )


@pytest.fixture
def authored_detector(recording, tmp_path, monkeypatch):
    seen = []

    class AuthoredOnnx:
        def __init__(self, model, manifest, *, confidence_threshold, iou_threshold):
            self.manifest = ModelManifest(
                "b" * 64, ("player", "actor_caption"), 32, 32, "raw_xywh", "authorized_recordings"
            )
            self.loaded_model_sha256 = "b" * 64
            self.confidence_threshold = confidence_threshold
            self.iou_threshold = iou_threshold
            self.runtime_settings = {"providers": ["authored-interface-probe"]}

        def detect(self, frame):
            seen.append(frame.sequence)
            assert (frame.width, frame.height) == (32, 32)
            return (Detection("player", (4, 4, 12, 16), 0.95),)

    monkeypatch.setattr("maple_vision.recording_candidates.OnnxDetector", AuthoredOnnx)
    detector = RecordingRegionDetector(
        recording.path, tmp_path / "unused.onnx", tmp_path / "unused.json", region=(8, 4, 40, 36)
    )
    return SimpleNamespace(detector=detector, seen=seen)


def test_counter_retains_base_metadata_and_rejects_extra_call_before_inference(
    recording, authored_detector
):
    detector = authored_detector.detector
    metadata = _detector_metadata(detector, include_runtime=True)
    with case.DetectCounter(detector, recording.manifest, 2) as counter:
        assert _detector_metadata(detector, include_runtime=True) == metadata
        for frame in recording.frames[:2]:
            predictions = detector.detect(frame)
            assert predictions[0].bbox == (12, 8, 20, 20)
        with pytest.raises(ValueError, match="budget or source sequence"):
            detector.detect(recording.frames[2])
    assert authored_detector.seen == [0, 1]
    assert "detect" not in vars(detector)
    assert _detector_metadata(detector, include_runtime=True) == metadata
    receipt = counter.receipt()
    assert receipt["measurement"] == "RecordingRegionDetector.detect completed calls"
    assert receipt["completed_calls"] == receipt["started_calls"] == 2
    assert receipt["rejected_before_call"] == 1
    assert receipt["failed_calls"] == 0
    assert receipt["complete"] is False
    assert receipt["global_model_forward_counter"] is False
    assert [row["frame_rgb_sha256"] for row in receipt["frames"]] == [
        hashlib.sha256(frame.pixels).hexdigest() for frame in recording.frames[:2]
    ]


def test_counter_keeps_source_check_and_restores_method_after_underlying_failure(
    recording, authored_detector
):
    detector = authored_detector.detector
    original = detector.detect
    object.__setattr__(detector, "detect", original)
    corrupted = replace(recording.frames[1], pixels=b"\0" * len(recording.frames[1].pixels))
    with pytest.raises(ValueError, match="bound recording"):
        with case.DetectCounter(detector, recording.manifest, 3) as counter:
            detector.detect(recording.frames[0])
            detector.detect(corrupted)
    assert vars(detector)["detect"] is original
    assert authored_detector.seen == [0]
    receipt = counter.receipt()
    assert (receipt["started_calls"], receipt["completed_calls"], receipt["failed_calls"]) == (
        2,
        1,
        1,
    )
    assert receipt["complete"] is False


def test_native_counter_trace_reverifies_with_an_ordinary_unwrapped_detector(recording, tmp_path):
    onnx = pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")
    values = np.array([[[4, 4, 12, 16, 0.95, 0], [2, 18, 14, 21, 0.9, 1]]], dtype=np.float32)
    graph = onnx.helper.make_graph(
        [
            onnx.helper.make_node(
                "Constant", [], ["detections"], value=onnx.numpy_helper.from_array(values)
            )
        ],
        "independently-authored-call-counter",
        [onnx.helper.make_tensor_value_info("images", onnx.TensorProto.FLOAT, [1, 3, 32, 32])],
        [onnx.helper.make_tensor_value_info("detections", onnx.TensorProto.FLOAT, [1, 2, 6])],
    )
    model = tmp_path / "authored.onnx"
    onnx.save_model(
        onnx.helper.make_model(
            graph, opset_imports=[onnx.helper.make_opsetid("", 17)], ir_version=9
        ),
        model,
    )
    model_manifest = tmp_path / "model-manifest.json"
    write(
        model_manifest,
        asdict(
            ModelManifest(
                hashlib.sha256(model.read_bytes()).hexdigest(),
                ("player", "actor_caption"),
                32,
                32,
                "end2end_xyxy",
                "authorized_recordings",
            )
        ),
    )

    def fresh():
        return RecordingRegionDetector(recording.path, model, model_manifest, region=(8, 4, 40, 36))

    detector = fresh()
    with case.DetectCounter(detector, recording.manifest, 3) as counter:
        track_recording(recording.path, tmp_path / "trace", detector, preview_max_frames=3)
    assert counter.receipt()["complete"] is True
    assert [row["detections"] for row in counter.receipt()["frames"]] == [2, 2, 2]
    verified = verify_recording_tracking(recording.path, tmp_path / "trace", fresh())
    assert verified["verified"] is True


def validation_metrics():
    return {
        "class_metrics_on_complete_frames": {
            "player": {"micro": {"precision": 0.9, "recall": 0.9}},
            "actor_caption": {"micro": {"precision": 0.9, "recall": 0.9}},
        },
        "pair_metrics_on_complete_frames": {"precision": 0.9, "recall": 0.9},
    }


@pytest.mark.parametrize("bad", [None, 0.89999, True, float("nan"), float("inf")])
def test_screening_requires_defined_finite_scores_for_all_six_checks(bad):
    complete = case._screening(validation_metrics())
    assert complete["passed"] is True
    assert len(complete["checks"]) == 6
    assert complete["deployment_promoted"] is False
    assert complete["identity_acceptance_established"] is False
    assert complete["independent_session_evaluation"] is False
    for category in ("player", "actor_caption", "complete_pairs"):
        for metric in ("precision", "recall"):
            metrics = validation_metrics()
            target = (
                metrics["pair_metrics_on_complete_frames"]
                if category == "complete_pairs"
                else metrics["class_metrics_on_complete_frames"][category]["micro"]
            )
            target[metric] = bad
            result = case._screening(metrics)
            assert result["passed"] is False
            assert result["checks"][f"{category}/{metric}"]["passed"] is False


def test_evaluation_preserves_whole_windows_and_caps_only_preview(tmp_path, monkeypatch):
    output = tmp_path / "attempt"
    output.mkdir()
    paths = {f"{split}_recording": tmp_path / split for split in ("train", "val", "legacy")}
    paths.update(
        {f"{split}_projection": tmp_path / f"{split}-projection" for split in ("train", "val")}
    )
    files = {}
    for key in ("source_i_annotations", "source_ii_training_annotations", "candidate_labels"):
        files[key] = tmp_path / f"{key}.json"
        write(files[key], {"region": [8, 4, 40, 36]})
    files["legacy_actor_selection"] = tmp_path / "selection.json"
    files["legacy_actor_labels"] = tmp_path / "actor-labels.json"
    selection = {"frozen_selection": "independent-legacy-oracle"}
    write(files["legacy_actor_selection"], selection)
    state = {"detector_calls": {}, "completed_stages": []}
    observed = []
    preview = {}

    def stage(name, recording, region, destination, document, status, action):
        observed.append(name)
        result = action(object())
        status["detector_calls"][name] = {
            "completed_calls": document["evaluation"]["stage_calls"][name]
        }
        return result

    def tracking(recording, replay, detector, **kwargs):
        preview[recording.name] = kwargs
        assert 2 <= kwargs["preview_max_frames"] <= 120

    def benchmark(recording, replay, labels, collection, projection, report, detector, **kwargs):
        assert kwargs["iou_threshold"] == 0.5
        assert kwargs["pairing_config"].to_dict() == protocol()["inference"]["pairing_config"]
        return {**validation_metrics(), "reviewed_frames": 30 if recording.name == "train" else 6}

    monkeypatch.setattr(case, "_stage", stage)
    monkeypatch.setattr(case, "track_recording", tracking)
    monkeypatch.setattr(case, "benchmark_recording_assigned_candidates", benchmark)
    monkeypatch.setattr(
        case, "benchmark_recording_candidates", lambda *args, **kwargs: {"scope": "partial"}
    )
    monkeypatch.setattr(
        case,
        "benchmark_actor_recording",
        lambda *args, **kwargs: {
            "diagnostics": [
                {
                    "source_sequence": 2232 + index,
                    "reference_visibility": "visible" if index < 48 else "uncertain",
                    "outcome": "correct_target" if index < 48 else "uncertain",
                }
                for index in range(73)
            ]
        },
    )
    result = case._evaluate(protocol(), files, tmp_path / "collection", paths, output, state)
    assert observed == [
        "train_track",
        "train_benchmark",
        "val_track",
        "val_benchmark",
        "legacy_track",
        "legacy_candidates",
        "legacy_actor",
    ]
    assert preview["train"] == {"preview_stride": 1, "preview_max_frames": 30}
    assert preview["val"] == {"preview_stride": 2, "preview_max_frames": 120}
    assert preview["legacy"] == {
        "preview_stride": 1,
        "preview_max_frames": 85,
        "actor_selection": selection,
    }
    assert result["post_export_real_frame_detect_calls"] == 737
    assert result["legacy_actor"]["visible_reference_frames"] == 48
    assert result["legacy_actor"]["uncertain_reference_frames"] == 25
    assert result["legacy_partial_candidates"] == {"scope": "partial"}
    assert result["deployment_promoted"] is False
    assert result["full_scene_accuracy_established"] is False
    assert result["identity_during_uncertainty_established"] is False
