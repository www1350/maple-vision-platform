"""Adversarial saved-contract fixtures; these are not measured training reports.

Pixels come from self-authored test recordings. Pipeline dictionaries below are
hand-constructed schema examples, never represented as native-run evidence.
"""

import hashlib
import json
from collections import Counter
from copy import deepcopy

import numpy as np
import pytest
from test_recording_collection_input import _make_collection

from maple_vision.catalog import canonical_json
from maple_vision.recording_canvas_inputs import materialize_collection_position_inputs
from maple_vision.recording_canvas_model import _derived, _pipeline
from maple_vision.recording_canvas_position_model import validate_position_progress
from maple_vision.recording_collection import create_recording_collection

SLOTS = ("center", "nw", "ne", "sw", "se")
STAGES = ("train", "epoch_validation", "final_validation")
RECEIPT_FIELDS = {
    "validated",
    "manifest_sha256",
    "frames",
    "split_frames",
    "class_counts",
    "omitted_canonical_views_materialized",
    "independent_session_evaluation",
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    return (canonical_json(value) + "\n").encode()


def rebind_manifest(derived):
    derived["manifest_sha256"] = sha(
        encoded({k: v for k, v in derived.items() if k not in RECEIPT_FIELDS})
    )


def rebind_review(derived, base):
    base["source_review_sha256"] = sha(encoded(base["source_review"]))
    for variant in derived["variants"]:
        if variant["base_sample_id"] == base["base_sample_id"]:
            variant["source_review_sha256"] = base["source_review_sha256"]


@pytest.fixture(scope="module")
def position_contract(tmp_path_factory):
    root = tmp_path_factory.mktemp("position-model-contract-fixture")
    _make_collection(root, selected=[[0, 1, 2], [0]], empty_samples=((0, 1),))
    annotation_path = root / "source_0/annotations.json"
    annotation = json.loads(annotation_path.read_bytes())
    # A fully reviewed class inventory can legitimately contain a body-only
    # view with partial pairing coverage. It must survive model packaging.
    row = annotation["frames"][2]
    row["objects"] = [item for item in row["objects"] if item["class_id"] == "player"]
    row["associations"] = []
    row["association_coverage"] = "partial"
    annotation_path.write_bytes(encoded(annotation))
    assignment_path = root / "assignment.json"
    assignment = json.loads(assignment_path.read_bytes())
    assignment["references"][0]["annotations_sha256"] = sha(annotation_path.read_bytes())
    assignment_path.write_bytes(encoded(assignment))
    collection = root / "partial-collection"
    create_recording_collection(assignment_path, root / "bindings.json", collection)
    return materialize_collection_position_inputs(collection, root / "position")


def targets_hashes(selected):
    classes, boxes, indices = [], [], []
    for index, sample in enumerate(selected):
        for target in sample["targets"]:
            classes.append([target["class_index"]])
            boxes.append(target["normalized_xywh"])
            indices.append(index)
    return {
        "cls_sha256": sha(np.asarray(classes, dtype="<f4").reshape(-1, 1).tobytes()),
        "bboxes_sha256": sha(np.asarray(boxes, dtype="<f4").reshape(-1, 4).tobytes()),
        "batch_idx_sha256": sha(np.asarray(indices, dtype="<f4").tobytes()),
    }


def synthetic_pipeline(derived, epochs=5, batch=2):
    """Construct a valid schema example independently of the native runtime."""
    by_slot = {(s["base_sample_id"], s["slot_id"]): s for s in derived["variants"]}
    rows, counts = [], Counter()
    for epoch in range(epochs):
        # Deliberately alternate base order: valid actual shuffle order should
        # be bound, not silently replaced by sorted IDs in the saved contract.
        order = derived["base_loader_order"]["train"][:: -1 if epoch % 2 else 1]
        for batch_index, start in enumerate(range(0, len(order), batch)):
            ids = order[start : start + batch]
            slots = [SLOTS[(epoch + int(base[:8], 16) % 5) % 5] for base in ids]
            selected = [by_slot[(base, slot)] for base, slot in zip(ids, slots, strict=True)]
            rows.append(
                {
                    "epoch_index": epoch,
                    "batch_index": batch_index,
                    "global_batch_index": len(rows),
                    "optimizer_updates_before": len(rows),
                    "base_sample_ids": ids,
                    "slot_ids": slots,
                    "variant_sample_ids": [s["sample_id"] for s in selected],
                    "image_sha256s": [s["image_sha256"] for s in selected],
                    "float32_chw_sha256s": [s["float32_tensor_sha256"] for s in selected],
                    **targets_hashes(selected),
                }
            )
            counts.update(s["image"] for s in selected)
    stages = {}
    identities = (
        "sample_id",
        "reference_id",
        "source_sha256",
        "session_id",
        "region",
        "group_id",
        "original_split",
        "source_sequence",
        "split",
        "base_sample_id",
        "variant_id",
        "slot_id",
        "image_sha256",
    )
    for name in STAGES:
        expected = (
            counts
            if name == "train"
            else Counter(
                {
                    s["image"]: epochs if name == "epoch_validation" else 1
                    for s in derived["variants"]
                    if s["split"] == "val"
                }
            )
        )
        selected = {s["image"]: s for s in derived["variants"] if s["image"] in expected}
        stages[name] = {
            "batches": len(rows)
            if name == "train"
            else (epochs if name == "epoch_validation" else 1),
            "images": sum(expected.values()),
            "samples": {
                filename: {
                    **{k: sample[k] for k in identities},
                    "rgb_sha256": sample["image_rgb_sha256"],
                    "float32_chw_sha256": sample["float32_tensor_sha256"],
                    "observations": expected[filename],
                }
                for filename, sample in selected.items()
            },
        }
    result = {
        "schema_version": 2,
        "contract": "project_canvas320_position_v1",
        "measurement": "native_preprocess_and_model_entry",
        "complete": True,
        "derived_manifest_sha256": derived["manifest_sha256"],
        "input_kind": derived["kind"],
        "source_collection_manifest_sha256": derived["source_collection_manifest_sha256"],
        "assignment_sha256": derived["assignment_sha256"],
        "audited_ultralytics": "8.4.218",
        "image_shape_chw": [3, 512, 512],
        "image_dtype": "float32",
        "device": "cpu",
        "normalization": "numpy_float32_divide_float32_255",
        "target_float32_absolute_tolerance": 2e-7,
        "epoch_validations": epochs,
        "final_validations": 1,
        "training_epoch_images": {
            str(e): derived["split_frames"]["train"] for e in range(1, epochs + 1)
        },
        "model_entry_pending": False,
        "model_entry_error": None,
        "input_spec": deepcopy(derived["input_spec"]),
        "train_target_measurement": "native_forward_batch_dictionary",
        "validation_target_measurement": "native_metric_batch",
        "target_array_encoding": "little_endian_float32_c_order",
        "base_loader_order": deepcopy(derived["base_loader_order"]),
        "base_loader_order_sha256": derived["base_loader_order_sha256"],
        "scope": "reviewed preprocessing and network entries; not a global forward counter",
        "implementation_sha256": "1" * 64,
        "dependencies": {"ultralytics": "8.4.218", "torch": "fixture-version"},
        "stages": stages,
        "model_entry_stages": deepcopy(stages),
        "validation_target_stages": {name: deepcopy(stages[name]) for name in STAGES[1:]},
        "training_schedule": rows,
        "model_entry_training_schedule": deepcopy(rows),
        "training_base_batch_order_sha256": "",
    }
    rebind_schedule(result)
    return result


def rebind_schedule(pipeline):
    pipeline["model_entry_training_schedule"] = deepcopy(pipeline["training_schedule"])
    pipeline["training_base_batch_order_sha256"] = sha(
        canonical_json(
            [
                {"epoch_index": row["epoch_index"], "base_sample_ids": row["base_sample_ids"]}
                for row in pipeline["training_schedule"]
            ]
        ).encode()
    )


def test_complete_empty_and_body_only_partial_reviews_survive_saved_model_contract(
    position_contract,
):
    original = deepcopy(position_contract)
    assert _derived(position_contract) == original
    empty = [b for b in position_contract["base_samples"] if not b["source_review"]["objects"]]
    partial = [
        b
        for b in position_contract["base_samples"]
        if b["source_review"]["association_coverage"] == "partial"
    ]
    assert len(empty) == len(partial) == 1
    assert partial[0]["source_review"]["complete_classes"] == ["player", "actor_caption"]
    pipeline = synthetic_pipeline(position_contract)
    assert _pipeline(pipeline, position_contract, 5) == pipeline
    progress = {
        "accumulate": 1,
        "loader_batch_size": 2,
        "batches_per_epoch": 2,
        "optimizer_steps": 10,
        "epochs": [{"optimizer_steps": 2} for _ in range(5)],
    }
    validate_position_progress(
        pipeline, progress, {"batch": 2, "nominal_batch_size": 2, "epochs": 5}, position_contract
    )
    assert position_contract == original


def test_zero_object_batches_still_have_complete_variant_and_target_witnesses(position_contract):
    pipeline = synthetic_pipeline(position_contract, batch=1)
    assert _pipeline(pipeline, position_contract, 5) == pipeline
    empty = next(
        base["base_sample_id"]
        for base in position_contract["base_samples"]
        if not base["source_review"]["objects"]
    )
    rows = [row for row in pipeline["training_schedule"] if row["base_sample_ids"] == [empty]]
    assert len(rows) == 5
    assert {row["slot_ids"][0] for row in rows} == set(SLOTS)
    for row in rows:
        assert row["cls_sha256"] == row["bboxes_sha256"] == row["batch_idx_sha256"] == sha(b"")
        assert len(row["image_sha256s"]) == len(row["float32_chw_sha256s"]) == 1


@pytest.mark.parametrize(
    "mutation",
    [
        "boolean_schema",
        "unknown_variant",
        "wrong_geometry",
        "missing_target",
        "wrong_label",
        "wrong_annotation",
        "cross_split_variant",
        "reordered_bases",
        "incomplete_review",
        "unknown_reference",
        "invalid_previous_use",
        "unknown_group",
    ],
)
def test_rehashed_derived_metadata_must_remain_source_compatible(position_contract, mutation):
    value = deepcopy(position_contract)
    variant = next(v for v in value["variants"] if v["slot_id"] != "center" and v["objects"])
    base = next(
        b for b in value["base_samples"] if b["base_sample_id"] == variant["base_sample_id"]
    )
    if mutation == "boolean_schema":
        value["schema_version"] = True
    elif mutation == "unknown_variant":
        variant["unreviewed_data"] = False
    elif mutation == "wrong_geometry":
        variant["transform"]["pad_left"] += 1
    elif mutation == "missing_target":
        variant["targets"].pop()
    elif mutation == "wrong_label":
        variant["label_sha256"] = sha(b"")
    elif mutation == "wrong_annotation":
        variant["source_annotation_sha256"] = "0" * 64
    elif mutation == "cross_split_variant":
        other = next(v for v in value["variants"] if v["split"] == "val")
        variant["image_rgb_sha256"] = other["image_rgb_sha256"]
    elif mutation == "reordered_bases":
        value["base_samples"].reverse()
    elif mutation == "incomplete_review":
        base["source_review"]["complete_classes"] = ["player"]
        rebind_review(value, base)
    elif mutation == "unknown_reference":
        value["references"][0]["independent_holdout"] = True
    elif mutation == "invalid_previous_use":
        value["references"][0]["previous_use"] = []
    elif mutation == "unknown_group":
        value["source_groups"][0]["independent_holdout"] = True
    rebind_manifest(value)
    with pytest.raises(ValueError):
        _derived(value)


@pytest.mark.parametrize(
    "mutation",
    [
        "boolean_epoch",
        "wrong_slot",
        "wrong_variant",
        "wrong_tensor",
        "loss_target",
        "loss_class",
        "loss_batch_index",
        "duplicate_base",
        "omitted_base",
        "epoch_order",
        "global_batch",
        "optimizer_counter",
        "unknown_row",
        "unknown_pipeline",
        "base_loader_order",
        "entry_mismatch",
        "validation_target_mismatch",
        "validation_variant",
    ],
)
def test_pipeline_rebinding_cannot_hide_wrong_schedule_or_actual_targets(
    position_contract, mutation
):
    pipeline = synthetic_pipeline(position_contract)
    row = pipeline["training_schedule"][0]
    if mutation == "boolean_epoch":
        row["epoch_index"] = False
    elif mutation == "wrong_slot":
        row["slot_ids"][0] = SLOTS[(SLOTS.index(row["slot_ids"][0]) + 1) % 5]
    elif mutation == "wrong_variant":
        row["variant_sample_ids"][0] = row["base_sample_ids"][0]
    elif mutation == "wrong_tensor":
        row["float32_chw_sha256s"][0] = "0" * 64
    elif mutation == "loss_target":
        row["bboxes_sha256"] = sha(b"")
    elif mutation == "loss_class":
        row["cls_sha256"] = "0" * 64
    elif mutation == "loss_batch_index":
        row["batch_idx_sha256"] = sha(b"")
    elif mutation == "duplicate_base":
        row["base_sample_ids"][1] = row["base_sample_ids"][0]
    elif mutation == "omitted_base":
        pipeline["training_schedule"].pop()
    elif mutation == "epoch_order":
        pipeline["training_schedule"][0], pipeline["training_schedule"][2] = (
            pipeline["training_schedule"][2],
            pipeline["training_schedule"][0],
        )
    elif mutation == "global_batch":
        row["global_batch_index"] = 1
    elif mutation == "optimizer_counter":
        row["optimizer_updates_before"] = 1
    elif mutation == "unknown_row":
        row["unspecified_slot_override"] = False
    elif mutation == "unknown_pipeline":
        pipeline["unreviewed_option"] = True
    elif mutation == "base_loader_order":
        pipeline["base_loader_order"]["train"].reverse()
        pipeline["base_loader_order_sha256"] = sha(
            canonical_json(pipeline["base_loader_order"]).encode()
        )
    elif mutation == "validation_variant":
        stage = pipeline["stages"]["final_validation"]
        key = next(iter(stage["samples"]))
        stage["samples"][key]["slot_id"] = "nw"
        pipeline["model_entry_stages"]["final_validation"] = deepcopy(stage)
        pipeline["validation_target_stages"]["final_validation"] = deepcopy(stage)
    rebind_schedule(pipeline)
    if mutation == "entry_mismatch":
        pipeline["model_entry_training_schedule"][0]["bboxes_sha256"] = "0" * 64
    elif mutation == "validation_target_mismatch":
        pipeline["validation_target_stages"]["final_validation"]["images"] = 0
    with pytest.raises(ValueError):
        _pipeline(pipeline, position_contract, 5)


@pytest.mark.parametrize(
    "mutation",
    ["accumulation", "loader_size", "update_budget", "partial_batch", "per_epoch_updates"],
)
def test_native_progress_must_use_base_sized_fixed_budget(position_contract, mutation):
    pipeline = synthetic_pipeline(position_contract)
    progress = {
        "accumulate": 1,
        "loader_batch_size": 2,
        "batches_per_epoch": 2,
        "optimizer_steps": 10,
        "epochs": [{"optimizer_steps": 2} for _ in range(5)],
    }
    if mutation == "accumulation":
        progress["accumulate"] = 2
    elif mutation == "loader_size":
        progress["loader_batch_size"] = 1
    elif mutation == "update_budget":
        progress["optimizer_steps"] = 40
    elif mutation == "partial_batch":
        pipeline["training_schedule"][0]["base_sample_ids"].pop()
    elif mutation == "per_epoch_updates":
        progress["epochs"][0]["optimizer_steps"] = 1
    with pytest.raises(ValueError):
        validate_position_progress(
            pipeline,
            progress,
            {"batch": 2, "nominal_batch_size": 2, "epochs": 5},
            position_contract,
        )


@pytest.mark.parametrize("position_adapter", [False, True])
def test_explicit_adapter_rejects_other_contract_before_native_model(
    tmp_path, monkeypatch, position_adapter
):
    from maple_vision.recording_canvas_detector import (
        RecordingCanvasDetector,
        RecordingPositionCanvasDetector,
    )

    _make_collection(tmp_path)
    monkeypatch.setattr(
        "maple_vision.recording_canvas_detector.load_canvas_model",
        lambda *_: {
            "contract": "project_canvas320_v1"
            if position_adapter
            else "project_canvas320_position_v1"
        },
    )

    def forbidden(*args, **kwargs):
        pytest.fail("wrong model contract reached native loader")

    monkeypatch.setattr("maple_vision.recording_canvas_detector.OnnxDetector", forbidden)
    adapter = RecordingPositionCanvasDetector if position_adapter else RecordingCanvasDetector
    with pytest.raises(ValueError, match="adapter differs"):
        adapter(
            tmp_path / "source_0/recording",
            tmp_path / "unused.onnx",
            tmp_path / "unused.json",
            region=(7, 9, 192, 244),
        )
