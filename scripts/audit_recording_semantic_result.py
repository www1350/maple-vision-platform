"""Independently audit one completed semantic-candidate run from saved bytes.

Only stdlib, NumPy, Pillow and frozen pure audit arithmetic are imported. No
project model module, checkpoint loader, inference or training runs here. The
v5 benchmark/actor rematching routines are reused unchanged; their historical
actor-summary decoration is explicitly adapted to the v6 summary schema.
This evaluation-only implementation was written after the training-code freeze.
"""

from __future__ import annotations

import argparse
import hashlib
import io
from collections import Counter
from datetime import datetime
from pathlib import Path

import audit_recording_position_result as pure
import numpy as np
from PIL import Image

CONTRACT = "project_canvas320_position_v1"
BASELINE_PROTOCOL = {
    "path": "reports/recording-collections/2026-11-29-position-canvas-v5/candidate-protocol.json",
    "sha256": "f427f1c7f982e7200e582f07d055c9b8a9bbcee874522b1fe97d1d5b08f26dc5",
}
ACTOR_SUMMARY_FIELDS = (
    "visible_reference_frames",
    "correct_reference_matches",
    "uncertain_reference_frames",
    "initialization",
    "full_window",
    "report",
)


def verify_training_numbers(training, protocol, reviews):
    """Pure reconciliation of all updates, exposures and original-target schedules."""

    def same(actual, expected, label):
        if pure.encoded(actual) != pure.encoded(expected):
            raise ValueError("semantic training audit differs: " + label)

    derived, pipeline, progress = (
        training[k] for k in ("derived_inputs", "input_pipeline", "training_progress")
    )
    settings = {
        key: protocol["training"][key]
        for key in (
            "epochs",
            "image_size",
            "batch",
            "nominal_batch_size",
            "seed",
            "input_contract",
            "pretrained",
            "optimizer",
            "geometric_augmentation",
            "color_augmentation",
        )
    }
    settings.update(
        cpu_threads=protocol["training"]["threads"],
        device="cpu",
        learning_rate=protocol["training"]["lr0"],
        checkpoint_selection=protocol["training"]["checkpoint"],
    )
    same(training["settings"], settings, "actual training settings")
    same(derived["split_frames"], {"train": 32, "val": 10}, "32/10 bases")
    same(derived["frames"], 42, "42 bases")
    same(derived["contract"], CONTRACT, "position input")
    same(derived["input_spec"], pure.INPUT_SPEC, "fixed input specification")
    order = derived["base_loader_order"]
    same({k: len(v) for k, v in order.items()}, {"train": 32, "val": 10}, "loader counts")
    if len(set(order["train"] + order["val"])) != 42:
        raise ValueError("semantic training base IDs repeat")
    same(pipeline["base_loader_order"], order, "actual loader order")
    same(pipeline["base_loader_order_sha256"], pure.digest(order), "actual order digest")
    for key, value in {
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
    }.items():
        same(progress[key], value, key)
    same(
        progress["epochs"],
        [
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
        "all 200 epoch update events",
    )
    same(pipeline["model_entry_stages"], pipeline["stages"], "actual forward stage coverage")
    same(
        pipeline["validation_target_stages"],
        {k: pipeline["stages"][k] for k in ("epoch_validation", "final_validation")},
        "actual metric-target coverage",
    )
    for key, value in {
        "complete": True,
        "model_entry_pending": False,
        "model_entry_error": None,
        "epoch_validations": 200,
        "final_validations": 1,
        "contract": CONTRACT,
        "input_spec": pure.INPUT_SPEC,
        "training_epoch_images": {str(e): 32 for e in range(1, 201)},
        "train_target_measurement": "native_forward_batch_dictionary",
        "validation_target_measurement": "native_metric_batch",
        "target_array_encoding": "little_endian_float32_c_order",
    }.items():
        same(pipeline[key], value, key)
    bases = {s["sample_id"]: s for s in derived["samples"]}
    variants = derived["variants"]
    if len(variants) != 170 or len({v["variant_id"] for v in variants}) != 170:
        raise ValueError("semantic variant inventory must contain 170 distinct identities")
    expected_slots = {
        (sid, slot)
        for split, ids in order.items()
        for sid in ids
        for slot in (pure.SLOTS if split == "train" else ("center",))
    }
    same(
        {(v["base_sample_id"], v["slot_id"]) for v in variants}, expected_slots, "all variant slots"
    )
    targets, witnesses = {}, {}
    for variant in variants:
        base = bases[variant["base_sample_id"]]
        review = reviews[base["reference_id"]][base["source_sequence"]]
        same(set(review["complete_classes"]), set(pure.CLASSES), "complete source classes")
        expected = pure.fraction_targets(review["objects"], base["region"], variant["slot_id"])
        same(len(variant["targets"]), len(expected), "complete loss target count")
        for observed, target in zip(variant["targets"], expected, strict=True):
            for key in ("object_id", "class_id", "class_index", "source_bbox"):
                same(observed[key], target[key], "original loss target " + key)
        same(
            pure.loss_target_hashes([variant["targets"]]),
            pure.loss_target_hashes([expected]),
            "actual float32 targets from original integer boxes",
        )
        targets[variant["variant_id"]] = expected
        witnesses[variant["image"]] = {
            **{key: variant[key] for key in pure.IDENTITY_FIELDS},
            "base_sample_id": base["sample_id"],
            "variant_id": variant["variant_id"],
            "slot_id": variant["slot_id"],
            "image_sha256": variant["image_sha256"],
            "rgb_sha256": variant["image_rgb_sha256"],
            "float32_chw_sha256": variant["float32_tensor_sha256"],
        }
    for name, split, count, batches, images in (
        ("train", "train", 40, 1600, 6400),
        ("epoch_validation", "val", 200, 400, 2000),
        ("final_validation", "val", 1, 2, 10),
    ):
        samples = {
            path: {**row, "observations": count}
            for path, row in witnesses.items()
            if row["split"] == split
        }
        same(
            pipeline["stages"][name],
            {"images": images, "batches": batches, "samples": samples},
            name,
        )
    schedule = pure.verify_position_schedule(pipeline, variants, targets, epochs=200, batch=4)
    same(schedule["slot_observations"], [40] * 160, "160 train variants each observed 40 times")
    same(
        protocol["derived_contract"],
        {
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
            "epoch_slot_schedule_sha256": schedule["epoch_slot_schedule_sha256"],
            "baseline_optimizer_steps": 1200,
            "matched_compute": False,
            "single_factor_effect_identified": False,
        },
        "complete registered budget and schedule",
    )
    return {
        "epochs": 200,
        "optimizer_steps": 1600,
        "train_exposures": 6400,
        "epoch_validation_images": 2000,
        "final_validation_images": 10,
        "schedule": schedule,
        "native_events_are_saved_observations": True,
        "matched_compute": False,
    }


class SemanticAudit(pure.Audit):
    """Reuse saved geometry rematching, never the production score implementation."""

    def __init__(self, root, run, protocol_path, protocol_sha, summary_sha):
        super().__init__(root, run, protocol_path, protocol_sha, summary_sha)
        self.semantic_code_sha = pure.raw_hash(Path(__file__))
        self.helper_code_sha = pure.raw_hash(Path(pure.__file__))
        self.result.update(
            kind="independent_saved_semantic_candidate_result_audit",
            arithmetic_helper_sha256=self.helper_code_sha,
            semantic_audit_code_sha256=self.semantic_code_sha,
            audit_implementation_phase="post_training_freeze_saved_result_only",
            audit_participated_in_training=False,
        )

    def equal(self, name, actual, expected):
        if name == "legacy_actor_summary":
            # The reused v5 method decorates its result with the older v4 saved
            # comparison. v6 keeps that comparison separately in the protocol.
            # Retain every recomputed metric and initialization field unchanged.
            expected = {key: expected[key] for key in ACTOR_SUMMARY_FIELDS}
        super().equal(name, actual, expected)

    def provenance(self):
        self.protocol = p = self.document(self.protocol_path)
        self.summary = summary = self.document(self.run / "summary.json")
        start = self.document(self.run / "attempt-start.json")
        self.equal("protocol_sha", self.sha(self.protocol_path), self.protocol_sha)
        self.equal(
            "completed_summary_sha", self.sha(self.run / "summary.json"), self.notified_summary_sha
        )
        self.result["provenance"] = {
            "protocol_sha256": self.protocol_sha,
            "summary_sha256": self.notified_summary_sha,
            "training_implementation": p["implementation"],
        }
        self.equal(
            "frozen_arithmetic_helper",
            self.helper_code_sha,
            p["implementation"]["files_sha256"]["scripts/audit_recording_position_result.py"],
        )
        self.equal("protocol_kind", p["kind"], "recording_semantic_candidate_protocol")
        self.equal("summary_kind", summary["kind"], "semantic_candidate_result")
        self.equal("completed", summary["status"], "completed")
        self.equal("one_candidate", p["candidate_count"], 1)
        self.equal("exact_output", self.run.resolve(), Path(p["registered_output_absolute"]))
        self.equal(
            "relative_output", p["registered_output"], "collection-work/semantic-candidate-v6-run"
        )
        for key in (
            "parameter_search_planned",
            "post_result_reference_changes_allowed",
            "automatic_retry_permitted",
            "test_set_scoring_planned",
            "model_promotion_planned",
            "independent_session_evaluation",
        ):
            self.equal("protocol_boundary/" + key, p[key], False)
        for key in (
            "deployment_promoted",
            "identity_acceptance_established",
            "full_scene_accuracy_established",
            "independent_session_evaluation",
            "added_training_views_scored",
        ):
            self.equal("result_boundary/" + key, summary[key], False)
        self.equal(
            "original_train_diagnostic", summary["train_diagnostic_scope"], "original_22_views_only"
        )
        self.equal("no_client_execution", summary["real_client_execution"], "none")
        for key in ("real_candidate_training_attempts", "export_attempts"):
            self.equal("single_" + key, summary[key], 1)
            self.equal("start_" + key, start[key], 0)
        proof = {
            "protocol_sha256": self.protocol_sha,
            "implementation": p["implementation"],
            "collection": p["collection"],
            "input_audit": p["input_audit"],
            "semantic_review": p["semantic_review"],
        }
        self.equal("start_proof", start["proof"], proof)
        self.equal("completed_proof", summary["proof"], proof)
        times = [
            datetime.fromisoformat(t)
            for t in (
                p["frozen_before_real_training_utc"],
                start["started_at"],
                summary["completed_at"],
            )
        ]
        self.require("chronological", times[0] <= times[1] <= times[2])
        self.equal(
            "baseline_protocol_constant", p["comparison_baseline"]["protocol"], BASELINE_PROTOCOL
        )
        prior = self.document(self.bound_file(BASELINE_PROTOCOL))
        for key in ("inference", "evaluation", "legacy"):
            self.equal("unchanged_primary_" + key, p[key], prior[key])

        def strip(rows):
            return [{k: v for k, v in row.items() if k != "projection_sha256"} for row in rows]

        self.equal(
            "unchanged_all_25_references", strip(p["references"]), strip(prior["references"])
        )
        self.equal(
            "exact_training_settings",
            p["training"],
            {**prior["training"], "expected_optimizer_steps": 1600},
        )
        self.equal(
            "fixed_inference",
            p["inference"],
            {
                "confidence": 0.25,
                "match_iou": 0.5,
                "nms_iou": 0.45,
                "pairing_config": pure.PAIR_CONFIG,
            },
        )
        self.equal(
            "v5_comparison_14_of_48",
            p["comparison_baseline"]["strictly_after_anchor"],
            {"visible": 48, "correct_target_frames": 14, "uncertain": 25},
        )
        self.equal("unmatched_compute", p["derived_contract"]["matched_compute"], False)
        self.equal(
            "no_causal_claim", p["derived_contract"]["single_factor_effect_identified"], False
        )
        self.equal("summary_budget", summary["derived_contract"], p["derived_contract"])
        self.equal("summary_comparison", summary["comparison_baseline"], p["comparison_baseline"])
        self.equal("summary_input_contract", summary["input_contract"], CONTRACT)
        self.equal("registered_input_spec", p["input_spec"], pure.INPUT_SPEC)
        for name in ("semantic_review", "input_audit", "bindings"):
            self.bound_file(p[name], local=True)
        audit = self.document(Path(p["input_audit"]["path"]))
        for key, value in {
            "passed": True,
            "collection_manifest_sha256": p["collection"]["manifest_sha256"],
            "canonical_manifest_sha256": p["collection"]["canonical_input_manifest_sha256"],
            "semantic_review_sha256": p["semantic_review"]["sha256"],
            "baseline_collection_manifest_sha256": prior["collection"]["manifest_sha256"],
            "kind": "recording_semantic_input_audit",
            "failures": [],
        }.items():
            self.equal("registered_input_audit/" + key, audit[key], value)
        self.file_map("input_audit_sources", audit["source_sha256"], self.root)
        self.expected_stages = [
            r["reference_id"] + "/" + stage
            for r in p["references"]
            for stage in ("track", "benchmark")
        ] + ["legacy/" + stage for stage in ("track", "candidates", "actor")]
        self.equal(
            "completed_stage_order",
            summary["completed_stages"],
            ["prepare", "training", "export", *self.expected_stages],
        )
        self.equal(
            "entire_run_inventory",
            self.initial_inventory,
            sorted([*summary["files_sha256"], "summary.json"]),
        )
        self.file_map("completed_file_map", summary["files_sha256"], self.run)
        self.frozen_checkout()

    def fresh_anchor(self):
        super().fresh_anchor()
        # The pure v5 helper labels its older v4 comparison. Keep all fresh-epoch
        # checks, and identify the v6 comparison separately instead of retaining it.
        self.result["fresh_anchor"].pop("saved_baseline_matches")
        self.result["fresh_anchor"].pop("saved_baseline_visible")
        self.result["fresh_anchor"]["comparison_baseline"] = self.protocol["comparison_baseline"][
            "strictly_after_anchor"
        ]

    def inputs_and_training(self):
        p = self.protocol
        snapshot, canvas = (
            self.run / "training/input_snapshot",
            self.run / "training/project_inputs",
        )
        source, derived = (
            self.document(snapshot / "manifest.json"),
            self.document(canvas / "manifest.json"),
        )
        self.training = training = self.document(self.run / "training/training.json")
        for path, digest in (
            (snapshot / "manifest.json", p["collection"]["manifest_sha256"]),
            (snapshot / "assignment.json", p["collection"]["assignment_sha256"]),
            (canvas / "manifest.json", p["collection"]["canonical_input_manifest_sha256"]),
        ):
            self.equal("frozen_private_input", self.sha(path), digest)
        self.equal(
            "actual_derived_receipt",
            training["derived_inputs"],
            {
                **derived,
                "validated": True,
                "manifest_sha256": self.sha(canvas / "manifest.json"),
                "frames": 42,
                "split_frames": {"train": 32, "val": 10},
                "class_counts": p["collection"]["class_counts"],
                "omitted_canonical_views_materialized": False,
                "independent_session_evaluation": False,
            },
        )
        self.equal(
            "source_sample_inventory",
            [r["sample_id"] for r in source["samples"]],
            [r["sample_id"] for r in derived["samples"]],
        )
        self.equal(
            "source_splits",
            dict(Counter(r["split"] for r in source["samples"])),
            {"train": 32, "val": 10},
        )
        for base, manifest in ((snapshot, source), (canvas, derived)):
            self.equal(
                "saved_data_yaml", self.sha(base / "data.yaml"), manifest["data_yaml_sha256"]
            )
        for item in source["samples"]:
            for key in ("image", "label"):
                self.equal(
                    "original_sample_bytes",
                    self.sha(pure.joined(snapshot, item[key])),
                    item[key + "_sha256"],
                )
        reviews = {}
        for reference in source["references"]:
            for key, field in (
                ("annotations", "annotations_sha256"),
                ("source_manifest", "source_manifest_file_sha256"),
                ("dataset_manifest", "dataset_manifest_sha256"),
            ):
                if reference[key] is not None:
                    self.equal(
                        "source_reference_bytes",
                        self.sha(pure.joined(snapshot, reference[key])),
                        reference[field],
                    )
            reviews[reference["reference_id"]] = {
                r["source_sequence"]: r
                for r in self.document(pure.joined(snapshot, reference["annotations"]))["frames"]
            }
        self.result["training"] = verify_training_numbers(training, p, reviews)
        for key, digest in (
            ("derived_manifest_sha256", p["collection"]["canonical_input_manifest_sha256"]),
            ("source_collection_manifest_sha256", p["collection"]["manifest_sha256"]),
            ("assignment_sha256", p["collection"]["assignment_sha256"]),
            (
                "implementation_sha256",
                self.sha(self.root / "src/maple_vision/recording_canvas_runtime.py"),
            ),
        ):
            self.equal("pipeline_source_binding", training["input_pipeline"][key], digest)
        for item in [*derived["samples"], *derived["variants"]]:
            for key in ("image", "label"):
                self.equal(
                    "canvas_file_bytes",
                    self.sha(pure.joined(canvas, item[key])),
                    item[key + "_sha256"],
                )
            with Image.open(io.BytesIO(self.raw(pure.joined(canvas, item["image"])))) as image:
                self.equal("canonical_rgb_mode", image.mode, "RGB")
                self.equal("canonical_size", list(image.size), [512, 512])
                rgb = np.asarray(image, dtype=np.uint8)
                self.equal(
                    "canonical_rgb_hash",
                    hashlib.sha256(rgb.tobytes()).hexdigest(),
                    item["image_rgb_sha256"],
                )
                if "float32_tensor_sha256" in item:
                    tensor = np.ascontiguousarray(
                        rgb.transpose(2, 0, 1), dtype=np.float32
                    ) / np.float32(255)
                    self.equal(
                        "actual_tensor_hash",
                        hashlib.sha256(tensor.tobytes()).hexdigest(),
                        item["float32_tensor_sha256"],
                    )
        self.equal("trained_status", training["status"], "trained")
        for key, expected in (
            ("dataset_manifest_sha256", p["collection"]["manifest_sha256"]),
            ("assignment_sha256", p["collection"]["assignment_sha256"]),
            ("model_config_sha256", p["training"]["config"]["sha256"]),
        ):
            self.equal("actual_training_" + key, training[key], expected)
        for receipt in (derived, training["input_pipeline"], training):
            for package, version in receipt["dependencies"].items():
                self.equal("runtime_version", version, p["runtime_versions"][package])
        self.result["training"]["full_source_to_canvas_pixel_audit"] = (
            "bound independent pretraining audit; not rerun"
        )

    def model(self):
        bundle = self.run / "model"
        self.model_hash = self.sha(bundle / "model.onnx")
        self.model_manifest = self.document(bundle / "onnx-manifest.json")
        self.envelope = self.document(bundle / "recording-model.json")
        self.envelope_sha = self.sha(bundle / "recording-model.json")
        export = self.document(bundle / "export.json")
        self.equal(
            "five_bundle_files",
            pure.inventory(bundle),
            sorted(
                [
                    "model.onnx",
                    "onnx-manifest.json",
                    "recording-model.json",
                    "export.json",
                    "training.json",
                ]
            ),
        )
        for obj in (self.envelope, self.model_manifest, export, self.summary):
            self.equal("model_file_binding", obj["model_sha256"], self.model_hash)
        self.equal(
            "exported_training_receipt",
            self.sha(bundle / "training.json"),
            self.sha(self.run / "training/training.json"),
        )
        for key, filename in (
            ("onnx_manifest_sha256", "onnx-manifest.json"),
            ("training_report_sha256", "training.json"),
            ("export_report_sha256", "export.json"),
        ):
            self.equal("envelope_byte_binding", self.envelope[key], self.sha(bundle / filename))
        best = self.sha(self.run / "training/run/weights/best.pt")
        for obj in (export, self.envelope, self.training):
            self.equal("best_checkpoint_binding", obj["weights_sha256"], best)
        self.equal("best_checkpoint_named_binding", self.training["best_weights_sha256"], best)
        self.equal(
            "last_checkpoint_binding",
            self.training["last_weights_sha256"],
            self.sha(self.run / "training/run/weights/last.pt"),
        )
        self.equal(
            "input_pipeline_binding",
            self.envelope["input_pipeline_sha256"],
            pure.digest(self.training["input_pipeline"]),
        )
        self.equal("envelope_contract", self.envelope["contract"], CONTRACT)
        self.equal("input_shape", export["input_shape"], [1, 3, 512, 512])
        self.equal("output_shape", export["output_shape"], [1, 6, 20480])
        self.result["model"] = {
            "model_sha256": self.model_hash,
            "best_checkpoint_sha256": best,
            "bytes_hashed_only": True,
            "checkpoint_loaded": False,
        }

    def finish(self):
        self.frozen_checkout()
        self.equal("unchanged_run_inventory", pure.inventory(self.run), self.initial_inventory)
        for path, expected in list(self.read_hashes.items()):
            self.equal("unchanged_read_bytes", pure.raw_hash(path), expected)
        self.equal("audit_code_unchanged", pure.raw_hash(Path(__file__)), self.semantic_code_sha)
        self.equal(
            "helper_code_unchanged", pure.raw_hash(Path(pure.__file__)), self.helper_code_sha
        )
        self.result.update(
            audit_passed=not self.failures,
            checks_performed=self.checks,
            failures=self.failures,
            run_inventory_file_count=len(self.initial_inventory),
            run_files_sha256={
                name: self.read_hashes[self.run / name] for name in self.initial_inventory
            },
            all_read_files_rehashed_at_end=len(self.read_hashes),
            limitations=[
                "Saved detections are independently rematched; no detector or tracker is rerun.",
                "Native event receipts are reconciled, not newly observed or checkpoint-loaded.",
                "The original 25 reference windows are scored; ten added train views are not.",
                "All 60/48 visible and 25 uncertain actor frames keep waiting/missing outcomes.",
                "The original-pixel input audit is bound; source-to-canvas rendering is not rerun.",
                "Exposed development sources do not establish independent-session acceptance.",
            ],
        )


def run(root, candidate, protocol, output, *, protocol_sha256, summary_sha256):
    root, candidate, protocol, output = (
        Path(p).absolute() for p in (root, candidate, protocol, output)
    )
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    if output.resolve().is_relative_to(candidate.resolve()) or output.resolve().is_relative_to(
        root.resolve()
    ):
        raise ValueError("saved-result audit output must be outside RUN and the frozen checkout")
    audit = SemanticAudit(root, candidate, protocol, protocol_sha256, summary_sha256)
    with pure.no_native_imports() as attempted:
        try:
            audit.provenance()
            audit.inputs_and_training()
            audit.model()
            audit.sources_and_tracks()
            audit.fresh_anchor()
            audit.scoring()
            audit.actor()
            audit.finish()
        except Exception as exc:
            audit.failures.append(
                {
                    "check": "audit_execution",
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:4096],
                }
            )
            audit.result.update(
                audit_passed=False, checks_performed=audit.checks, failures=audit.failures
            )
        audit.result["forbidden_import_attempts"] = list(attempted)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as stream:
        stream.write(pure.encoded(audit.result) + b"\n")
    return audit.result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "candidate", "protocol", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--protocol-sha256", required=True)
    parser.add_argument("--summary-sha256", required=True)
    args = parser.parse_args()
    result = run(
        args.root,
        args.candidate,
        args.protocol,
        args.output,
        protocol_sha256=args.protocol_sha256,
        summary_sha256=args.summary_sha256,
    )
    print(
        pure.encoded(
            {k: result[k] for k in ("audit_passed", "checks_performed", "failures")}
        ).decode()
    )
    raise SystemExit(0 if result["audit_passed"] else 1)


if __name__ == "__main__":
    main()
