"""Pure saved-artifact arithmetic adapted for the fixed-source-canvas candidate.

No prior experiment outcomes or zero-result assertions are imported.
Only frozen references, saved detections and saved observation receipts are used.
"""

import copy
import csv
import hashlib
import io
import json
import math
import stat
import struct
from collections import Counter
from pathlib import Path

CLASSES = ("player", "actor_caption")
PAIR_CONFIG = {
    "schema_version": 1,
    "min_confidence": 0.25,
    "min_vertical_gap": -2.0,
    "max_vertical_gap": 32.0,
    "max_horizontal_center_offset_ratio": 0.75,
}
ARITHMETIC_SOURCE_SHA256 = "a9a3275456f6c5b68be6c3ab1e16978bc86121d67d6ca0f6ac19fe5c9fc30e7f"


def encoded(value):
    def fallback(item):
        if isinstance(item, Path):
            return item.as_posix()
        if isinstance(item, (set, frozenset)):
            return sorted(item)
        raise TypeError("unsupported audit value")

    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=fallback,
    ).encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def strict_json(raw):
    def reject(value):
        raise ValueError("non-finite JSON value")

    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject)


def joined(root, relative):
    part = Path(relative)
    if part.is_absolute() or not part.parts or ".." in part.parts:
        raise ValueError("artifact path escapes its fixed root")
    return root / part


def regular(path):
    for item in (path, *path.parents):
        if item.is_symlink():
            raise ValueError("symlink in audited path")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 1024**3:
        raise ValueError("not a bounded regular artifact")


def raw_hash(path):
    regular(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(root):
    result = []
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("symlink in run inventory")
        if path.is_file():
            result.append(path.relative_to(root).as_posix())
    return sorted(result)


def ratio(a, b):
    return a / b if b else None


def overlap(a, b):
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[2], b[2]), min(a[3], b[3])
    common = max(right - left, 0) * max(bottom - top, 0)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - common
    return common / union if union > 0 else 0.0


def match_objects(predictions, references, confidence=0.25, threshold=0.5):
    """Independent per-frame confidence-ordered, one-to-one IoU matching."""
    remaining = set(range(len(references)))
    result = {}
    for index in sorted(range(len(predictions)), key=lambda i: (-predictions[i]["confidence"], i)):
        pred = predictions[index]
        if pred["confidence"] < confidence:
            continue
        options = [j for j in remaining if references[j]["class_id"] == pred["class_id"]]
        if not options:
            continue
        best = min(options, key=lambda j: (-overlap(pred["bbox"], references[j]["bbox"]), j))
        if overlap(pred["bbox"], references[best]["bbox"]) >= threshold:
            remaining.remove(best)
            result[index] = references[best]["object_id"]
    return result


def spatial_pairs(predictions):
    """Construct a bipartite geometry graph; accept only degree-one endpoints."""
    bodies = [
        i
        for i, p in enumerate(predictions)
        if p["class_id"] == "player" and p["confidence"] >= 0.25
    ]
    captions = [
        i
        for i, p in enumerate(predictions)
        if p["class_id"] == "actor_caption" and p["confidence"] >= 0.25
    ]
    edges = []
    for p in bodies:
        body = predictions[p]["bbox"]
        center = (body[0] + body[2]) / 2
        for c in captions:
            caption = predictions[c]["bbox"]
            gap = caption[1] - body[3]
            if (
                -2 <= gap <= 32
                and caption[0] <= center <= caption[2]
                and abs((caption[0] + caption[2]) / 2 - center) <= 0.75 * (body[2] - body[0])
            ):
                edges.append((p, c))
    body_degree = Counter(p for p, _ in edges)
    caption_degree = Counter(c for _, c in edges)
    return [(p, c) for p, c in edges if body_degree[p] == caption_degree[c] == 1]


def count_metrics(tp, fp, fn):
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "ground_truth": tp + fn,
        "predictions": tp + fp,
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
    }


class SavedMetricMixin:
    def inputs_and_training(self):
        p = self.protocol
        train = self.document(self.run / "training/training.json")
        self.training = train
        snapshot = self.run / "training/input_snapshot"
        canonical = self.run / "training/project_inputs"
        data = self.document(snapshot / "manifest.json")
        derived = self.document(canonical / "manifest.json")
        self.equal(
            "snapshot_manifest",
            self.sha(snapshot / "manifest.json"),
            p["collection"]["manifest_sha256"],
        )
        self.equal(
            "canonical_manifest",
            self.sha(canonical / "manifest.json"),
            p["collection"]["canonical_input_manifest_sha256"],
        )
        self.equal(
            "snapshot_assignment",
            self.sha(snapshot / "assignment.json"),
            p["collection"]["assignment_sha256"],
        )
        self.equal(
            "source_group_splits",
            sorted(g["split"] for g in data["source_groups"]),
            ["train", "val"],
        )
        self.equal(
            "snapshot_split_counts",
            dict(Counter(x["split"] for x in data["samples"])),
            p["collection"]["split_frames"],
        )
        self.equal(
            "canonical_split_counts",
            dict(Counter(x["split"] for x in derived["samples"])),
            p["collection"]["split_frames"],
        )
        self.equal(
            "sample_ids_preserved",
            [x["sample_id"] for x in derived["samples"]],
            [x["sample_id"] for x in data["samples"]],
        )
        for reference in data["references"]:
            for file_key, sha_key in (
                ("annotations", "annotations_sha256"),
                ("source_manifest", "source_manifest_file_sha256"),
                ("dataset_manifest", "dataset_manifest_sha256"),
            ):
                if reference[file_key] is not None:
                    self.equal(
                        "snapshot_reference/" + reference["reference_id"] + "/" + file_key,
                        self.sha(joined(snapshot, reference[file_key])),
                        reference[sha_key],
                    )
        for base, manifest in ((snapshot, data), (canonical, derived)):
            self.equal(
                "input_data_yaml", self.sha(base / "data.yaml"), manifest["data_yaml_sha256"]
            )
            for sample in manifest["samples"]:
                for key in ("image", "label"):
                    self.equal(
                        "input_sample/" + sample["sample_id"] + "/" + key,
                        self.sha(joined(base, sample[key])),
                        sample[key + "_sha256"],
                    )
                if base == snapshot:
                    self.equal(
                        "source_png/" + sample["sample_id"],
                        self.sha(joined(base, sample["source_image"])),
                        sample["source_image_sha256"],
                    )
        self.equal("trained_status", train["status"], "trained")
        self.equal(
            "training_collection",
            train["dataset_manifest_sha256"],
            p["collection"]["manifest_sha256"],
        )
        self.equal(
            "training_assignment", train["assignment_sha256"], p["collection"]["assignment_sha256"]
        )
        self.equal(
            "training_canonical",
            train["derived_inputs"]["manifest_sha256"],
            p["collection"]["canonical_input_manifest_sha256"],
        )
        self.equal(
            "training_model_config", train["model_config_sha256"], p["training"]["config"]["sha256"]
        )
        self.equal(
            "private_training_model_config",
            self.sha(self.run / "training/model.yaml"),
            p["training"]["config"]["sha256"],
        )
        for key in (
            "epochs",
            "image_size",
            "batch",
            "nominal_batch_size",
            "seed",
            "input_contract",
            "optimizer",
            "pretrained",
            "geometric_augmentation",
            "color_augmentation",
        ):
            self.equal("training_setting/" + key, train["settings"][key], p["training"][key])
        self.equal("training_cpu_threads", train["settings"]["cpu_threads"], 2)
        self.equal("training_effective_threads", train["effective_cpu_threads"], 2)
        progress = train["training_progress"]
        self.equal("training_progress_receipt", progress, self.receipt["training_progress"])
        for key, expected in {
            "complete": True,
            "epochs_completed": 200,
            "optimizer_steps": p["training"]["expected_optimizer_steps"],
            "microbatches_started": p["training"]["expected_optimizer_steps"],
            "microbatches_completed": p["training"]["expected_optimizer_steps"],
            "ema_updates": p["training"]["expected_optimizer_steps"],
            "adamw_step_min": p["training"]["expected_optimizer_steps"],
            "adamw_step_max": p["training"]["expected_optimizer_steps"],
            "train_images": p["collection"]["split_frames"]["train"],
            "loader_batch_size": 4,
            "accumulate": 1,
            "nominal_batch_size": 4,
            "batches_per_epoch": math.ceil(
                p["collection"]["split_frames"]["train"] / p["training"]["batch"]
            ),
            "measurement": "torch_optimizer_step_post_hook",
        }.items():
            self.equal("native_progress/" + key, progress[key], expected)
        self.require("adamw_has_parameter_counters", progress["adamw_parameters_with_state"] > 0)
        self.equal("epoch_receipt_count", len(progress["epochs"]), 200)
        for epoch, row in enumerate(progress["epochs"], 1):
            for key, value in {
                "epoch": epoch,
                "microbatches": 4,
                "optimizer_steps": 4,
                "ema_updates": 4,
                "optimizer_steps_total": epoch * 4,
                "ema_updates_total": epoch * 4,
                "accumulate": 1,
            }.items():
                self.equal(f"epoch/{epoch}/{key}", row[key], value)
        curve_path = self.run / "training/run/results.csv"
        curve = list(csv.DictReader(io.StringIO(self.raw(curve_path).decode())))
        curve = [{k.strip(): v.strip() for k, v in row.items()} for row in curve]
        self.equal("csv_epochs", [int(float(row["epoch"])) for row in curve], list(range(1, 201)))
        pipeline = train["input_pipeline"]
        self.equal("pipeline_receipt", pipeline, self.receipt["input_pipeline"])
        self.equal("pipeline_complete", pipeline["complete"], True)
        self.equal("pipeline_contract", pipeline["contract"], "project_canvas320_v1")
        self.equal(
            "pipeline_manifest",
            pipeline["derived_manifest_sha256"],
            p["collection"]["canonical_input_manifest_sha256"],
        )
        self.equal(
            "pipeline_implementation",
            pipeline["implementation_sha256"],
            p["implementation_files_sha256"]["src/maple_vision/recording_canvas_runtime.py"],
        )
        self.equal("epoch_validation_count", pipeline["epoch_validations"], 200)
        self.equal("final_validation_count", pipeline["final_validations"], 1)
        self.equal(
            "every_train_epoch_full_inventory",
            pipeline["training_epoch_images"],
            {str(i): p["collection"]["split_frames"]["train"] for i in range(1, 201)},
        )
        from PIL import Image

        float_lut = [struct.pack("=f", i / 255.0) for i in range(256)]
        pixel_hashes = {}
        for sample in derived["samples"]:
            with Image.open(io.BytesIO(self.raw(joined(canonical, sample["image"])))) as image:
                self.equal("canonical_image_size", list(image.size), [512, 512])
                rgb = image.convert("RGB").tobytes()
            self.equal(
                "canonical_decoded_rgb/" + sample["sample_id"],
                hashlib.sha256(rgb).hexdigest(),
                sample["image_rgb_sha256"],
            )
            float_hash = hashlib.sha256()
            for channel in range(3):
                float_hash.update(b"".join(float_lut[v] for v in rgb[channel::3]))
            pixel_hashes[sample["image"]] = float_hash.hexdigest()
        stage_results = {}
        for stage, split, observations, images in (
            ("train", "train", 200, 2800),
            ("epoch_validation", "val", 200, 2000),
            ("final_validation", "val", 1, 10),
        ):
            actual = pipeline["stages"][stage]
            expected = {row["image"]: row for row in derived["samples"] if row["split"] == split}
            self.equal(stage + "/sample_keys", sorted(actual["samples"]), sorted(expected))
            self.equal(stage + "/images", actual["images"], images)
            self.equal(
                stage + "/sum_observations",
                sum(r["observations"] for r in actual["samples"].values()),
                images,
            )
            for image_key, sample in expected.items():
                row = actual["samples"][image_key]
                for key in (
                    "sample_id",
                    "reference_id",
                    "source_sha256",
                    "session_id",
                    "region",
                    "group_id",
                    "original_split",
                    "source_sequence",
                    "split",
                ):
                    self.equal(stage + "/" + sample["sample_id"] + "/" + key, row[key], sample[key])
                self.equal(
                    stage + "/observations/" + sample["sample_id"],
                    row["observations"],
                    observations,
                )
                self.equal(
                    stage + "/rgb/" + sample["sample_id"],
                    row["rgb_sha256"],
                    sample["image_rgb_sha256"],
                )
                self.equal(
                    stage + "/normalized_pixels/" + sample["sample_id"],
                    row["float32_chw_sha256"],
                    pixel_hashes[image_key],
                )
            stage_results[stage] = {
                "unique_images": len(expected),
                "observations_per_image": observations,
                "images": actual["images"],
                "batches": actual["batches"],
                "canonical_rgb_and_float32_hashes_recomputed": True,
            }
        self.result["training"] = {
            "epochs": len(progress["epochs"]),
            "csv_epochs": len(curve),
            "optimizer_steps_from_per_epoch_receipts": sum(
                r["optimizer_steps"] for r in progress["epochs"]
            ),
            "ema_updates_from_per_epoch_receipts": sum(
                r["ema_updates"] for r in progress["epochs"]
            ),
            "adamw_step_min": progress["adamw_step_min"],
            "adamw_step_max": progress["adamw_step_max"],
            "input_stages": stage_results,
            "results_csv_sha256": self.sha(curve_path),
            "native_event_counts_are_saved_observations_not_newly_observed_by_audit": True,
        }

    def model(self):
        manifest = self.document(self.run / "model/onnx-manifest.json")
        export = self.document(self.run / "model/export.json")
        model_hash = self.sha(self.run / "model/model.onnx")
        best_hash = self.sha(self.run / "training/run/weights/best.pt")
        last_hash = self.sha(self.run / "training/run/weights/last.pt")
        self.equal("model_manifest_hash", manifest["model_sha256"], model_hash)
        self.equal("model_export_hash", export["model_sha256"], model_hash)
        self.equal("model_summary_hash", self.summary["model_sha256"], model_hash)
        self.equal("model_receipt_hash", self.receipt["model_sha256"], model_hash)
        self.equal("export_checkpoint_hash", export["weights_sha256"], best_hash)
        for key in ("weights_sha256", "best_weights_sha256"):
            self.equal("training/" + key, self.training[key], best_hash)
        self.equal("training_last_checkpoint", self.training["last_weights_sha256"], last_hash)
        self.equal("export_input", export["input_shape"], [1, 3, 512, 512])
        self.equal("export_output", export["output_shape"], [1, 6, 20480])
        self.equal("model_classes", manifest["class_names"], list(CLASSES))
        self.equal("model_scope", manifest["scope"], "authorized_recordings")
        self.model_hash = model_hash
        self.model_manifest = manifest
        self.result["model"] = {
            "model_sha256": model_hash,
            "best_checkpoint_sha256": best_hash,
            "last_checkpoint_sha256": last_hash,
            "input_shape": export["input_shape"],
            "output_shape": export["output_shape"],
            "checkpoint_loaded_by_audit": False,
        }

    def benchmark(self, split, labels, report, expected_reviewed):
        rows = self.tracks[split]
        refs = {r["source_sequence"]: r for r in labels["frames"]}
        diagnostics = report["diagnostics"]
        self.equal(split + "/diagnostic_frames", len(diagnostics), len(rows))
        self.equal(split + "/benchmark_frames_processed", report["frames_processed"], len(rows))
        self.equal(
            split + "/benchmark_reviewed_frames", report["reviewed_frames"], expected_reviewed
        )
        self.equal(
            split + "/benchmark_tracks_hash",
            report["tracks_sha256"],
            self.track_reports[split]["tracks_sha256"],
        )
        self.equal(
            split + "/benchmark_metadata",
            report["detector_metadata"],
            self.track_reports[split]["detector_metadata"],
        )
        self.equal(split + "/benchmark_region", report["region"], labels["region"])
        self.equal(
            split + "/detector_region",
            self.track_reports[split]["detector_metadata"]["region_identity"]["region"],
            labels["region"],
        )
        self.equal(split + "/pairing_contract", report["pairing_config"], PAIR_CONFIG)
        self.equal(split + "/benchmark_confidence", report["candidate_confidence_threshold"], 0.25)
        self.equal(split + "/benchmark_iou", report["candidate_iou_threshold"], 0.5)
        verification = report["verification"]
        for key in ("verified", "trajectory_recomputed", "preview_verified", "preview_recomputed"):
            self.equal(split + "/saved_reinference/" + key, verification[key], True)
        self.equal(split + "/saved_reinference_frames", verification["frames_verified"], len(rows))
        self.equal(
            split + "/saved_reinference_window",
            verification["tracking_window_id"],
            self.track_reports[split]["tracking_window_id"],
        )
        counts = {name: Counter() for name in CLASSES}
        known = {name: Counter() for name in CLASSES}
        pairs = Counter()
        selected = []
        for track, diagnostic in zip(rows, diagnostics):
            seq = track["source_sequence"]
            reference = refs.get(seq)
            predictions = track["belief"]["observation"]["detections"]
            self.equal(split + f"/diagnostic/{seq}/sequence", diagnostic["source_sequence"], seq)
            self.equal(
                split + f"/diagnostic/{seq}/rgb",
                diagnostic["frame_rgb_sha256"],
                track["frame_rgb_sha256"],
            )
            self.equal(
                split + f"/diagnostic/{seq}/detections", diagnostic["detections"], predictions
            )
            geometry = spatial_pairs(predictions)
            claimed_geometry = [
                (r["player_index"], r["caption_index"])
                for r in diagnostic["spatial_pairing"]["relations"]
                if r["status"] == "spatial_hypothesis"
            ]
            self.equal(split + f"/geometry/{seq}", claimed_geometry, geometry)
            eligible = reference is not None and reference["split"] == "evaluation"
            status = (
                "evaluation"
                if eligible
                else ("excluded" if reference is not None else "unreviewed")
            )
            self.equal(split + f"/review_status/{seq}", diagnostic["review_status"], status)
            if reference is not None:
                self.equal(
                    split + f"/reference_rgb/{seq}",
                    reference["frame_rgb_sha256"],
                    track["frame_rgb_sha256"],
                )
            if not eligible:
                self.equal(
                    split + f"/unscored_pair_outcomes/{seq}",
                    diagnostic["pair_reference_outcomes"],
                    [],
                )
                continue
            selected.append(seq)
            self.equal(
                split + f"/completeness/{seq}",
                diagnostic["complete_classes"],
                reference["complete_classes"],
            )
            matching = match_objects(predictions, reference["objects"])
            for name in CLASSES:
                objects = [obj for obj in reference["objects"] if obj["class_id"] == name]
                matched = sum(obj["object_id"] in matching.values() for obj in objects)
                known[name]["reference_objects"] += len(objects)
                known[name]["matched_objects"] += matched
                if name in reference["complete_classes"]:
                    predicted = sum(
                        obj["class_id"] == name and obj["confidence"] >= 0.25 for obj in predictions
                    )
                    counts[name]["complete_frames"] += 1
                    counts[name]["tp"] += matched
                    counts[name]["fp"] += predicted - matched
                    counts[name]["fn"] += len(objects) - matched
                else:
                    counts[name]["partial_frames"] += 1
            complete = reference["association_coverage"] == "complete" and set(
                reference["complete_classes"]
            ) == set(CLASSES)
            derived_outcomes = []
            if complete:
                pairs["complete_reference_frames"] += 1
                expected_pairs = {
                    (r["player_id"], r["caption_id"]) for r in reference["associations"]
                }
                pairs["reference_pairs"] += len(expected_pairs)
                for body, caption in geometry:
                    actual_pair = (matching.get(body), matching.get(caption))
                    correct = actual_pair in expected_pairs
                    pairs["proposed_pairs"] += 1
                    pairs["correct" if correct else "incorrect"] += 1
                    derived_outcomes.append(
                        {
                            "player_index": body,
                            "caption_index": caption,
                            "player_reference_id": actual_pair[0],
                            "caption_reference_id": actual_pair[1],
                            "correct": correct,
                        }
                    )
            else:
                pairs["partial_reference_frames"] += 1
            self.equal(
                split + f"/pair_outcomes/{seq}",
                diagnostic["pair_reference_outcomes"],
                derived_outcomes,
            )
        self.equal(split + "/actual_reviewed_count", len(selected), expected_reviewed)
        if split in self.expected_selected:
            self.equal(split + "/all_assigned_frames", selected, self.expected_selected[split])
        result = {
            "reviewed_source_sequences": selected,
            "frames_processed": len(rows),
            "classes": {},
        }
        for name in CLASSES:
            count = counts[name]
            value = count_metrics(count["tp"], count["fp"], count["fn"])
            published = report["class_metrics_on_complete_frames"][name]
            self.equal(split + "/" + name + "/micro_recomputed", published["micro"], value)
            self.equal(
                split + "/" + name + "/complete_denominator",
                published["images"],
                count["complete_frames"],
            )
            self.equal(
                split + "/" + name + "/coverage",
                report["class_coverage"][name],
                {key: count[key] for key in ("complete_frames", "partial_frames") if count[key]},
            )
            provided = known[name]
            self.equal(
                split + "/" + name + "/provided_references",
                report["known_reference_coverage"][name]["reference_objects"],
                provided["reference_objects"],
            )
            self.equal(
                split + "/" + name + "/provided_matches",
                report["known_reference_coverage"][name]["matched_objects"],
                provided["matched_objects"],
            )
            self.equal(
                split + "/" + name + "/provided_recall",
                report["known_reference_coverage"][name]["recall_of_provided_objects"],
                ratio(provided["matched_objects"], provided["reference_objects"]),
            )
            result["classes"][name] = {
                **value,
                "complete_frames": count["complete_frames"],
                "partial_frames": count["partial_frames"],
                "provided_references": provided["reference_objects"],
                "provided_matches": provided["matched_objects"],
            }
        pair_value = {
            key: pairs[key]
            for key in (
                "complete_reference_frames",
                "partial_reference_frames",
                "reference_pairs",
                "proposed_pairs",
                "correct",
                "incorrect",
            )
        }
        pair_value.update(
            precision=ratio(pairs["correct"], pairs["proposed_pairs"]),
            recall=ratio(pairs["correct"], pairs["reference_pairs"]),
        )
        self.equal(
            split + "/pair_metrics_recomputed",
            report["pair_metrics_on_complete_frames"],
            pair_value,
        )
        result["complete_pairs"] = pair_value
        return result

    def actor(self):
        labels_path = joined(self.root, self.protocol["legacy"]["actor_labels"]["path"])
        labels = self.document(labels_path)
        report = self.document(self.run / "evaluation/legacy-85/actor.json")
        tracks = self.tracks["legacy"]
        refs = labels["frames"]
        self.equal("actor_diagnostic_count", len(report["diagnostics"]), 85)
        self.equal("actor_label_count", len(refs), 85)
        self.equal("actor_bound_labels", report["bindings"]["labels_sha256"], self.sha(labels_path))
        self.equal(
            "actor_bound_tracks",
            report["bindings"]["tracks_sha256"],
            self.track_reports["legacy"]["tracks_sha256"],
        )
        self.equal(
            "actor_bound_report",
            report["bindings"]["tracking_report_sha256"],
            self.sha(self.run / "evaluation/legacy-85/tracking/report.json"),
        )
        self.equal(
            "actor_bound_preview",
            report["bindings"]["preview_sha256"],
            self.track_reports["legacy"]["preview_sha256"],
        )
        self.equal("actor_saved_reinference_frames", report["verification"]["frames_verified"], 85)
        self.equal(
            "actor_saved_reinference", report["verification"]["actor_selection_recomputed"], True
        )
        visibility, statuses, outcomes = Counter(), Counter(), Counter()
        post_visibility, post_outcomes = Counter(), Counter()
        correct_runs = []
        current = []
        previous_identity = None
        adjacent = switches = 0
        first_invalidation = None
        last_status = None
        for ref, row, diagnostic in zip(refs, tracks, report["diagnostics"]):
            seq = row["source_sequence"]
            review = ref["review"]
            state = row["actor_selection"]
            selected = state["status"] == "selected"
            tracks_by_id = [
                track
                for track in row["belief"]["tracks"]
                if track["track_id"] == state["actor_track_id"]
                and track["class_id"] == "player"
                and track["observed_this_frame"]
            ]
            self.equal(
                "actor_unique_selected_track/" + str(seq), len(tracks_by_id), 1 if selected else 0
            )
            box = tracks_by_id[0]["bbox"] if selected else None
            expected_selection = {
                "bbox": box,
                "reason": state["reason"],
                "status": state["status"],
                "track_id": state["actor_track_id"],
            }
            self.equal(
                "actor_selection_from_track/" + str(seq),
                diagnostic["selection"],
                expected_selection,
            )
            for key in (
                "sequence",
                "source_sequence",
                "timestamp_ms",
                "source_timestamp_ms",
                "pts",
            ):
                self.equal("actor_identity/" + str(seq) + "/" + key, diagnostic[key], ref[key])
                self.equal("actor_track_identity/" + str(seq) + "/" + key, row[key], ref[key])
            self.equal("actor_rgb/" + str(seq), diagnostic["rgb_sha256"], ref["rgb_sha256"])
            self.equal(
                "actor_reference_bbox/" + str(seq),
                diagnostic["review_actor_bbox"],
                review["actor_bbox"],
            )
            self.equal(
                "actor_reference_others/" + str(seq),
                diagnostic["review_other_actors"],
                review["other_actors"],
            )
            self.equal(
                "actor_reference_visibility/" + str(seq),
                diagnostic["reference_visibility"],
                review["visibility"],
            )
            visible = review["visibility"]
            actors = list(review["other_actors"])
            if visible == "visible":
                actors = [{"actor_id": "target", "bbox": review["actor_bbox"]}, *actors]
            matched = [
                actor["actor_id"]
                for actor in actors
                if box is not None and overlap(box, actor["bbox"]) >= 0.5
            ]
            if visible == "uncertain":
                outcome = "reference_uncertain"
                unique_identity = None
            elif visible == "not_visible":
                outcome = (
                    "selected_when_not_visible" if selected else "correct_abstention_not_visible"
                )
                unique_identity = matched[0] if len(matched) == 1 else None
            elif not selected:
                outcome, unique_identity = "missed_visible_target", None
            elif len(matched) > 1:
                outcome, unique_identity = "ambiguous_reference_match", None
            elif len(matched) == 1:
                unique_identity = matched[0]
                outcome = "correct_target" if unique_identity == "target" else "wrong_other_actor"
            else:
                outcome, unique_identity = "localization_mismatch", None
            self.equal("actor_recomputed_outcome/" + str(seq), diagnostic["outcome"], outcome)
            self.equal(
                "actor_recomputed_matches/" + str(seq),
                diagnostic["reference_match"]["matched_actor_ids"],
                matched,
            )
            visibility[visible] += 1
            statuses[state["status"]] += 1
            outcomes[outcome] += 1
            if seq > 2231:
                post_visibility[visible] += 1
                post_outcomes[outcome] += 1
            if state["status"] == "invalidated" and first_invalidation is None:
                first_invalidation = {"source_sequence": seq, "reason": state["reason"]}
            if last_status == "invalidated":
                self.equal("terminal_invalidation/" + str(seq), state["status"], "invalidated")
            last_status = state["status"]
            if unique_identity is not None:
                if previous_identity is not None and previous_identity[0] + 1 == seq:
                    adjacent += 1
                    switches += int(previous_identity[1] != unique_identity)
                previous_identity = (seq, unique_identity)
            else:
                previous_identity = None
            if outcome == "correct_target":
                current.append(seq)
            elif current:
                correct_runs.append(current)
                current = []
        if current:
            correct_runs.append(current)
        self.equal("legacy_full_visible", visibility["visible"], 60)
        self.equal("legacy_full_uncertain", visibility["uncertain"], 25)
        for name, expected in {
            "reviewed": 85,
            "unreviewed": 0,
            "visible": 60,
            "not_visible": 0,
            "uncertain": 25,
        }.items():
            self.equal("actor_coverage/" + name, report["coverage"][name], expected)
        self.equal("legacy_post_anchor_visible", post_visibility["visible"], 48)
        self.equal("legacy_post_anchor_uncertain", post_visibility["uncertain"], 25)
        for name in report["outcomes"]:
            self.equal("actor_outcome_count/" + name, report["outcomes"][name], outcomes[name])
        for name in ("waiting", "selected", "invalidated"):
            self.equal(
                "actor_status_count/" + name,
                report["selection_status_counts"][name],
                statuses[name],
            )
        self.equal(
            "actor_correct_matches",
            report["metrics"]["correct_target_frames"],
            outcomes["correct_target"],
        )
        self.equal(
            "actor_target_recall",
            report["metrics"]["target_recall"],
            ratio(outcomes["correct_target"], 60),
        )
        self.equal(
            "actor_continuity_adjacent",
            report["continuity"]["eligible_adjacent_identity_pairs"],
            adjacent,
        )
        self.equal(
            "actor_continuity_changes", report["continuity"]["reference_identity_changes"], switches
        )
        self.equal(
            "actor_longest_run",
            report["continuity"]["longest_correct_target_run_frames"],
            max(map(len, correct_runs), default=0),
        )
        expected_summary = {
            "visible_reference_frames": 48,
            "correct_reference_matches": post_outcomes["correct_target"],
            "uncertain_reference_frames": 25,
            "scope": "unchanged provisional visible-extent compatibility, not identity truth",
            "report": "evaluation/legacy-85/actor.json",
        }
        self.equal("legacy_actor_summary", self.summary["legacy_actor"], expected_summary)
        self.result["legacy_actor"] = {
            "frames": 85,
            "visible": 60,
            "uncertain": 25,
            "full_window_correct": outcomes["correct_target"],
            "full_window_reference_match_fraction": ratio(outcomes["correct_target"], 60),
            "anchor_source_sequence": 2231,
            "post_anchor_frames": 73,
            "post_anchor_visible": 48,
            "post_anchor_uncertain": 25,
            "post_anchor_correct": post_outcomes["correct_target"],
            "post_anchor_reference_match_fraction": ratio(post_outcomes["correct_target"], 48),
            "all_frame_outcomes": dict(outcomes),
            "selection_status_counts": dict(statuses),
            "first_invalidation": first_invalidation,
            "eligible_adjacent_identity_pairs": adjacent,
            "reference_identity_changes": switches,
            "longest_correct_run_frames": max(map(len, correct_runs), default=0),
            "scope": "unchanged_provisional_visual_extent_compatibility_not_new_identity_truth",
        }


def projection_document(
    collection_manifest,
    assignment_sha,
    collection_sha,
    reference,
    annotation,
    source,
    selected,
):
    document = copy.deepcopy(annotation)
    sequences = [row["source_sequence"] for row in selected]
    selected_set = set(sequences)
    for frame in document["frames"]:
        frame["split"] = "evaluation" if frame["source_sequence"] in selected_set else "excluded"
    projected_sha = hashlib.sha256(encoded(document) + b"\n").hexdigest()
    original_frames = {frame["source_sequence"]: frame for frame in annotation["frames"]}
    split = selected[0]["split"]
    projection = {
        "schema_version": 1,
        "kind": "recording_reference_projection",
        "algorithm_version": "recording-reference-projection-v1",
        "scope": "development",
        "purpose": "development_validation" if split == "val" else "development_diagnostic",
        "reference_id": reference["reference_id"],
        "reference_kind": reference["kind"],
        "source_sha256": source["source_sha256"],
        "session_id": source["session_id"],
        "region": annotation["region"],
        "source_manifest_sha256": annotation["manifest_sha256"],
        "source_manifest_file_sha256": reference["source_manifest_file_sha256"],
        "original_annotations_sha256": reference["annotations_sha256"],
        "projected_annotations": "projected-annotations.json",
        "projected_annotations_sha256": projected_sha,
        "collection_manifest_sha256": collection_sha,
        "assignment_sha256": assignment_sha,
        "previous_use": reference["previous_use"],
        "group_id": selected[0]["group_id"],
        "experiment_split": split,
        "selected_source_sequences": sequences,
        "frame_uses": [
            {
                "source_sequence": seq,
                "original_split": original_frames[seq]["split"],
                "experiment_split": split,
            }
            for seq in sequences
        ],
        "independent_session_evaluation": False,
    }
    return projection, document
