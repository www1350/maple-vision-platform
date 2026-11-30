"""Explicit canvas CLI routing; these tests never instantiate a native model."""

import json
from pathlib import Path

import pytest

from maple_vision.cli import main


@pytest.mark.parametrize(
    "arguments,target,expected",
    [
        (
            ["recording", "materialize-canvas-inputs", "collection", "--output", "canvas"],
            "maple_vision.recording_canvas_inputs.materialize_collection_canvas_inputs",
            (Path("collection"), Path("canvas")),
        ),
        (
            ["recording", "check-canvas-inputs", "collection", "canvas"],
            "maple_vision.recording_canvas_inputs.validate_collection_canvas_inputs",
            (Path("collection"), Path("canvas")),
        ),
        (
            ["model", "export-recording-canvas", "training", "--output", "bundle"],
            "maple_vision.recording_canvas_model.export_canvas_yolo",
            (Path("training"), Path("bundle")),
        ),
    ],
)
def test_canvas_artifact_commands_route_exact_paths(
    monkeypatch, capsys, arguments, target, expected
):
    calls = []

    def operation(*args, **kwargs):
        calls.append((args, kwargs))
        return {"mock_routing": True}

    monkeypatch.setattr(target, operation)
    assert main(arguments) == 0
    assert calls == [(expected, {})]
    assert json.loads(capsys.readouterr().out) == {"mock_routing": True}


@pytest.mark.parametrize(
    "contract", [None, "project_canvas320_v1", "project_canvas320_position_v1"]
)
def test_collection_training_requires_explicit_new_contract_and_retains_old_default(
    monkeypatch, capsys, contract
):
    calls = []

    def operation(*args, **kwargs):
        calls.append((args, kwargs))
        return {"mock_routing": True}

    monkeypatch.setattr(
        "maple_vision.recording_training.train_recording_collection_yolo", operation
    )
    arguments = [
        "model",
        "train-recording-collection",
        "collection",
        "--config",
        "tiny.yaml",
        "--output",
        "training",
        "--image-size",
        "512",
    ]
    if contract:
        arguments += ["--input-contract", contract]
    assert main(arguments) == 0
    args, kwargs = calls[0]
    assert args == (Path("collection"), Path("training"), Path("tiny.yaml"))
    assert kwargs["image_size"] == 512
    if contract:
        assert kwargs["input_contract"] == contract
    else:
        assert "input_contract" not in kwargs
    assert json.loads(capsys.readouterr().out) == {"mock_routing": True}


@pytest.mark.parametrize(
    "operation,target,extra",
    [
        ("track", "maple_vision.recording_tracking.track_recording", ["--output", "replay"]),
        (
            "verify-tracking",
            "maple_vision.recording_tracking.verify_recording_tracking",
            ["replay"],
        ),
        (
            "benchmark-candidates",
            "maple_vision.recording_candidate_evaluation.benchmark_recording_candidates",
            ["replay", "--labels", "labels.json", "--output", "report.json"],
        ),
        (
            "benchmark-actor",
            "maple_vision.recording_actor_evaluation.benchmark_actor_recording",
            ["replay", "--labels", "labels.json", "--output", "report.json"],
        ),
        (
            "benchmark-movement",
            "maple_vision.recording_movement_evaluation.benchmark_movement_recording",
            ["replay", "--labels", "labels.json", "--output", "report.json"],
        ),
        (
            "benchmark-assigned-candidates",
            "maple_vision.recording_reference_projection.benchmark_recording_assigned_candidates",
            [
                "replay",
                "--labels",
                "labels.json",
                "--collection",
                "collection",
                "--projection",
                "projection",
                "--output",
                "report.json",
            ],
        ),
    ],
)
@pytest.mark.parametrize("contract", ["project_canvas320_v1", "project_canvas320_position_v1"])
def test_recording_commands_use_explicit_canvas_detector_without_passing_labels_to_it(
    monkeypatch, capsys, operation, target, extra, contract
):
    detector = object()
    builds, calls = [], []

    def construct(*args, **kwargs):
        builds.append((args, kwargs))
        return detector

    def run(*args, **kwargs):
        calls.append((args, kwargs))
        return {"mock_routing": True}

    def wrong_path(*args, **kwargs):
        pytest.fail("explicit canvas route constructed a legacy detector")

    adapter = (
        "RecordingPositionCanvasDetector"
        if contract == "project_canvas320_position_v1"
        else "RecordingCanvasDetector"
    )
    monkeypatch.setattr(f"maple_vision.recording_canvas_detector.{adapter}", construct)
    monkeypatch.setattr(
        "maple_vision.recording_candidates.RecordingRegionDetector.__init__", wrong_path
    )
    monkeypatch.setattr("maple_vision.onnx_detector.OnnxDetector.__init__", wrong_path)
    monkeypatch.setattr(target, run)
    arguments = [
        "recording",
        operation,
        "source",
        *extra,
        "--model",
        "bundle/model.onnx",
        "--manifest",
        "bundle/recording-model.json",
        "--detector-region",
        "7",
        "9",
        "192",
        "244",
        "--input-contract",
        contract,
    ]
    assert main(arguments) == 0
    assert builds == [
        (
            (Path("source"), Path("bundle/model.onnx"), Path("bundle/recording-model.json")),
            {"region": (7, 9, 192, 244)},
        )
    ]
    assert calls[0][0][0] == Path("source")
    assert calls[0][1]["detector"] is detector
    assert json.loads(capsys.readouterr().out) == {"mock_routing": True}


def test_canvas_contract_without_explicit_roi_fails_before_detector_construction(
    monkeypatch, capsys
):
    def forbidden(*args, **kwargs):
        pytest.fail("canvas route without an observed ROI reached a native detector")

    monkeypatch.setattr("maple_vision.recording_canvas_detector.RecordingCanvasDetector", forbidden)
    monkeypatch.setattr("maple_vision.onnx_detector.OnnxDetector.__init__", forbidden)
    assert (
        main(
            [
                "recording",
                "track",
                "source",
                "--output",
                "replay",
                "--model",
                "bundle/model.onnx",
                "--manifest",
                "bundle/recording-model.json",
                "--input-contract",
                "project_canvas320_v1",
            ]
        )
        == 2
    )
    assert "requires --detector-region" in capsys.readouterr().err
