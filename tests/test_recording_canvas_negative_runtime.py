"""One bounded native check for reviewed empty ROIs, using self-authored pixels.

This verifies target shapes and actual image/target accounting, not real-video
accuracy. It performs one epoch, no export, no deployment and no candidate run.
"""

import importlib
import json
from collections import Counter
from functools import wraps
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from test_recording_canvas_inputs import REGIONS, files
from test_recording_canvas_runtime import NATIVE, STAGES, _json, _raw_oracle, _sha, _tensor
from test_recording_collection_input import _make_collection

from maple_vision.recording_collection import validate_recording_collection
from maple_vision.recording_training import train_recording_collection_yolo
from maple_vision.training import _offline_runtime


def _negative_case(tmp_path):
    arrays = []
    for index, (left, top, right, bottom) in enumerate(REGIONS):
        pair = []
        for sequence in (0, 1):
            image = Image.new("RGB", (400, 360), (21 + 30 * index, 43 + sequence, 67))
            draw = ImageDraw.Draw(image)
            if sequence == 0:
                draw.rectangle((left + 5, top + 3, right - 10, bottom - 18), fill=(220, 30, 40))
                draw.rectangle((left, bottom - 12, right - 1, bottom - 3), fill=(30, 90, 230))
            else:
                # This green disk is an explicitly authored non-target, not an
                # omitted player/caption. Both classes are completely reviewed.
                draw.ellipse((left + 20, top + 20, left + 42, top + 42), fill=(40, 160, 70))
            pair.append(np.array(image))
        arrays.append(pair)
    collection, config, _, objects, originals = _make_collection(
        tmp_path,
        regions=REGIONS,
        arrays=arrays,
        selected=[[0, 1], [0, 1]],
        empty_samples={(0, 1), (1, 1)},
    )
    manifest = json.loads((collection / "manifest.json").read_bytes())
    expected = {}
    for sample in manifest["samples"]:
        identity = sample["sample_id"]
        rgb = _raw_oracle(collection / sample["source_image"], sample["region"])
        expected[identity] = {
            "sample": sample,
            "tensor": _tensor(rgb),
            "targets": objects[identity],
        }
        assert sample["objects"] == len(objects[identity])
        if not objects[identity]:
            assert (collection / sample["label"]).read_bytes() == b""
            assert sample["class_counts"] == {"player": 0, "actor_caption": 0}
    return collection, config, expected, originals


@NATIVE
def test_reviewed_empty_rois_reach_native_train_and_both_validation_stages(tmp_path, monkeypatch):
    import torch

    collection, config, expected, originals = _negative_case(tmp_path)
    before = files(collection)
    source_receipt = validate_recording_collection(collection)
    assert source_receipt["split_frames"] == {"train": 2, "val": 2}
    assert source_receipt["class_counts"] == {
        "train": {"player": 1, "actor_caption": 1},
        "val": {"player": 1, "actor_caption": 1},
    }
    network = {stage: [] for stage in STAGES}
    targets = {stage: [] for stage in STAGES}
    losses, metric_rows, validation_counts = [], [], []
    phase = {"value": None}
    with _offline_runtime(tmp_path / "inspect-native"):
        validator_class = importlib.import_module("ultralytics.engine.validator").BaseValidator
        detection_class = importlib.import_module("ultralytics.nn.tasks").DetectionModel
        metric_class = importlib.import_module(
            "ultralytics.models.yolo.detect.val"
        ).DetectionValidator
        stats_class = importlib.import_module("ultralytics.utils.metrics").DetMetrics
    original_validation = validator_class.__call__
    original_loss = detection_class.loss
    original_metrics = metric_class.update_metrics
    original_stats = stats_class.update_stats

    def inspect_targets(batch, stage):
        classes = batch["cls"].detach().cpu().numpy()
        boxes = batch["bboxes"].detach().cpu().numpy()
        indices = batch["batch_idx"].detach().cpu().numpy()
        assert classes.ndim == 2 and classes.shape[1] == 1
        assert boxes.shape == (len(classes), 4) and indices.shape == (len(classes),)
        for index, filename in enumerate(batch["im_file"]):
            identity = Path(filename).stem
            oracle = expected[identity]
            assert oracle["sample"]["split"] == ("train" if stage == "train" else "val")
            selected = indices == index
            count = len(oracle["targets"])
            assert classes[selected].shape == (count, 1)
            assert boxes[selected].shape == (count, 4)
            if count:
                np.testing.assert_array_equal(classes[selected], np.array([[0], [1]]))
            else:
                assert classes[selected].size == boxes[selected].size == 0
            targets[stage].append(
                {
                    "sample_id": identity,
                    "source_sha256": oracle["sample"]["source_sha256"],
                    "source_sequence": oracle["sample"]["source_sequence"],
                    "region": oracle["sample"]["region"],
                    "target_count": count,
                    "class_shape": list(classes[selected].shape),
                    "box_shape": list(boxes[selected].shape),
                }
            )

    def network_entry(module, arguments):
        if not isinstance(module, detection_class) or not arguments:
            return
        value = arguments[0]
        if isinstance(value, dict):
            stage, tensor = "train", value["img"]
            inspect_targets(value, stage)
        elif phase["value"] is not None:
            stage, tensor = phase["value"], value
            if not torch.count_nonzero(tensor):
                return  # Ignore the native backend's documented zero warmup.
        else:
            return
        assert tensor.device.type == "cpu" and tensor.dtype == torch.float32
        assert tuple(tensor.shape[1:]) == (3, 512, 512)
        for actual in tensor.detach().cpu().numpy():
            identities = [
                key for key, item in expected.items() if np.array_equal(actual, item["tensor"])
            ]
            assert len(identities) == 1
            identity = identities[0]
            assert expected[identity]["sample"]["split"] == ("train" if stage == "train" else "val")
            network[stage].append(identity)

    @wraps(original_loss)
    def measured_loss(model, batch, preds=None):
        result = original_loss(model, batch, preds)
        if model.training:
            assert len(batch["im_file"]) == 1  # Every negative gets an all-negative batch.
            loss, components = result
            assert torch.isfinite(loss).all()
            assert all(torch.isfinite(value).all() for value in components.values())
            negative = batch["cls"].shape[0] == 0
            if negative:
                assert tuple(batch["cls"].shape) == (0, 1)
                assert tuple(batch["bboxes"].shape) == (0, 4)
                assert tuple(batch["batch_idx"].shape) == (0,)
                assert float(components["cls_loss"]) > 0
            losses.append(
                {
                    "sample_id": Path(batch["im_file"][0]).stem,
                    "all_negative_batch": negative,
                    "loss": loss.detach().cpu().tolist(),
                    "components": {key: float(value) for key, value in components.items()},
                }
            )
        return result

    @wraps(original_validation)
    def measured_validation(validator, trainer=None, model=None, **kwargs):
        previous = phase["value"]
        stage = "epoch_validation" if trainer is not None else "final_validation"
        phase["value"] = stage
        try:
            result = original_validation(validator, trainer=trainer, model=model, **kwargs)
            assert validator.seen == 2
            np.testing.assert_array_equal(validator.metrics.nt_per_class, [1, 1])
            np.testing.assert_array_equal(validator.metrics.nt_per_image, [1, 1])
            validation_counts.append(
                {
                    "stage": stage,
                    "images_seen": validator.seen,
                    "targets_per_class": validator.metrics.nt_per_class.tolist(),
                    "positive_images_per_class": validator.metrics.nt_per_image.tolist(),
                }
            )
            return result
        finally:
            phase["value"] = previous

    @wraps(original_metrics)
    def measured_metrics(validator, predictions, batch):
        stage = "epoch_validation" if validator.training else "final_validation"
        inspect_targets(batch, stage)
        return original_metrics(validator, predictions, batch)

    @wraps(original_stats)
    def measured_stats(metrics, row):
        identity = Path(row["im_name"]).stem
        count = len(expected[identity]["targets"])
        assert len(row["target_cls"]) == count
        if not count:
            assert len(row["target_img"]) == 0 and not row["tp"].any()
        result = original_stats(metrics, row)
        metric_rows.append(
            {
                "stage": phase["value"],
                "sample_id": identity,
                "target_count": count,
                "predictions": len(row["pred_cls"]),
                "true_positives_at_each_iou": row["tp"].sum(axis=0).tolist(),
            }
        )
        return result

    monkeypatch.setattr(detection_class, "loss", measured_loss)
    monkeypatch.setattr(validator_class, "__call__", measured_validation)
    monkeypatch.setattr(metric_class, "update_metrics", measured_metrics)
    monkeypatch.setattr(stats_class, "update_stats", measured_stats)
    hook = torch.nn.modules.module.register_module_forward_pre_hook(network_entry)
    try:
        result = train_recording_collection_yolo(
            collection,
            tmp_path / "training",
            config,
            epochs=1,
            image_size=512,
            batch=1,
            nominal_batch_size=1,
            seed=19,
            threads=2,
            input_contract="project_canvas320_v1",
        )
    finally:
        hook.remove()
        _json(
            tmp_path / "negative-native-observations.json",
            {
                "scope": "self_authored_engineering_only",
                "training_invocations": 1,
                "actual_network_images": network,
                "actual_targets": targets,
                "completed_training_loss_batches": losses,
                "native_metric_rows": metric_rows,
                "validation_denominators": validation_counts,
            },
        )
    assert len(losses) == 2 and sum(row["all_negative_batch"] for row in losses) == 1
    for stage in STAGES:
        split = "train" if stage == "train" else "val"
        wanted = Counter(key for key, item in expected.items() if item["sample"]["split"] == split)
        assert Counter(network[stage]) == wanted
        assert Counter(row["sample_id"] for row in targets[stage]) == wanted
        assert sum(row["target_count"] == 0 for row in targets[stage]) == 1
    for stage in STAGES[1:]:
        rows = [row for row in metric_rows if row["stage"] == stage]
        assert len(rows) == 2 and sum(row["target_count"] == 0 for row in rows) == 1
    assert len(validation_counts) == 2
    pipeline = result["input_pipeline"]
    assert pipeline["complete"] is True
    assert pipeline["model_entry_stages"] == pipeline["stages"]
    assert pipeline["validation_target_stages"] == {
        stage: pipeline["stages"][stage] for stage in STAGES[1:]
    }
    assert pipeline["training_epoch_images"] == {"1": 2}
    assert pipeline["epoch_validations"] == pipeline["final_validations"] == 1
    for stage in STAGES:
        assert pipeline["stages"][stage]["images"] == 2
        for row in pipeline["stages"][stage]["samples"].values():
            assert row["observations"] == 1
            assert row["float32_chw_sha256"] == _sha(expected[row["sample_id"]]["tensor"].tobytes())
    assert result["training_progress"]["optimizer_steps"] == 2
    assert validate_recording_collection(collection) == source_receipt
    assert files(collection) == before
    assert all(path.read_bytes() == raw for path, raw in originals.items())
    for sample in result["derived_inputs"]["samples"]:
        if sample["source_sequence"] == 1:
            assert sample["targets"] == [] and sample["objects"] == 0
            assert (tmp_path / "training/project_inputs" / sample["label"]).read_bytes() == b""
