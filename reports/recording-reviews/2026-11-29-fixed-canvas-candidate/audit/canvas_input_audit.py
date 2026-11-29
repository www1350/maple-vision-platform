"""Independent saved canvas pixels, integer targets and model-envelope checks.

This module imports only the standard library, Pillow, NumPy and the local
arithmetic helper. It never imports project code or opens a native model.
"""

import hashlib
import io
import math
from collections import Counter

import numpy as np
from PIL import Image

from stored_metric_helpers import CLASSES, digest, inventory, joined

CONTRACT = "project_canvas320_v1"
PUBLIC_TREE = "b036df14b26b5fec2015204785aa54b8405c3071"
SOURCE_SPLITS = {
    "274efc91aa9bb0d63d0c3546bc2ef1810189ccabe9bb217a7f22ef6e9c901d8f": "train",
    "dd4ccde5c8c05bcfda4823c8b4b818b52b35e56e000694ecdefde90dccc33040": "val",
}
IDENTITY_FIELDS = (
    "sample_id",
    "reference_id",
    "source_sha256",
    "session_id",
    "region",
    "group_id",
    "original_split",
    "source_sequence",
    "split",
)


def canvas_geometry(width, height):
    if any(type(value) is not int or not 1 <= value <= 320 for value in (width, height)):
        raise ValueError("canvas ROI size must be bounded integer source pixels")
    left, top = (320 - width) // 2, (320 - height) // 2
    content = [left, top, left + width, top + height]
    return {
        "original_width": width,
        "original_height": height,
        "canvas_width": 320,
        "canvas_height": 320,
        "model_width": 512,
        "model_height": 512,
        "pad_left": left,
        "pad_top": top,
        "pad_right": 320 - width - left,
        "pad_bottom": 320 - height - top,
        "content_rect": content,
        "model_content_rect": [value * (8 / 5) for value in content],
        "effective_pad_x": left * (8 / 5),
        "effective_pad_y": top * (8 / 5),
        "scale_numerator": 8,
        "scale_denominator": 5,
        "scale_x": 8 / 5,
        "scale_y": 8 / 5,
        "outside_region_observed": False,
    }


def rebuilt_targets(objects, region, geometry):
    targets, lines = [], []
    left, top, _, _ = region
    scale = 8 / 5
    for item in objects:
        x1, y1, x2, y2 = item["bbox"]
        if any(type(value) is not int for value in item["bbox"]):
            raise ValueError("frozen source annotations must have integer coordinates")
        box = [
            (x1 - left + geometry["pad_left"]) * scale,
            (y1 - top + geometry["pad_top"]) * scale,
            (x2 - left + geometry["pad_left"]) * scale,
            (y2 - top + geometry["pad_top"]) * scale,
        ]
        normalized = [
            (box[0] + box[2]) / 1024,
            (box[1] + box[3]) / 1024,
            (box[2] - box[0]) / 512,
            (box[3] - box[1]) / 512,
        ]
        class_index = CLASSES.index(item["class_id"])
        targets.append(
            {
                "object_id": item["object_id"],
                "class_id": item["class_id"],
                "class_index": class_index,
                "source_bbox": item["bbox"],
                "canonical_bbox": box,
                "normalized_xywh": normalized,
            }
        )
        lines.append(str(class_index) + " " + " ".join(f"{value:.17g}" for value in normalized))
    return targets, ("\n".join(lines) + ("\n" if lines else "")).encode()


class CanvasAuditMixin:
    def canvas_provenance(self, preflight):
        protocol = self.protocol
        self.equal("preflight_kind", preflight["kind"], "canvas_candidate_preflight")
        for key, expected in {
            "validated": True,
            "registered_output_absent": True,
            "training_attempts": 0,
            "model_constructors": 0,
            "real_frame_detect_calls": 0,
        }.items():
            self.equal("preflight/" + key, preflight[key], expected)
        self.equal("protocol_kind", protocol["kind"], "recording_canvas_candidate_protocol")
        self.equal("attempt_kind", self.start["kind"], "canvas_candidate_attempt")
        self.equal(
            "training_receipt_kind", self.receipt["kind"], "canvas_candidate_training_receipt"
        )
        self.equal("summary_input_contract", self.summary["input_contract"], CONTRACT)
        self.equal("training_input_contract", protocol["training"]["input_contract"], CONTRACT)
        self.equal("input_spec_contract", protocol["input_spec"]["contract"], CONTRACT)
        for document in (self.start, self.receipt, self.summary):
            self.equal(
                "proof_canvas_input_spec", document["proof"]["input_spec"], protocol["input_spec"]
            )
            self.equal(
                "proof_closed_comparison",
                document["proof"]["comparison_baseline"],
                protocol["comparison_baseline"],
            )
        self.equal(
            "summary_comparison",
            self.summary["comparison_baseline"],
            protocol["comparison_baseline"],
        )
        baseline = protocol["comparison_baseline"]
        self.equal(
            "baseline_collection",
            baseline["collection_manifest_sha256"],
            protocol["collection"]["manifest_sha256"],
        )
        self.equal(
            "baseline_assignment",
            baseline["assignment_sha256"],
            protocol["collection"]["assignment_sha256"],
        )
        for key in ("protocol", "summary"):
            row = baseline[key]
            self.equal(
                "closed_baseline_" + key, self.sha(joined(self.root, row["path"])), row["sha256"]
            )
        self.result["frozen_implementation"] = {
            "public_commit": "b1a5bbe8ccc504756d7f3ac976460e86b3c0d259",
            "public_tree": PUBLIC_TREE,
            "verification": (
                "all registered source bytes and protocol SHA; no mutable source imports"
            ),
        }
        self.result["comparison_scope"] = {
            "input_contract": CONTRACT,
            "comparison_baseline": baseline,
            "old_experiment_scoring_reexecuted": False,
            "distribution_or_architecture_causes_of_quality_inferred": False,
        }

    def canvas_inputs_and_pipeline(self):
        root = self.run / "training"
        snapshot, canonical = root / "input_snapshot", root / "project_inputs"
        source = self.document(snapshot / "manifest.json")
        derived = self.document(canonical / "manifest.json")
        pipeline, training = self.training["input_pipeline"], self.training
        collection = self.protocol["collection"]
        self.equal("derived_kind", derived["kind"], "recording_collection_canvas_inputs")
        self.equal("derived_contract", derived["contract"], CONTRACT)
        self.equal("derived_spec", derived["input_spec"], self.protocol["input_spec"])
        self.equal(
            "derived_original_collection",
            derived["source_collection_manifest_sha256"],
            collection["manifest_sha256"],
        )
        self.equal(
            "derived_assignment", derived["assignment_sha256"], collection["assignment_sha256"]
        )
        self.equal("derived_development_scope", derived["scope"], "development")
        self.equal("derived_split_unit", derived["split_unit"], "source_groups_development")
        self.equal("derived_class_order", derived["classes"], list(CLASSES))
        for key in ("references", "source_groups", "statistics", "omitted_frames"):
            self.equal("derived_unchanged_" + key, derived[key], source[key])
        for name, expected in derived["implementation_sha256"].items():
            self.equal(
                "derived_frozen_implementation/" + name,
                self.sha(self.root / "src/maple_vision" / name),
                expected,
            )
        for package, expected in derived["dependencies"].items():
            self.equal(
                "derived_runtime/" + package, expected, self.protocol["runtime_versions"][package]
            )
        expected_receipt = {
            **derived,
            "validated": True,
            "manifest_sha256": self.sha(canonical / "manifest.json"),
            "frames": collection["frames"],
            "split_frames": collection["split_frames"],
            "class_counts": collection["class_counts"],
            "omitted_canonical_views_materialized": False,
            "independent_session_evaluation": False,
        }
        self.equal("training_exact_derived_receipt", training["derived_inputs"], expected_receipt)
        self.equal(
            "collection_original_source_splits",
            {
                sha: group["split"]
                for group in source["source_groups"]
                for sha in group["source_sha256s"]
            },
            SOURCE_SPLITS,
        )
        self.equal(
            "unique_source_group_assignment",
            sum(len(group["source_sha256s"]) for group in source["source_groups"]),
            len(SOURCE_SPLITS),
        )
        refs = {row["reference_id"]: row for row in source["references"]}
        originals = {row["sample_id"]: row for row in source["samples"]}
        original_labels = {
            key: self.document(joined(snapshot, row["annotations"])) for key, row in refs.items()
        }
        source_manifests = {
            key: self.document(joined(snapshot, row["source_manifest"]))
            for key, row in refs.items()
        }
        self.equal("unique_source_sample_ids", len(originals), len(source["samples"]))
        self.equal(
            "derived_sample_inventory",
            sorted(row["sample_id"] for row in derived["samples"]),
            sorted(originals),
        )
        expected_files = {"manifest.json", "data.yaml"}
        sample_evidence, counts, pair_coverage = (
            {},
            {"train": Counter(), "val": Counter()},
            {"train": Counter(), "val": Counter()},
        )
        for sample in derived["samples"]:
            sid, rid, split = sample["sample_id"], sample["reference_id"], sample["split"]
            prefix = "canvas_sample/" + sid + "/"
            original = originals[sid]
            expected_files.update((sample["image"], sample["label"]))
            for key in IDENTITY_FIELDS:
                self.equal(prefix + key, sample[key], original[key])
            self.equal(
                prefix + "whole_original_source_split",
                split,
                SOURCE_SPLITS[sample["source_sha256"]],
            )
            for key in ("source_image", "source_image_sha256", "source_rgb_sha256"):
                self.equal(prefix + key, sample[key], original[key])
            for key, expected_key in (
                ("source_crop", "image"),
                ("source_crop_sha256", "image_sha256"),
                ("source_crop_rgb_sha256", "image_rgb_sha256"),
            ):
                self.equal(prefix + key, sample[key], original[expected_key])
            manifest = source_manifests[rid]
            seq = sample["source_sequence"]
            frame = manifest["frames"][seq - manifest["source_start_frame"]]
            self.equal(prefix + "manifest_png", frame["sha256"], sample["source_image_sha256"])
            self.equal(prefix + "manifest_rgb", frame["rgb_sha256"], sample["source_rgb_sha256"])
            self.equal(
                prefix + "manifest_source", manifest["source_sha256"], sample["source_sha256"]
            )
            labels = original_labels[rid]
            selected = [row for row in labels["frames"] if row["source_sequence"] == seq]
            self.equal(prefix + "one_original_reference", len(selected), 1)
            label_frame = selected[0]
            self.equal(
                prefix + "reference_rgb", label_frame["frame_rgb_sha256"], frame["rgb_sha256"]
            )
            review = label_frame
            self.equal(
                prefix + "complete_detection_classes", set(review["complete_classes"]), set(CLASSES)
            )
            region = sample["region"]
            left, top, right, bottom = region
            geometry = canvas_geometry(right - left, bottom - top)
            self.equal(prefix + "geometry", sample["transform"], geometry)
            self.equal(
                prefix + "source_dimensions",
                [original["width"], original["height"]],
                [right - left, bottom - top],
            )
            with Image.open(
                io.BytesIO(self.raw(joined(snapshot, original["source_image"])))
            ) as image:
                full = image.convert("RGB")
                self.equal(
                    prefix + "source_full_dimensions",
                    list(full.size),
                    [manifest["width"], manifest["height"]],
                )
                self.equal(
                    prefix + "source_full_rgb",
                    hashlib.sha256(full.tobytes()).hexdigest(),
                    sample["source_rgb_sha256"],
                )
                crop = full.crop(region)
            with Image.open(io.BytesIO(self.raw(joined(snapshot, original["image"])))) as image:
                saved_crop = image.convert("RGB")
                self.equal(prefix + "crop_size", list(saved_crop.size), list(crop.size))
                self.equal(
                    prefix + "crop_pixels_from_source_roi",
                    hashlib.sha256(saved_crop.tobytes()).hexdigest(),
                    hashlib.sha256(crop.tobytes()).hexdigest(),
                )
            self.equal(
                prefix + "crop_rgb",
                hashlib.sha256(crop.tobytes()).hexdigest(),
                sample["source_crop_rgb_sha256"],
            )
            canvas = Image.new("RGB", (320, 320), (114, 114, 114))
            canvas.paste(crop, (geometry["pad_left"], geometry["pad_top"]))
            self.equal(
                prefix + "canvas_rgb",
                hashlib.sha256(canvas.tobytes()).hexdigest(),
                sample["canvas_rgb_sha256"],
            )
            resized = canvas.resize((512, 512), Image.Resampling.BILINEAR)
            with Image.open(io.BytesIO(self.raw(joined(canonical, sample["image"])))) as image:
                actual_image = image.convert("RGB")
                self.equal(prefix + "canonical_dimensions", list(actual_image.size), [512, 512])
                self.equal(
                    prefix + "canonical_rebuilt_pixels",
                    hashlib.sha256(actual_image.tobytes()).hexdigest(),
                    hashlib.sha256(resized.tobytes()).hexdigest(),
                )
            self.equal(
                prefix + "canonical_rgb",
                hashlib.sha256(resized.tobytes()).hexdigest(),
                sample["image_rgb_sha256"],
            )
            rgb = np.asarray(resized, dtype=np.uint8)
            tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1), dtype=np.float32)
            tensor /= np.float32(255)
            tensor_sha = hashlib.sha256(tensor.tobytes()).hexdigest()
            targets, label = rebuilt_targets(review["objects"], region, geometry)
            self.equal(prefix + "integer_source_targets", sample["targets"], targets)
            self.equal(
                prefix + "unrounded_serialized_labels",
                hashlib.sha256(self.raw(joined(canonical, sample["label"]))).hexdigest(),
                hashlib.sha256(label).hexdigest(),
            )
            self.equal(
                prefix + "labels_hash", hashlib.sha256(label).hexdigest(), sample["label_sha256"]
            )
            classes = Counter(target["class_id"] for target in targets)
            self.equal(
                prefix + "class_counts",
                sample["class_counts"],
                {name: classes[name] for name in CLASSES},
            )
            self.equal(prefix + "objects", sample["objects"], len(targets))
            counts[split].update(classes)
            pair_coverage[split][review["association_coverage"] + "_frames"] += 1
            if review["association_coverage"] == "complete":
                pair_coverage[split]["complete_reference_pairs"] += len(review["associations"])
            sample_evidence[sample["image"]] = {
                **{key: sample[key] for key in IDENTITY_FIELDS},
                "rgb_sha256": sample["image_rgb_sha256"],
                "float32_chw_sha256": tensor_sha,
                "original_integer_targets_sha256": digest(review["objects"]),
                "canonical_targets_sha256": digest(targets),
                "label_sha256": hashlib.sha256(label).hexdigest(),
                "objects": len(targets),
            }
        self.equal("strict_canvas_input_inventory", inventory(canonical), sorted(expected_files))
        self.equal(
            "all84_box_counts_from_integer_references",
            {split: {name: row[name] for name in CLASSES} for split, row in counts.items()},
            collection["class_counts"],
        )
        self.equal(
            "all84_total_integer_boxes", sum(sum(row.values()) for row in counts.values()), 84
        )
        for split, coverage in pair_coverage.items():
            expected = self.protocol["evaluation"]["reference_pair_coverage"][split]
            self.equal(
                "integer_reference_pair_coverage/" + split,
                {
                    "complete_pair_frames": coverage["complete_frames"],
                    "partial_pair_frames": coverage["partial_frames"],
                    "complete_reference_pairs": coverage["complete_reference_pairs"],
                },
                expected,
            )
        required = {
            "schema_version": 1,
            "contract": CONTRACT,
            "measurement": "native_preprocess_and_model_entry",
            "complete": True,
            "input_kind": derived["kind"],
            "source_collection_manifest_sha256": collection["manifest_sha256"],
            "assignment_sha256": collection["assignment_sha256"],
            "derived_manifest_sha256": collection["canonical_input_manifest_sha256"],
            "audited_ultralytics": "8.4.218",
            "image_shape_chw": [3, 512, 512],
            "image_dtype": "float32",
            "device": "cpu",
            "normalization": "numpy_float32_divide_float32_255",
            "target_float32_absolute_tolerance": 2e-7,
            "model_entry_pending": False,
            "model_entry_error": None,
            "input_spec": self.protocol["input_spec"],
            "train_target_measurement": "native_forward_batch_dictionary",
            "validation_target_measurement": "native_metric_batch",
            "scope": "reviewed preprocessing and network entries; not a global forward counter",
        }
        for key, expected in required.items():
            self.equal("canvas_pipeline/" + key, pipeline[key], expected)
        for name, value in pipeline["dependencies"].items():
            self.equal("pipeline_runtime/" + name, value, self.protocol["runtime_versions"][name])
        self.equal(
            "three_preprocess_stages",
            set(pipeline["stages"]),
            {"train", "epoch_validation", "final_validation"},
        )
        self.equal("all_native_network_entries", pipeline["model_entry_stages"], pipeline["stages"])
        self.equal(
            "all_native_metric_targets",
            pipeline["validation_target_stages"],
            {name: pipeline["stages"][name] for name in ("epoch_validation", "final_validation")},
        )
        witnesses = {}
        for name, split, observations, batch_size in (
            ("train", "train", 200, 4),
            ("epoch_validation", "val", 200, 8),
            ("final_validation", "val", 1, 8),
        ):
            sample_rows = {
                key: row for key, row in sample_evidence.items() if row["split"] == split
            }
            expected_samples = {
                key: {
                    **{
                        field: row[field]
                        for field in (*IDENTITY_FIELDS, "rgb_sha256", "float32_chw_sha256")
                    },
                    "observations": observations,
                }
                for key, row in sample_rows.items()
            }
            expected_stage = {
                "images": len(sample_rows) * observations,
                "batches": math.ceil(len(sample_rows) / batch_size) * observations,
                "samples": expected_samples,
            }
            for family in ("stages", "model_entry_stages"):
                self.equal("canvas_" + family + "/" + name, pipeline[family][name], expected_stage)
            if name != "train":
                self.equal(
                    "canvas_validation_target_stages/" + name,
                    pipeline["validation_target_stages"][name],
                    expected_stage,
                )
            witnesses[name] = {
                "unique_samples": len(sample_rows),
                "observations_per_sample": observations,
                "images": expected_stage["images"],
                "batches": expected_stage["batches"],
                "preprocess_matches_rebuilt_source_canvas": True,
                "saved_network_entry_matches_preprocess": True,
                "target_measurement": pipeline[
                    "train_target_measurement"
                    if name == "train"
                    else "validation_target_measurement"
                ],
                "native_target_values_reobserved_by_audit": False,
            }
        self.result["canvas_input_evidence"] = {
            "contract": CONTRACT,
            "input_spec": self.protocol["input_spec"],
            "roi_views": len(sample_evidence),
            "class_counts": collection["class_counts"],
            "integer_boxes": sum(sum(row.values()) for row in counts.values()),
            "per_sample": sample_evidence,
            "three_stage_witnesses": witnesses,
            "saved_target_observation_scope": (
                "Frozen native hooks checked targets against the bound derived sample. "
                "This audit rebuilds source targets and verifies all saved sample/observation "
                "receipts; native target tensor bytes were not separately stored."
            ),
        }

    def model(self):
        super().model()
        bundle = self.run / "model"
        envelope = self.document(bundle / "recording-model.json")
        self.envelope = envelope
        self.envelope_sha = self.sha(bundle / "recording-model.json")
        self.equal(
            "five_file_canvas_model_bundle",
            inventory(bundle),
            sorted(
                (
                    "model.onnx",
                    "onnx-manifest.json",
                    "recording-model.json",
                    "training.json",
                    "export.json",
                )
            ),
        )
        self.equal(
            "bundled_training_raw_bytes",
            self.sha(bundle / "training.json"),
            self.sha(self.run / "training/training.json"),
        )
        expected = {
            "schema_version": 1,
            "kind": "recording_canvas_model",
            "scope": "authorized_recordings",
            "contract": CONTRACT,
            "input_spec": self.protocol["input_spec"],
            "model": "model.onnx",
            "model_sha256": self.model_hash,
            "onnx_manifest": "onnx-manifest.json",
            "onnx_manifest_sha256": self.sha(bundle / "onnx-manifest.json"),
            "training_report": "training.json",
            "training_report_sha256": self.sha(bundle / "training.json"),
            "export_report": "export.json",
            "export_report_sha256": self.sha(bundle / "export.json"),
            "weights_sha256": self.training["weights_sha256"],
            "derived_manifest_sha256": self.protocol["collection"][
                "canonical_input_manifest_sha256"
            ],
            "source_collection_manifest_sha256": self.protocol["collection"]["manifest_sha256"],
            "assignment_sha256": self.protocol["collection"]["assignment_sha256"],
            "input_pipeline_sha256": digest(self.training["input_pipeline"]),
        }
        self.equal("complete_model_envelope", envelope, expected)
        self.equal(
            "summary_envelope_binding",
            self.summary["recording_model_contract_sha256"],
            self.envelope_sha,
        )
        self.equal(
            "raw_onnx_manifest",
            self.model_manifest,
            {
                "schema_version": 1,
                "model_sha256": self.model_hash,
                "class_names": list(CLASSES),
                "input_width": 512,
                "input_height": 512,
                "output_format": "raw_xywh",
                "scope": "authorized_recordings",
            },
        )
        export = self.document(bundle / "export.json")
        for key, expected_value in {
            "status": "exported",
            "scope": "authorized_recordings",
            "class_names": list(CLASSES),
            "output_format": "raw_xywh",
            "opset": 17,
            "nms": False,
            "simplify": False,
            "smoke_inference": "passed",
            "model": "model.onnx",
            "manifest": "manifest.json",
        }.items():
            self.equal("preserved_generic_export/" + key, export[key], expected_value)
        self.result["model"].update(
            {
                "recording_model_contract_sha256": self.envelope_sha,
                "onnx_manifest_sha256": self.sha(bundle / "onnx-manifest.json"),
                "input_pipeline_sha256": digest(self.training["input_pipeline"]),
                "entry_manifest": "model/recording-model.json",
                "raw_manifest": "model/onnx-manifest.json",
                "complete_five_file_envelope_checked": True,
                "export_smoke_reexecuted_by_audit": False,
            }
        )

    def canvas_detector_identity(self, rid, identity, reference):
        left, top, right, bottom = reference["region"]
        values = {
            "schema_version": 1,
            "algorithm_version": "recording-region-canvas320-onnx-v1",
            "input_contract": CONTRACT,
            "input_spec": self.protocol["input_spec"],
            "canvas_transform": canvas_geometry(right - left, bottom - top),
            "recording_model_contract": self.envelope,
            "recording_model_contract_sha256": self.envelope_sha,
            "output_coordinates": "original_recording_pixels",
            "outside_region_observed": False,
            "identity_verified": False,
        }
        for key, expected in values.items():
            self.equal(rid + "/canvas_detector/" + key, identity[key], expected)
