"""Saved-evidence checks for the explicit finite-position canvas model.

These checks do not load a model, read recording pixels, or run a score. They
reconcile the complete derivative inventory with the observed native schedule.
The historical centered model keeps its separate schema and validation path.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import numpy as np

from .catalog import canonical_json
from .recording_canvas_inputs import MAX_CANVAS_INPUT_PIXELS
from .recording_canvas_model import (
    _IDENTITY_FIELDS,
    _SAMPLE_FIELDS,
    _STAGES,
    _object,
    _same,
    _versions,
)
from .recording_collection import (
    _REFERENCE_FIELDS,
    MAX_COLLECTION_REFERENCES,
    MAX_COLLECTION_SOURCES,
    _identifier,
)
from .recording_dataset import (
    _FRAME_FIELDS,
    _ID,
    MAX_OBJECTS,
    RECORDING_DETECTION_CLASSES,
    _encoded,
    _hash,
    _integer,
    _sha,
    _text,
)
from .recording_source_canvas import (
    POSITION_SLOTS,
    PROJECT_CANVAS_POSITION_CONTRACT,
    position_canvas_geometry,
    position_canvas_input_spec,
    position_slot,
)

_BASE_FIELDS = {
    "base_sample_id",
    "split",
    "source_annotation_sha256",
    "source_review_sha256",
    "source_review",
    "slot_ids",
    "variant_ids",
    "distinct_transforms",
    "distinct_rgb",
}
_VARIANT_FIELDS = _SAMPLE_FIELDS | {
    "variant_id",
    "base_sample_id",
    "slot_id",
    "source_annotation_sha256",
    "source_review_sha256",
    "float32_tensor_sha256",
}
_VARIANT_CHANGED = {
    "sample_id",
    "image",
    "label",
    "image_sha256",
    "image_rgb_sha256",
    "canvas_rgb_sha256",
    "label_sha256",
    "transform",
    "targets",
}
_ROW_FIELDS = {
    "epoch_index",
    "batch_index",
    "global_batch_index",
    "optimizer_updates_before",
    "base_sample_ids",
    "slot_ids",
    "variant_sample_ids",
    "image_sha256s",
    "float32_chw_sha256s",
    "cls_sha256",
    "bboxes_sha256",
    "batch_idx_sha256",
}


def _provenance(derived: dict[str, Any]) -> None:
    """Keep source history, grouping and omissions as strict collection records."""
    references = derived["references"]
    seen_names: set[str] = set()
    seen_reviews: set[tuple[str, str]] = set()
    for reference in references:
        if set(reference) != _REFERENCE_FIELDS | {
            "source_manifest",
            "annotations",
            "dataset_manifest",
            "region",
        }:
            raise ValueError("position reference has missing or unknown fields")
        name = _identifier(reference["reference_id"], "position reference ID")
        if name.casefold() in seen_names:
            raise ValueError("position reference IDs alias by case")
        seen_names.add(name.casefold())
        if reference["kind"] not in ("recording_reference", "recording_dataset_v1"):
            raise ValueError("position reference kind differs")
        for key in ("source_manifest_sha256", "source_manifest_file_sha256", "annotations_sha256"):
            _hash(reference[key], f"position reference {key}")
        prefix = f"references/{name}"
        for key, expected in {
            "source_manifest": f"{prefix}/source-manifest.json",
            "annotations": f"{prefix}/annotations.json",
            "dataset_manifest": (
                f"{prefix}/dataset-manifest.json"
                if reference["kind"] == "recording_dataset_v1"
                else None
            ),
        }.items():
            _same(reference[key], expected, f"position reference {key}")
        if reference["kind"] == "recording_dataset_v1":
            _hash(reference["dataset_manifest_sha256"], "position original dataset manifest")
        elif reference["dataset_manifest_sha256"] is not None:
            raise ValueError("position recording reference cannot declare a dataset manifest")
        history = reference["previous_use"]
        if not isinstance(history, list) or not 1 <= len(history) <= 32:
            raise ValueError("position reference needs its bounded declared previous use")
        for item in history:
            _text(item, "position reference previous use", maximum=512)
        if len(set(history)) != len(history):
            raise ValueError("position reference history repeats")
        pair = (reference["source_sha256"], reference["annotations_sha256"])
        if pair in seen_reviews:
            raise ValueError("position reference repeats an original review")
        seen_reviews.add(pair)
    names: set[str] = set()
    for group in derived["source_groups"]:
        if set(group) != {"group_id", "source_sha256s", "split", "reason", "reviewer"}:
            raise ValueError("position source group has missing or unknown fields")
        name = _identifier(group["group_id"], "position group ID")
        if name.casefold() in names:
            raise ValueError("position group IDs alias by case")
        names.add(name.casefold())
        if len(group["source_sha256s"]) > MAX_COLLECTION_SOURCES:
            raise ValueError("position source group exceeds its bound")
        _text(group["reason"], "position source grouping reason")
        _text(group["reviewer"], "position source group reviewer", maximum=128)
    samples = derived["samples"]
    _same(
        derived["statistics"],
        {
            "references": len(references),
            "sources": len({r["source_sha256"] for r in references}),
            "selected_source_groups": len({s["group_id"] for s in samples}),
            "physical_frames": len({(s["source_sha256"], s["source_sequence"]) for s in samples}),
            "roi_views": len(samples),
            "unique_source_png_files": len({s["source_image"] for s in samples}),
            "split_sources": {
                split: len({s["source_sha256"] for s in samples if s["split"] == split})
                for split in ("train", "val")
            },
            "split_source_groups": {
                split: len({s["group_id"] for s in samples if s["split"] == split})
                for split in ("train", "val")
            },
        },
        "position original collection statistics",
    )
    omissions = derived["omitted_frames"]
    if not isinstance(omissions, list) or len(omissions) > MAX_COLLECTION_REFERENCES * 5000:
        raise ValueError("position omission inventory exceeds its bound")
    by_reference = {r["reference_id"]: r for r in references}
    seen = {(s["source_sha256"], s["source_sequence"], tuple(s["region"])) for s in samples}
    for value in omissions:
        item = _object(value, "position omitted frame")
        if set(item) != {
            "reference_id",
            "source_sha256",
            "source_sequence",
            "region",
            "original_split",
            "complete_classes",
            "reason",
        }:
            raise ValueError("position omitted frame fields differ")
        name = _identifier(item["reference_id"], "position omission reference")
        reference = by_reference.get(name)
        if reference is None:
            raise ValueError("position omission references an unknown source")
        for key in ("source_sha256", "region"):
            _same(item[key], reference[key], f"position omission {key}")
        _integer(item["source_sequence"], "position omitted source sequence", 0, 2**53)
        if item["original_split"] not in ("train", "val", "evaluation", "excluded"):
            raise ValueError("position omitted original split differs")
        complete = item["complete_classes"]
        if (
            not isinstance(complete, list)
            or any(not isinstance(x, str) for x in complete)
            or len(set(complete)) != len(complete)
            or not set(complete) <= set(RECORDING_DETECTION_CLASSES)
        ):
            raise ValueError("position omitted complete classes differ")
        _text(item["reason"], "position omission reason")
        identity = (item["source_sha256"], item["source_sequence"], tuple(item["region"]))
        if identity in seen:
            raise ValueError("position omission repeats a selected or omitted source view")
        seen.add(identity)


def _review(base: dict[str, Any], metadata: dict[str, Any]) -> None:
    review = _object(metadata["source_review"], "position original frame review")
    if set(review) != _FRAME_FIELDS:
        raise ValueError("position original frame review has missing or unknown fields")
    _same(metadata["source_review_sha256"], _sha(_encoded(review)), "position review bytes")
    for key, source in (
        ("source_sequence", "source_sequence"),
        ("frame_rgb_sha256", "source_rgb_sha256"),
        ("split", "original_split"),
    ):
        _same(review[key], base[source], f"position review {key}")
    complete = review["complete_classes"]
    if (
        not isinstance(complete, list)
        or any(not isinstance(item, str) for item in complete)
        or len(set(complete)) != len(complete)
        or set(complete) != set(RECORDING_DETECTION_CLASSES)
    ):
        raise ValueError("position review complete classes differ")
    _text(review["note"], "position review note", empty=True)
    if review["association_coverage"] not in ("complete", "partial"):
        raise ValueError("position review association coverage differs")
    expected = [
        {"object_id": t["object_id"], "class_id": t["class_id"], "bbox": t["source_bbox"]}
        for t in base["targets"]
    ]
    _same(review["objects"], expected, "position full original object inventory")
    identities = {item["object_id"]: item["class_id"] for item in expected}
    if any(_ID.fullmatch(identity) is None for identity in identities):
        raise ValueError("position review object identifier differs")
    associations = review["associations"]
    if not isinstance(associations, list) or len(associations) > MAX_OBJECTS:
        raise ValueError("position review associations exceed their bound")
    players: set[str] = set()
    captions: set[str] = set()
    for item in associations:
        pair = _object(item, "position association")
        if set(pair) != {"player_id", "caption_id"}:
            raise ValueError("position association fields differ")
        player, caption = pair["player_id"], pair["caption_id"]
        if (
            not isinstance(player, str)
            or not isinstance(caption, str)
            or identities.get(player) != "player"
            or identities.get(caption) != "actor_caption"
            or player in players
            or caption in captions
        ):
            raise ValueError("position association references differ")
        players.add(player)
        captions.add(caption)


def validate_position_derived(derived: dict[str, Any]) -> None:
    """Extend the already checked centered bases with all registered variants."""
    _provenance(derived)
    samples = derived["samples"]
    metadata = derived["base_samples"]
    variants = derived["variants"]
    if not isinstance(metadata, list) or len(metadata) != len(samples):
        raise ValueError("position base metadata is incomplete")
    count = 5 * derived["split_frames"]["train"] + derived["split_frames"]["val"]
    if (
        not isinstance(variants, list)
        or len(variants) != count
        or (count + len(samples)) * 512 * 512 > MAX_CANVAS_INPUT_PIXELS
    ):
        raise ValueError("position variant or stored-pixel budget differs")
    order = {
        split: [
            s["sample_id"] for s in sorted(samples, key=lambda x: x["image"]) if s["split"] == split
        ]
        for split in ("train", "val")
    }
    _same(derived["base_loader_order"], order, "position base loader order")
    _same(
        derived["base_loader_order_sha256"],
        _sha(canonical_json(order).encode()),
        "position base loader order digest",
    )
    _same(
        derived["variant_statistics"],
        {
            "base_frames": len(samples),
            "variant_frames": count,
            "split_variant_frames": {
                "train": 5 * derived["split_frames"]["train"],
                "val": derived["split_frames"]["val"],
            },
            "stored_image_frames": len(samples) + count,
        },
        "position variant statistics",
    )
    references = {r["reference_id"]: r for r in derived["references"]}
    index = 0
    all_ids: set[str] = set()
    rgb_splits: dict[str, str] = {}
    for base, raw_meta in zip(samples, metadata, strict=True):
        meta = _object(raw_meta, "position base metadata")
        if set(meta) != _BASE_FIELDS:
            raise ValueError("position base metadata has missing or unknown fields")
        _same(meta["base_sample_id"], base["sample_id"], "position ordered base identity")
        _same(meta["split"], base["split"], "position base split")
        annotation = references[base["reference_id"]].get("annotations_sha256")
        _hash(annotation, "position source annotation")
        _same(meta["source_annotation_sha256"], annotation, "position annotation binding")
        _review(base, meta)
        slots = list(POSITION_SLOTS) if base["split"] == "train" else ["center"]
        _same(meta["slot_ids"], slots, "position slot inventory")
        selected = variants[index : index + len(slots)]
        index += len(slots)
        transforms: set[tuple[int, int]] = set()
        rgbs: set[str] = set()
        ids: list[str] = []
        for slot, raw_variant in zip(slots, selected, strict=True):
            variant = _object(raw_variant, "position variant")
            if set(variant) != _VARIANT_FIELDS:
                raise ValueError("position variant has missing or unknown fields")
            left, top, right, bottom = base["region"]
            geometry = position_canvas_geometry(right - left, bottom - top, slot)
            transform = geometry.to_dict()
            identity = _sha(
                canonical_json(
                    {
                        "input_spec": position_canvas_input_spec(),
                        "base_sample_id": base["sample_id"],
                        "slot_id": slot,
                        "transform": transform,
                    }
                ).encode()
            )
            if identity in all_ids:
                raise ValueError("position variant identity repeats")
            all_ids.add(identity)
            ids.append(identity)
            for key in _SAMPLE_FIELDS - _VARIANT_CHANGED:
                _same(variant[key], base[key], f"position preserved base {key}")
            for key, expected in {
                "sample_id": identity,
                "variant_id": identity,
                "base_sample_id": base["sample_id"],
                "slot_id": slot,
                "source_annotation_sha256": annotation,
                "source_review_sha256": meta["source_review_sha256"],
                "image": f"variants/images/{base['split']}/{identity}.png",
                "label": f"variants/labels/{base['split']}/{identity}.txt",
                "transform": transform,
            }.items():
                _same(variant[key], expected, f"position variant {key}")
            for key, value in variant.items():
                if key.endswith("sha256"):
                    _hash(value, f"position variant {key}")
            targets, lines = [], []
            for old in base["targets"]:
                x1, y1, x2, y2 = old["source_bbox"]
                box = [
                    (x1 - left + geometry.pad_left) * geometry.scale_x,
                    (y1 - top + geometry.pad_top) * geometry.scale_y,
                    (x2 - left + geometry.pad_left) * geometry.scale_x,
                    (y2 - top + geometry.pad_top) * geometry.scale_y,
                ]
                normalized = [
                    (box[0] + box[2]) / 1024,
                    (box[1] + box[3]) / 1024,
                    (box[2] - box[0]) / 512,
                    (box[3] - box[1]) / 512,
                ]
                targets.append({**old, "canonical_bbox": box, "normalized_xywh": normalized})
                lines.append(
                    str(old["class_index"]) + " " + " ".join(f"{n:.17g}" for n in normalized)
                )
            _same(variant["targets"], targets, "position complete projected target inventory")
            label = ("\n".join(lines) + ("\n" if lines else "")).encode()
            _same(variant["label_sha256"], _sha(label), "position complete label bytes")
            if slot == "center":
                for key in (
                    "image_sha256",
                    "image_rgb_sha256",
                    "canvas_rgb_sha256",
                    "label_sha256",
                    "targets",
                ):
                    _same(variant[key], base[key], f"position center compatibility {key}")
            digest, split = variant["image_rgb_sha256"], base["split"]
            if digest in rgb_splits and rgb_splits[digest] != split:
                raise ValueError("position derived RGB leaks between train and validation")
            rgb_splits[digest] = split
            transforms.add((geometry.pad_left, geometry.pad_top))
            rgbs.add(digest)
        _same(meta["variant_ids"], ids, "position ordered variant identities")
        _same(meta["distinct_transforms"], len(transforms), "position distinct placements")
        _same(meta["distinct_rgb"], len(rgbs), "position distinct RGB count")


def _target_hashes(variants: list[dict[str, Any]]) -> dict[str, str]:
    classes, boxes, indices = [], [], []
    for index, sample in enumerate(variants):
        for target in sample["targets"]:
            classes.append([target["class_index"]])
            boxes.append(target["normalized_xywh"])
            indices.append(index)
    arrays = {
        "cls_sha256": np.asarray(classes, dtype="<f4").reshape(-1, 1),
        "bboxes_sha256": np.asarray(boxes, dtype="<f4").reshape(-1, 4),
        "batch_idx_sha256": np.asarray(indices, dtype="<f4"),
    }
    return {name: _sha(np.ascontiguousarray(array).tobytes()) for name, array in arrays.items()}


def validate_position_pipeline(
    value: object, derived: dict[str, Any], epochs: int
) -> dict[str, Any]:
    """Verify measured stage coverage and each actual base/epoch/slot batch."""
    pipeline = _object(value, "position input pipeline")
    required: dict[str, Any] = {
        "schema_version": 2,
        "contract": PROJECT_CANVAS_POSITION_CONTRACT,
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
        "input_spec": position_canvas_input_spec(),
        "train_target_measurement": "native_forward_batch_dictionary",
        "validation_target_measurement": "native_metric_batch",
        "target_array_encoding": "little_endian_float32_c_order",
        "base_loader_order": derived["base_loader_order"],
        "base_loader_order_sha256": derived["base_loader_order_sha256"],
        "scope": "reviewed preprocessing and network entries; not a global forward counter",
    }
    other = {
        "implementation_sha256",
        "dependencies",
        "stages",
        "model_entry_stages",
        "validation_target_stages",
        "training_schedule",
        "model_entry_training_schedule",
        "training_base_batch_order_sha256",
    }
    if set(pipeline) != set(required) | other:
        raise ValueError("position input pipeline has missing or unknown fields")
    for key, expected in required.items():
        _same(pipeline[key], expected, f"position input pipeline {key}")
    _hash(pipeline["implementation_sha256"], "position runtime implementation")
    dependencies = _versions(pipeline["dependencies"], "position pipeline dependencies")
    if dependencies.get("ultralytics") != "8.4.218":
        raise ValueError("position native runtime version differs")
    stages = _object(pipeline["stages"], "position stages")
    if set(stages) != set(_STAGES):
        raise ValueError("position stages are incomplete")
    _same(pipeline["model_entry_stages"], stages, "position actual network entry coverage")
    _same(
        pipeline["validation_target_stages"],
        {s: stages[s] for s in _STAGES[1:]},
        "position actual validation target coverage",
    )
    variants = {(v["base_sample_id"], v["slot_id"]): v for v in derived["variants"]}
    expected_counts: Counter[str] = Counter()
    train_ids = derived["base_loader_order"]["train"]
    for epoch in range(epochs):
        for base_id in train_ids:
            expected_counts[variants[(base_id, position_slot(base_id, epoch))]["image"]] += 1
    for stage_name in _STAGES:
        stage = _object(stages[stage_name], "position stage")
        if set(stage) != {"batches", "images", "samples"}:
            raise ValueError("position stage fields differ")
        counts = (
            expected_counts
            if stage_name == "train"
            else Counter(
                {
                    v["image"]: 1 if stage_name == "final_validation" else epochs
                    for v in derived["variants"]
                    if v["split"] == "val"
                }
            )
        )
        _same(stage["images"], sum(counts.values()), f"position {stage_name} exposures")
        _integer(stage["batches"], "position stage batches", 1, stage["images"])
        observed = _object(stage["samples"], "position observed sample inventory")
        if set(observed) != set(counts):
            raise ValueError("position stage did not observe its exact assigned variants")
        by_image = {v["image"]: v for v in derived["variants"]}
        for name, count in counts.items():
            sample = by_image[name]
            _same(
                observed[name],
                {
                    **{k: sample[k] for k in _IDENTITY_FIELDS},
                    **{
                        k: sample[k]
                        for k in ("base_sample_id", "variant_id", "slot_id", "image_sha256")
                    },
                    "rgb_sha256": sample["image_rgb_sha256"],
                    "float32_chw_sha256": sample["float32_tensor_sha256"],
                    "observations": count,
                },
                f"position {stage_name} actual variant",
            )
    rows = pipeline["training_schedule"]
    if not isinstance(rows, list) or len(rows) != stages["train"]["batches"]:
        raise ValueError("position measured training batch schedule is incomplete")
    _same(
        pipeline["model_entry_training_schedule"],
        rows,
        "position preprocessing and actual forward schedule",
    )
    seen: dict[int, set[str]] = {}
    batch_numbers: Counter[int] = Counter()
    counted: Counter[str] = Counter()
    for global_index, raw in enumerate(rows):
        row = _object(raw, "position training schedule row")
        if set(row) != _ROW_FIELDS:
            raise ValueError("position schedule row fields differ")
        epoch = _integer(row["epoch_index"], "position epoch", 0, epochs - 1)
        if epoch not in {0 if not seen else max(seen), 0 if not seen else max(seen) + 1}:
            raise ValueError("position schedule epoch order differs")
        base_ids = row["base_sample_ids"]
        if (
            not isinstance(base_ids, list)
            or not 1 <= len(base_ids) <= 64
            or any(not isinstance(b, str) or b not in train_ids for b in base_ids)
            or len(set(base_ids)) != len(base_ids)
            or set(base_ids) & seen.setdefault(epoch, set())
        ):
            raise ValueError("position schedule repeats, omits or changes a training base")
        slots = [position_slot(b, epoch) for b in base_ids]
        selected = [variants[(b, slot)] for b, slot in zip(base_ids, slots, strict=True)]
        desired = {
            "epoch_index": epoch,
            "batch_index": batch_numbers[epoch],
            "global_batch_index": global_index,
            "optimizer_updates_before": global_index,
            "base_sample_ids": base_ids,
            "slot_ids": slots,
            "variant_sample_ids": [v["sample_id"] for v in selected],
            "image_sha256s": [v["image_sha256"] for v in selected],
            "float32_chw_sha256s": [v["float32_tensor_sha256"] for v in selected],
            **_target_hashes(selected),
        }
        _same(row, desired, "position measured schedule and complete loss targets")
        seen[epoch].update(base_ids)
        batch_numbers[epoch] += 1
        counted.update(v["image"] for v in selected)
    if set(seen) != set(range(epochs)) or any(s != set(train_ids) for s in seen.values()):
        raise ValueError("position schedule did not consume each base once in every epoch")
    _same(dict(counted), dict(expected_counts), "position schedule and stage exposure counts")
    _same(
        pipeline["training_base_batch_order_sha256"],
        _sha(
            canonical_json(
                [
                    {"epoch_index": r["epoch_index"], "base_sample_ids": r["base_sample_ids"]}
                    for r in rows
                ]
            ).encode()
        ),
        "position observed base batch order digest",
    )
    return pipeline


def validate_position_progress(
    pipeline: dict[str, Any],
    progress: dict[str, Any],
    settings: dict[str, Any],
    derived: dict[str, Any],
) -> None:
    """Bind the complete native schedule to observed optimizer/EMA updates."""
    batch = settings["batch"]
    _same(settings["nominal_batch_size"], batch, "position one-step batch budget")
    _same(progress["accumulate"], 1, "position accumulation")
    effective_batch = min(batch, derived["split_frames"]["train"])
    batches = (derived["split_frames"]["train"] + effective_batch - 1) // effective_batch
    _same(progress["loader_batch_size"], effective_batch, "position native batch size")
    _same(progress["batches_per_epoch"], batches, "position base batch count")
    _same(progress["optimizer_steps"], batches * settings["epochs"], "position actual updates")
    for row in pipeline["training_schedule"]:
        desired_size = min(
            effective_batch, derived["split_frames"]["train"] - row["batch_index"] * effective_batch
        )
        _same(len(row["base_sample_ids"]), desired_size, "position batch boundary")
    for row in progress["epochs"]:
        _same(row["optimizer_steps"], batches, "position per-epoch actual updates")
