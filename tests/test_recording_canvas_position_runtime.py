"""Position scheduler boundary faults; these tests never fit a candidate model.

The native class constructor is replaced by a no-op only inside this test. An
authored torch module receives batches to exercise the real one-shot guard. Its
manually supplied EMA count is test input, never an accepted optimizer witness.
The separate bounded native smoke verifies actual training and optimizer calls.
"""

import hashlib
import importlib
import json
from copy import deepcopy
from importlib.util import find_spec
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image
from test_recording_canvas_inputs import canvas_case

from maple_vision.catalog import canonical_json
from maple_vision.recording_canvas_inputs import materialize_collection_position_inputs
from maple_vision.recording_canvas_runtime import (
    _position_target_hashes,
    build_canvas_input_trainer,
)
from maple_vision.recording_training import train_recording_collection_yolo
from maple_vision.training import _offline_runtime


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def test_position_target_hashes_bind_actual_float32_arrays_and_empty_shapes():
    classes = np.array([[0], [1]], dtype=np.float32)
    boxes = np.array([[0.25, 0.75, 0.1, 0.2], [0.5, 0.25, 0.2, 0.3]], dtype=np.float32)
    indices = np.array([0, 1], dtype=np.float32)
    value = _position_target_hashes(classes, boxes, indices)
    assert value == {
        "cls_sha256": sha(classes.astype("<f4").tobytes()),
        "bboxes_sha256": sha(boxes.astype("<f4").tobytes()),
        "batch_idx_sha256": sha(indices.astype("<f4").tobytes()),
    }
    empty = _position_target_hashes(
        np.empty((0, 1), dtype=np.float32),
        np.empty((0, 4), dtype=np.float32),
        np.empty(0, dtype=np.float32),
    )
    assert set(empty.values()) == {sha(b"")}
    with pytest.raises(ValueError, match="float32"):
        _position_target_hashes(classes.astype(np.float64), boxes, indices)
    with pytest.raises(ValueError, match="float32"):
        _position_target_hashes(classes, boxes, indices.reshape(-1, 1))
    boxes[0, 0] = np.nan
    with pytest.raises(ValueError, match="finite"):
        _position_target_hashes(classes, boxes, indices)


def test_position_nominal_batch_preflight_does_not_read_source_or_start_attempt(tmp_path):
    output = tmp_path / "untouched" / "attempt"
    with pytest.raises(ValueError, match="nominal_batch_size equal"):
        train_recording_collection_yolo(
            tmp_path / "missing",
            output,
            tmp_path / "missing.yaml",
            epochs=5,
            image_size=512,
            batch=2,
            nominal_batch_size=4,
            input_contract="project_canvas320_position_v1",
        )
    assert not output.parent.exists()


@pytest.fixture
def boundary(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    if find_spec("ultralytics") is None:
        pytest.skip("optional ultralytics dependency is not installed")
    collection, _, expected, _ = canvas_case(tmp_path)
    derived = tmp_path / "derived"
    receipt = materialize_collection_position_inputs(collection, derived)
    original_image_open = Image.open
    with _offline_runtime(tmp_path / "inspect"):
        native = importlib.import_module("ultralytics.models.yolo.detect.train")
        monkeypatch.setattr(native.DetectionTrainer, "__init__", lambda self, *a, **k: None)
        cls = build_canvas_input_trainer(derived, receipt)
        trainer = cls()
    assert Image.open is original_image_open

    class AuthoredEntry(torch.nn.Module):
        def forward(self, batch):
            return batch["img"]

    trainer.args = SimpleNamespace(
        imgsz=512,
        amp=False,
        compile=False,
        multi_scale=0,
        rect=False,
        augment=False,
        single_cls=False,
        classes=None,
        tile=False,
        cache=False,
        fraction=1.0,
        channels_last=False,
        quantize=None,
        task="detect",
        workers=0,
        warmup_epochs=0,
        nbs=2,
        batch=2,
        epochs=5,
    )
    trainer.device = torch.device("cpu")
    trainer.batch_size = 2
    trainer.accumulate = 1
    trainer.epoch = 0
    trainer.ema = SimpleNamespace(updates=0)
    trainer.model = AuthoredEntry()
    bases = sorted(
        [s for s in receipt["samples"] if s["split"] == "train"], key=lambda s: s["image"]
    )

    def batch(selected=None):
        selected = bases if selected is None else selected
        arrays, classes, boxes, indices = [], [], [], []
        for index, sample in enumerate(selected):
            oracle = expected[sample["sample_id"]]
            arrays.append(np.ascontiguousarray(oracle["rgb"].transpose(2, 0, 1)))
            classes.extend([[t["class_index"]] for t in oracle["targets"]])
            boxes.extend([t["normalized_xywh"] for t in oracle["targets"]])
            indices.extend([index] * len(oracle["targets"]))
        return {
            "img": torch.from_numpy(np.stack(arrays)),
            "im_file": [str(derived / s["image"]) for s in selected],
            "cls": torch.tensor(classes, dtype=torch.float32).reshape(-1, 1),
            "bboxes": torch.tensor(boxes, dtype=torch.float32).reshape(-1, 4),
            "batch_idx": torch.tensor(indices, dtype=torch.float32),
        }

    return trainer, batch, bases, receipt, derived, expected


def test_five_epoch_boundary_selects_exact_native_pixel_placements(boundary):
    trainer, batch, bases, receipt, _, expected = boundary
    slots = ("center", "nw", "ne", "sw", "se")
    seen = {base["sample_id"]: [] for base in bases}
    for epoch in range(5):
        trainer.epoch = epoch
        trainer.ema.updates = epoch  # Authored boundary input, not actual training evidence.
        payload = trainer.preprocess_batch(batch())
        trainer.model(payload)
        for index, base in enumerate(bases):
            identity = base["sample_id"]
            slot = slots[(epoch + int(identity[:8], 16) % 5) % 5]
            seen[identity].append(slot)
            source = expected[identity]
            left, top, right, bottom = source["region"]
            width, height = right - left, bottom - top
            px, py = (320 - width) // 2, (320 - height) // 2
            if slot != "center":
                px = max(0, px - 32) if slot[1] == "w" else min(320 - width, px + 32)
                py = max(0, py - 32) if slot[0] == "n" else min(320 - height, py + 32)
            canvas = np.full((320, 320, 3), 114, dtype=np.uint8)
            canvas[py : py + height, px : px + width] = source["original"][top:bottom, left:right]
            rgb = np.asarray(Image.fromarray(canvas).resize((512, 512), Image.Resampling.BILINEAR))
            want = np.ascontiguousarray(rgb.transpose(2, 0, 1), dtype=np.float32) / np.float32(255)
            np.testing.assert_array_equal(payload["img"][index].numpy(), want)
    assert all(set(value) == set(slots) for value in seen.values())
    report = trainer.failure_input_contract_receipt()
    assert report["complete"] is False  # No fit or optimizer was run by this test.
    assert report["training_schedule"] == report["model_entry_training_schedule"]
    assert report["stages"] == report["model_entry_stages"]
    assert report["training_epoch_images"] == {str(i): len(bases) for i in range(1, 6)}
    assert len(report["stages"]["train"]["samples"]) == len(bases) * 5
    variants = {v["sample_id"]: v for v in receipt["variants"]}
    for index, row in enumerate(report["training_schedule"]):
        assert row["epoch_index"] == row["global_batch_index"] == index
        assert row["optimizer_updates_before"] == index
        assert row["batch_index"] == 0
        assert row["base_sample_ids"] == [base["sample_id"] for base in bases]
        assert row["float32_chw_sha256s"] == [
            variants[identity]["float32_tensor_sha256"] for identity in row["variant_sample_ids"]
        ]


@pytest.mark.parametrize("mutation", ["pixel", "targets", "indices", "epoch", "updates"])
def test_bad_base_or_epoch_rejected_before_any_model_entry(boundary, mutation):
    trainer, batch, _, _, _, _ = boundary
    value = batch()
    if mutation == "pixel":
        value["img"][0, 0, 0, 0] ^= 1
    elif mutation == "targets":
        value["bboxes"][0, 0] += 0.1
    elif mutation == "indices":
        value["batch_idx"][0] = 2
    elif mutation == "epoch":
        trainer.epoch = 1
    else:
        trainer.ema.updates = 1
    with pytest.raises(ValueError):
        trainer.preprocess_batch(value)
    receipt = trainer.failure_input_contract_receipt()
    assert not receipt["training_schedule"]
    assert receipt["model_entry_stages"]["train"]["images"] == 0


@pytest.mark.parametrize("mutation", ["pixels", "targets", "names", "indices"])
def test_actual_model_entry_rejects_mutation_after_preprocess_and_latches_failure(
    boundary, mutation
):
    trainer, batch, _, _, _, _ = boundary
    value = trainer.preprocess_batch(batch())
    if mutation == "pixels":
        value["img"][0, 0, 0, 0] += 0.1
    elif mutation == "targets":
        value["bboxes"][0, 0] += 0.1
    elif mutation == "names":
        value["im_file"].reverse()
    else:
        value["batch_idx"][0] = 1
    with pytest.raises(ValueError):
        trainer.model(value)
    with pytest.raises(ValueError, match="previous model entry"):
        trainer.preprocess_batch(batch())
    report = trainer.failure_input_contract_receipt()
    assert report["model_entry_error"]
    assert not report["model_entry_training_schedule"]


def test_epoch_cannot_advance_with_missing_base_or_repeat_the_same_base(boundary):
    trainer, batch, bases, _, _, _ = boundary
    trainer.model(trainer.preprocess_batch(batch([bases[0]])))
    trainer.ema.updates = 1
    with pytest.raises(ValueError, match="identity, split, shape or epoch"):
        trainer.preprocess_batch(batch([bases[0]]))
    trainer.epoch = 1
    with pytest.raises(ValueError, match="previous base coverage"):
        trainer.preprocess_batch(batch([bases[1]]))


def test_missing_forward_cannot_be_counted_as_a_completed_epoch(boundary):
    trainer, batch, _, _, _, _ = boundary
    trainer.preprocess_batch(batch())
    trainer.epoch = 1
    trainer.ema.updates = 1
    with pytest.raises(ValueError, match="previous model entry"):
        trainer.preprocess_batch(batch())
    report = trainer.failure_input_contract_receipt()
    assert report["model_entry_pending"] is True
    assert len(report["training_schedule"]) == 1
    assert not report["model_entry_training_schedule"]


@pytest.mark.parametrize(
    "mutation", ["order", "missing", "repeat", "source", "geometry", "targets", "path"]
)
def test_rebound_receipt_cannot_change_base_order_or_variant_contract(boundary, tmp_path, mutation):
    _, _, _, receipt, derived, _ = boundary
    bad = deepcopy(receipt)
    if mutation == "order":
        bad["base_loader_order"]["train"].reverse()
        bad["base_loader_order_sha256"] = sha(canonical_json(bad["base_loader_order"]).encode())
    elif mutation == "missing":
        bad["variants"].pop()
    elif mutation == "repeat":
        bad["variants"].append(deepcopy(bad["variants"][0]))
    elif mutation == "source":
        bad["variants"][0]["source_crop_sha256"] = "0" * 64
    elif mutation == "geometry":
        bad["variants"][0]["transform"]["pad_left"] += 1
    elif mutation == "targets":
        sample = next(v for v in bad["variants"] if v["targets"])
        sample["targets"][0]["normalized_xywh"][0] += 0.1
    else:
        bad["variants"][0]["image"] = "../escape.png"
    original = json.loads((derived / "manifest.json").read_bytes())
    # Rebind the manifest/receipt checksum, so rejection must come from the
    # semantic input contract rather than merely an unreconciled outer hash.
    raw = (canonical_json({key: bad[key] for key in original}) + "\n").encode()
    (derived / "manifest.json").write_bytes(raw)
    bad["manifest_sha256"] = sha(raw)
    with _offline_runtime(tmp_path / "inspect-rebound"):
        with pytest.raises(ValueError, match="position input|position variant"):
            build_canvas_input_trainer(derived, bad)
