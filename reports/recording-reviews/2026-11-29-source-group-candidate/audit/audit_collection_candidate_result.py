"""Read-only arithmetic and provenance audit of the one registered collection run.

This file never imports the project, torch, ultralytics or an inference runtime.
It reads already saved predictions and frozen references. Pillow is used only
to decode the 36 archived canonical input images for normalized-pixel hashes.
Run only after the owner has notified that summary.json is complete.
The audit JSON is written exclusively outside the repository and run directory.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import stat
import struct
from collections import Counter
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path

CASE = "reports/recording-collections/2026-11-29-source-groups-v1"
FROZEN_PROTOCOL = "25493d21a403e67547b5a9389d968cd1efbbbc963edd453dc0c5945ef03a170b"
CLASSES = ("player", "actor_caption")
STAGES = {
    "train_track": ("train", 30),
    "train_benchmark": ("train", 30),
    "val_track": ("val", 211),
    "val_benchmark": ("val", 211),
    "legacy_track": ("legacy", 85),
    "legacy_candidates": ("legacy", 85),
    "legacy_actor": ("legacy", 85),
}
WINDOWS = {
    "train": ("source-i", "source_i_manifest", 705, 30),
    "val": ("source-ii-training", "source_ii_training_manifest", 1980, 211),
    "legacy": ("source-ii-evaluation", "source_ii_evaluation_manifest", 2220, 85),
}
EXPECTED_SELECTED = {
    "train": list(range(705, 735)),
    "val": [1995, 2000, 2010, 2015, 2100, 2130],
}
PAIR_CONFIG = {
    "schema_version": 1,
    "min_confidence": 0.25,
    "min_vertical_gap": -2.0,
    "max_vertical_gap": 32.0,
    "max_horizontal_center_offset_ratio": 0.75,
}
BASE_ARTIFACTS = {
    "training/training.json",
    "training/input_snapshot/manifest.json",
    "training/project_inputs/manifest.json",
    "training/run/weights/best.pt",
    "training/run/weights/last.pt",
    "model/model.onnx",
    "model/manifest.json",
    "model/export.json",
    "source-i/manifest.json",
    "source-ii-training/manifest.json",
    "source-ii-evaluation/manifest.json",
    "train-projection/projection.json",
    "train-projection/projected-annotations.json",
    "val-projection/projection.json",
    "val-projection/projected-annotations.json",
}
FINAL_ARTIFACTS = (
    BASE_ARTIFACTS
    | {
        "training-receipt.json",
        "evaluation/train-benchmark.json",
        "evaluation/val-benchmark.json",
        "evaluation/legacy-candidates.json",
        "evaluation/legacy-actor.json",
    }
    | {
        f"evaluation/{split}-tracking/{name}"
        for split in WINDOWS
        for name in ("report.json", "tracks.jsonl", "preview.gif")
    }
)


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


class Audit:
    def __init__(self, root, run):
        self.root, self.run = root, run
        self.checks = 0
        self.failures = []
        self.read_hashes = {}
        self.result = {
            "schema_version": 1,
            "kind": "independent_saved_collection_candidate_audit",
            "scope": "saved_artifact_hashes_and_independent_arithmetic_only",
            "created_at_utc": datetime.now(UTC).isoformat(),
            "project_modules_imported": False,
            "training_runs_performed_by_audit": 0,
            "model_inference_calls_performed_by_audit": 0,
            "old_experiments_reexecuted": False,
            "original_mp4_redecoded_by_audit": False,
            "private_images_or_weights_embedded": False,
            "absolute_paths_embedded": False,
            "deployment_promoted": False,
            "identity_acceptance_established": False,
            "independent_session_evaluation": False,
            "client_task_acceptance_established": False,
        }
        self.initial_inventory = inventory(run)

    def equal(self, name, actual, expected):
        self.checks += 1
        if actual != expected:
            self.failures.append(
                {
                    "check": name,
                    "actual_value_sha256": digest(actual),
                    "expected_value_sha256": digest(expected),
                }
            )

    def require(self, name, condition):
        self.equal(name, bool(condition), True)

    def sha(self, path):
        value = raw_hash(path)
        if path in self.read_hashes:
            self.equal("read_artifact_stayed_unchanged", value, self.read_hashes[path])
        else:
            self.read_hashes[path] = value
        return value

    def raw(self, path, limit=64 * 1024 * 1024):
        regular(path)
        if path.stat().st_size > limit:
            raise ValueError("text artifact byte budget exceeded")
        data = path.read_bytes()
        value = hashlib.sha256(data).hexdigest()
        if path in self.read_hashes:
            self.equal("reopened_artifact_stayed_unchanged", value, self.read_hashes[path])
        self.read_hashes[path] = value
        return data

    def document(self, path):
        return strict_json(self.raw(path))

    def file_map(self, label, mapping, base):
        for relative, expected in mapping.items():
            self.equal(label + "/" + relative, self.sha(joined(base, relative)), expected)

    def provenance(self):
        protocol_path = self.root / CASE / "candidate-protocol.json"
        self.protocol = self.document(protocol_path)
        self.equal("frozen_protocol_sha256", self.sha(protocol_path), FROZEN_PROTOCOL)
        self.summary = self.document(self.run / "summary.json")
        self.start = self.document(self.run / "attempt-start.json")
        self.receipt = self.document(self.run / "training-receipt.json")
        p, s, start, receipt = self.protocol, self.summary, self.start, self.receipt
        self.equal("candidate_count", p["candidate_count"], 1)
        self.equal("search_disabled", p["parameter_search_planned"], False)
        self.equal(
            "post_result_reference_changes_disabled",
            p["post_result_reference_changes_allowed"],
            False,
        )
        # The immutable protocol preserves the original run destination. The
        # explicit read-only input may be an archived copy in another directory.
        self.equal(
            "registered_output",
            p["registered_output"],
            "collection-work/source-group-candidate-run",
        )
        self.equal("summary_completed", s["status"], "completed")
        self.equal("start_status", start["status"], "started")
        self.equal("start_attempts", start["real_candidate_training_attempts"], 0)
        self.equal("final_attempts", s["real_candidate_training_attempts"], 1)
        self.equal("final_exports", s["export_attempts"], 1)
        self.equal("receipt_attempts", receipt["real_candidate_training_attempts"], 1)
        self.equal("stage_order", s["completed_stages"], ["prepare", "training", "export", *STAGES])
        self.require("no_failed_attempt_receipt", not (self.run / "attempt-failure.json").exists())
        self.require(
            "no_failed_training_receipt", not (self.run / "training/training-failure.json").exists()
        )
        self.equal("attempt_proof_preserved", s["proof"], start["proof"])
        self.equal("receipt_proof_preserved", receipt["proof"], start["proof"])
        proof = s["proof"]
        self.equal("proof_protocol", proof["protocol_sha256"], FROZEN_PROTOCOL)
        self.equal(
            "proof_frozen_sources",
            proof["implementation_files_sha256"],
            p["implementation_files_sha256"],
        )
        self.equal("77_frozen_implementation_files", len(p["implementation_files_sha256"]), 77)
        current_sources = {"scripts/verify_recording_collection_case.py"} | {
            path.relative_to(self.root).as_posix()
            for path in (self.root / "src/maple_vision").glob("*.py")
        }
        self.equal(
            "frozen_implementation_inventory",
            set(p["implementation_files_sha256"]),
            current_sources,
        )
        self.file_map("implementation", p["implementation_files_sha256"], self.root)
        for name, spec in p["files"].items():
            self.equal(
                "frozen_input/" + name, self.sha(joined(self.root, spec["path"])), spec["sha256"]
            )
            self.equal("proof_input/" + name, proof["inputs_sha256"][name], spec["sha256"])
        self.equal(
            "model_config",
            self.sha(joined(self.root, p["training"]["config"])),
            p["training"]["config_sha256"],
        )
        for key in ("manifest_sha256", "assignment_sha256", "canonical_input_manifest_sha256"):
            proof_key = "collection_manifest_sha256" if key == "manifest_sha256" else key
            self.equal("proof/" + key, proof[proof_key], p["collection"][key])
        self.equal("proof_runtime_versions", proof["runtime_versions"], p["runtime_versions"])
        frozen_time = datetime.fromisoformat(p["frozen_before_real_training_utc"])
        started = datetime.fromisoformat(start["started_at"])
        completed = datetime.fromisoformat(s["completed_at"])
        self.require("chronology", frozen_time <= started <= completed)
        self.equal("summary_start_time", s["started_at"], start["started_at"])
        self.equal("summary_artifact_inventory", sorted(s["files_sha256"]), sorted(FINAL_ARTIFACTS))
        self.equal(
            "receipt_artifact_inventory", sorted(receipt["files_sha256"]), sorted(BASE_ARTIFACTS)
        )
        self.file_map("summary_artifact", s["files_sha256"], self.run)
        self.file_map("receipt_artifact", receipt["files_sha256"], self.run)
        self.equal(
            "training_receipt_sha256",
            self.sha(self.run / "training-receipt.json"),
            s["training_receipt_sha256"],
        )
        for document in (s, receipt):
            self.equal(
                "native_validation_not_screening",
                document["native_validation_is_project_screening"],
                False,
            )
        for key, expected in {
            "deployment_promoted": False,
            "independent_session_evaluation": False,
            "real_client_execution": "none",
            "identity_during_uncertainty_established": False,
            "automatic_reidentification_implemented": False,
            "full_scene_accuracy_established": False,
        }.items():
            self.equal("no_promotion/" + key, s[key], expected)
        self.equal("receipt_no_quality_claim", receipt["quality_acceptance_claimed"], False)
        self.result["provenance"] = {
            "protocol_sha256": FROZEN_PROTOCOL,
            "frozen_implementation_files": 77,
            "attempt_start_sha256": self.sha(self.run / "attempt-start.json"),
            "summary_sha256": self.sha(self.run / "summary.json"),
            "training_receipt_sha256": s["training_receipt_sha256"],
            "started_at": start["started_at"],
            "completed_at": s["completed_at"],
            "real_candidate_training_attempts": s["real_candidate_training_attempts"],
            "export_attempts": s["export_attempts"],
            "declared_final_artifacts": len(s["files_sha256"]),
        }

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
            {"train": 30, "val": 6},
        )
        self.equal(
            "canonical_split_counts",
            dict(Counter(x["split"] for x in derived["samples"])),
            {"train": 30, "val": 6},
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
            "training_model_config", train["model_config_sha256"], p["training"]["config_sha256"]
        )
        self.equal(
            "private_training_model_config",
            self.sha(self.run / "training/model.yaml"),
            p["training"]["config_sha256"],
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
            "optimizer_steps": 1600,
            "microbatches_started": 1600,
            "microbatches_completed": 1600,
            "ema_updates": 1600,
            "adamw_step_min": 1600,
            "adamw_step_max": 1600,
            "train_images": 30,
            "loader_batch_size": 4,
            "accumulate": 1,
            "nominal_batch_size": 4,
            "batches_per_epoch": 8,
            "measurement": "torch_optimizer_step_post_hook",
        }.items():
            self.equal("native_progress/" + key, progress[key], expected)
        self.require("adamw_has_parameter_counters", progress["adamw_parameters_with_state"] > 0)
        self.equal("epoch_receipt_count", len(progress["epochs"]), 200)
        for epoch, row in enumerate(progress["epochs"], 1):
            for key, value in {
                "epoch": epoch,
                "microbatches": 8,
                "optimizer_steps": 8,
                "ema_updates": 8,
                "optimizer_steps_total": epoch * 8,
                "ema_updates_total": epoch * 8,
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
        self.equal("pipeline_contract", pipeline["contract"], "project_pil_v1")
        self.equal(
            "pipeline_manifest",
            pipeline["derived_manifest_sha256"],
            p["collection"]["canonical_input_manifest_sha256"],
        )
        self.equal(
            "pipeline_implementation",
            pipeline["implementation_sha256"],
            p["implementation_files_sha256"]["src/maple_vision/recording_input_runtime.py"],
        )
        self.equal("epoch_validation_count", pipeline["epoch_validations"], 200)
        self.equal("final_validation_count", pipeline["final_validations"], 1)
        self.equal(
            "every_train_epoch_has_30",
            pipeline["training_epoch_images"],
            {str(i): 30 for i in range(1, 201)},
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
            ("train", "train", 200, 6000),
            ("epoch_validation", "val", 200, 1200),
            ("final_validation", "val", 1, 6),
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
        manifest = self.document(self.run / "model/manifest.json")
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

    def sources_and_tracks(self):
        self.manifests, self.tracks, self.track_reports = {}, {}, {}
        for split, (directory, protocol_key, start, count) in WINDOWS.items():
            manifest = self.document(self.run / directory / "manifest.json")
            self.manifests[split] = manifest
            self.equal(
                split + "/frozen_source_manifest",
                self.sha(self.run / directory / "manifest.json"),
                self.protocol["files"][protocol_key]["sha256"],
            )
            self.equal(split + "/source_start", manifest["source_start_frame"], start)
            self.equal(split + "/source_frame_count", manifest["frame_count"], count)
            self.equal(
                split + "/source_local_sequence",
                [f["sequence"] for f in manifest["frames"]],
                list(range(count)),
            )
            for frame in manifest["frames"]:
                self.equal(
                    split + "/source_png/" + str(frame["sequence"]),
                    self.sha(joined(self.run / directory, frame["file"])),
                    frame["sha256"],
                )
            replay = self.run / "evaluation" / (split + "-tracking")
            report = self.document(replay / "report.json")
            rows = [strict_json(line) for line in self.raw(replay / "tracks.jsonl").splitlines()]
            self.tracks[split], self.track_reports[split] = rows, report
            self.equal(split + "/tracking_count", len(rows), count)
            self.equal(split + "/report_count", report["frames_processed"], count)
            self.equal(
                split + "/tracks_sha256", report["tracks_sha256"], self.sha(replay / "tracks.jsonl")
            )
            self.equal(
                split + "/preview_sha256",
                report["preview_sha256"],
                self.sha(replay / "preview.gif"),
            )
            self.equal(
                split + "/source_identity", report["source"]["manifest_sha256"], digest(manifest)
            )
            self.equal(split + "/read_only", report["mode"], "read_only")
            self.equal(split + "/no_execution", report["action_execution"], "none")
            self.equal(split + "/detector_only", report["perception_mode"], "detector_only")
            metadata = report["detector_metadata"]
            self.equal(split + "/bound_model", metadata["model_sha256"], self.model_hash)
            bound_source = metadata["region_identity"]["source"]
            for key in (
                "frame_count",
                "height",
                "width",
                "session_id",
                "source_sha256",
                "source_start_frame",
                "timebase",
                "video_clock",
            ):
                self.equal(split + "/region_source/" + key, bound_source[key], manifest[key])
            self.equal(
                split + "/region_source_manifest", bound_source["manifest_sha256"], digest(manifest)
            )
            bound_model = metadata["region_identity"]["model"]
            self.equal(split + "/model_manifest", bound_model["manifest"], self.model_manifest)
            self.equal(split + "/confidence", bound_model["confidence_threshold"], 0.25)
            self.equal(split + "/nms", bound_model["nms_iou_threshold"], 0.45)
            identity = {
                "recording_manifest": manifest,
                "state_config": report["state_config"],
                "detector_metadata": metadata,
                "retain_detection_hypotheses": True,
            }
            if split == "legacy":
                selection = self.document(
                    joined(self.root, self.protocol["files"]["legacy_actor_selection"]["path"])
                )
                self.equal(
                    "legacy_selection_specification",
                    report["actor_selection_analysis"]["specification"],
                    selection,
                )
                identity["actor_selection"] = {
                    "algorithm_version": report["actor_selection_analysis"]["algorithm_version"],
                    "specification": selection,
                    "retain_multiple_player_hypotheses": True,
                }
            self.equal(
                split + "/window_id_recomputed", report["tracking_window_id"], digest(identity)
            )
            detections = Counter()
            for index, (frame, row) in enumerate(zip(manifest["frames"], rows)):
                for key, expected in {
                    "sequence": index,
                    "source_sequence": start + index,
                    "source_start_frame": start,
                    "frame_sha256": frame["sha256"],
                    "frame_rgb_sha256": frame["rgb_sha256"],
                    "timestamp_ms": frame["timestamp_ms"],
                    "pts": frame.get("pts"),
                    "tracking_window_id": report["tracking_window_id"],
                    "source_sha256": manifest["source_sha256"],
                    "session_id": manifest["session_id"],
                    "video_clock": manifest.get("video_clock"),
                }.items():
                    self.equal(split + f"/track/{index}/" + key, row[key], expected)
                observation = row["belief"]["observation"]
                self.equal(
                    split + f"/observation/{index}/sequence", observation["sequence"], start + index
                )
                self.equal(
                    split + f"/observation/{index}/source",
                    observation["source_id"],
                    "recording-window:" + report["tracking_window_id"],
                )
                if frame.get("pts") is not None:
                    clock = manifest["video_clock"]
                    numerator = frame["pts"] * clock["numerator"] * 1000
                    denominator = clock["denominator"]
                    self.equal(
                        split + f"/track/{index}/original_pts_time",
                        row["source_timestamp_ms"],
                        round(Fraction(numerator, denominator)),
                    )
                for detection in observation["detections"]:
                    self.require(
                        split + f"/detection/{index}/class", detection["class_id"] in CLASSES
                    )
                    self.require(
                        split + f"/detection/{index}/confidence",
                        type(detection["confidence"]) in (int, float)
                        and math.isfinite(detection["confidence"])
                        and 0 <= detection["confidence"] <= 1,
                    )
                    detections[detection["class_id"]] += 1
            self.equal(
                split + "/detections_by_class",
                report["detections_by_class"],
                dict(sorted(detections.items())),
            )
            self.equal(
                split + "/frames_with_detections",
                report["frames_with_detections"],
                sum(bool(row["belief"]["observation"]["detections"]) for row in rows),
            )
        self.equal("seven_stages", set(self.summary["detector_calls"]), set(STAGES))
        stage_results = {}
        total = 0
        for name, (split, count) in STAGES.items():
            stage = self.summary["detector_calls"][name]
            source = self.manifests[split]
            self.equal(name + "/source_sha256", stage["source_sha256"], source["source_sha256"])
            self.equal(name + "/session_id", stage["session_id"], source["session_id"])
            for key in ("expected_calls", "started_calls", "completed_calls"):
                self.equal(name + "/" + key, stage[key], count)
            for key in ("failed_calls", "rejected_before_call"):
                self.equal(name + "/" + key, stage[key], 0)
            self.equal(name + "/complete", stage["complete"], True)
            self.equal(name + "/not_global_forwards", stage["global_model_forward_counter"], False)
            expected_rows = [
                {
                    "source_sequence": row["source_sequence"],
                    "frame_rgb_sha256": row["frame_rgb_sha256"],
                    "detections": len(row["belief"]["observation"]["detections"]),
                }
                for row in self.tracks[split]
            ]
            self.equal(
                name + "/complete_sequence_rgb_detection_counts", stage["frames"], expected_rows
            )
            total += stage["completed_calls"]
            stage_results[name] = {
                "completed_calls": stage["completed_calls"],
                "source_start": expected_rows[0]["source_sequence"],
                "source_end": expected_rows[-1]["source_sequence"],
                "sequence_and_frame_hashes_bound_to_saved_tracks": True,
            }
        self.equal("737_stage_calls", total, 737)
        self.equal(
            "summary_737_stage_calls", self.summary["post_export_real_frame_detect_calls"], 737
        )
        self.result["post_export_detection_calls"] = {
            "stages": stage_results,
            "total": total,
            "measurement": "saved RecordingRegionDetector.detect completed-call receipts",
            "global_native_model_forward_count": False,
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
        if split in EXPECTED_SELECTED:
            self.equal(split + "/all_assigned_frames", selected, EXPECTED_SELECTED[split])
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

    def scoring(self):
        metrics = {}
        for split, annotation_key, summary_key in (
            ("train", "source_i_annotations", "train_diagnostic"),
            ("val", "source_ii_training_annotations", "development_validation"),
        ):
            projection_path = self.run / (split + "-projection/projection.json")
            projection = self.document(projection_path)
            labels_path = self.run / (split + "-projection/projected-annotations.json")
            labels = self.document(labels_path)
            original = self.document(
                joined(self.root, self.protocol["files"][annotation_key]["path"])
            )
            original_rows = {r["source_sequence"]: r for r in original["frames"]}
            self.equal(
                split + "/frozen_projection",
                self.sha(projection_path),
                self.protocol["projections"][split + "_manifest_sha256"],
            )
            self.equal(
                split + "/projected_annotation_sha",
                self.sha(labels_path),
                projection["projected_annotations_sha256"],
            )
            self.equal(
                split + "/projection_selected",
                projection["selected_source_sequences"],
                EXPECTED_SELECTED[split],
            )
            self.equal(
                split + "/projection_frame_inventory",
                [r["source_sequence"] for r in labels["frames"]],
                [r["source_sequence"] for r in original["frames"]],
            )
            for row in labels["frames"]:
                expected = dict(original_rows[row["source_sequence"]])
                expected["split"] = (
                    "evaluation"
                    if row["source_sequence"] in EXPECTED_SELECTED[split]
                    else "excluded"
                )
                self.equal(
                    split + "/only_split_projected/" + str(row["source_sequence"]), row, expected
                )
            report = self.document(self.run / ("evaluation/" + split + "-benchmark.json"))
            self.equal(split + "/summary_same_benchmark", self.summary[summary_key], report)
            self.equal(
                split + "/benchmark_labels_sha", report["labels_sha256"], self.sha(labels_path)
            )
            self.equal(
                split + "/benchmark_original_sha",
                report["original_annotations_sha256"],
                self.protocol["files"][annotation_key]["sha256"],
            )
            self.equal(
                split + "/benchmark_collection",
                report["collection_manifest_sha256"],
                self.protocol["collection"]["manifest_sha256"],
            )
            for key, value in projection.items():
                self.equal(
                    split + "/benchmark_projection/" + key,
                    report["reference_projection"][key],
                    value,
                )
            self.equal(
                split + "/benchmark_projection_hash",
                report["reference_projection"]["manifest_sha256"],
                self.sha(projection_path),
            )
            metrics[split] = self.benchmark(split, labels, report, len(EXPECTED_SELECTED[split]))
            expected_objects = 60 if split == "train" else 6
            for name in CLASSES:
                self.equal(
                    split + "/full_object_denominator/" + name,
                    metrics[split]["classes"][name]["ground_truth"],
                    expected_objects,
                )
            self.equal(
                split + "/full_pair_denominator",
                metrics[split]["complete_pairs"]["reference_pairs"],
                expected_objects,
            )
        legacy_labels_path = joined(self.root, self.protocol["files"]["candidate_labels"]["path"])
        legacy_labels = self.document(legacy_labels_path)
        partial = self.document(self.run / "evaluation/legacy-candidates.json")
        self.equal(
            "legacy_candidate_labels", partial["labels_sha256"], self.sha(legacy_labels_path)
        )
        self.equal("summary_legacy_candidates", self.summary["legacy_partial_candidates"], partial)
        metrics["legacy_partial_candidates"] = self.benchmark("legacy", legacy_labels, partial, 11)
        for name, expected in (("player", 3), ("actor_caption", 7)):
            self.equal(
                "legacy_provided_denominator/" + name,
                metrics["legacy_partial_candidates"]["classes"][name]["provided_references"],
                expected,
            )
        screening = {}
        for name in CLASSES:
            for measure in ("precision", "recall"):
                value = metrics["val"]["classes"][name][measure]
                screening[name + "/" + measure] = {
                    "value": value,
                    "minimum": 0.9,
                    "passed": value is not None and math.isfinite(value) and value >= 0.9,
                }
        for measure in ("precision", "recall"):
            value = metrics["val"]["complete_pairs"][measure]
            screening["complete_pairs/" + measure] = {
                "value": value,
                "minimum": 0.9,
                "passed": value is not None and math.isfinite(value) and value >= 0.9,
            }
        self.equal(
            "six_screening_checks_recomputed",
            self.summary["development_screening"]["checks"],
            screening,
        )
        passed = all(item["passed"] for item in screening.values())
        self.equal(
            "screening_result_recomputed", self.summary["development_screening"]["passed"], passed
        )
        self.result["independently_recomputed_metrics"] = metrics
        self.result["development_screening"] = {
            "checks": screening,
            "passed": passed,
            "scope": "previously exposed development validation only",
            "deployment_promoted": False,
        }

    def actor(self):
        labels_path = joined(self.root, self.protocol["files"]["legacy_actor_labels"]["path"])
        labels = self.document(labels_path)
        report = self.document(self.run / "evaluation/legacy-actor.json")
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
            self.sha(self.run / "evaluation/legacy-tracking/report.json"),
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
            "fraction": ratio(post_outcomes["correct_target"], 48),
            "uncertain_reference_frames": 25,
            "scope": "unchanged_provisional_visual_extent_compatibility_not_new_identity_truth",
        }
        self.equal("legacy_actor_summary", self.summary["legacy_actor"], expected_summary)
        self.result["legacy_actor"] = {
            "frames": 85,
            "visible": 60,
            "uncertain": 25,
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

    def finish(self):
        self.equal("run_file_inventory_unchanged", inventory(self.run), self.initial_inventory)
        for path, expected in list(self.read_hashes.items()):
            self.equal("final_read_artifact_hash", raw_hash(path), expected)
        self.result["all_read_files_rehashed_at_end"] = len(self.read_hashes)
        self.result["run_inventory_file_count"] = len(self.initial_inventory)
        self.result["run_inventory_sha256"] = digest(self.initial_inventory)
        self.result["checks_performed"] = self.checks
        self.result["failures"] = self.failures
        self.result["audit_passed"] = not self.failures
        self.result["limitations"] = [
            (
                "This audit reuses saved detector outputs and independently "
                "recomputes matching, geometry pairs and arithmetic; it does not "
                "rerun inference."
            ),
            (
                "Native optimizer and preprocessing counters are verified from "
                "saved observed receipts; the audit does not independently "
                "observe historical execution."
            ),
            (
                "Checkpoint bytes are hashed, not unpickled; no "
                "checkpoint-internal optimizer state is asserted."
            ),
            (
                "All 30 adjacent Forest I training frames are correlated; the "
                "six Forest II validation images were previously used."
            ),
            (
                "The 0.90 screening applies only to development validation; "
                "native validation fitness is a separate measurement."
            ),
            (
                "Legacy85 is previously viewed development material; partial "
                "labels and 25 uncertain identity frames remain unchanged."
            ),
            (
                "Body and caption regions and their geometric pairs are not OCR "
                "names, ownership or continuous actor identity."
            ),
            (
                "AP metrics, visual truth, real terrain, action effects and "
                "client tasks are not newly validated by this audit."
            ),
            (
                "No private pixel data, model weights, user-specific paths or "
                "private links are included in this public JSON."
            ),
            "Successful numerical audit does not promote a model or authorize deployment.",
        ]
        return self.result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        "--repository",
        dest="root",
        type=Path,
        required=True,
        help="checkout containing the frozen experiment implementation",
    )
    parser.add_argument(
        "--run",
        type=Path,
        required=True,
        help="existing completed candidate run, including private input artifacts",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="new audit JSON outside the repository and run directories",
    )
    parser.add_argument("--completed-result-notification-received", action="store_true")
    args = parser.parse_args()
    if not args.completed_result_notification_received:
        parser.error("wait for the owner's completed-summary notification before auditing")
    root, run, output = args.root.resolve(), args.run.resolve(), args.output.resolve()
    if output.is_relative_to(root) or output.is_relative_to(run):
        parser.error("audit output must be outside the repository and run directories")
    if output.exists():
        parser.error("audit output already exists; use a new filename")
    if not (run / "summary.json").is_file():
        parser.error("completed summary.json is absent; no audit was performed")
    audit = Audit(root, run)
    for phase in (
        "provenance",
        "inputs_and_training",
        "model",
        "sources_and_tracks",
        "scoring",
        "actor",
    ):
        try:
            getattr(audit, phase)()
        except Exception as exc:
            audit.failures.append(
                {
                    "check": phase,
                    "error_type": type(exc).__name__,
                    "detail": "audit section could not complete; inspect locally",
                }
            )
            if isinstance(exc, KeyError) and len(str(exc)) < 128:
                audit.failures[-1]["missing_field"] = str(exc)
            audit.result["incomplete_section"] = phase
            break
    result = audit.finish()
    result["auditor_script_sha256"] = raw_hash(Path(__file__).absolute())
    with output.open("xb") as stream:
        stream.write(
            json.dumps(
                result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
            ).encode()
            + b"\n"
        )
    print(
        json.dumps(
            {
                "audit_passed": result["audit_passed"],
                "checks_performed": result["checks_performed"],
                "failures": result["failures"],
                "development_screening": result.get("development_screening"),
                "legacy_actor": result.get("legacy_actor"),
            },
            ensure_ascii=False,
        )
    )
    raise SystemExit(0 if result["audit_passed"] else 1)


if __name__ == "__main__":
    main()
