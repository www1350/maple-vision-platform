"""Independent multi-source pixel, identity and native model-entry checks."""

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
from maple_vision.recording_input_contract import (
    cleanup_project_input_caches,
    materialize_collection_project_inputs,
    validate_collection_project_inputs,
)
from maple_vision.recording_input_runtime import build_project_input_trainer
from maple_vision.recordings import import_recording
from maple_vision.training import _offline_runtime

SIZE = 64
CLASSES = ["player", "actor_caption"]
NATIVE = pytest.mark.skipif(
    os.environ.get("MAPLE_TRAINING_SMOKE") != "1",
    reason="opt-in native collection input verification on self-authored pixels",
)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _write(path, value):
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def _oracle(array, region):
    left, top, right, bottom = region
    crop = Image.fromarray(array[top:bottom, left:right])
    ratio = min(SIZE / crop.width, SIZE / crop.height)
    width, height = round(crop.width * ratio), round(crop.height * ratio)
    pad_x, pad_y = (SIZE - width) // 2, (SIZE - height) // 2
    image = Image.new("RGB", (SIZE, SIZE), (114, 114, 114))
    image.paste(crop.resize((width, height), Image.Resampling.BILINEAR), (pad_x, pad_y))
    return np.asarray(image), (width, height, pad_x, pad_y)


def _make_collection(tmp_path, *, regions=None, arrays=None, selected=None, empty_samples=()):
    """Use two independently authored sources with deliberately repeated seq 0."""
    from maple_vision.recording_collection import create_recording_collection

    if regions is None:
        regions = [[7, 9, 192, 244], [11, 13, 206, 124]]
    if selected is None:
        selected = [[0, 1], [0]]
    if arrays is None:
        rng = np.random.default_rng(882732)
        arrays = [
            [rng.integers(0, 256, (252, 224, 3), dtype=np.uint8) for _ in range(3)] for _ in regions
        ]
    references, groups, selections, bindings = [], [], [], []
    expected, original_files, objects = {}, {}, {}
    for index, (region, source_arrays, sequences) in enumerate(
        zip(regions, arrays, selected, strict=True)
    ):
        reference_id = f"source_{index}"
        directory = tmp_path / reference_id
        directory.mkdir()
        source = directory / "pngs"
        source.mkdir()
        for sequence, rgb in enumerate(source_arrays):
            Image.fromarray(rgb).save(source / f"{sequence:04}.png")
        recording = directory / "recording"
        import_recording(
            source,
            recording,
            source_uri=f"urn:test:collection-input:{index}",
            permission="explicit_permission",
            license="Self-authored independent collection regression pixels",
            fps=20,
        )
        raw_source = (recording / "manifest.json").read_bytes()
        manifest = json.loads(raw_source)
        left, top, right, bottom = region
        boxes = [
            {
                "object_id": "p",
                "class_id": "player",
                "bbox": [left + 5, top + 3, right - 9, bottom - 17],
            },
            {
                "object_id": "c",
                "class_id": "actor_caption",
                "bbox": [left, bottom - 12, right, bottom - 2],
            },
        ]
        annotation = {
            "schema_version": 1,
            "kind": "recording_detection_annotations",
            "domain": "authorized_recordings",
            "reviewer": "independent-collection-input-author",
            "session_id": manifest["session_id"],
            "source_sha256": manifest["source_sha256"],
            "manifest_sha256": _sha(canonical_json(manifest).encode()),
            "region": region,
            "frames": [
                {
                    "source_sequence": sequence,
                    "frame_rgb_sha256": item["rgb_sha256"],
                    "split": "excluded",
                    "complete_classes": CLASSES,
                    "objects": [] if (index, sequence) in empty_samples else boxes,
                    "associations": []
                    if (index, sequence) in empty_samples
                    else [{"player_id": "p", "caption_id": "c"}],
                    "association_coverage": "complete",
                    "note": "Original reference remains excluded; assignment is separate",
                }
                for sequence, item in enumerate(manifest["frames"])
            ],
        }
        annotations_path = directory / "annotations.json"
        _write(annotations_path, annotation)
        reference = {
            "reference_id": reference_id,
            "kind": "recording_reference",
            "source_sha256": manifest["source_sha256"],
            "session_id": manifest["session_id"],
            "source_manifest_sha256": annotation["manifest_sha256"],
            "source_manifest_file_sha256": _sha(raw_source),
            "annotations_sha256": _sha(annotations_path.read_bytes()),
            "dataset_manifest_sha256": None,
            "previous_use": ["reference_only"],
        }
        references.append(reference)
        groups.append(
            {
                "group_id": f"group_{index}",
                "source_sha256s": [manifest["source_sha256"]],
                "split": "train" if index == 0 else "val",
                "reason": "Independently authored source for development regression only",
                "reviewer": "independent-collection-input-author",
            }
        )
        selections.append(
            {
                "reference_id": reference_id,
                "source_sequences": sequences,
                "omission_reason": "Not selected in this fixed development assignment",
            }
        )
        bindings.append(
            {
                "reference_id": reference_id,
                "path": str(recording),
                "annotations": str(annotations_path),
            }
        )
        original_files[annotations_path] = annotations_path.read_bytes()
        original_files[recording / "manifest.json"] = raw_source
        for sequence in sequences:
            identity = {
                "source_sha256": manifest["source_sha256"],
                "source_sequence": sequence,
                "region": region,
            }
            sample_id = _sha(canonical_json(identity).encode())
            expected[sample_id] = _oracle(source_arrays[sequence], region)
            objects[sample_id] = [] if (index, sequence) in empty_samples else boxes
    assignment = {
        "schema_version": 1,
        "kind": "recording_collection_assignment",
        "scope": "development",
        "split_unit": "source_groups_development",
        "classes": CLASSES,
        "reviewer": "independent-collection-input-author",
        "references": references,
        "source_groups": groups,
        "selections": selections,
        "independent_session_evaluation": False,
    }
    assignment_path, bindings_path = tmp_path / "assignment.json", tmp_path / "bindings.json"
    _write(assignment_path, assignment)
    _write(
        bindings_path,
        {"schema_version": 1, "kind": "recording_collection_bindings", "references": bindings},
    )
    original_files[assignment_path] = assignment_path.read_bytes()
    collection = tmp_path / "collection"
    create_recording_collection(assignment_path, bindings_path, collection)
    config = yaml.safe_load((Path(__file__).parents[1] / "configs/tiny-yolo.yaml").read_text())
    config["nc"] = 2
    config_path = tmp_path / "model.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return collection, config_path, expected, objects, original_files


def test_collection_inputs_preserve_multisource_identity_and_exact_independent_pixels(tmp_path):
    from maple_vision.recording_collection import validate_recording_collection

    collection, _, expected, objects, originals = _make_collection(tmp_path)
    before = validate_recording_collection(collection)
    derived = tmp_path / "canonical"
    receipt = materialize_collection_project_inputs(collection, derived, SIZE)
    assert receipt == validate_collection_project_inputs(collection, derived)
    assert receipt["kind"] == "recording_collection_project_inputs"
    assert receipt["frames"] == 3
    assert receipt["split_frames"] == {"train": 2, "val": 1}
    assert receipt["source_collection_manifest_sha256"] == before["manifest_sha256"]
    assert receipt["assignment_sha256"] == before["assignment_sha256"]
    assert receipt["independent_session_evaluation"] is False
    assert receipt["omitted_canonical_views_materialized"] is False
    assert "omitted_pixels_materialized" not in receipt
    assert {sample["sample_id"] for sample in receipt["samples"]} == set(expected)
    assert Counter(sample["source_sequence"] for sample in receipt["samples"]) == {0: 2, 1: 1}
    for sample in receipt["samples"]:
        array, (width, height, pad_x, pad_y) = expected[sample["sample_id"]]
        with Image.open(derived / sample["image"]) as image:
            assert np.array_equal(np.asarray(image), array)
        assert sample["image_rgb_sha256"] == _sha(array.tobytes())
        assert sample["original_split"] == "excluded"
        assert sample["image"] == f"images/{sample['split']}/{sample['sample_id']}.png"
        left, top, right, bottom = sample["region"]
        for target, original in zip(sample["targets"], objects[sample["sample_id"]], strict=True):
            x1, y1, x2, y2 = original["bbox"]
            canonical = [
                (x1 - left) * (width / (right - left)) + pad_x,
                (y1 - top) * (height / (bottom - top)) + pad_y,
                (x2 - left) * (width / (right - left)) + pad_x,
                (y2 - top) * (height / (bottom - top)) + pad_y,
            ]
            assert target["source_bbox"] == original["bbox"]
            assert target["canonical_bbox"] == canonical
            assert target["normalized_xywh"] == [
                (canonical[0] + canonical[2]) / (2 * SIZE),
                (canonical[1] + canonical[3]) / (2 * SIZE),
                (canonical[2] - canonical[0]) / SIZE,
                (canonical[3] - canonical[1]) / SIZE,
            ]
    assert validate_recording_collection(collection) == before
    assert all(path.read_bytes() == raw for path, raw in originals.items())


def test_distinct_sources_that_collapse_only_after_resize_cannot_cross_splits(tmp_path):
    regions = [[7, 9, 135, 137], [7, 9, 135, 137]]
    rng = np.random.default_rng(91132)
    arrays = [[rng.integers(0, 256, (145, 147, 3), dtype=np.uint8)] for _ in regions]
    for source in arrays:
        source[0][9:137, 7:135] = 101
    arrays[1][0][73, 71] = 102
    assert not np.array_equal(arrays[0][0][9:137, 7:135], arrays[1][0][9:137, 7:135])
    assert np.array_equal(
        _oracle(arrays[0][0], regions[0])[0], _oracle(arrays[1][0], regions[1])[0]
    )
    collection, _, _, _, _ = _make_collection(
        tmp_path, regions=regions, arrays=arrays, selected=[[0], [0]]
    )
    with pytest.raises(ValueError, match="canonical RGB leaked"):
        materialize_collection_project_inputs(collection, tmp_path / "canonical", SIZE)


@pytest.mark.parametrize("mutation", ["target", "identity", "source_binding", "extra", "pixel"])
def test_rehashed_collection_derivation_edits_fail_independent_validation(tmp_path, mutation):
    collection, _, _, _, _ = _make_collection(tmp_path)
    derived = tmp_path / "canonical"
    materialize_collection_project_inputs(collection, derived, SIZE)
    manifest = json.loads((derived / "manifest.json").read_text())
    sample = manifest["samples"][0]
    if mutation == "target":
        sample["targets"][0]["normalized_xywh"][0] += 0.01
    elif mutation == "identity":
        sample["reference_id"] = manifest["samples"][-1]["reference_id"]
    elif mutation == "source_binding":
        manifest["assignment_sha256"] = "0" * 64
    elif mutation == "extra":
        (derived / "extra").write_bytes(b"unknown")
    else:
        image_path = derived / sample["image"]
        with Image.open(image_path) as image:
            array = np.asarray(image).copy()
        array[0, 0, 0] ^= 1
        Image.fromarray(array).save(image_path)
        sample["image_sha256"] = _sha(image_path.read_bytes())
        sample["image_rgb_sha256"] = _sha(array.tobytes())
    _write(derived / "manifest.json", manifest)
    with pytest.raises(ValueError):
        validate_collection_project_inputs(collection, derived)


def test_collection_pixel_budget_precedes_creation_and_only_native_caches_are_removed(
    tmp_path, monkeypatch
):
    collection, _, _, _, _ = _make_collection(tmp_path)
    derived = tmp_path / "canonical"
    with monkeypatch.context() as patch:
        patch.setattr("maple_vision.recording_input_contract.MAX_PROJECT_INPUT_PIXELS", 12287)
        with pytest.raises(ValueError, match="pixel budget"):
            materialize_collection_project_inputs(collection, derived, SIZE)
        assert not derived.exists()
    receipt = materialize_collection_project_inputs(collection, derived, SIZE)
    (derived / "labels/train.cache").write_bytes(b"native train cache")
    (derived / "labels/val.cache").write_bytes(b"native val cache")
    cleanup_project_input_caches(derived)
    assert validate_collection_project_inputs(collection, derived) == receipt
    with pytest.raises(FileExistsError):
        materialize_collection_project_inputs(collection, derived, SIZE)


@NATIVE
def test_collection_actual_native_model_entry_preserves_every_source_and_target(
    tmp_path, monkeypatch
):
    import torch

    from maple_vision.recording_collection import validate_recording_collection
    from maple_vision.recording_training import train_recording_collection_yolo

    collection, config, expected, objects, originals = _make_collection(tmp_path)
    before = validate_recording_collection(collection)
    oracles = {
        sample_id: np.ascontiguousarray(rgb.astype(np.float32).transpose(2, 0, 1) / np.float32(255))
        for sample_id, (rgb, _) in expected.items()
    }
    source_manifest = json.loads((collection / "manifest.json").read_text())
    sources = {sample["sample_id"]: sample for sample in source_manifest["samples"]}
    stage = {"value": None}
    observed = {key: [] for key in ("train", "epoch_validation", "final_validation")}
    observed_targets = {key: [] for key in observed}
    target_oracles = {}
    for sample_id, source in sources.items():
        left, top, right, bottom = source["region"]
        _, (width, height, pad_x, pad_y) = expected[sample_id]
        target_values = []
        for item in objects[sample_id]:
            x1, y1, x2, y2 = item["bbox"]
            target_values.append(
                [
                    ((x1 + x2 - 2 * left) * width / (right - left) + 2 * pad_x) / (2 * SIZE),
                    ((y1 + y2 - 2 * top) * height / (bottom - top) + 2 * pad_y) / (2 * SIZE),
                    (x2 - x1) * width / (right - left) / SIZE,
                    (y2 - y1) * height / (bottom - top) / SIZE,
                ]
            )
        target_oracles[sample_id] = np.asarray(target_values, dtype=np.float32)
    with _offline_runtime(tmp_path / "native-inspect"):
        validator = importlib.import_module("ultralytics.engine.validator").BaseValidator
        detection = importlib.import_module("ultralytics.nn.tasks").DetectionModel
        augment = importlib.import_module("ultralytics.data.augment")
    original_call = validator.__call__
    original_targets = validator.preprocess_targets

    def inspect_targets(batch, current):
        for batch_index, filename in enumerate(batch["im_file"]):
            sample_id = Path(filename).stem
            assert sample_id in sources
            indices = batch["batch_idx"].numpy() == batch_index
            assert np.array_equal(batch["cls"].numpy()[indices], [[0], [1]])
            assert np.allclose(
                batch["bboxes"].numpy()[indices], target_oracles[sample_id], atol=2e-7, rtol=0
            )
            observed_targets[current].append(sample_id)

    def validation_targets(self, batch):
        result = original_targets(self, batch)
        inspect_targets(result, stage["value"])
        return result

    @wraps(original_call)
    def validation_call(self, trainer=None, model=None, **kwargs):
        previous = stage["value"]
        stage["value"] = "epoch_validation" if trainer is not None else "final_validation"
        try:
            return original_call(self, trainer=trainer, model=model, **kwargs)
        finally:
            stage["value"] = previous

    def inspect_entry(model, args):
        if not isinstance(model, detection) or not args:
            return
        payload = args[0]
        if isinstance(payload, dict):
            current, tensor = "train", payload["img"]
            inspect_targets(payload, current)
        elif stage["value"] is not None:
            current, tensor = stage["value"], payload
            if not torch.count_nonzero(tensor):
                return
        else:
            return
        assert tensor.dtype == torch.float32 and tensor.device.type == "cpu"
        assert tuple(tensor.shape[1:]) == (3, SIZE, SIZE)
        for image in tensor.detach().numpy():
            matches = [
                sample_id for sample_id, oracle in oracles.items() if np.array_equal(image, oracle)
            ]
            assert len(matches) == 1, "native model received noncanonical multi-source pixels"
            sample_id = matches[0]
            observed[current].append(sample_id)

    monkeypatch.setattr(validator, "__call__", validation_call)
    monkeypatch.setattr(validator, "preprocess_targets", validation_targets)
    monkeypatch.setattr(augment.random, "uniform", lambda low, high: 0.0)
    hook = torch.nn.modules.module.register_module_forward_pre_hook(inspect_entry)
    try:
        result = train_recording_collection_yolo(
            collection,
            tmp_path / "training",
            config,
            epochs=1,
            image_size=SIZE,
            batch=2,
            nominal_batch_size=2,
            seed=17,
            threads=2,
        )
    finally:
        hook.remove()
    assert Counter(observed["train"]) == Counter(
        {sample_id: 1 for sample_id, source in sources.items() if source["split"] == "train"}
    )
    validation_ids = [
        sample_id for sample_id, source in sources.items() if source["split"] == "val"
    ]
    assert observed["epoch_validation"] == observed["final_validation"] == validation_ids
    assert observed_targets == observed
    receipt = result["input_pipeline"]
    assert receipt["complete"] is True
    assert receipt["input_kind"] == "recording_collection_project_inputs"
    assert receipt["source_collection_manifest_sha256"] == before["manifest_sha256"]
    assert receipt["assignment_sha256"] == before["assignment_sha256"]
    assert receipt["epoch_validations"] == receipt["final_validations"] == 1
    for stage_name, identities in observed.items():
        assert receipt["stages"][stage_name]["images"] == len(identities)
        for item in receipt["stages"][stage_name]["samples"].values():
            source = sources[item["sample_id"]]
            for key in (
                "reference_id",
                "source_sha256",
                "source_sequence",
                "region",
                "group_id",
                "original_split",
            ):
                assert item[key] == source[key]
            assert item["float32_chw_sha256"] == _sha(oracles[item["sample_id"]].tobytes())
    assert result["training_progress"]["optimizer_steps"] == 1
    assert validate_recording_collection(collection) == before
    assert all(path.read_bytes() == raw for path, raw in originals.items())
    assert not list((tmp_path / "training/project_inputs").rglob("*.cache"))


@NATIVE
def test_collection_final_validation_failure_keeps_source_bound_partial_receipt(
    tmp_path, monkeypatch
):
    from maple_vision.recording_collection import validate_recording_collection
    from maple_vision.recording_training import train_recording_collection_yolo

    collection, config, _, _, originals = _make_collection(tmp_path)
    before = validate_recording_collection(collection)
    with _offline_runtime(tmp_path / "native-inspect"):
        validator = importlib.import_module("ultralytics.engine.validator").BaseValidator
    original = validator.preprocess_targets

    def interrupt_final(self, batch):
        if not self.training:
            raise RuntimeError("independent multi-source final validation interruption")
        return original(self, batch)

    monkeypatch.setattr(validator, "preprocess_targets", interrupt_final)
    output = tmp_path / "training"
    with pytest.raises(RuntimeError, match="independent multi-source"):
        train_recording_collection_yolo(
            collection,
            output,
            config,
            epochs=1,
            image_size=SIZE,
            batch=2,
            nominal_batch_size=2,
            seed=17,
            threads=2,
        )
    failure = json.loads((output / "training-failure.json").read_text())
    receipt = failure["input_pipeline"]
    assert receipt["complete"] is False
    assert receipt["source_collection_manifest_sha256"] == before["manifest_sha256"]
    assert receipt["assignment_sha256"] == before["assignment_sha256"]
    assert receipt["epoch_validations"] == 1 and receipt["final_validations"] == 0
    assert receipt["stages"]["train"]["images"] == 2
    assert receipt["stages"]["epoch_validation"]["images"] == 1
    assert receipt["stages"]["final_validation"]["images"] == 0
    for stage_name in ("train", "epoch_validation"):
        for item in receipt["stages"][stage_name]["samples"].values():
            assert item["reference_id"] == ("source_0" if stage_name == "train" else "source_1")
            assert item["original_split"] == "excluded"
    assert failure["training_progress"]["optimizer_steps"] == 1
    assert (output / "run/weights/best.pt").is_file()
    assert not (output / "training.json").exists()
    assert validate_recording_collection(collection) == before
    assert all(path.read_bytes() == raw for path, raw in originals.items())


@NATIVE
@pytest.mark.parametrize("mutation", ["reference", "group", "sample_id", "kind", "omitted"])
def test_runtime_rejects_even_rehashed_collection_identity_conflicts(tmp_path, mutation):
    collection, _, _, _, _ = _make_collection(tmp_path)
    derived = tmp_path / "canonical"
    receipt = materialize_collection_project_inputs(collection, derived, SIZE)
    manifest = json.loads((derived / "manifest.json").read_text())
    sample = manifest["samples"][0]
    if mutation == "reference":
        sample["reference_id"] = manifest["samples"][-1]["reference_id"]
    elif mutation == "group":
        sample["group_id"] = manifest["samples"][-1]["group_id"]
    elif mutation == "sample_id":
        sample["sample_id"] = "0" * 64
    elif mutation == "kind":
        manifest["kind"] = "recording_project_inputs"
    else:
        receipt["omitted_canonical_views_materialized"] = True
    _write(derived / "manifest.json", manifest)
    receipt.update(deepcopy(manifest))
    receipt["manifest_sha256"] = _sha((derived / "manifest.json").read_bytes())
    with _offline_runtime(tmp_path / "native-inspect"):
        with pytest.raises(ValueError):
            build_project_input_trainer(derived, receipt)
