"""One opt-in self-authored native run with independent pixel/target witnesses.

This is an engineering test, not an experiment on authorized gameplay and not
evidence of detection or identity quality. A failed export must reuse a completed
training directory when diagnosed locally; it does not authorize another fit.
"""

import hashlib
import importlib
import json
import os
import shutil
from collections import Counter
from functools import wraps
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from test_recording_canvas_inputs import REGIONS, canvas_case, files

from maple_vision.catalog import canonical_json
from maple_vision.recording_collection import validate_recording_collection
from maple_vision.recording_training import train_recording_collection_yolo
from maple_vision.training import _offline_runtime

NATIVE = pytest.mark.skipif(
    os.environ.get("MAPLE_TRAINING_SMOKE") != "1",
    reason="opt-in single self-authored canvas training/export/recording contract smoke",
)
STAGES = ("train", "epoch_validation", "final_validation")


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _json(path, value):
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def _tensor(rgb):
    return np.ascontiguousarray(rgb.transpose(2, 0, 1), dtype=np.float32) / np.float32(255)


def _raw_oracle(path, region):
    """Independent native-pixel paste and a single Pillow resize, no production helper."""
    with Image.open(path) as original:
        pixels = np.array(original.convert("RGB"), copy=True)
    x1, y1, x2, y2 = region
    width, height = x2 - x1, y2 - y1
    left, top = (320 - width) // 2, (320 - height) // 2
    canvas = np.full((320, 320, 3), 114, dtype=np.uint8)
    canvas[top : top + height, left : left + width] = pixels[y1:y2, x1:x2]
    return np.asarray(Image.fromarray(canvas).resize((512, 512), Image.Resampling.BILINEAR))


def _exercise_export_and_tracking(tmp_path, training, monkeypatch):
    """A separately callable post-training phase lets local repairs reuse one fit."""
    import onnxruntime

    from maple_vision.onnx_detector import ModelManifest
    from maple_vision.recording_canvas_detector import RecordingCanvasDetector
    from maple_vision.recording_canvas_model import export_canvas_yolo, load_canvas_model
    from maple_vision.recording_tracking import track_recording, verify_recording_tracking
    from maple_vision.recordings import iter_recording
    from maple_vision.scene import ImageFrame

    original_run = onnxruntime.InferenceSession.run
    phase = {"value": "export"}
    observed = {"export": [], "tracking": [], "reinference": []}
    expected = {}
    for index, region in enumerate(REGIONS):
        for sequence in range(3):
            path = tmp_path / f"source_{index}/pngs/{sequence:04}.png"
            expected[f"source_{index}:{sequence}"] = _tensor(_raw_oracle(path, region))

    @wraps(original_run)
    def actual_onnx_input(session, output_names, input_feed, *args, **kwargs):
        assert len(input_feed) == 1
        tensor = next(iter(input_feed.values()))
        assert tensor.dtype == np.float32 and tensor.shape == (1, 3, 512, 512)
        if phase["value"] == "export":
            assert not tensor.any(), "the export smoke input changed from its documented zeros"
            identity = "export_zero_tensor"
        else:
            matches = [key for key, value in expected.items() if np.array_equal(value, tensor[0])]
            assert len(matches) == 1, "ORT received pixels different from the independent oracle"
            identity = matches[0]
        observed[phase["value"]].append(
            {"sample": identity, "float32_chw_sha256": _sha(tensor[0].tobytes())}
        )
        return original_run(session, output_names, input_feed, *args, **kwargs)

    with monkeypatch.context() as post_patch:
        post_patch.setattr(onnxruntime.InferenceSession, "run", actual_onnx_input)
        bundle = tmp_path / "canvas-model"
        exported = export_canvas_yolo(training, bundle)
        assert exported["manifest"] == str(bundle / "recording-model.json")
        assert exported["model"] == str(bundle / "model.onnx")
        assert set(files(bundle)) == {
            "model.onnx",
            "onnx-manifest.json",
            "training.json",
            "export.json",
            "recording-model.json",
        }
        before_bundle = files(bundle)
        envelope = load_canvas_model(bundle / "model.onnx", bundle / "recording-model.json")
        assert envelope["contract"] == "project_canvas320_v1"
        assert files(bundle) == before_bundle
        with pytest.raises(ValueError):
            ModelManifest.load(bundle / "recording-model.json")

        tracking_receipts = []
        for index, region in enumerate(REGIONS):
            recording = tmp_path / f"source_{index}/recording"
            replay = tmp_path / f"source_{index}/canvas-tracking"
            phase["value"] = "tracking"
            detector = RecordingCanvasDetector(
                recording,
                bundle / "model.onnx",
                bundle / "recording-model.json",
                region=tuple(region),
            )
            metadata = detector.identity_metadata
            assert metadata["outside_region_observed"] is False
            assert metadata["identity_verified"] is False
            assert metadata["canvas_transform"]["effective_pad_x"] == (
                107.2 if index == 0 else 99.2
            )
            assert metadata["recording_model_contract"] == envelope
            frames = list(iter_recording(recording))
            wrong = ImageFrame(
                frames[0].sequence,
                frames[0].timestamp_ms,
                frames[0].width,
                frames[0].height,
                bytes([frames[0].pixels[0] ^ 1]) + frames[0].pixels[1:],
            )
            calls_before = len(observed["tracking"])
            with pytest.raises(ValueError, match="bound recording"):
                detector.detect(wrong)
            assert len(observed["tracking"]) == calls_before
            report = track_recording(
                recording, replay, detector, preview_stride=1, preview_max_frames=3
            )
            rows = [json.loads(line) for line in (replay / "tracks.jsonl").read_text().splitlines()]
            assert len(rows) == 3
            assert report["detector_metadata"]["region_identity"] == metadata
            phase["value"] = "reinference"
            fresh = RecordingCanvasDetector(
                recording,
                bundle / "model.onnx",
                bundle / "recording-model.json",
                region=tuple(region),
            )
            verification = verify_recording_tracking(recording, replay, fresh)
            assert verification["verified"] is True
            tracking_receipts.append({"report": report, "verification": verification})

        assert len(observed["export"]) == 1
        expected_counts = Counter({key: 1 for key in expected})
        for name in ("tracking", "reinference"):
            assert Counter(item["sample"] for item in observed[name]) == expected_counts
        assert files(bundle) == before_bundle

        # A rebound corrupt saved report still cannot claim the canvas contract.
        for mutation in (
            "scope",
            "size",
            "end2end",
            "source-binding",
            "validation-targets",
            "rgb-binding",
            "input-spec",
            "extra-field",
            "boolean-version",
        ):
            mutated = tmp_path / f"bad-bundle-{mutation}"
            shutil.copytree(bundle, mutated)
            outer = json.loads((mutated / "recording-model.json").read_bytes())
            if mutation == "input-spec":
                outer["input_spec"]["outside_region_observed"] = True
            elif mutation == "extra-field":
                outer["unreviewed_option"] = True
            elif mutation == "boolean-version":
                outer["schema_version"] = True
            else:
                filename = (
                    "onnx-manifest.json"
                    if mutation in {"scope", "size", "end2end"}
                    else "training.json"
                )
                value = json.loads((mutated / filename).read_bytes())
                if mutation == "scope":
                    value["scope"] = "synthetic_fixture"
                elif mutation == "size":
                    value["input_width"] = 320
                elif mutation == "end2end":
                    value["output_format"] = "end2end_xyxy"
                elif mutation == "source-binding":
                    value["assignment_sha256"] = "0" * 64
                elif mutation == "validation-targets":
                    value["input_pipeline"]["validation_target_stages"]["final_validation"][
                        "images"
                    ] = 0
                    outer["input_pipeline_sha256"] = _sha(
                        canonical_json(value["input_pipeline"]).encode()
                    )
                else:
                    sample = next(
                        iter(value["input_pipeline"]["stages"]["train"]["samples"].values())
                    )
                    sample["rgb_sha256"] = "0" * 64
                    outer["input_pipeline_sha256"] = _sha(
                        canonical_json(value["input_pipeline"]).encode()
                    )
                _json(mutated / filename, value)
                hash_field = (
                    "onnx_manifest_sha256"
                    if filename == "onnx-manifest.json"
                    else "training_report_sha256"
                )
                outer[hash_field] = _sha((mutated / filename).read_bytes())
            _json(mutated / "recording-model.json", outer)
            calls_before = sum(map(len, observed.values()))
            with pytest.raises(ValueError):
                load_canvas_model(mutated / "model.onnx", mutated / "recording-model.json")
            assert sum(map(len, observed.values())) == calls_before

    receipt = {
        "scope": "self_authored_engineering_only",
        "training_repeated": False,
        "export_operations": 1,
        "actual_onnx_calls": {key: len(value) for key, value in observed.items()},
        "actual_onnx_inputs": observed,
        "model_sha256": _sha((bundle / "model.onnx").read_bytes()),
        "envelope_sha256": _sha((bundle / "recording-model.json").read_bytes()),
        "tracking": tracking_receipts,
        "real_recording_quality_evaluated": False,
        "identity_quality_evaluated": False,
    }
    _json(tmp_path / "post-training-witness.json", receipt)
    return receipt


@NATIVE
def test_native_canvas_train_and_both_validation_stages_match_independent_oracle(
    tmp_path, monkeypatch
):
    import torch

    import maple_vision.recording_canvas_runtime as canvas_runtime

    collection, config, expected, originals = canvas_case(tmp_path)
    source_before = files(collection)
    collection_receipt = validate_recording_collection(collection)
    float_oracles = {key: _tensor(value["rgb"]) for key, value in expected.items()}
    observed = {stage: [] for stage in STAGES}
    raw_observed = {stage: [] for stage in STAGES}
    target_observed = {stage: [] for stage in STAGES}
    stage = {"value": None}
    with _offline_runtime(tmp_path / "inspect-native"):
        augment = importlib.import_module("ultralytics.data.augment")
        validator_class = importlib.import_module("ultralytics.engine.validator").BaseValidator
        metric_class = importlib.import_module(
            "ultralytics.models.yolo.detect.val"
        ).DetectionValidator
        detection_class = importlib.import_module("ultralytics.nn.tasks").DetectionModel
    original_call = validator_class.__call__
    original_metric = metric_class.update_metrics
    original_factory = canvas_runtime.build_canvas_input_trainer

    def inspect_targets(batch, current):
        identities = [Path(filename).stem for filename in batch["im_file"]]
        classes = batch["cls"].detach().cpu().numpy()
        boxes = batch["bboxes"].detach().cpu().numpy()
        indices = batch["batch_idx"].detach().cpu().numpy()
        assert indices.shape == (len(classes),) and len(boxes) == len(classes)
        assert np.all(indices == np.floor(indices))
        assert np.all((indices >= 0) & (indices < len(identities)))
        for index, identity in enumerate(identities):
            oracle = expected[identity]
            assert oracle["split"] == ("train" if current == "train" else "val")
            targets = oracle["targets"]
            chosen = indices == index
            expected_classes = np.array(
                [[item["class_index"]] for item in targets], dtype=np.float32
            )
            expected_boxes = np.array(
                [item["normalized_xywh"] for item in targets], dtype=np.float32
            )
            np.testing.assert_array_equal(classes[chosen], expected_classes)
            np.testing.assert_allclose(boxes[chosen], expected_boxes, rtol=0, atol=2e-7)
            target_observed[current].append(
                {
                    "sample_id": identity,
                    "classes": classes[chosen].tolist(),
                    "normalized_xywh": boxes[chosen].tolist(),
                    "measurement": "native_forward_batch_dictionary"
                    if current == "train"
                    else "native_metric_batch",
                }
            )

    def inspect_uint8(batch, current):
        tensor = batch["img"]
        assert tensor.dtype == torch.uint8 and tensor.device.type == "cpu"
        for filename, actual in zip(batch["im_file"], tensor.numpy(), strict=True):
            identity = Path(filename).stem
            oracle = np.ascontiguousarray(expected[identity]["rgb"].transpose(2, 0, 1))
            np.testing.assert_array_equal(actual, oracle)
            raw_observed[current].append(identity)

    def instrumented_factory(derived_root, receipt):
        trainer = original_factory(derived_root, receipt)
        preprocess = trainer.preprocess_batch
        get_validator = trainer.get_validator

        @wraps(preprocess)
        def training_preprocess(self, batch):
            inspect_uint8(batch, "train")
            return preprocess(self, batch)

        @wraps(get_validator)
        def observed_validator(self):
            validator = get_validator(self)
            original = validator.preprocess

            @wraps(original)
            def validation_preprocess(batch):
                current = "epoch_validation" if validator.training else "final_validation"
                inspect_uint8(batch, current)
                return original(batch)

            validator.preprocess = validation_preprocess
            return validator

        trainer.preprocess_batch = training_preprocess
        trainer.get_validator = observed_validator
        return trainer

    @wraps(original_call)
    def validation_call(self, trainer=None, model=None, **kwargs):
        previous = stage["value"]
        stage["value"] = "epoch_validation" if trainer is not None else "final_validation"
        try:
            return original_call(self, trainer=trainer, model=model, **kwargs)
        finally:
            stage["value"] = previous

    @wraps(original_metric)
    def metric_targets(self, preds, batch):
        current = "epoch_validation" if self.training else "final_validation"
        inspect_targets(batch, current)
        return original_metric(self, preds, batch)

    def actual_forward(model, args):
        if not isinstance(model, detection_class) or not args:
            return
        payload = args[0]
        if isinstance(payload, dict):
            current, tensor = "train", payload["img"]
            inspect_targets(payload, current)
            names = [Path(filename).stem for filename in payload["im_file"]]
        elif stage["value"] is not None:
            current, tensor, names = stage["value"], payload, None
            if not torch.count_nonzero(tensor):
                return  # Initialization/warmup is not a source data observation.
        else:
            return
        assert tensor.device.type == "cpu" and tensor.dtype == torch.float32
        assert tuple(tensor.shape[1:]) == (3, 512, 512)
        for index, actual in enumerate(tensor.detach().numpy()):
            matches = [
                key for key, wanted in float_oracles.items() if np.array_equal(actual, wanted)
            ]
            assert len(matches) == 1, "the actual network received noncanonical pixels"
            identity = matches[0]
            assert expected[identity]["split"] == ("train" if current == "train" else "val")
            if names is not None:
                assert identity == names[index]
            observed[current].append(identity)

    monkeypatch.setattr(canvas_runtime, "build_canvas_input_trainer", instrumented_factory)
    monkeypatch.setattr(validator_class, "__call__", validation_call)
    monkeypatch.setattr(metric_class, "update_metrics", metric_targets)
    # At uniform()==0 the native Format boundary historically retained BGR even
    # with color augmentation disabled. Every channel differs in this fixture.
    monkeypatch.setattr(augment.random, "uniform", lambda low, high: 0.0)
    hook = torch.nn.modules.module.register_module_forward_pre_hook(actual_forward)
    training = tmp_path / "training"
    try:
        result = train_recording_collection_yolo(
            collection,
            training,
            config,
            epochs=1,
            image_size=512,
            batch=2,
            nominal_batch_size=2,
            seed=17,
            threads=2,
            input_contract="project_canvas320_v1",
        )
    finally:
        hook.remove()
        _json(
            tmp_path / "native-observations.json",
            {
                "actual_network_images": observed,
                "actual_preprocess_uint8_images": raw_observed,
                "actual_target_batches": target_observed,
                "scope": "self_authored_engineering_only",
                "training_invocations": 1,
            },
        )

    for current in STAGES:
        split = "train" if current == "train" else "val"
        wanted = Counter({key: 1 for key, value in expected.items() if value["split"] == split})
        assert Counter(observed[current]) == wanted
        assert Counter(raw_observed[current]) == wanted
        assert Counter(item["sample_id"] for item in target_observed[current]) == wanted
    pipeline = result["input_pipeline"]
    assert pipeline["complete"] is True
    assert pipeline["measurement"] == "native_preprocess_and_model_entry"
    assert pipeline["model_entry_stages"] == pipeline["stages"]
    assert pipeline["validation_target_stages"] == {
        stage: pipeline["stages"][stage] for stage in STAGES[1:]
    }
    assert pipeline["train_target_measurement"] == "native_forward_batch_dictionary"
    assert pipeline["validation_target_measurement"] == "native_metric_batch"
    assert pipeline["training_epoch_images"] == {"1": 2}
    assert pipeline["epoch_validations"] == pipeline["final_validations"] == 1
    assert pipeline["model_entry_pending"] is False and pipeline["model_entry_error"] is None
    for current in STAGES:
        assert pipeline["stages"][current]["images"] == len(observed[current])
        for entry in pipeline["stages"][current]["samples"].values():
            identity = entry["sample_id"]
            assert entry["float32_chw_sha256"] == _sha(float_oracles[identity].tobytes())
            assert entry["rgb_sha256"] == _sha(expected[identity]["rgb"].tobytes())
            assert entry["original_split"] == "excluded"
    assert result["training_progress"]["optimizer_steps"] == 1
    assert validate_recording_collection(collection) == collection_receipt
    assert files(collection) == source_before
    assert all(path.read_bytes() == raw for path, raw in originals.items())
    assert not list((training / "project_inputs").rglob("*.cache"))
    first_source = next(
        sample
        for sample in result["derived_inputs"]["samples"]
        if sample["reference_id"] == "source_0"
    )
    assert first_source["transform"]["effective_pad_x"] == 107.2
    _json(
        tmp_path / "native-training-witness.json",
        {
            "passed": True,
            "training_report_sha256": _sha((training / "training.json").read_bytes()),
            "collection_manifest_sha256": _sha((collection / "manifest.json").read_bytes()),
            "actual_uint8_counts": {key: len(value) for key, value in raw_observed.items()},
            "actual_network_counts": {key: len(value) for key, value in observed.items()},
            "actual_target_counts": {key: len(value) for key, value in target_observed.items()},
            "training_invocations": 1,
            "optimizer_steps": 1,
            "real_recording_quality_evaluated": False,
        },
    )
    _exercise_export_and_tracking(tmp_path, training, monkeypatch)


@pytest.mark.parametrize("region", [[7, 9, 328, 244], [7, 9, 192, 330]])
def test_training_oversize_preflight_rejects_before_attempt_directory_or_native_import(
    tmp_path, monkeypatch, region
):
    collection, config, _, _ = canvas_case(tmp_path, regions=[region, REGIONS[1]])

    def forbidden(*args, **kwargs):
        pytest.fail("oversize preflight reached native runtime")

    monkeypatch.setattr("maple_vision.recording_training._offline_runtime", forbidden)
    output = tmp_path / "training"
    with pytest.raises(ValueError, match="320"):
        train_recording_collection_yolo(
            collection,
            output,
            config,
            epochs=1,
            image_size=512,
            batch=2,
            nominal_batch_size=2,
            input_contract="project_canvas320_v1",
        )
    assert not output.exists()
