"""Independent pixel oracles at native train, epoch-val and final-val model entry."""

import hashlib
import importlib
import json
import os
from collections import Counter
from copy import deepcopy
from functools import wraps
from pathlib import Path

import numpy as np
import pytest
import yaml
from PIL import Image

from maple_vision.catalog import canonical_json
from maple_vision.recording_dataset import create_recording_dataset, validate_recording_dataset
from maple_vision.recording_input_contract import materialize_project_inputs
from maple_vision.recording_input_runtime import build_project_input_trainer
from maple_vision.recording_training import train_recording_yolo
from maple_vision.recordings import import_recording
from maple_vision.training import _offline_runtime

pytestmark = pytest.mark.skipif(
    os.environ.get("MAPLE_TRAINING_SMOKE") != "1",
    reason="opt-in native project input-contract verification on self-authored pixels",
)

REGION = (7, 9, 192, 244)
CLASSES = ["player", "actor_caption"]
SIZE = 64


def _make_inputs(tmp_path, *, duplicate_target=False):
    source = tmp_path / "source"
    source.mkdir()
    rng = np.random.default_rng(731019)
    expected = {}
    for sequence in range(3):
        rgb = rng.integers(0, 256, (252, 208, 3), dtype=np.uint8)
        Image.fromarray(rgb).save(source / f"{sequence:04}.png")
        # Independent PIL oracle: no production preprocessing helper is called.
        crop = Image.fromarray(rgb[9:244, 7:192])
        canvas = Image.new("RGB", (SIZE, SIZE), (114, 114, 114))
        resized_width = round(185 * (SIZE / 235))
        canvas.paste(
            crop.resize((resized_width, SIZE), Image.Resampling.BILINEAR),
            ((SIZE - resized_width) // 2, 0),
        )
        expected[sequence] = np.ascontiguousarray(
            np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1) / np.float32(255)
        )
    recording = tmp_path / "recording"
    import_recording(
        source,
        recording,
        source_uri="urn:test:independent-project-native-inputs",
        permission="explicit_permission",
        license="Self-authored test pixels",
        fps=20,
    )
    manifest = json.loads((recording / "manifest.json").read_text())
    frames = []
    for sequence in range(3):
        objects = [
            {"object_id": "p", "class_id": "player", "bbox": [33, 51, 72, 106]},
            {"object_id": "c", "class_id": "actor_caption", "bbox": [25, 108, 85, 119]},
        ]
        if duplicate_target and sequence == 0:
            objects.append({**objects[0], "object_id": "p2"})
        frames.append(
            {
                "source_sequence": sequence,
                "frame_rgb_sha256": manifest["frames"][sequence]["rgb_sha256"],
                "split": "val" if sequence == 2 else "train",
                "complete_classes": CLASSES,
                "objects": objects,
                "associations": [{"player_id": "p", "caption_id": "c"}],
                "association_coverage": "partial" if duplicate_target else "complete",
                "note": "Independently authored native-pipeline regression pixels",
            }
        )
    annotations = {
        "schema_version": 1,
        "kind": "recording_detection_annotations",
        "domain": "authorized_recordings",
        "reviewer": "independent-test-author",
        "session_id": manifest["session_id"],
        "source_sha256": manifest["source_sha256"],
        "manifest_sha256": hashlib.sha256(canonical_json(manifest).encode()).hexdigest(),
        "region": list(REGION),
        "frames": frames,
    }
    annotation_path = tmp_path / "annotations.json"
    annotation_path.write_text(canonical_json(annotations) + "\n")
    dataset = tmp_path / "dataset"
    create_recording_dataset(recording, annotation_path, dataset)
    config = yaml.safe_load((Path(__file__).parents[1] / "configs/tiny-yolo.yaml").read_text())
    config["nc"] = 2
    config_path = tmp_path / "model.yaml"
    config_path.write_text(yaml.safe_dump(config))
    return dataset, config_path, expected


def _train(dataset, config, output):
    return train_recording_yolo(
        dataset,
        output,
        config,
        epochs=1,
        image_size=SIZE,
        batch=2,
        nominal_batch_size=2,
        seed=17,
        threads=2,
        input_contract="project_pil_v1",
    )


def test_actual_native_model_entry_matches_independent_pil_for_all_three_stages(
    tmp_path, monkeypatch
):
    import torch

    dataset, config, expected = _make_inputs(tmp_path)
    before = validate_recording_dataset(dataset)
    # Exercise the exact native Format boundary case where uniform() == 0 would
    # otherwise retain BGR even when its probability setting is zero.
    with _offline_runtime(tmp_path / "inspect-native"):
        augment = importlib.import_module("ultralytics.data.augment")
        validator_class = importlib.import_module("ultralytics.engine.validator").BaseValidator
        detection_class = importlib.import_module("ultralytics.nn.tasks").DetectionModel
    original_call = validator_class.__call__
    stage = {"value": None}
    observed = {key: [] for key in ("train", "epoch_validation", "final_validation")}

    @wraps(original_call)
    def validation_call(self, trainer=None, model=None, **kwargs):
        previous = stage["value"]
        stage["value"] = "epoch_validation" if trainer is not None else "final_validation"
        try:
            return original_call(self, trainer=trainer, model=model, **kwargs)
        finally:
            stage["value"] = previous

    def inspect_model_entry(model, args):
        if not isinstance(model, detection_class) or not args:
            return
        payload = args[0]
        if isinstance(payload, dict):
            current = "train"
            tensor = payload["img"]
        elif stage["value"] is not None:
            current = stage["value"]
            tensor = payload
            # Model initialization/warmup tensors have no source identity; they
            # do not contribute to image-path or data-forward acceptance.
            if not torch.count_nonzero(tensor):
                return
        else:
            return
        assert tensor.device.type == "cpu"
        assert tensor.dtype == torch.float32
        assert tuple(tensor.shape[1:]) == (3, SIZE, SIZE)
        for image in tensor.detach().numpy():
            identities = [seq for seq, oracle in expected.items() if np.array_equal(image, oracle)]
            assert len(identities) == 1, "the model actually received noncanonical pixels"
            observed[current].append(identities[0])

    monkeypatch.setattr(validator_class, "__call__", validation_call)
    monkeypatch.setattr(augment.random, "uniform", lambda low, high: 0.0)
    hook = torch.nn.modules.module.register_module_forward_pre_hook(inspect_model_entry)
    try:
        result = _train(dataset, config, tmp_path / "training")
    finally:
        hook.remove()
    assert Counter(observed["train"]) == Counter({0: 1, 1: 1})
    assert observed["epoch_validation"] == observed["final_validation"] == [2]
    receipt = result["input_pipeline"]
    assert receipt["complete"] is True
    assert receipt["measurement"] == "native_preprocess_output"
    assert receipt["training_epoch_images"] == {"1": 2}
    assert receipt["epoch_validations"] == receipt["final_validations"] == 1
    assert receipt["image_shape_chw"] == [3, SIZE, SIZE]
    assert receipt["image_dtype"] == "float32"
    assert receipt["derived_manifest_sha256"] == result["derived_inputs"]["manifest_sha256"]
    for name, identities in observed.items():
        assert receipt["stages"][name]["images"] == len(identities)
        for entry in receipt["stages"][name]["samples"].values():
            assert (
                entry["float32_chw_sha256"]
                == hashlib.sha256(expected[entry["source_sequence"]].tobytes()).hexdigest()
            )
    assert result["training_progress"]["optimizer_steps"] == 1
    assert validate_recording_dataset(dataset) == before
    assert not list((tmp_path / "training/project_inputs").rglob("*.cache"))


def test_native_float_normalization_covers_all_256_values():
    import torch

    values = np.arange(256, dtype=np.uint8)
    expected = values.astype(np.float32) / np.float32(255)
    actual = (torch.from_numpy(values).float() / 255).numpy()
    assert actual.dtype == np.float32
    assert np.array_equal(actual, expected)


def test_native_duplicate_box_filtering_fails_before_training(tmp_path):
    dataset, config, _ = _make_inputs(tmp_path, duplicate_target=True)
    output = tmp_path / "duplicate-training"
    with pytest.raises(ValueError, match="native targets differ"):
        _train(dataset, config, output)
    failure = json.loads((output / "training-failure.json").read_text())
    assert failure["input_pipeline"]["complete"] is False
    assert failure["input_pipeline"]["stages"]["train"]["images"] == 0
    assert failure["training_progress"]["optimizer_steps"] == 0
    assert not (output / "training.json").exists()


def test_final_validation_failure_preserves_partial_input_receipt(tmp_path, monkeypatch):
    dataset, config, _ = _make_inputs(tmp_path)
    with _offline_runtime(tmp_path / "inspect-native"):
        validator_class = importlib.import_module("ultralytics.engine.validator").BaseValidator
    original = validator_class.preprocess_targets

    def fail_final(self, batch):
        if not self.training:
            raise RuntimeError("independent final-validation interruption")
        return original(self, batch)

    monkeypatch.setattr(validator_class, "preprocess_targets", fail_final)
    output = tmp_path / "interrupted-training"
    with pytest.raises(RuntimeError, match="independent final-validation interruption"):
        _train(dataset, config, output)
    failure = json.loads((output / "training-failure.json").read_text())
    receipt = failure["input_pipeline"]
    assert receipt["complete"] is False
    assert receipt["stages"]["train"]["images"] == 2
    assert receipt["stages"]["epoch_validation"]["images"] == 1
    assert receipt["stages"]["final_validation"]["images"] == 0
    assert receipt["epoch_validations"] == 1
    assert receipt["final_validations"] == 0
    assert (output / "run/weights/best.pt").is_file()
    assert not (output / "training.json").exists()


@pytest.mark.parametrize("mutation", ["pixels", "targets", "dtype"])
def test_runtime_rejects_native_batch_mutation_before_optimizer_update(
    tmp_path, monkeypatch, mutation
):
    dataset, config, _ = _make_inputs(tmp_path)
    with _offline_runtime(tmp_path / "inspect-native"):
        dataset_class = importlib.import_module("ultralytics.data.dataset").YOLODataset
    original = dataset_class.__getitem__

    def changed_item(self, index):
        result = original(self, index)
        if Path(result["im_file"]).parent.name == "train":
            if mutation == "pixels":
                result["img"][0, 0, 0] ^= 1
            elif mutation == "targets":
                result["bboxes"][0, 0] += 0.01
            else:
                result["img"] = result["img"].float()
        return result

    monkeypatch.setattr(dataset_class, "__getitem__", changed_item)
    output = tmp_path / "changed-batch-training"
    with pytest.raises(ValueError, match="project input native"):
        _train(dataset, config, output)
    failure = json.loads((output / "training-failure.json").read_text())
    assert failure["input_pipeline"]["complete"] is False
    assert failure["input_pipeline"]["stages"]["train"]["images"] == 0
    assert failure["training_progress"]["optimizer_steps"] == 0
    assert not (output / "training.json").exists()


def test_missing_final_validation_cannot_produce_completed_input_receipt(tmp_path, monkeypatch):
    dataset, config, _ = _make_inputs(tmp_path)
    with _offline_runtime(tmp_path / "inspect-native"):
        trainer_class = importlib.import_module("ultralytics.engine.trainer").BaseTrainer
    monkeypatch.setattr(trainer_class, "final_eval", lambda self: None)
    output = tmp_path / "missing-final-training"
    with pytest.raises(ValueError, match="preprocessing coverage is incomplete"):
        _train(dataset, config, output)
    failure = json.loads((output / "training-failure.json").read_text())
    assert failure["input_pipeline"]["complete"] is False
    assert failure["input_pipeline"]["epoch_validations"] == 1
    assert failure["input_pipeline"]["final_validations"] == 0
    assert not (output / "training.json").exists()


@pytest.mark.parametrize(
    "mutation",
    [
        "image",
        "label",
        "npy",
        "cache",
        "version",
        "root_link",
        "empty_directory",
        "receipt_target",
        "receipt_split",
    ],
)
def test_factory_rejects_changed_files_and_unaudited_native_version(
    tmp_path, monkeypatch, mutation
):
    dataset, _, _ = _make_inputs(tmp_path)
    derived = tmp_path / "derived"
    receipt = materialize_project_inputs(dataset, derived, SIZE)
    sample = receipt["samples"][0]
    if mutation == "image":
        Image.new("RGB", (SIZE, SIZE), (0, 0, 0)).save(derived / sample["image"])
    elif mutation == "label":
        (derived / sample["label"]).write_text("0 0.5 0.5 1 1\n")
    elif mutation == "npy":
        np.save((derived / sample["image"]).with_suffix(".npy"), np.zeros((SIZE, SIZE, 3)))
    elif mutation == "cache":
        (derived / "labels/train.cache").write_bytes(b"untrusted native cache must not load")
    elif mutation == "root_link":
        link = tmp_path / "linked-derived"
        try:
            link.symlink_to(derived, target_is_directory=True)
        except OSError:
            pytest.skip("this environment cannot create directory symlinks")
        derived = link
    elif mutation == "empty_directory":
        (derived / "unexpected").mkdir()
    elif mutation == "receipt_target":
        receipt["samples"][0]["targets"][0]["normalized_xywh"][0] += 0.01
    elif mutation == "receipt_split":
        receipt["samples"][0]["split"] = "val"
    with _offline_runtime(tmp_path / "inspect-native"):
        if mutation == "version":
            monkeypatch.setattr(importlib.import_module("ultralytics"), "__version__", "8.4.219")
        with pytest.raises(ValueError):
            build_project_input_trainer(derived, deepcopy(receipt))
