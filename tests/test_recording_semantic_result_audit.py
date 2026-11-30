"""Independent saved-number mutations; no model construction or inference."""

import copy
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest

SCRIPT = Path(__file__).parents[1] / "scripts/audit_recording_semantic_result.py"
SPEC = importlib.util.spec_from_file_location("semantic_result_audit_probe", SCRIPT)
assert SPEC and SPEC.loader
audit = importlib.util.module_from_spec(SPEC)
sys.path.insert(0, str(SCRIPT.parent))
try:
    SPEC.loader.exec_module(audit)
finally:
    sys.path.pop(0)
pure = audit.pure
ROOT = SCRIPT.parents[1]


def hash_text(text):
    return hashlib.sha256(text.encode()).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pure.encoded(value) + b"\n")


def read(path):
    return json.loads(path.read_bytes())


def target_arrays(selected):
    """Independent flattened arrays for the synthetic observed native batches."""
    classes, boxes, ids = [], [], []
    for index, variant in enumerate(selected):
        for target in variant["targets"]:
            classes.append(target["class_index"])
            boxes.extend(target["normalized_xywh"])
            ids.append(index)
    return {
        name: hashlib.sha256(np.array(values, dtype="<f4").tobytes()).hexdigest()
        for name, values in (
            ("cls_sha256", classes),
            ("bboxes_sha256", boxes),
            ("batch_idx_sha256", ids),
        )
    }


@pytest.fixture(scope="module")
def numbers():
    """Invented native witnesses with explicit blank views and all five placements."""
    bases, variants, reviews = [], [], {}
    placements = {
        "center": (150, 150),
        "nw": (118, 118),
        "ne": (182, 118),
        "sw": (118, 182),
        "se": (182, 182),
    }
    for i in range(42):
        sid, rid, split = hash_text(f"base-{i}"), f"r{i}", "train" if i < 32 else "val"
        base = {
            "sample_id": sid,
            "reference_id": rid,
            "source_sequence": i,
            "region": [0, 0, 20, 20],
            "split": split,
        }
        bases.append(base)
        objects = (
            []
            if i % 3 == 0
            else [
                {"object_id": "body", "class_id": "player", "bbox": [2, 2, 7, 10]},
                {"object_id": "caption", "class_id": "actor_caption", "bbox": [0, 11, 12, 15]},
            ]
        )
        reviews[rid] = {i: {"complete_classes": ["player", "actor_caption"], "objects": objects}}
        for slot in placements if split == "train" else ["center"]:
            px, py = placements[slot]
            targets = []
            for obj in objects:
                a, b, c, d = obj["bbox"]
                targets.append(
                    {
                        **{k: obj[k] for k in ("object_id", "class_id")},
                        "class_index": 0 if obj["class_id"] == "player" else 1,
                        "source_bbox": obj["bbox"],
                        "canonical_bbox": [
                            (a + px) * 1.6,
                            (b + py) * 1.6,
                            (c + px) * 1.6,
                            (d + py) * 1.6,
                        ],
                        "normalized_xywh": [
                            (a + c + 2 * px) / 640,
                            (b + d + 2 * py) / 640,
                            (c - a) / 320,
                            (d - b) / 320,
                        ],
                    }
                )
            vid = hash_text(sid + slot)
            variants.append(
                {
                    **base,
                    "sample_id": vid,
                    "base_sample_id": sid,
                    "variant_id": vid,
                    "slot_id": slot,
                    "image": f"variants/{vid}.png",
                    "image_sha256": hash_text("png" + vid),
                    "image_rgb_sha256": hash_text("rgb" + vid),
                    "float32_tensor_sha256": hash_text("tensor" + vid),
                    "session_id": split,
                    "source_sha256": hash_text(split),
                    "group_id": split,
                    "original_split": "excluded",
                    "targets": targets,
                }
            )
    order = {
        split: [b["sample_id"] for b in bases if b["split"] == split] for split in ("train", "val")
    }
    indexed = {(v["base_sample_id"], v["slot_id"]): v for v in variants}
    schedule = []
    canonical_schedule = []
    slots = list(placements)
    for epoch in range(200):
        chosen_ids = order["train"][epoch % 32 :] + order["train"][: epoch % 32]
        for batch in range(8):
            ids = chosen_ids[batch * 4 : batch * 4 + 4]
            chosen = [indexed[sid, slots[(epoch + int(sid[:8], 16)) % 5]] for sid in ids]
            schedule.append(
                {
                    "epoch_index": epoch,
                    "batch_index": batch,
                    "global_batch_index": len(schedule),
                    "optimizer_updates_before": len(schedule),
                    "base_sample_ids": ids,
                    "slot_ids": [v["slot_id"] for v in chosen],
                    "variant_sample_ids": [v["variant_id"] for v in chosen],
                    "image_sha256s": [v["image_sha256"] for v in chosen],
                    "float32_chw_sha256s": [v["float32_tensor_sha256"] for v in chosen],
                    **target_arrays(chosen),
                }
            )
        canonical_schedule.append(
            {
                "epoch_index": epoch,
                "selections": [
                    {
                        "base_sample_id": sid,
                        "slot_id": slots[(epoch + int(sid[:8], 16)) % 5],
                        "variant_id": indexed[sid, slots[(epoch + int(sid[:8], 16)) % 5]][
                            "variant_id"
                        ],
                    }
                    for sid in order["train"]
                ],
            }
        )
    derived = {
        "frames": 42,
        "split_frames": {"train": 32, "val": 10},
        "contract": audit.CONTRACT,
        "input_spec": pure.INPUT_SPEC,
        "base_loader_order": order,
        "samples": bases,
        "variants": variants,
    }
    progress = {
        "complete": True,
        "epochs_completed": 200,
        "train_images": 32,
        "loader_batch_size": 4,
        "configured_batch_size": 4,
        "nominal_batch_size": 4,
        "accumulate": 1,
        "batches_per_epoch": 8,
        "adamw_parameters_with_state": 71,
        **dict.fromkeys(
            (
                "optimizer_steps",
                "microbatches_started",
                "microbatches_completed",
                "ema_updates",
                "adamw_step_min",
                "adamw_step_max",
            ),
            1600,
        ),
        "epochs": [
            {
                "epoch": e,
                "microbatches": 8,
                "optimizer_steps": 8,
                "ema_updates": 8,
                "accumulate": 1,
                "optimizer_steps_total": 8 * e,
                "ema_updates_total": 8 * e,
            }
            for e in range(1, 201)
        ],
    }
    witnesses = {
        v["image"]: {
            **{k: v[k] for k in pure.IDENTITY_FIELDS},
            "base_sample_id": v["base_sample_id"],
            "variant_id": v["variant_id"],
            "slot_id": v["slot_id"],
            "image_sha256": v["image_sha256"],
            "rgb_sha256": v["image_rgb_sha256"],
            "float32_chw_sha256": v["float32_tensor_sha256"],
        }
        for v in variants
    }
    stages = {}
    for name, split, count, batches in (
        ("train", "train", 40, 1600),
        ("epoch_validation", "val", 200, 400),
        ("final_validation", "val", 1, 2),
    ):
        samples = {
            name: {**row, "observations": count}
            for name, row in witnesses.items()
            if row["split"] == split
        }
        stages[name] = {"images": len(samples) * count, "batches": batches, "samples": samples}
    pipeline = {
        "complete": True,
        "model_entry_pending": False,
        "model_entry_error": None,
        "epoch_validations": 200,
        "final_validations": 1,
        "contract": audit.CONTRACT,
        "input_spec": pure.INPUT_SPEC,
        "training_epoch_images": {str(e): 32 for e in range(1, 201)},
        "train_target_measurement": "native_forward_batch_dictionary",
        "validation_target_measurement": "native_metric_batch",
        "target_array_encoding": "little_endian_float32_c_order",
        "stages": stages,
        "model_entry_stages": copy.deepcopy(stages),
        "validation_target_stages": {
            k: copy.deepcopy(stages[k]) for k in ("epoch_validation", "final_validation")
        },
        "base_loader_order": order,
        "base_loader_order_sha256": pure.digest(order),
        "training_schedule": schedule,
        "model_entry_training_schedule": copy.deepcopy(schedule),
        "training_base_batch_order_sha256": pure.digest(
            [{k: row[k] for k in ("epoch_index", "base_sample_ids")} for row in schedule]
        ),
    }
    return (
        {
            "derived_inputs": derived,
            "training_progress": progress,
            "input_pipeline": pipeline,
            "settings": {
                "epochs": 200,
                "image_size": 512,
                "batch": 4,
                "nominal_batch_size": 4,
                "seed": 20261129,
                "input_contract": audit.CONTRACT,
                "pretrained": False,
                "optimizer": "AdamW",
                "geometric_augmentation": False,
                "color_augmentation": False,
                "cpu_threads": 2,
                "device": "cpu",
                "learning_rate": 0.001,
                "checkpoint_selection": "best_validation_fitness_within_fixed_epoch_budget",
            },
        },
        {
            "training": read(ROOT / audit.BASELINE_PROTOCOL["path"])["training"],
            "derived_contract": {
                "base_frames": 42,
                "train_base_frames": 32,
                "validation_base_frames": 10,
                "added_training_views": 10,
                "expected_optimizer_steps": 1600,
                "expected_batches_per_epoch": 8,
                "epochs": 200,
                "expected_native_stage_images": {
                    "train": 6400,
                    "epoch_validation": 2000,
                    "final_validation": 10,
                },
                "stored_train_variants": 160,
                "train_exposures_per_base_slot": 40,
                "base_loader_order_sha256": pure.digest(order),
                "epoch_slot_schedule_sha256": pure.digest(canonical_schedule),
                "baseline_optimizer_steps": 1200,
                "matched_compute": False,
                "single_factor_effect_identified": False,
            },
        },
        reviews,
    )


def test_all_native_numbers_and_loss_schedule_recomputed_without_native_imports(numbers):
    with pure.no_native_imports() as attempted:
        result = audit.verify_training_numbers(*numbers)
    assert attempted == []
    assert result["optimizer_steps"] == 1600 and result["train_exposures"] == 6400
    assert result["schedule"]["slot_observations"] == [40] * 160
    assert result["schedule"]["loss_target_hashes_recomputed_from_original_integer_boxes"] is True


@pytest.mark.parametrize(
    "fault",
    [
        "updates",
        "epoch_update",
        "ema",
        "forward",
        "wrong_slot",
        "missing_base",
        "wrong_target",
        "wrong_tensor",
        "wrong_source_object",
        "removed_source_object",
        "exposures",
        "slot_exposures",
        "validation_missing",
        "final_missing",
        "wrong_denominator",
        "wrong_order_hash",
        "unknown_complete",
        "wrong_registered_budget",
        "changed_seed",
        "changed_optimizer",
        "changed_learning_rate",
    ],
)
def test_self_consistent_totals_cannot_hide_wrong_saved_witnesses(numbers, fault):
    training, protocol, reviews = copy.deepcopy(numbers)
    pipeline = training["input_pipeline"]
    if fault == "updates":
        training["training_progress"]["optimizer_steps"] = 1200
    elif fault == "epoch_update":
        training["training_progress"]["epochs"][50]["optimizer_steps"] = 7
    elif fault == "ema":
        training["training_progress"]["ema_updates"] = 1599
    elif fault == "forward":
        pipeline["model_entry_training_schedule"].pop()
    elif fault in {"wrong_slot", "missing_base", "wrong_target", "wrong_tensor"}:
        for key in ("training_schedule", "model_entry_training_schedule"):
            row = pipeline[key][100]
            if fault == "wrong_slot":
                row["slot_ids"][0] = "center" if row["slot_ids"][0] != "center" else "nw"
            elif fault == "missing_base":
                row["base_sample_ids"][0] = row["base_sample_ids"][1]
            elif fault == "wrong_target":
                row["bboxes_sha256"] = "0" * 64
            else:
                row["float32_chw_sha256s"][0] = "0" * 64
    elif fault == "wrong_source_object":
        reviews["r1"][1]["objects"][0]["bbox"][0] += 1
    elif fault == "removed_source_object":
        reviews["r1"][1]["objects"].pop()
    elif fault == "exposures":
        pipeline["stages"]["train"]["images"] = 4400
    elif fault == "slot_exposures":
        next(iter(pipeline["stages"]["train"]["samples"].values()))["observations"] = 41
    elif fault == "validation_missing":
        pipeline["stages"]["epoch_validation"]["images"] = 1999
    elif fault == "final_missing":
        pipeline["stages"]["final_validation"]["images"] = 9
    elif fault == "wrong_denominator":
        training["derived_inputs"]["split_frames"]["train"] = 31
    elif fault == "wrong_order_hash":
        pipeline["base_loader_order_sha256"] = "0" * 64
    elif fault == "wrong_registered_budget":
        protocol["derived_contract"]["expected_optimizer_steps"] = 1200
    elif fault == "changed_seed":
        training["settings"]["seed"] += 1
    elif fault == "changed_optimizer":
        training["settings"]["optimizer"] = "SGD"
    elif fault == "changed_learning_rate":
        training["settings"]["learning_rate"] = 0.01
    else:
        reviews["r1"][1]["complete_classes"] = ["player"]
    with pure.no_native_imports(), pytest.raises((ValueError, KeyError)):
        audit.verify_training_numbers(training, protocol, reviews)


def blank_audit(root=ROOT, run=Path("/unread")):
    value = object.__new__(audit.SemanticAudit)
    value.root, value.run = root, run
    value.checks, value.failures, value.read_hashes, value.result = 0, [], {}, {}
    return value


@pytest.mark.parametrize(
    "fault", [None, "change_micro", "delete_prediction", "complete_as_partial", "changed_iou"]
)
def test_saved_validation_rematched_from_detections_and_original_references(fault):
    protocol = read(ROOT / audit.BASELINE_PROTOCOL["path"])
    reference = next(r for r in protocol["references"] if r["reference_id"] == "forest_ii_complete")
    labels = read(ROOT / reference["annotations"]["path"])
    selected = set(reference["selected_sequences"])
    for row in labels["frames"]:
        row["split"] = "evaluation" if row["source_sequence"] in selected else "excluded"
    report = read(
        ROOT
        / "reports/recording-reviews/2026-11-29-position-candidate"
        / "benchmarks/forest_ii_complete.json"
    )
    rows = [
        {
            "source_sequence": d["source_sequence"],
            "frame_rgb_sha256": d["frame_rgb_sha256"],
            "belief": {"observation": {"detections": copy.deepcopy(d["detections"])}},
        }
        for d in report["diagnostics"]
    ]
    value = blank_audit()
    value.tracks = {"validation": rows}
    value.expected_selected = {"validation": reference["selected_sequences"]}
    value.track_reports = {
        "validation": {
            "tracks_sha256": report["tracks_sha256"],
            "detector_metadata": report["detector_metadata"],
            "tracking_window_id": report["verification"]["tracking_window_id"],
        }
    }
    if fault == "change_micro":
        report["class_metrics_on_complete_frames"]["player"]["micro"]["tp"] += 1
    elif fault == "delete_prediction":
        next(
            r
            for r in rows
            if r["source_sequence"] in selected and r["belief"]["observation"]["detections"]
        )["belief"]["observation"]["detections"].pop()
    elif fault == "complete_as_partial":
        next(
            r
            for r in labels["frames"]
            if r["source_sequence"] in selected and r["association_coverage"] == "complete"
        )["association_coverage"] = "partial"
    elif fault == "changed_iou":
        report["candidate_iou_threshold"] = 0.4
    with pure.no_native_imports():
        metrics = value.benchmark("validation", labels, report, len(selected))
    assert bool(value.failures) is bool(fault)
    if fault is None:
        assert (
            metrics["classes"]["player"]["ground_truth"]
            == reference["derived_counts"]["class_counts"]["player"]
        )


@pytest.mark.parametrize(
    "fault",
    [None, "claimed_success", "deleted_waiting", "uncertain_as_visible", "changed_threshold"],
)
def test_actor_recall_recomputed_with_waiting_missing_and_uncertain_denominators(tmp_path, fault):
    protocol = read(ROOT / audit.BASELINE_PROTOCOL["path"])
    original = read(ROOT / "reports/recording-reviews/2026-11-29-position-candidate/summary.json")
    report = read(
        ROOT
        / "reports/recording-reviews/2026-11-29-position-candidate/evidence/actor-benchmark.json"
    )
    tracks = []
    for d in report["diagnostics"]:
        selection = d["selection"]
        row = {
            k: d[k]
            for k in ("sequence", "source_sequence", "timestamp_ms", "source_timestamp_ms", "pts")
        }
        row["actor_selection"] = {
            "status": selection["status"],
            "reason": selection["reason"],
            "actor_track_id": selection["track_id"],
        }
        row["belief"] = {
            "tracks": (
                [
                    {
                        "class_id": "player",
                        "track_id": selection["track_id"],
                        "observed_this_frame": True,
                        "bbox": selection["bbox"],
                    }
                ]
                if selection["status"] == "selected"
                else []
            )
        }
        tracks.append(row)
    value = blank_audit(run=tmp_path)
    value.protocol = protocol
    value.tracks = {"legacy": tracks}
    value.track_reports = {
        "legacy": {
            "tracks_sha256": report["bindings"]["tracks_sha256"],
            "preview_sha256": report["bindings"]["preview_sha256"],
        }
    }
    report_path = tmp_path / "evaluation/legacy-85/tracking/report.json"
    write(report_path, value.track_reports["legacy"])
    report["bindings"]["tracking_report_sha256"] = pure.raw_hash(report_path)
    value.summary = {
        "legacy_actor": {k: original["legacy_actor"][k] for k in audit.ACTOR_SUMMARY_FIELDS}
    }
    if fault == "claimed_success":
        next(d for d in report["diagnostics"] if d["outcome"] == "missed_visible_target")[
            "outcome"
        ] = "correct_target"
    elif fault == "deleted_waiting":
        report["coverage"]["visible"] = 48
    elif fault == "uncertain_as_visible":
        next(d for d in report["diagnostics"] if d["reference_visibility"] == "uncertain")[
            "reference_visibility"
        ] = "visible"
    elif fault == "changed_threshold":
        report["actor_iou_threshold"] = 0.4
    write(tmp_path / "evaluation/legacy-85/actor.json", report)
    with pure.no_native_imports():
        value.actor()
    assert bool(value.failures) is bool(fault)
    assert value.result["legacy_actor"]["visible"] == 60
    assert value.result["legacy_actor"]["post_anchor_visible"] == 48
    assert value.result["legacy_actor"]["post_anchor_uncertain"] == 25
    assert value.result["legacy_actor"]["post_anchor_correct"] == 14


def test_zero_denominators_remain_undefined():
    assert pure.ratio(0, 0) is None
    assert pure.count_metrics(0, 0, 2)["precision"] is None
    assert pure.count_metrics(0, 0, 2)["recall"] == 0


def test_fresh_anchor_reuse_cannot_relabel_the_older_baseline_as_v5(monkeypatch):
    value = blank_audit()
    value.protocol = {
        "comparison_baseline": {
            "strictly_after_anchor": {"visible": 48, "correct_target_frames": 14, "uncertain": 25}
        }
    }

    def saved_v5_scope(instance):
        instance.result["fresh_anchor"] = {
            "saved_baseline_matches": 1,
            "saved_baseline_visible": 48,
            "saved_reset_boundary_and_observation_hashes_verified": True,
        }

    monkeypatch.setattr(pure.Audit, "fresh_anchor", saved_v5_scope)
    value.fresh_anchor()
    result = value.result["fresh_anchor"]
    assert "saved_baseline_matches" not in result
    assert result["comparison_baseline"]["correct_target_frames"] == 14
    assert result["saved_reset_boundary_and_observation_hashes_verified"] is True


def test_new_report_cannot_overwrite_frozen_run_or_checkout(tmp_path):
    root, run = tmp_path / "root", tmp_path / "run"
    root.mkdir()
    run.mkdir()
    for output in (root / "audit.json", run / "audit.json"):
        with pytest.raises(ValueError, match="outside"):
            audit.run(
                root,
                run,
                tmp_path / "protocol.json",
                output,
                protocol_sha256="0" * 64,
                summary_sha256="0" * 64,
            )
    output = tmp_path / "existing.json"
    output.write_text("preserve", encoding="utf-8")
    with pytest.raises(FileExistsError):
        audit.run(
            root,
            run,
            tmp_path / "protocol.json",
            output,
            protocol_sha256="0" * 64,
            summary_sha256="0" * 64,
        )
    assert output.read_text() == "preserve"
