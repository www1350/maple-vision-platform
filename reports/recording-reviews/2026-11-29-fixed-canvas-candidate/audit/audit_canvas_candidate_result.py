"""Audit one completed fixed-source-canvas candidate using saved artifacts and arithmetic only.

The completion-notification gate is checked before any RUN path is inspected.
No model, checkpoint, project scorer or training API is loaded or invoked.
"""

import argparse
import csv
import hashlib
import io
import math
from collections import Counter
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path

from PIL import Image

from canvas_input_audit import CanvasAuditMixin
from stored_metric_helpers import (
    CLASSES,
    SavedMetricMixin,
    digest,
    encoded,
    inventory,
    joined,
    projection_document,
    raw_hash,
    regular,
    strict_json,
)

PROTOCOL_PATH = (
    "reports/recording-collections/2026-11-29-fixed-source-canvas-v3/candidate-protocol.json"
)
PROTOCOL_SHA = "6cf09476f4281c6090c807441361868531e3b8d067e29eda50a4affe5e70f725"
PREFLIGHT_SHA = "310299816e876b667b2e675a41957bc6076545fa9b096e06d623e527fcde85d6"
PUBLIC_COMMIT = "b1a5bbe8ccc504756d7f3ac976460e86b3c0d259"


def screening(metrics, minimum):
    values = {}
    for category in CLASSES:
        for measure in ("precision", "recall"):
            values[f"{category}/{measure}"] = metrics["class_metrics_on_complete_frames"][category][
                "micro"
            ][measure]
    for measure in ("precision", "recall"):
        values[f"complete_pairs/{measure}"] = metrics["pair_metrics_on_complete_frames"][measure]
    checks = {
        key: {
            "value": value,
            "minimum": minimum,
            "passed": type(value) in (int, float) and math.isfinite(value) and value >= minimum,
        }
        for key, value in values.items()
    }
    return {
        "scope": "previously exposed development validation screening only",
        "checks": checks,
        "passed": all(row["passed"] for row in checks.values()),
        "deployment_promoted": False,
        "identity_acceptance_established": False,
        "independent_session_evaluation": False,
    }


def aggregate(metrics):
    classes = {}
    for category in CLASSES:
        counts = {
            key: sum(row["classes"][category][key] for row in metrics) for key in ("tp", "fp", "fn")
        }
        tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
        classes[category] = {
            "micro": {
                **counts,
                "precision": tp / (tp + fp) if tp + fp else None,
                "recall": tp / (tp + fn) if tp + fn else None,
            }
        }
    pairs = {
        key: sum(row["complete_pairs"][key] for row in metrics)
        for key in (
            "complete_reference_frames",
            "partial_reference_frames",
            "reference_pairs",
            "proposed_pairs",
            "correct",
            "incorrect",
        )
    }
    pairs["precision"] = (
        pairs["correct"] / pairs["proposed_pairs"] if pairs["proposed_pairs"] else None
    )
    pairs["recall"] = (
        pairs["correct"] / pairs["reference_pairs"] if pairs["reference_pairs"] else None
    )
    return {
        "reviewed_roi_views": sum(len(row["reviewed_source_sequences"]) for row in metrics),
        "class_metrics_on_complete_frames": classes,
        "pair_metrics_on_complete_frames": pairs,
        "aggregation": (
            "sum TP/FP/FN and pair counts across every registered reference; no new matching"
        ),
        "identity_verified": False,
        "independent_session_evaluation": False,
    }


class Audit(CanvasAuditMixin, SavedMetricMixin):
    def __init__(self, root, run, preflight, notified_summary_sha):
        self.root, self.run, self.preflight_path = root, run, preflight
        self.notified_summary_sha = notified_summary_sha
        self.read_hashes, self.failures = {}, []
        self.checks = 0
        self.initial_inventory = inventory(run)
        self.initial_code_hashes = {
            name: raw_hash(Path(__file__).with_name(name))
            for name in (
                "audit_canvas_candidate_result.py",
                "stored_metric_helpers.py",
                "canvas_input_audit.py",
            )
        }
        self.result = {
            "schema_version": 1,
            "kind": "independent_saved_canvas_candidate_result_audit",
            "created_at_utc": datetime.now(UTC).isoformat(),
            "scope": (
                "original completed RUN: saved predictions, JSON/CSV/PNG identities "
                "and independent arithmetic"
            ),
            "completed_result_notification_received": True,
            "project_modules_imported": False,
            "training_runs_performed_by_audit": 0,
            "model_inference_calls_performed_by_audit": 0,
            "old_experiments_reexecuted": False,
            "original_mp4_redecoded_by_audit": False,
            "checkpoint_or_onnx_loaded_by_audit": False,
            "private_images_or_weights_embedded": False,
            "absolute_paths_embedded": False,
            "deployment_promoted": False,
            "identity_acceptance_established": False,
            "independent_session_evaluation": False,
            "client_task_acceptance_established": False,
        }

    def equal(self, name, actual, expected):
        self.checks += 1
        if encoded(actual) != encoded(expected):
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
        self.read_hashes[path] = value
        return value

    def raw(self, path, limit=64 * 1024 * 1024):
        regular(path)
        if path.stat().st_size > limit:
            raise ValueError("Saved text or PNG exceeds the audit byte limit")
        raw = path.read_bytes()
        value = hashlib.sha256(raw).hexdigest()
        if path in self.read_hashes:
            self.equal("reopened_artifact_stayed_unchanged", value, self.read_hashes[path])
        self.read_hashes[path] = value
        return raw

    def document(self, path):
        return strict_json(self.raw(path))

    def file_map(self, label, mapping, base):
        for relative, expected in mapping.items():
            self.equal(label + "/" + relative, self.sha(joined(base, relative)), expected)

    def provenance(self):
        self.protocol = self.document(self.root / PROTOCOL_PATH)
        protocol = self.protocol
        self.equal("frozen_protocol", self.sha(self.root / PROTOCOL_PATH), PROTOCOL_SHA)
        preflight = self.document(self.preflight_path)
        self.equal("frozen_preflight", self.sha(self.preflight_path), PREFLIGHT_SHA)
        self.summary = self.document(self.run / "summary.json")
        self.start = self.document(self.run / "attempt-start.json")
        self.receipt = self.document(self.run / "training-receipt.json")
        summary, start, receipt = self.summary, self.start, self.receipt
        summary_sha = self.sha(self.run / "summary.json")
        self.equal("completed_notice_summary_hash", summary_sha, self.notified_summary_sha)
        self.equal("completed_summary", summary["status"], "completed")
        self.canvas_provenance(preflight)
        self.equal("result_kind", summary["kind"], "canvas_candidate_result")
        self.equal(
            "registered_run",
            protocol["registered_output"],
            "collection-work/canvas-candidate-v3-run",
        )
        self.equal("single_candidate", protocol["candidate_count"], 1)
        self.equal("no_parameter_search", protocol["parameter_search_planned"], False)
        self.equal(
            "no_post_result_reference_changes",
            protocol["post_result_reference_changes_allowed"],
            False,
        )
        for field in (
            "deployment_promoted",
            "independent_session_evaluation",
            "identity_acceptance_established",
            "full_scene_accuracy_established",
        ):
            self.equal("summary_boundary/" + field, summary[field], False)
        self.equal("no_client_execution", summary["real_client_execution"], "none")
        self.equal("one_real_training_attempt", summary["real_candidate_training_attempts"], 1)
        self.equal("one_export_attempt", summary["export_attempts"], 1)
        self.equal("attempt_started", start["status"], "started")
        self.equal("attempt_before_training", start["real_candidate_training_attempts"], 0)
        self.equal("attempt_before_export", start["export_attempts"], 0)
        self.equal("attempt_no_completed_stages", start["completed_stages"], [])
        for document in (summary, start, receipt):
            self.equal("proof_matches_no_start_preflight", document["proof"], preflight["proof"])
        self.equal("proof_protocol", summary["proof"]["protocol_sha256"], PROTOCOL_SHA)
        self.equal(
            "proof_implementation",
            summary["proof"]["implementation_files_sha256"],
            protocol["implementation_files_sha256"],
        )
        self.equal("proof_references", summary["proof"]["references"], protocol["references"])
        self.equal("proof_legacy", summary["proof"]["legacy"], protocol["legacy"])
        self.equal(
            "proof_versions", summary["proof"]["runtime_versions"], protocol["runtime_versions"]
        )
        for field, expected in (
            ("collection_manifest_sha256", protocol["collection"]["manifest_sha256"]),
            ("assignment_sha256", protocol["collection"]["assignment_sha256"]),
            (
                "canonical_input_manifest_sha256",
                protocol["collection"]["canonical_input_manifest_sha256"],
            ),
            ("bindings_sha256", protocol["bindings_sha256"]),
        ):
            self.equal("proof_binding/" + field, summary["proof"][field], expected)
        self.file_map("frozen_implementation", protocol["implementation_files_sha256"], self.root)
        entries = [
            *protocol["review_files"],
            protocol["architecture_audit"],
            protocol["architecture_script"],
            protocol["training"]["config"],
        ]
        for reference in protocol["references"]:
            entries.extend((reference["annotations"], reference["source_manifest"]))
        entries.extend(
            protocol["legacy"][key]
            for key in ("source_manifest", "candidate_labels", "actor_labels", "actor_selection")
        )
        for entry in entries:
            self.equal(
                "frozen_repo_evidence/" + entry["path"],
                self.sha(joined(self.root, entry["path"])),
                entry["sha256"],
            )
        self.equal(
            "summary_inventory",
            set(self.initial_inventory),
            set(summary["files_sha256"]) | {"summary.json"},
        )
        self.require(
            "no_failure_receipt",
            not any(
                path.endswith(("attempt-failure.json", "training-failure.json"))
                for path in self.initial_inventory
            ),
        )
        self.file_map("all_summary_artifacts", summary["files_sha256"], self.run)
        self.file_map("all_pre_evaluation_artifacts", receipt["files_sha256"], self.run)
        self.equal("receipt_one_training_attempt", receipt["real_candidate_training_attempts"], 1)
        self.equal("receipt_no_quality_claim", receipt["quality_acceptance_claimed"], False)
        self.equal("start_time_preserved", start["started_at"], summary["started_at"])
        self.require(
            "frozen_before_attempt_completed",
            datetime.fromisoformat(protocol["frozen_before_real_training_utc"])
            <= datetime.fromisoformat(start["started_at"])
            <= datetime.fromisoformat(summary["completed_at"]),
        )
        self.expected_stages = [
            name
            for ref in protocol["references"]
            for name in (ref["reference_id"] + "/track", ref["reference_id"] + "/benchmark")
        ] + ["legacy/track", "legacy/candidates", "legacy/actor"]
        self.equal(
            "completed_stage_order",
            summary["completed_stages"],
            ["prepare", "training", "export", *self.expected_stages],
        )
        self.result["provenance"] = {
            "protocol_sha256": PROTOCOL_SHA,
            "summary_sha256": summary_sha,
            "training_receipt_sha256": self.sha(self.run / "training-receipt.json"),
            "attempt_start_sha256": self.sha(self.run / "attempt-start.json"),
            "preflight_sha256": PREFLIGHT_SHA,
            "public_protocol_commit": PUBLIC_COMMIT,
            "implementation_files_verified": len(protocol["implementation_files_sha256"]),
            "started_at": summary["started_at"],
            "completed_at": summary["completed_at"],
            "real_candidate_training_attempts": summary["real_candidate_training_attempts"],
            "export_attempts": summary["export_attempts"],
            "summary_bound_file_count": len(summary["files_sha256"]),
        }

    def training_extras(self):
        training = self.training
        self.equal(
            "training_learning_rate",
            training["settings"]["learning_rate"],
            self.protocol["training"]["lr0"],
        )
        self.equal(
            "checkpoint_selection_policy",
            training["settings"]["checkpoint_selection"],
            self.protocol["training"]["checkpoint"],
        )
        for actual in (
            self.summary["native_validation_metrics"],
            self.receipt["native_validation_metrics"],
        ):
            self.equal(
                "native_best_metrics_consistent", actual, training["metrics_validation_split"]
            )
        self.equal(
            "native_not_project_screen",
            self.summary["native_validation_is_project_screening"],
            False,
        )
        rows = [
            {key.strip(): value.strip() for key, value in row.items()}
            for row in csv.DictReader(
                io.StringIO(self.raw(self.run / "training/run/results.csv").decode())
            )
        ]
        ranges = {}
        for column in rows[0]:
            if column.startswith("metrics/"):
                values = [float(row[column]) for row in rows]
                self.require(
                    "native_csv_finite/" + column, all(math.isfinite(value) for value in values)
                )
                best = max(values)
                ranges[column] = {
                    "minimum": min(values),
                    "maximum": best,
                    "epochs_at_column_maximum": [
                        int(float(row["epoch"]))
                        for row, value in zip(rows, values, strict=True)
                        if value == best
                    ],
                }
        self.result["native_checkpoint_selection"] = {
            "policy": training["settings"]["checkpoint_selection"],
            "best_checkpoint_export_byte_binding_verified": True,
            "recorded_epoch_fields": {
                key: training[key]
                for key in ("best_epoch", "selected_epoch", "checkpoint_epoch")
                if key in training
            },
            "exact_selected_epoch_inferred_without_receipt": False,
            "checkpoint_loaded": False,
            "csv_native_metric_ranges": ranges,
            "native_final_best_validation_metrics": training["metrics_validation_split"],
            "native_metrics_are_fixed_project_threshold_metrics": False,
        }
        self.result["training"]["native_csv_elapsed_time_last_seconds"] = (
            float(rows[-1]["time"]) if "time" in rows[-1] else None
        )

    def sources_and_tracks(self):
        self.manifests, self.tracks, self.track_reports = {}, {}, {}
        self.expected_selected = {
            row["reference_id"]: row["selected_sequences"] for row in self.protocol["references"]
        }
        windows = [
            (row["reference_id"], row, row["reference_id"]) for row in self.protocol["references"]
        ]
        windows.append(("legacy", self.protocol["legacy"], "legacy-85"))
        for rid, reference, directory in windows:
            source_dir = self.run / "recordings" / directory
            source = self.document(source_dir / "manifest.json")
            self.manifests[rid] = source
            self.equal(
                rid + "/frozen_source_manifest",
                self.sha(source_dir / "manifest.json"),
                reference["source_manifest"]["sha256"],
            )
            count, start = reference["frame_count"], source["source_start_frame"]
            self.equal(rid + "/source_count", source["frame_count"], count)
            self.equal(rid + "/source_video", source["source_sha256"], reference["source_sha256"])
            self.equal(
                rid + "/local_sequence",
                [frame["sequence"] for frame in source["frames"]],
                list(range(count)),
            )
            for frame in source["frames"]:
                path = joined(source_dir, frame["file"])
                self.equal(rid + "/source_png", self.sha(path), frame["sha256"])
                with Image.open(io.BytesIO(self.raw(path))) as image:
                    rgb = image.convert("RGB")
                    self.equal(
                        rid + "/decoded_source_dimensions",
                        list(rgb.size),
                        [frame["width"], frame["height"]],
                    )
                    self.equal(
                        rid + "/decoded_source_rgb",
                        hashlib.sha256(rgb.tobytes()).hexdigest(),
                        frame["rgb_sha256"],
                    )
            replay = self.run / "evaluation" / directory / "tracking"
            report = self.document(replay / "report.json")
            rows = [strict_json(line) for line in self.raw(replay / "tracks.jsonl").splitlines()]
            self.tracks[rid], self.track_reports[rid] = rows, report
            self.equal(rid + "/tracks_count", len(rows), count)
            self.equal(rid + "/report_count", report["frames_processed"], count)
            self.equal(
                rid + "/tracks_hash", report["tracks_sha256"], self.sha(replay / "tracks.jsonl")
            )
            self.equal(
                rid + "/preview_hash", report["preview_sha256"], self.sha(replay / "preview.gif")
            )
            self.equal(
                rid + "/source_identity", report["source"]["manifest_sha256"], digest(source)
            )
            self.equal(rid + "/read_only", report["mode"], "read_only")
            self.equal(rid + "/no_execution", report["action_execution"], "none")
            self.equal(rid + "/detector_only", report["perception_mode"], "detector_only")
            metadata = report["detector_metadata"]
            self.equal(rid + "/model_binding", metadata["model_sha256"], self.model_hash)
            self.equal(rid + "/region", metadata["region_identity"]["region"], reference["region"])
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
                self.equal(rid + "/region_source/" + key, bound_source[key], source[key])
            self.equal(
                rid + "/region_source_manifest", bound_source["manifest_sha256"], digest(source)
            )
            model = metadata["region_identity"]["model"]
            self.equal(rid + "/model_manifest", model["manifest"], self.model_manifest)
            self.canvas_detector_identity(rid, metadata["region_identity"], reference)
            self.equal(
                rid + "/confidence",
                model["confidence_threshold"],
                self.protocol["inference"]["confidence"],
            )
            self.equal(
                rid + "/nms", model["nms_iou_threshold"], self.protocol["inference"]["nms_iou"]
            )
            identity = {
                "recording_manifest": source,
                "state_config": report["state_config"],
                "detector_metadata": metadata,
                "retain_detection_hypotheses": True,
            }
            if rid == "legacy":
                selection = self.document(
                    joined(self.root, self.protocol["legacy"]["actor_selection"]["path"])
                )
                self.equal(
                    "legacy_selection_spec",
                    report["actor_selection_analysis"]["specification"],
                    selection,
                )
                identity["actor_selection"] = {
                    "algorithm_version": report["actor_selection_analysis"]["algorithm_version"],
                    "specification": selection,
                    "retain_multiple_player_hypotheses": True,
                }
            self.equal(rid + "/window_id", report["tracking_window_id"], digest(identity))
            detections = Counter()
            for index, (frame, row) in enumerate(zip(source["frames"], rows, strict=True)):
                for key, expected in {
                    "sequence": index,
                    "source_sequence": start + index,
                    "source_start_frame": start,
                    "frame_sha256": frame["sha256"],
                    "frame_rgb_sha256": frame["rgb_sha256"],
                    "timestamp_ms": frame["timestamp_ms"],
                    "pts": frame.get("pts"),
                    "tracking_window_id": report["tracking_window_id"],
                    "source_sha256": source["source_sha256"],
                    "session_id": source["session_id"],
                    "video_clock": source.get("video_clock"),
                }.items():
                    self.equal(rid + f"/frame/{index}/" + key, row[key], expected)
                observation = row["belief"]["observation"]
                self.equal(rid + "/observation_sequence", observation["sequence"], start + index)
                self.equal(
                    rid + "/observation_source",
                    observation["source_id"],
                    "recording-window:" + report["tracking_window_id"],
                )
                if frame.get("pts") is not None:
                    clock = source["video_clock"]
                    self.equal(
                        rid + "/absolute_pts_time",
                        row["source_timestamp_ms"],
                        round(
                            Fraction(frame["pts"] * clock["numerator"] * 1000, clock["denominator"])
                        ),
                    )
                for detection in observation["detections"]:
                    self.require(rid + "/detection_class", detection["class_id"] in CLASSES)
                    self.require(
                        rid + "/detection_confidence",
                        type(detection["confidence"]) in (int, float)
                        and math.isfinite(detection["confidence"])
                        and 0 <= detection["confidence"] <= 1,
                    )
                    self.require(
                        rid + "/detection_box",
                        len(detection["bbox"]) == 4
                        and all(
                            type(value) in (int, float) and math.isfinite(value)
                            for value in detection["bbox"]
                        ),
                    )
                    detections[detection["class_id"]] += 1
            self.equal(
                rid + "/detection_class_totals",
                report["detections_by_class"],
                dict(sorted(detections.items())),
            )
            self.equal(
                rid + "/frames_with_detections",
                report["frames_with_detections"],
                sum(bool(row["belief"]["observation"]["detections"]) for row in rows),
            )
        stages, total = {}, 0
        self.equal(
            "all_37_stage_keys", set(self.summary["detector_calls"]), set(self.expected_stages)
        )
        for name in self.expected_stages:
            rid = name.split("/")[0]
            source, rows = self.manifests[rid], self.tracks[rid]
            stage = self.summary["detector_calls"][name]
            count = self.protocol["evaluation"]["stage_detect_calls"][name]
            for key, expected in {
                "expected_calls": count,
                "started_calls": count,
                "completed_calls": count,
                "failed_calls": 0,
                "rejected_before_call": 0,
                "complete": True,
                "global_model_forward_counter": False,
                "source_sha256": source["source_sha256"],
                "session_id": source["session_id"],
            }.items():
                self.equal(name + "/" + key, stage[key], expected)
            expected_frames = [
                {
                    "source_sequence": row["source_sequence"],
                    "frame_rgb_sha256": row["frame_rgb_sha256"],
                    "detections": len(row["belief"]["observation"]["detections"]),
                }
                for row in rows
            ]
            self.equal(
                name + "/full_sequence_rgb_detection_counts", stage["frames"], expected_frames
            )
            total += stage["completed_calls"]
            stages[name] = {
                "completed_calls": count,
                "source_start": expected_frames[0]["source_sequence"],
                "source_end": expected_frames[-1]["source_sequence"],
                "sequence_rgb_counts_bound_to_saved_tracks": True,
            }
        self.equal("stage_count", len(stages), 37)
        self.equal(
            "895_completed_detect_calls", total, self.protocol["evaluation"]["total_detect_calls"]
        )
        self.equal(
            "summary_detect_count", self.summary["post_export_real_frame_detect_calls"], total
        )
        self.result["post_export_detection_calls"] = {
            "stage_count": len(stages),
            "total": total,
            "stages": stages,
            "global_native_forward_counter": False,
            "measurement": (
                "saved completed RecordingCanvasDetector.detect receipts, independently checked "
                "against saved frame identities and detections"
            ),
        }

    def scoring(self):
        protocol = self.protocol
        data = self.document(self.run / "training/input_snapshot/manifest.json")
        original_refs = {row["reference_id"]: row for row in data["references"]}
        metrics, by_split, reference_checks = {}, {"train": [], "val": []}, {}
        for reference in protocol["references"]:
            rid, split = reference["reference_id"], reference["split"]
            original = self.document(joined(self.root, reference["annotations"]["path"]))
            source = self.manifests[rid]
            selected = [sample for sample in data["samples"] if sample["reference_id"] == rid]
            expected_projection, expected_labels = projection_document(
                data,
                protocol["collection"]["assignment_sha256"],
                protocol["collection"]["manifest_sha256"],
                original_refs[rid],
                original,
                source,
                selected,
            )
            projection_dir = self.run / "projections" / rid
            projection = self.document(projection_dir / "projection.json")
            labels = self.document(projection_dir / "projected-annotations.json")
            self.equal(
                rid + "/projection_independently_reconstructed", projection, expected_projection
            )
            self.equal(
                rid + "/projected_annotations_independently_reconstructed", labels, expected_labels
            )
            self.equal(
                rid + "/registered_projection_hash",
                self.sha(projection_dir / "projection.json"),
                reference["projection_sha256"],
            )
            self.equal(
                rid + "/projected_labels_hash",
                self.sha(projection_dir / "projected-annotations.json"),
                projection["projected_annotations_sha256"],
            )
            path = self.run / "evaluation" / rid / "benchmark.json"
            report = self.document(path)
            receipt = dict(projection)
            receipt["validated"] = True
            receipt["manifest_sha256"] = self.sha(projection_dir / "projection.json")
            self.equal(rid + "/report_projection", report["reference_projection"], receipt)
            for key, expected in {
                "labels_sha256": projection["projected_annotations_sha256"],
                "original_annotations_sha256": reference["annotations"]["sha256"],
                "projected_annotations_sha256": projection["projected_annotations_sha256"],
                "collection_manifest_sha256": protocol["collection"]["manifest_sha256"],
                "assignment_sha256": protocol["collection"]["assignment_sha256"],
                "source_sha256": source["source_sha256"],
                "session_id": source["session_id"],
                "independent_session_evaluation": False,
            }.items():
                self.equal(rid + "/benchmark_binding/" + key, report[key], expected)
            value = self.benchmark(rid, labels, report, len(reference["selected_sequences"]))
            metrics[rid] = value
            by_split[split].append(value)
            published = self.summary["references"][rid]
            self.equal(
                rid + "/summary_report_path",
                published["report"],
                f"evaluation/{rid}/benchmark.json",
            )
            self.equal(rid + "/summary_report_hash", published["report_sha256"], self.sha(path))
            self.equal(rid + "/summary_split", published["split"], split)
            per_ref = screening(aggregate([value]), protocol["evaluation"]["screening_minimum"])
            self.equal(rid + "/individual_saved_six_checks", published["screening"], per_ref)
            four = {
                key: per_ref["checks"][key]
                for key in protocol["evaluation"]["per_reference_required_metrics"]
            }
            reference_checks[rid] = {
                "split": split,
                "required_for_overall_gate": split == "val",
                "checks": four,
                "four_detection_checks_passed": all(row["passed"] for row in four.values()),
                "complete_pair_checks": {
                    key: per_ref["checks"][key]
                    for key in ("complete_pairs/precision", "complete_pairs/recall")
                },
                "partial_pair_nulls_are_not_individual_detection_failures": True,
            }
        self.equal("all_17_benchmarks", set(metrics), set(self.summary["references"]))
        aggregated = {split: aggregate(values) for split, values in by_split.items()}
        self.equal(
            "train_aggregate_independent", self.summary["train_diagnostic"], aggregated["train"]
        )
        self.equal(
            "validation_aggregate_independent",
            self.summary["development_validation"],
            aggregated["val"],
        )
        for split, expected in (
            ("train", {"player": 21, "actor_caption": 21}),
            ("val", {"player": 20, "actor_caption": 22}),
        ):
            for category, count in expected.items():
                actual = sum(row["classes"][category]["ground_truth"] for row in by_split[split])
                self.equal(split + "/full_class_denominator/" + category, actual, count)
        overall = screening(aggregated["val"], protocol["evaluation"]["screening_minimum"])
        overall["each_validation_reference_detection_checks_passed"] = all(
            row["four_detection_checks_passed"]
            for row in reference_checks.values()
            if row["split"] == "val"
        )
        overall["pair_reference_coverage"] = {
            key: aggregated["val"]["pair_metrics_on_complete_frames"][key]
            for key in ("complete_reference_frames", "partial_reference_frames", "reference_pairs")
        }
        overall["pair_screening_scope"] = "complete_association_frames_only"
        overall["unknown_pairings_counted_as_success"] = False
        overall["passed"] = (
            overall["passed"] and overall["each_validation_reference_detection_checks_passed"]
        )
        self.equal(
            "all_six_and_per_reference_four_gate", self.summary["development_screening"], overall
        )
        self.equal(
            "complete_pair_denominator",
            overall["pair_reference_coverage"],
            {"complete_reference_frames": 7, "partial_reference_frames": 3, "reference_pairs": 10},
        )
        legacy_labels = self.document(
            joined(self.root, protocol["legacy"]["candidate_labels"]["path"])
        )
        legacy_report = self.document(self.run / "evaluation/legacy-85/candidates.json")
        legacy_sequences = [
            frame["source_sequence"]
            for frame in legacy_labels["frames"]
            if frame["split"] == "evaluation"
        ]
        self.expected_selected["legacy"] = legacy_sequences
        legacy_value = self.benchmark("legacy", legacy_labels, legacy_report, len(legacy_sequences))
        self.equal(
            "legacy_candidate_report_embedded_unchanged",
            self.summary["legacy_partial_candidates"],
            legacy_report,
        )
        self.result["independently_recomputed_metrics"] = {
            "references": metrics,
            "aggregated_train_diagnostic": aggregated["train"],
            "aggregated_development_validation": aggregated["val"],
            "legacy_partial_candidates": legacy_value,
        }
        self.result["development_screening"] = {
            "aggregate_six_checks": overall["checks"],
            "per_reference_four_detection_checks": reference_checks,
            "required_validation_reference_count": sum(
                row["split"] == "val" for row in reference_checks.values()
            ),
            "pair_reference_coverage": overall["pair_reference_coverage"],
            "pair_screening_scope": overall["pair_screening_scope"],
            "each_validation_reference_detection_checks_passed": overall[
                "each_validation_reference_detection_checks_passed"
            ],
            "passed": overall["passed"],
            "unknown_pairings_counted_as_success": False,
            "scope": (
                "previously exposed development validation; "
                "no product release or identity acceptance"
            ),
        }

    def finish(self):
        self.equal("run_inventory_unchanged", inventory(self.run), self.initial_inventory)
        for path, expected in list(self.read_hashes.items()):
            self.equal("final_saved_input_hash", raw_hash(path), expected)
        protocol_sha = raw_hash(self.root / PROTOCOL_PATH)
        summary_sha = raw_hash(self.run / "summary.json")
        self.equal(
            "final_protocol_binding", protocol_sha, self.result["provenance"]["protocol_sha256"]
        )
        self.equal(
            "final_summary_binding", summary_sha, self.result["provenance"]["summary_sha256"]
        )
        self.equal("final_inventory_after_hash_checks", inventory(self.run), self.initial_inventory)
        code_hashes = {
            name: raw_hash(Path(__file__).with_name(name)) for name in self.initial_code_hashes
        }
        self.equal("audit_source_unchanged_during_execution", code_hashes, self.initial_code_hashes)
        self.result["provenance"]["protocol_sha256"] = protocol_sha
        self.result["provenance"]["summary_sha256"] = summary_sha
        self.result["run_files_sha256"] = {
            name: self.read_hashes[self.run / name] for name in self.initial_inventory
        }
        self.result["run_files_sha256_digest"] = digest(self.result["run_files_sha256"])
        self.result["run_inventory_file_count"] = len(self.initial_inventory)
        self.result["run_inventory_sha256"] = digest(self.initial_inventory)
        self.result["all_read_files_rehashed_at_end"] = len(self.read_hashes)
        self.result["checks_performed"] = self.checks
        self.result["failures"] = self.failures
        self.result["audit_passed"] = not self.failures
        self.result["audit_code_sha256"] = code_hashes
        self.result["limitations"] = [
            (
                "This audit independently rematches saved detections and recomputes geometric "
                "pair counts; it does not rerun a detector, tracker or project scoring entry point."
            ),
            (
                "Native optimizer and input-stage counts are checked against preserved event "
                "receipts and CSV, not re-observed live by this audit."
            ),
            (
                "Model and best/last checkpoint bytes are hashed only. No weights are loaded and "
                "no undocumented checkpoint epoch is inferred."
            ),
            (
                "AP and native validation quality are preserved separately; this audit "
                "independently recomputes the registered fixed-threshold TP/FP/FN, complete-pair "
                "precision/recall and gates."
            ),
            (
                "The unchanged legacy references describe provisional visible extents. "
                "Full-window 60 visible frames and post-anchor 48 visible frames are different "
                "denominators; 25 uncertain frames remain excluded from target recall."
            ),
            (
                "Both original videos were previously exposed. A passing development screen "
                "cannot establish independent-session, full-scene, identity, action-effect or "
                "live-client acceptance."
            ),
        ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", "--root", dest="root", required=True, type=Path)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--preflight", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--notified-summary-sha256", required=True)
    parser.add_argument("--completed-result-notification-received", action="store_true")
    args = parser.parse_args()
    if not args.completed_result_notification_received:
        parser.error("Wait for root's explicit unique-run completion notice; RUN was not inspected")
    root, run, output = args.root.resolve(), args.run.resolve(), args.output.resolve()
    if output.exists() or output.is_relative_to(root) or output.is_relative_to(run):
        parser.error("Audit output must be a new file outside the repository and original RUN")
    if not (run / "summary.json").is_file():
        parser.error("Completed summary is absent; no audit performed")
    summary = strict_json((run / "summary.json").read_bytes())
    if summary.get("status") != "completed":
        parser.error("Only a completed unique run may be audited")
    auditor = Audit(root, run, args.preflight.resolve(), args.notified_summary_sha256)
    auditor.provenance()
    auditor.inputs_and_training()
    auditor.canvas_inputs_and_pipeline()
    auditor.model()
    auditor.training_extras()
    auditor.sources_and_tracks()
    auditor.scoring()
    auditor.actor()
    auditor.finish()
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as stream:
        stream.write(encoded(auditor.result) + b"\n")
    print(
        encoded(
            {
                "audit_passed": auditor.result["audit_passed"],
                "checks_performed": auditor.checks,
                "failure_count": len(auditor.failures),
                "audit_sha256": raw_hash(output),
                "protocol_sha256": auditor.result["provenance"]["protocol_sha256"],
                "summary_sha256": auditor.result["provenance"]["summary_sha256"],
                "development_screen_passed": auditor.result["development_screening"]["passed"],
            }
        ).decode()
    )
    if auditor.failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
