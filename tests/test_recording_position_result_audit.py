"""Adversarial saved-evidence arithmetic; no native model or real candidate run."""

import copy
import hashlib
import importlib
import importlib.util
import json
import struct
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts/audit_recording_position_result.py"
SPEC = importlib.util.spec_from_file_location("position_result_independent_audit", SCRIPT)
assert SPEC and SPEC.loader
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def bare():
    instance = object.__new__(audit.Audit)
    instance.checks, instance.failures, instance.result = 0, [], {}
    return instance


def sha(value):
    return hashlib.sha256(value).hexdigest()


def packed(values):
    return sha(struct.pack("<" + "f" * len(values), *values))


def batch_row(ids, epoch, batch_index, global_index, variants, targets):
    slots = [("center", "nw", "ne", "sw", "se")[(int(sid[:8], 16) + epoch) % 5] for sid in ids]
    selected = [variants[(sid, slot)] for sid, slot in zip(ids, slots, strict=True)]
    classes, boxes, indices = [], [], []
    for index, variant in enumerate(selected):
        for target in targets[variant["variant_id"]]:
            classes.append(target["class_index"])
            boxes.extend(target["normalized_xywh"])
            indices.append(index)
    return {
        "epoch_index": epoch,
        "batch_index": batch_index,
        "global_batch_index": global_index,
        "optimizer_updates_before": global_index,
        "base_sample_ids": ids,
        "slot_ids": slots,
        "variant_sample_ids": [v["variant_id"] for v in selected],
        "image_sha256s": [v["image_sha256"] for v in selected],
        "float32_chw_sha256s": [v["float32_tensor_sha256"] for v in selected],
        "cls_sha256": packed(classes),
        "bboxes_sha256": packed(boxes),
        "batch_idx_sha256": packed(indices),
    }


@pytest.fixture(scope="module")
def measured_schedule():
    bases = [f"{i:08x}" + "a" * 56 for i in range(22)]
    variants, targets = {}, {}
    for index, base in enumerate(bases):
        for slot_index, slot in enumerate(audit.SLOTS):
            vid = sha((base + slot).encode())
            variants[(base, slot)] = {
                "base_sample_id": base,
                "slot_id": slot,
                "variant_id": vid,
                "image_sha256": sha((vid + "PNG").encode()),
                "float32_tensor_sha256": sha((vid + "tensor").encode()),
            }
            targets[vid] = (
                []
                if index % 3 == 0
                else [
                    {"class_index": 0, "normalized_xywh": [0.25 + slot_index / 20, 0.4, 0.1, 0.2]},
                    {"class_index": 1, "normalized_xywh": [0.25 + slot_index / 20, 0.6, 0.2, 0.03]},
                ]
            )
    rows = []
    for epoch in range(200):
        offset = epoch % len(bases)
        order = bases[offset:] + bases[:offset]
        for batch_index, start in enumerate(range(0, len(bases), 4)):
            rows.append(
                batch_row(
                    order[start : start + 4], epoch, batch_index, len(rows), variants, targets
                )
            )
    pipeline = {
        "base_loader_order": {"train": bases, "val": []},
        "training_schedule": rows,
        "model_entry_training_schedule": copy.deepcopy(rows),
        "training_base_batch_order_sha256": audit.digest(
            [
                {"epoch_index": r["epoch_index"], "base_sample_ids": r["base_sample_ids"]}
                for r in rows
            ]
        ),
    }
    return pipeline, list(variants.values()), targets


def test_full_200_epoch_schedule_counts_each_slot_40_and_each_base_200(measured_schedule):
    result = audit.verify_position_schedule(*measured_schedule)
    assert result["batches"] == 1200
    assert result["exposures"] == 4400
    assert result["base_count"] == 22
    assert result["slot_observations"] == [40] * 110


@pytest.mark.parametrize(
    "field,value",
    [
        ("slot_ids", ["center"] * 4),
        ("optimizer_updates_before", False),
        ("global_batch_index", 7),
        ("bboxes_sha256", "0" * 64),
        ("cls_sha256", "0" * 64),
        ("batch_idx_sha256", "0" * 64),
        ("float32_chw_sha256s", ["0" * 64] * 4),
        ("variant_sample_ids", ["0" * 64] * 4),
    ],
)
def test_measured_row_forgery_rejected_even_when_both_stage_copies_match(
    measured_schedule, field, value
):
    pipeline, variants, targets = copy.deepcopy(measured_schedule)
    for key in ("training_schedule", "model_entry_training_schedule"):
        pipeline[key][0][field] = value
    with pytest.raises(ValueError, match="actual slot, tensor, loss targets or optimizer"):
        audit.verify_position_schedule(pipeline, variants, targets)


def test_complete_empty_base_cannot_be_replaced_by_a_duplicate_positive(measured_schedule):
    pipeline, variants, targets = copy.deepcopy(measured_schedule)
    indexed = {(v["base_sample_id"], v["slot_id"]): v for v in variants}
    ids = pipeline["training_schedule"][0]["base_sample_ids"][:]
    assert not targets[indexed[(ids[0], "center")]["variant_id"]]
    ids[0] = ids[1]
    changed = batch_row(ids, 0, 0, 0, indexed, targets)
    for key in ("training_schedule", "model_entry_training_schedule"):
        pipeline[key][0] = copy.deepcopy(changed)
    with pytest.raises(ValueError, match="epoch omitted or repeated"):
        audit.verify_position_schedule(pipeline, variants, targets)


def test_missing_final_batch_and_entry_mismatch_are_rejected(measured_schedule):
    pipeline, variants, targets = copy.deepcopy(measured_schedule)
    pipeline["training_schedule"].pop()
    pipeline["model_entry_training_schedule"].pop()
    with pytest.raises(ValueError, match="schedule is incomplete"):
        audit.verify_position_schedule(pipeline, variants, targets)


def test_schedule_digest_binds_actual_order(measured_schedule):
    pipeline, variants, targets = copy.deepcopy(measured_schedule)
    pipeline["training_base_batch_order_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="base batch order digest"):
        audit.verify_position_schedule(pipeline, variants, targets)


@pytest.mark.parametrize(
    "slot,left,top",
    [
        ("center", 67, 109),
        ("nw", 35, 77),
        ("ne", 99, 77),
        ("sw", 35, 141),
        ("se", 99, 141),
    ],
)
def test_odd_roi_fractional_one_pixel_boundary_and_fully_padded_slots(slot, left, top):
    geometry = audit.position_geometry(185, 101, slot)
    assert (geometry["pad_left"], geometry["pad_top"]) == (left, top)
    obj = {"object_id": "edge", "class_id": "player", "bbox": [191, 109, 192, 110]}
    target = audit.fraction_targets([obj], [7, 9, 192, 110], slot)[0]
    assert target["normalized_xywh"] == [
        (184.5 + left) / 320,
        (100.5 + top) / 320,
        1 / 320,
        1 / 320,
    ]
    assert audit.position_geometry(320, 320, slot)["content_rect"] == [0, 0, 320, 320]
    assert audit.fraction_targets([], [7, 9, 192, 110], slot) == []


@pytest.mark.parametrize("size", [True, 0, 321, 1.5])
def test_geometry_rejects_boolean_oversize_and_noninteger(size):
    with pytest.raises(ValueError):
        audit.position_geometry(size, 101, "center")


def detection(cls, box, confidence=0.9):
    return {"class_id": cls, "bbox": box, "confidence": confidence}


def test_confidence_order_one_to_one_and_ambiguous_pairing():
    body = [10, 10, 20, 20]
    references = [{"class_id": "player", "bbox": body, "object_id": "real"}]
    predictions = [detection("player", body, 0.4), detection("player", body, 0.9)]
    assert audit.match_objects(predictions, references) == {1: "real"}
    predictions.append(detection("actor_caption", [9, 20, 21, 24]))
    assert audit.spatial_pairs(predictions) == []
    assert audit.match_objects([detection("player", body, 0.249)], references) == {}


def benchmark_fixture():
    instance = bare()
    boxes = [[10, 10, 20, 20], [9, 20, 21, 24], [40, 10, 50, 20], [39, 20, 51, 24]]
    truth = [
        {
            "class_id": "player" if i % 2 == 0 else "actor_caption",
            "bbox": box,
            "object_id": ["b1", "c1", "b2", "c2"][i],
        }
        for i, box in enumerate(boxes)
    ]
    predictions = [
        [detection(o["class_id"], o["bbox"]) for o in truth],
        [detection("player", [70, 10, 80, 20]), detection("actor_caption", [69, 20, 81, 24])],
        [detection("player", [100, 10, 110, 20])],
        [detection("player", [10, 10, 20, 20])],
    ]
    objects = [
        truth,
        [],
        [{"class_id": "player", "bbox": [100, 10, 110, 20], "object_id": "body_only"}],
    ]
    labels = {"region": [0, 0, 160, 40], "frames": []}
    rows, diagnostics = [], []
    geometries = [[(0, 1), (2, 3)], [(0, 1)], [], []]
    for index, preds in enumerate(predictions):
        seq, rgb = 10 + index, sha(str(index).encode())
        rows.append(
            {
                "source_sequence": seq,
                "frame_rgb_sha256": rgb,
                "belief": {"observation": {"detections": preds}},
            }
        )
        outcomes = []
        if index == 0:
            outcomes = [
                {
                    "player_index": b,
                    "caption_index": c,
                    "player_reference_id": truth[b]["object_id"],
                    "caption_reference_id": truth[c]["object_id"],
                    "correct": True,
                }
                for b, c in geometries[index]
            ]
        elif index == 1:
            outcomes = [
                {
                    "player_index": 0,
                    "caption_index": 1,
                    "player_reference_id": None,
                    "caption_reference_id": None,
                    "correct": False,
                }
            ]
        diagnostics.append(
            {
                "source_sequence": seq,
                "frame_rgb_sha256": rgb,
                "detections": preds,
                "spatial_pairing": {
                    "relations": [
                        {"player_index": b, "caption_index": c, "status": "spatial_hypothesis"}
                        for b, c in geometries[index]
                    ]
                },
                "review_status": "evaluation" if index < 3 else "unreviewed",
                "complete_classes": list(audit.CLASSES),
                "pair_reference_outcomes": outcomes,
            }
        )
        if index < 3:
            labels["frames"].append(
                {
                    "source_sequence": seq,
                    "frame_rgb_sha256": rgb,
                    "split": "evaluation",
                    "complete_classes": list(audit.CLASSES),
                    "association_coverage": "partial" if index == 2 else "complete",
                    "objects": objects[index],
                    "associations": [
                        {"player_id": "b1", "caption_id": "c1"},
                        {"player_id": "b2", "caption_id": "c2"},
                    ]
                    if index == 0
                    else [],
                }
            )
    metadata = {"region_identity": {"region": labels["region"]}}
    tracking = {
        "tracks_sha256": "a" * 64,
        "detector_metadata": metadata,
        "tracking_window_id": "b" * 64,
    }
    instance.tracks, instance.track_reports, instance.expected_selected = (
        {"case": rows},
        {"case": tracking},
        {"case": [10, 11, 12]},
    )
    report = {
        "diagnostics": diagnostics,
        "frames_processed": 4,
        "reviewed_frames": 3,
        "tracks_sha256": tracking["tracks_sha256"],
        "detector_metadata": metadata,
        "region": labels["region"],
        "pairing_config": audit.PAIR_CONFIG,
        "candidate_confidence_threshold": 0.25,
        "candidate_iou_threshold": 0.5,
        "verification": {
            "verified": True,
            "trajectory_recomputed": True,
            "preview_verified": True,
            "preview_recomputed": True,
            "frames_verified": 4,
            "tracking_window_id": "b" * 64,
        },
        "class_metrics_on_complete_frames": {
            "player": {"micro": audit.count_metrics(3, 1, 0), "images": 3},
            "actor_caption": {"micro": audit.count_metrics(2, 1, 0), "images": 3},
        },
        "class_coverage": {name: {"complete_frames": 3} for name in audit.CLASSES},
        "known_reference_coverage": {
            name: {"reference_objects": n, "matched_objects": n, "recall_of_provided_objects": 1.0}
            for name, n in (("player", 3), ("actor_caption", 2))
        },
        "pair_metrics_on_complete_frames": {
            "complete_reference_frames": 2,
            "partial_reference_frames": 1,
            "reference_pairs": 2,
            "proposed_pairs": 3,
            "correct": 2,
            "incorrect": 1,
            "precision": 2 / 3,
            "recall": 1.0,
        },
    }
    return instance, labels, report


def test_saved_predictions_rematch_multiplayer_empty_negative_and_body_only():
    instance, labels, report = benchmark_fixture()
    with audit.no_native_imports():
        value = instance.benchmark("case", labels, report, 3)
    assert not instance.failures
    assert value["classes"]["player"]["tp"] == 3
    assert value["classes"]["player"]["fp"] == 1
    assert value["complete_pairs"]["partial_reference_frames"] == 1
    assert value["complete_pairs"]["correct"] == 2
    assert value["complete_pairs"]["incorrect"] == 1
    assert audit.screening(audit.aggregate([value]), 0.9)["passed"] is False


@pytest.mark.parametrize(
    "mutation", ["false_negative_success", "wrong_pair", "omitted_reference", "altered_prediction"]
)
def test_report_scalar_or_prediction_forgery_is_detected(mutation):
    instance, labels, report = benchmark_fixture()
    if mutation == "false_negative_success":
        report["class_metrics_on_complete_frames"]["player"]["micro"]["fp"] = 0
    elif mutation == "wrong_pair":
        report["diagnostics"][1]["pair_reference_outcomes"][0]["correct"] = True
    elif mutation == "omitted_reference":
        labels["frames"].pop(1)
    else:
        report = copy.deepcopy(report)
        report["diagnostics"][0]["detections"][0]["bbox"][0] += 1
    instance.benchmark("case", labels, report, 3)
    assert instance.failures


def test_undefined_precision_and_pairing_are_not_success():
    value = {
        "reviewed_source_sequences": [1],
        "classes": {name: {"tp": 0, "fp": 0, "fn": 0} for name in audit.CLASSES},
        "complete_pairs": dict.fromkeys(
            (
                "complete_reference_frames",
                "partial_reference_frames",
                "reference_pairs",
                "proposed_pairs",
                "correct",
                "incorrect",
            ),
            0,
        ),
    }
    checks = audit.screening(audit.aggregate([value]), 0.9)
    assert checks["passed"] is False
    assert all(row["value"] is None and row["passed"] is False for row in checks["checks"].values())


@pytest.mark.parametrize(
    "name", ["maple_vision", "torch", "ultralytics", "onnx", "onnxruntime", "cv2"]
)
def test_import_guard_blocks_native_and_project_even_when_cached(name):
    with audit.no_native_imports() as attempts:
        with pytest.raises(RuntimeError, match="forbidden"):
            importlib.import_module(name)
        assert attempts == [name]
    assert importlib.import_module("json") is json


def test_completion_notice_required_before_any_run_path_inspection(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("RUN was inspected before a completion notice")

    monkeypatch.setattr(Path, "exists", unexpected)
    monkeypatch.setattr(Path, "is_file", unexpected)
    with pytest.raises(SystemExit) as exc:
        audit.main(
            [
                "--root",
                "/unused",
                "--run",
                "/unused-run",
                "--protocol",
                "/unused-protocol",
                "--protocol-sha256",
                "a" * 64,
                "--notified-summary-sha256",
                "b" * 64,
                "--output",
                "/unused-audit.json",
            ]
        )
    assert exc.value.code == 2


def test_failed_attempt_cannot_be_audited_as_completed(tmp_path, monkeypatch):
    root, run = tmp_path / "root", tmp_path / "run"
    root.mkdir()
    run.mkdir()
    raw = b'{"status":"failed"}\n'
    (run / "summary.json").write_bytes(raw)
    output = tmp_path / "audit.json"

    def unexpected(*args, **kwargs):
        pytest.fail("failed result reached full audit")

    monkeypatch.setattr(audit, "Audit", unexpected)
    with pytest.raises(SystemExit) as exc:
        audit.main(
            [
                "--root",
                str(root),
                "--run",
                str(run),
                "--protocol",
                str(tmp_path / "protocol.json"),
                "--protocol-sha256",
                "a" * 64,
                "--notified-summary-sha256",
                sha(raw),
                "--completed-result-notification-received",
                "--output",
                str(output),
            ]
        )
    assert exc.value.code == 2
    assert not output.exists()
    assert (run / "summary.json").read_bytes() == raw


@pytest.mark.parametrize("raw", [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}'])
def test_noncanonical_json_cannot_hide_forged_evidence(raw):
    with pytest.raises(ValueError):
        audit.strict_json(raw)


def actor_fixture():
    """Eighty-five authored rows; the anchor itself is outside the post-anchor 48."""
    instance = bare()
    instance.root, instance.run = Path("/unused-root"), Path("/unused-run")
    instance.protocol = {"legacy": {"actor_labels": {"path": "labels.json"}}}
    labels, rows, diagnostics = {"frames": []}, [], []
    for index in range(85):
        visible, selected = index < 60, index in (11, 12)
        status = "waiting" if index < 11 else ("selected" if selected else "invalidated")
        reason = "authored_" + status
        identity = {
            "sequence": index,
            "source_sequence": 2220 + index,
            "timestamp_ms": index * 33,
            "source_timestamp_ms": 74000 + index * 33,
            "pts": 44400 + index * 20,
        }
        review = {
            "visibility": "visible" if visible else "uncertain",
            "actor_bbox": [10, 10, 20, 30] if visible else None,
            "other_actors": [{"actor_id": "B", "bbox": [50, 10, 60, 30]}],
        }
        rgb = sha(f"authored {index}".encode())
        labels["frames"].append({**identity, "rgb_sha256": rgb, "review": review})
        state = {
            "status": status,
            "reason": reason,
            "actor_track_id": "track-authored" if selected else None,
        }
        rows.append(
            {
                **identity,
                "frame_rgb_sha256": rgb,
                "actor_selection": state,
                "belief": {
                    "tracks": [
                        {
                            "track_id": "track-authored",
                            "class_id": "player",
                            "bbox": [10, 10, 20, 30],
                            "observed_this_frame": True,
                        }
                    ]
                    if selected
                    else []
                },
            }
        )
        outcome = (
            "reference_uncertain"
            if not visible
            else ("correct_target" if selected else "missed_visible_target")
        )
        diagnostics.append(
            {
                **identity,
                "rgb_sha256": rgb,
                "review_actor_bbox": review["actor_bbox"],
                "review_other_actors": review["other_actors"],
                "reference_visibility": review["visibility"],
                "selection": {
                    "bbox": [10, 10, 20, 30] if selected else None,
                    "status": status,
                    "reason": reason,
                    "track_id": state["actor_track_id"],
                },
                "outcome": outcome,
                "reference_match": {"matched_actor_ids": ["target"] if selected else []},
            }
        )
    outcomes = dict.fromkeys(
        (
            "correct_target",
            "wrong_other_actor",
            "localization_mismatch",
            "ambiguous_reference_match",
            "missed_visible_target",
            "correct_abstention_not_visible",
            "selected_when_not_visible",
            "unreviewed",
            "reference_uncertain",
        ),
        0,
    )
    outcomes.update(correct_target=2, missed_visible_target=58, reference_uncertain=25)
    report = {
        "diagnostics": diagnostics,
        "actor_iou_threshold": 0.5,
        "bindings": dict.fromkeys(
            ("labels_sha256", "tracks_sha256", "tracking_report_sha256", "preview_sha256"), "f" * 64
        ),
        "verification": {"frames_verified": 85, "actor_selection_recomputed": True},
        "coverage": {
            "reviewed": 85,
            "unreviewed": 0,
            "visible": 60,
            "not_visible": 0,
            "uncertain": 25,
        },
        "outcomes": outcomes,
        "selection_status_counts": {"waiting": 11, "selected": 2, "invalidated": 72},
        "metrics": {
            "visible_target_frames": 60,
            "correct_target_frames": 2,
            "selected_visible_target_frames": 2,
            "target_recall": 2 / 60,
            "visible_selection_coverage": 2 / 60,
            "not_visible_frames": 0,
            "selected_when_not_visible_frames": 0,
            "not_visible_selection_rate": None,
            "reviewed_decidable_frames": 60,
            "selected_decidable_frames": 2,
            "selection_coverage": 2 / 60,
            "correct_abstention_not_visible_frames": 0,
        },
        "continuity": {
            "eligible_adjacent_identity_pairs": 1,
            "reference_identity_changes": 0,
            "longest_correct_target_run_frames": 2,
        },
    }
    instance.tracks = {"legacy": rows}
    instance.track_reports = {"legacy": {"tracks_sha256": "f" * 64, "preview_sha256": "f" * 64}}
    instance.document = lambda path: labels if path.name == "labels.json" else report
    instance.sha = lambda path: "f" * 64
    instance.summary = {
        "legacy_actor": {
            "visible_reference_frames": 48,
            "correct_reference_matches": 1,
            "uncertain_reference_frames": 25,
            "scope": "fresh-current-observation provisional visible-extent development reference",
            "initialization": audit.INITIALIZATION,
            "saved_baseline_correct_reference_matches": 1,
            "saved_baseline_visible_reference_frames": 48,
            "full_window": {
                "visible_reference_frames": 60,
                "correct_reference_matches": 2,
                "uncertain_reference_frames": 25,
            },
            "report": "evaluation/legacy-85/actor.json",
        }
    }
    return instance, labels, rows, report


def test_actor_full_60_strict_post_anchor_48_and_unknown_25_are_independent():
    instance, _, _, _ = actor_fixture()
    with audit.no_native_imports():
        instance.actor()
    assert not instance.failures
    measured = instance.result["legacy_actor"]
    assert measured["full_window_correct"] == 2
    assert measured["post_anchor_correct"] == 1
    assert measured["post_anchor_visible"] == 48
    assert measured["post_anchor_uncertain"] == 25


@pytest.mark.parametrize(
    "mutation", ["anchor_in_post", "unknown_success", "hidden_outcome", "changed_threshold"]
)
def test_actor_unknown_or_denominator_or_threshold_forgery_rejected(mutation):
    instance, _, _, report = actor_fixture()
    if mutation == "anchor_in_post":
        instance.summary["legacy_actor"]["correct_reference_matches"] = 2
    elif mutation == "unknown_success":
        report["diagnostics"][60]["outcome"] = "correct_target"
    elif mutation == "hidden_outcome":
        report["outcomes"]["reference_uncertain"] = 0
    else:
        report["actor_iou_threshold"] = 0.3
    instance.actor()
    assert instance.failures


def fresh_fixture():
    instance = bare()
    selection = {
        "schema_version": 2,
        "initialization": audit.INITIALIZATION,
        "anchor": {"source_sequence": 2231, "timestamp_ms": 367, "rgb_sha256": "a" * 64},
        "config": {"min_confidence": 0.7},
    }
    config = {"min_confidence": 0.25}
    selector_id = audit.digest(
        {
            "algorithm_version": "geometric-selected-actor-v1",
            "anchor": selection["anchor"],
            "config": selection["config"],
            "state_config": config,
            "initialization": audit.INITIALIZATION,
        }
    )
    observation = {
        "sequence": 2231,
        "source_id": "authored-source",
        "timestamp_ms": 367,
        "detections": [
            detection("player", [10, 10, 20, 30], 0.9),
            detection("player", [50, 10, 60, 30], 0.6),
        ],
    }
    before = {"epoch": 1, "observation": observation, "tracks": [{"track_id": "track-1-0"}]}
    after = {
        "epoch": 2,
        "observation": observation,
        "tracks": [
            {
                **d,
                "track_id": f"track-2-{i}",
                "observed_this_frame": True,
                "velocity_px_per_second": None,
                "candidate_ids": [],
            }
            for i, d in enumerate(observation["detections"])
        ],
    }
    state = {
        "status": "selected",
        "reason": "anchor_selected",
        "selection_id": selector_id,
        "source_sequence": 2231,
        "epoch": 2,
        "belief_sha256": audit.digest(after),
        "actionable": False,
        "owner_identity_verified": False,
    }
    event = {
        "schema_version": 1,
        "kind": "recording_actor_anchor_initialization",
        "initialization": audit.INITIALIZATION,
        "selection_specification_sha256": audit.digest(selection),
        "selection_id": selector_id,
        "source_sequence": 2231,
        "timestamp_ms": 367,
        "rgb_sha256": "a" * 64,
        "before_belief": before,
        "before_belief_sha256": audit.digest(before),
        "after_belief_sha256": audit.digest(after),
        "observation_sha256": audit.digest(observation),
        "before_epoch": 1,
        "after_epoch": 2,
        "perception_calls_for_frame": 1,
        "new_perception_calls_for_initialization": 0,
        "selection_status": "selected",
        "selection_reason": "anchor_selected",
        "read_only": True,
        "actionable": False,
        "owner_identity_verified": False,
        "status": "rebuilt",
        "reason": "fresh_state_initialized",
        "discarded_history": ["tracks", "velocities", "fields", "accepted_watermarks", "movement"],
        "movement_restarted": False,
    }
    row = {
        "source_sequence": 2231,
        "belief": after,
        "actor_selection": state,
        "actor_initialization": event,
    }
    analysis = {
        "schema_version": 2,
        "identity_scope": "explicit_anchor_fresh_epoch_then_uninterrupted_geometric_track",
        "initialization_events": [event],
        "initialization_events_sha256": audit.digest([event]),
    }
    report = {"actor_selection_analysis": analysis, "state_config": config}
    instance.tracks, instance.track_reports = {"legacy": [row]}, {"legacy": report}
    instance.protocol = {
        "legacy": {"actor_selection": {"path": "selection.json", "sha256": "a" * 64}}
    }
    instance.bound_file = lambda item: Path("selection.json")
    instance.document = lambda path: selection
    return instance, row, report


def test_fresh_anchor_preserves_all_current_players_without_another_model_call():
    instance, _, _ = fresh_fixture()
    with audit.no_native_imports():
        instance.fresh_anchor()
    assert not instance.failures
    assert instance.result["fresh_anchor"]["new_inference_for_initialization"] == 0


@pytest.mark.parametrize(
    "mutation", ["removed_other_player", "retained_velocity", "extra_inference", "old_track_id"]
)
def test_rebound_fresh_event_still_exposes_filtered_pixels_or_retained_history(mutation):
    instance, row, report = fresh_fixture()
    if mutation == "removed_other_player":
        row["belief"]["tracks"].pop()
    elif mutation == "retained_velocity":
        row["belief"]["tracks"][0]["velocity_px_per_second"] = [10.0, 1.0]
    elif mutation == "old_track_id":
        row["belief"]["tracks"][0]["track_id"] = "track-1-0"
    else:
        row["actor_initialization"]["new_perception_calls_for_initialization"] = 1
    row["actor_selection"]["belief_sha256"] = audit.digest(row["belief"])
    row["actor_initialization"]["after_belief_sha256"] = audit.digest(row["belief"])
    report["actor_selection_analysis"]["initialization_events_sha256"] = audit.digest(
        [row["actor_initialization"]]
    )
    instance.fresh_anchor()
    assert instance.failures
