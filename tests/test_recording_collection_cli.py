"""Public entry points preserve explicit source assignments and training mode."""

import json

import pytest
from test_recording_collection import collection_case

from maple_vision.cli import main


def test_public_collection_and_projection_commands_preserve_originals(tmp_path, capsys):
    case = collection_case(tmp_path, dataset_val=True)
    originals = {
        path: path.read_bytes()
        for reference in case["references"].values()
        for path in (reference["annotations"], reference["recording"] / "manifest.json")
    }
    collection, projection = tmp_path / "collected", tmp_path / "projected"
    assert (
        main(
            [
                "recording",
                "collection",
                str(case["assignment"]),
                "--bindings",
                str(case["bindings"]),
                "--output",
                str(collection),
            ]
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    assert created["split_frames"] == {"train": 2, "val": 2}
    assert created["independent_session_evaluation"] is False
    assert main(["recording", "check-collection", str(collection)]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked["manifest_sha256"] == created["manifest_sha256"]
    assert (
        main(
            [
                "recording",
                "project-reference",
                str(collection),
                "--reference-id",
                "second",
                "--output",
                str(projection),
            ]
        )
        == 0
    )
    projected = json.loads(capsys.readouterr().out)
    assert projected["selected_source_sequences"] == [0, 1]
    assert projected["purpose"] == "development_validation"
    assert main(["recording", "check-projection", str(collection), str(projection)]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["projected_annotations_sha256"] == projected["projected_annotations_sha256"]
    assert main(["recording", "check-dataset", str(collection)]) == 2
    assert "error:" in capsys.readouterr().err
    assert (
        main(
            [
                "recording",
                "project-reference",
                str(collection),
                "--reference-id",
                "first",
                "--output",
                str(tmp_path / "wrong-purpose"),
            ]
        )
        == 2
    )
    assert not (tmp_path / "wrong-purpose").exists()
    assert "error:" in capsys.readouterr().err
    assert all(path.read_bytes() == raw for path, raw in originals.items())


def test_collection_training_cli_keeps_fixed_project_mode_and_explicit_budget(
    tmp_path, monkeypatch, capsys
):
    observed = {}

    def trainer(*args, **kwargs):
        observed.update(args=args, kwargs=kwargs)
        return {"status": "test-only"}

    monkeypatch.setattr("maple_vision.recording_training.train_recording_collection_yolo", trainer)
    arguments = [
        "model",
        "train-recording-collection",
        str(tmp_path / "collection"),
        "--output",
        str(tmp_path / "training"),
        "--config",
        str(tmp_path / "model.yaml"),
        "--epochs",
        "2",
        "--image-size",
        "64",
        "--batch",
        "4",
        "--nominal-batch-size",
        "4",
        "--seed",
        "17",
        "--threads",
        "1",
    ]
    assert main(arguments) == 0
    assert observed["args"] == (
        tmp_path / "collection",
        tmp_path / "training",
        tmp_path / "model.yaml",
    )
    assert observed["kwargs"] == {
        "epochs": 2,
        "image_size": 64,
        "batch": 4,
        "nominal_batch_size": 4,
        "seed": 17,
        "threads": 1,
    }
    assert json.loads(capsys.readouterr().out) == {"status": "test-only"}
    with pytest.raises(SystemExit) as error:
        main([*arguments, "--input-contract", "native"])
    assert error.value.code == 2


def test_assigned_benchmark_cli_binds_original_labels_collection_and_projection(
    tmp_path, monkeypatch, capsys
):
    observed = {}

    def detector(*args, **kwargs):
        observed["region"] = kwargs["region"]
        return None

    def benchmark(*args, **kwargs):
        observed.update(args=args, kwargs=kwargs)
        return {"status": "test-only"}

    monkeypatch.setattr("maple_vision.recording_candidates.RecordingRegionDetector", detector)
    monkeypatch.setattr(
        "maple_vision.recording_reference_projection.benchmark_recording_assigned_candidates",
        benchmark,
    )
    paths = [
        tmp_path / name
        for name in (
            "recording",
            "replay",
            "original.json",
            "collection",
            "projection",
            "result.json",
        )
    ]
    assert (
        main(
            [
                "recording",
                "benchmark-assigned-candidates",
                str(paths[0]),
                str(paths[1]),
                "--labels",
                str(paths[2]),
                "--collection",
                str(paths[3]),
                "--projection",
                str(paths[4]),
                "--output",
                str(paths[5]),
                "--model",
                str(tmp_path / "model.onnx"),
                "--manifest",
                str(tmp_path / "model.json"),
                "--detector-region",
                "8",
                "4",
                "40",
                "36",
                "--iou-threshold",
                "0.6",
            ]
        )
        == 0
    )
    assert observed["args"] == tuple(paths)
    assert observed["region"] == (8, 4, 40, 36)
    assert observed["kwargs"] == {"detector": None, "iou_threshold": 0.6}
    assert json.loads(capsys.readouterr().out) == {"status": "test-only"}
