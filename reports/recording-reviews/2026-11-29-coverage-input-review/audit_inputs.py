"""Independently rederive every fixed-canvas input from original video/annotations.

Only Pillow, NumPy and PyAV data decoding are used. Project modules and model
runtimes are forbidden imports. Existing files are read-only; this directory
receives a new audit result. This does not reassess annotation semantics.
"""

from __future__ import annotations

import argparse
import builtins
import hashlib
import io
import json
import math
import traceback
from collections import Counter, defaultdict
from datetime import UTC, datetime
from fractions import Fraction
from importlib.metadata import version
from pathlib import Path

REPO = COLLECTION = PREPARATION = DERIVED = OUT = REPORT = None
BASE_COLLECTION = BASE_CANVAS = None
SOURCE_FILES = {}
SOURCE_I = "274efc91aa9bb0d63d0c3546bc2ef1810189ccabe9bb217a7f22ef6e9c901d8f"
SOURCE_II = "dd4ccde5c8c05bcfda4823c8b4b818b52b35e56e000694ecdefde90dccc33040"
EXPECTED_COLLECTION = EXPECTED_ASSIGNMENT = EXPECTED_DERIVED = None
OLD_PROTOCOL = None
OLD_PROTOCOL_SHA = "6cf09476f4281c6090c807441361868531e3b8d067e29eda50a4affe5e70f725"
APPROVAL_SHA = "f99872544c7ba08b23c3c890f21da44e10b53a858b12dbdc59d3483eb48b3189"
PRODUCTION_RECEIPT_SHA = "771882be5bc932c09c846540c78eb1e6809e608db8f0dd1fa12c033f148dd45c"
ASSEMBLY_RECEIPT_SHA = "dcd429e278e7a8ce98d9f7efbc5bea500b28e164249461854ed224ad55c895ff"
OLD_ORACLE_SHA = "585d8b5f0fd23c62031eaf9b2b4c416bf103c2c6decc1e395e14db48b3ee9046"
CLASSES = ("player", "actor_caption")
seen_files = {}
checks = 0
import_attempts = []
original_import = builtins.__import__


def guarded_import(name, *args, **kwargs):
    if name.split(".")[0] in {"maple_vision", "torch", "ultralytics", "onnx", "onnxruntime"}:
        import_attempts.append(name)
        raise AssertionError("independent oracle attempted forbidden import: " + name)
    return original_import(name, *args, **kwargs)


builtins.__import__ = guarded_import
import av  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402


def require(condition, description):
    global checks
    checks += 1
    if not condition:
        raise AssertionError(description)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def path_in(root, relative):
    path = Path(relative)
    require(not path.is_absolute() and ".." not in path.parts, "relative input path")
    target = root / path
    require(target.resolve().is_relative_to(root.resolve()), "path must stay in bound root")
    for item in (target, *target.parents):
        require(not item.is_symlink() and not item.is_junction(), "no linked source path")
    return target


def raw(path):
    require(path.is_file() and not path.is_symlink(), f"regular file: {path}")
    data = path.read_bytes()
    digest = sha(data)
    key = str(path)
    require(
        key not in seen_files or seen_files[key] == digest, f"input changed while reading: {path}"
    )
    seen_files[key] = digest
    return data


def document(path):
    return json.loads(
        raw(path), parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value))
    )


def inventory(root):
    result = {}
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink() and not path.is_junction(), "no linked inventory entry")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = sha(raw(path))
    return result


def original_video_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def pil_rgb(data):
    with Image.open(io.BytesIO(data)) as image:
        require(image.format == "PNG" and image.mode == "RGB", "strict original RGB PNG")
        image.load()
        return image.copy()


def near(actual, expected, tolerance, label):
    require(len(actual) == len(expected), label + " dimensions")
    error = max(
        (abs(float(a) - float(b)) for a, b in zip(actual, expected, strict=True)), default=0.0
    )
    require(all(math.isfinite(float(value)) for value in actual) and error <= tolerance, label)
    return error


def public_read_inventory():
    result = {}
    roots = (
        (COLLECTION, "collection"),
        (DERIVED, "canvas-inputs"),
        (BASE_COLLECTION, "closed-collection"),
        (BASE_CANVAS, "closed-canvas-inputs"),
        (PREPARATION, "v4-preparation"),
        (REPO, "repository"),
    )
    for filename, digest in seen_files.items():
        path = Path(filename)
        for root, prefix in roots:
            if path.is_relative_to(root):
                result[prefix + "/" + path.relative_to(root).as_posix()] = digest
                break
        else:
            raise AssertionError("read file outside explicitly bound input roots")
    return result


def main():
    require(not REPORT.exists(), "do not overwrite an independent review")
    started = datetime.now(UTC).isoformat()
    source_inventory = inventory(COLLECTION)
    derived_inventory = inventory(DERIVED)
    collection = document(COLLECTION / "manifest.json")
    assignment = document(COLLECTION / "assignment.json")
    derived = document(DERIVED / "manifest.json")
    receipt = document(PREPARATION / "canonical-input-receipt.json")
    assembly = document(PREPARATION / "data-assembly-receipt.json")
    production_receipt = document(PREPARATION / "production-reference-receipt.json")
    require(
        sha(raw(PREPARATION / "data-assembly-receipt.json")) == ASSEMBLY_RECEIPT_SHA,
        "notified append-only data assembly receipt bytes",
    )
    require(
        sha(raw(PREPARATION / "production-reference-receipt.json")) == PRODUCTION_RECEIPT_SHA,
        "notified production reference receipt bytes",
    )
    require(
        derived_inventory["manifest.json"] == EXPECTED_DERIVED, "notified canvas manifest bytes"
    )
    approval_file = PREPARATION / "root-review/final-roi-review.json"
    require(sha(raw(approval_file)) == APPROVAL_SHA, "root approved final ROI review bytes")
    approval = document(approval_file)
    require(
        approval["kind"] == "completed_two_reviewer_roi_annotation_review"
        and approval["approved_for_source_bound_production_annotations"] is True
        and approval["source_sha256"] == SOURCE_I
        and approval["model_predictions_used_for_annotations"] is False,
        "actual human approval scope",
    )
    approved = {
        (row["source_sequence"], tuple(row["region"])): row for row in approval["approved_views"]
    }
    require(
        len(approved) == len(approval["approved_views"]) == 8, "exact eight approved new ROI views"
    )
    revision_counts = Counter()
    for row in approval["approved_views"]:
        require(
            sha(raw(path_in(PREPARATION, row["approved_draft_path"])))
            == row["approved_draft_sha256"],
            "exact approved draft bytes; no newer unapproved revision",
        )
        revision_counts["v2" if "/second-revision/" in row["approved_draft_path"] else "v1"] += 1
    require(dict(revision_counts) == {"v1": 6, "v2": 2}, "six v1 and two v2 approved drafts")
    production_by_id = {row["reference_id"]: row for row in production_receipt["new_references"]}
    require(
        len(production_by_id) == 8 and production_receipt["approval_sha256"] == APPROVAL_SHA,
        "production receipt binds all eight approved references",
    )
    approval_mapping = []
    require(source_inventory["manifest.json"] == EXPECTED_COLLECTION, "notified new collection")
    require(
        source_inventory["assignment.json"] == EXPECTED_ASSIGNMENT,
        "notified append-only assignment",
    )
    require(sha(raw(OLD_PROTOCOL)) == OLD_PROTOCOL_SHA, "closed original protocol bytes")
    old_protocol = document(OLD_PROTOCOL)
    original_entries = {row["reference_id"]: row for row in old_protocol["references"]}
    require(len(original_entries) == 17, "closed selected reference inventory")
    old_collection = document(BASE_COLLECTION / "manifest.json")
    old_assignment = document(BASE_COLLECTION / "assignment.json")
    old_canvas = document(BASE_CANVAS / "manifest.json")
    require(
        sha(raw(BASE_COLLECTION / "manifest.json"))
        == old_protocol["collection"]["manifest_sha256"],
        "exact closed v3 collection bytes",
    )
    require(
        sha(raw(BASE_COLLECTION / "assignment.json"))
        == old_protocol["collection"]["assignment_sha256"],
        "exact closed v3 assignment bytes",
    )
    require(
        sha(raw(BASE_CANVAS / "manifest.json"))
        == old_protocol["collection"]["canonical_input_manifest_sha256"],
        "exact closed v3 canonical input bytes",
    )
    old_references = {row["reference_id"]: row for row in old_collection["references"]}
    old_specs = {row["reference_id"]: row for row in old_assignment["references"]}
    old_selections = {row["reference_id"]: row for row in old_assignment["selections"]}
    require(len(old_references) == 19, "all nineteen closed reference metadata entries")
    require(
        {rid for rid, row in old_selections.items() if not row["source_sequences"]}
        == {"forest_i_000480", "forest_i_001200"},
        "exact two old omitted references",
    )
    require(
        canonical(collection["omitted_frames"]) == canonical(old_collection["omitted_frames"]),
        "all original omitted rows and reasons remain byte-content identical",
    )
    require(
        canonical(assignment["source_groups"]) == canonical(old_assignment["source_groups"]),
        "original source-group allocation unchanged",
    )
    require(
        derived["source_collection_manifest_sha256"] == EXPECTED_COLLECTION,
        "derived collection binding",
    )
    require(derived["assignment_sha256"] == EXPECTED_ASSIGNMENT, "derived assignment binding")
    require(
        derived["contract"] == "project_canvas320_v1" and derived["image_size"] == 512,
        "explicit canvas contract",
    )
    for key in (
        "references",
        "source_groups",
        "statistics",
        "omitted_frames",
        "classes",
        "split_unit",
        "scope",
    ):
        require(
            canonical(derived[key]) == canonical(collection[key]),
            "preserved collection metadata: " + key,
        )
    require(
        collection["independent_session_evaluation"] is False, "development sources remain exposed"
    )
    require(
        receipt["validated"] is True and receipt["independent_session_evaluation"] is False,
        "receipt scope",
    )
    receipt_fields = {
        "validated",
        "manifest_sha256",
        "frames",
        "split_frames",
        "class_counts",
        "omitted_canonical_views_materialized",
        "independent_session_evaluation",
    }
    require(
        canonical({k: v for k, v in receipt.items() if k not in receipt_fields})
        == canonical(derived),
        "receipt exactly wraps saved manifest",
    )
    require(
        receipt["manifest_sha256"] == derived_inventory["manifest.json"],
        "receipt binds exact derived manifest bytes",
    )
    require(receipt["omitted_canonical_views_materialized"] is False, "no omitted views added")
    require(
        assembly["collection_manifest_sha256"] == EXPECTED_COLLECTION
        and assembly["canvas_manifest_sha256"] == EXPECTED_DERIVED
        and assembly["assignment_sha256"] == EXPECTED_ASSIGNMENT
        and assembly["production_reference_receipt_sha256"] == PRODUCTION_RECEIPT_SHA
        and assembly["approval_sha256"] == APPROVAL_SHA
        and assembly["passed"] is True,
        "assembly receipt identity and scope",
    )
    collection_validation = document(PREPARATION / "collection-validation.json")
    canonical_validation = document(PREPARATION / "canonical-input-validation.json")
    require(
        collection_validation["validated"] is True
        and collection_validation["manifest_sha256"] == EXPECTED_COLLECTION,
        "collection validation receipt bound to actual new manifest",
    )
    require(
        canonical(canonical_validation) == canonical(receipt),
        "create and validation canvas receipts agree",
    )
    spec = derived["input_spec"]
    fixed_spec = {
        "source_canvas_width": 320,
        "source_canvas_height": 320,
        "model_input_width": 512,
        "model_input_height": 512,
        "source_pixel_scale": [1, 1],
        "padding_rgb": [114, 114, 114],
        "outside_region_observed": False,
        "padding_source": "synthetic_constant_only",
        "resize": "pillow_bilinear_once",
        "effective_scale_numerator": 8,
        "effective_scale_denominator": 5,
        "label_source": "immutable_original_integer_annotations",
    }
    for key, value in fixed_spec.items():
        require(canonical(spec[key]) == canonical(value), "declared fixed spec: " + key)
    require(
        document(DERIVED / "data.yaml")
        == {"names": list(CLASSES), "path": ".", "train": "images/train", "val": "images/val"},
        "derived data paths",
    )
    require(derived["data_yaml_sha256"] == derived_inventory["data.yaml"], "derived YAML hash")
    require(collection["data_yaml_sha256"] == source_inventory["data.yaml"], "source YAML hash")
    for name, digest in derived["implementation_sha256"].items():
        require(
            sha(raw(path_in(REPO / "src/maple_vision", name))) == digest,
            "materializer implementation bytes: " + name,
        )
    require(
        derived["dependencies"] == {name: version(name) for name in ("Pillow", "numpy")},
        "pixel dependency versions",
    )

    references = {row["reference_id"]: row for row in collection["references"]}
    registered = {row["reference_id"]: row for row in assignment["references"]}
    selections = {
        row["reference_id"]: set(row["source_sequences"]) for row in assignment["selections"]
    }
    require(
        len(references) == len(registered) == len(selections) == 27,
        "nineteen old plus eight approved references",
    )
    require(
        len(assignment["references"]) == 27 and len(assignment["selections"]) == 27,
        "no duplicate assignment reference or selection aliases",
    )
    require(
        set(references) == set(registered) == set(selections)
        and set(old_references) < set(references),
        "exact new/old reference inventory",
    )
    require(
        set(production_by_id) == set(references) - set(old_references),
        "only approved references were added",
    )
    selection_rows = {row["reference_id"]: row for row in assignment["selections"]}
    for rid in old_references:
        require(
            canonical(references[rid]) == canonical(old_references[rid])
            and canonical(registered[rid]) == canonical(old_specs[rid])
            and canonical(selection_rows[rid]) == canonical(old_selections[rid]),
            "unchanged old reference specification and selected/omitted state: " + rid,
        )
        for field in ("source_manifest", "annotations"):
            require(
                raw(path_in(COLLECTION, references[rid][field]))
                == raw(path_in(BASE_COLLECTION, old_references[rid][field])),
                "old raw annotation/source manifest byte preservation: " + rid + "/" + field,
            )
    manifests, annotations, frame_rows, annotated_pairs = {}, {}, {}, set()
    all_roi_keys = set()
    by_video = defaultdict(dict)
    source_images = {}
    for rid, reference in references.items():
        source_bytes = raw(path_in(COLLECTION, reference["source_manifest"]))
        annotation_bytes = raw(path_in(COLLECTION, reference["annotations"]))
        require(
            sha(source_bytes)
            == reference["source_manifest_file_sha256"]
            == registered[rid]["source_manifest_file_sha256"],
            "reference source file binding: " + rid,
        )
        require(
            sha(annotation_bytes)
            == reference["annotations_sha256"]
            == registered[rid]["annotations_sha256"],
            "reference original annotation bytes: " + rid,
        )
        manifest, annotation = json.loads(source_bytes), json.loads(annotation_bytes)
        if rid in original_entries:
            entry = original_entries[rid]
            for key, expected_bytes in (
                ("source_manifest", source_bytes),
                ("annotations", annotation_bytes),
            ):
                original = raw(path_in(REPO, entry[key]["path"]))
                require(
                    original == expected_bytes and sha(original) == entry[key]["sha256"],
                    "unchanged original registered reference: " + rid + "/" + key,
                )
            # The target oracle consumes the original registered annotation bytes.
            annotation = json.loads(raw(path_in(REPO, entry["annotations"]["path"])))
        manifest_hash = sha(canonical(manifest).encode())
        require(
            manifest_hash == reference["source_manifest_sha256"] == annotation["manifest_sha256"],
            "canonical source manifest identity: " + rid,
        )
        for key in ("session_id", "source_sha256"):
            require(
                reference[key] == registered[rid][key] == manifest[key] == annotation[key],
                "original source identity: " + rid + "/" + key,
            )
        require(
            reference["previous_use"] == registered[rid]["previous_use"],
            "prior exposure history retained",
        )
        require(
            manifest["source_kind"] == "mp4"
            and manifest["source_hash_basis"] == "mp4_file"
            and manifest["timebase"] == "video_presentation_ticks",
            "original MP4/PTS identity, no PNG alias",
        )
        require(manifest["source_sha256"] in SOURCE_FILES, "only the two frozen original videos")
        require(annotation["region"] == reference["region"], "unchanged reviewed ROI")
        rows = {row["source_sequence"]: row for row in annotation["frames"]}
        require(len(rows) == len(annotation["frames"]), "unique original annotation rows")
        require(selections[rid] <= rows.keys(), "assignment selects only existing reference rows")
        for sequence in rows:
            identity = (manifest["source_sha256"], sequence, tuple(annotation["region"]))
            require(
                identity not in all_roi_keys,
                "same original video/frame/ROI cannot be a new reference alias",
            )
            all_roi_keys.add(identity)
        if rid in production_by_id:
            require(
                len(rows) == 1 and manifest["source_sha256"] == SOURCE_I,
                "new references are one-frame source I only",
            )
            sequence = next(iter(rows))
            current = rows[sequence]
            approved_row = approved[(sequence, tuple(annotation["region"]))]
            materialized = production_by_id[rid]
            require(
                current["frame_rgb_sha256"] == approved_row["source_rgb_sha256"]
                and canonical(current["objects"]) == canonical(approved_row["objects"])
                and canonical(current["complete_classes"])
                == canonical(approved_row["approved_complete_classes_for_this_roi_only"])
                and current["split"] == approved_row["approved_split"] == "train"
                and current["associations"] == approved_row["associations"] == []
                and current["association_coverage"]
                == approved_row["association_coverage"]
                == "partial",
                "production annotations exactly reflect final human-approved ROI objects and scope",
            )
            require(
                materialized["approved_draft_path"] == approved_row["approved_draft_path"]
                and materialized["approved_draft_sha256"] == approved_row["approved_draft_sha256"]
                and materialized["specification"] == registered[rid]
                and raw(path_in(PREPARATION, materialized["annotations_relative_to_v4"]))
                == annotation_bytes
                and raw(path_in(PREPARATION, materialized["source_manifest_relative_to_v4"]))
                == source_bytes,
                "production receipt binds exact original annotations and source manifest",
            )
            require(selections[rid] == {sequence}, "each approved new ROI selected exactly once")
            approval_mapping.append(
                {
                    "reference_id": rid,
                    "draft_id": approved_row["draft_id"],
                    "approved_draft_path": approved_row["approved_draft_path"],
                    "approved_draft_sha256": approved_row["approved_draft_sha256"],
                    "production_annotations_sha256": sha(annotation_bytes),
                    "source_manifest_file_sha256": sha(source_bytes),
                    "source_sequence": sequence,
                    "source_rgb_sha256": current["frame_rgb_sha256"],
                    "region": annotation["region"],
                    "objects_equal_to_approved": True,
                    "associations": [],
                    "association_coverage": "partial",
                }
            )
        clock = Fraction(
            manifest["video_clock"]["numerator"], manifest["video_clock"]["denominator"]
        )
        require(len(manifest["frames"]) == manifest["frame_count"], "source window frame inventory")
        for local, declared_frame in enumerate(manifest["frames"]):
            sequence = manifest.get("source_start_frame", 0) + local
            require(
                declared_frame["sequence"] == local
                and declared_frame["source_name"] == f"video-frame-{sequence:06}",
                "all source metadata keeps absolute frame identity",
            )
            require(
                declared_frame["timestamp_ms"]
                == round((declared_frame["pts"] - manifest["frames"][0]["pts"]) * clock * 1000),
                "every declared source timestamp derives from original PTS",
            )
            wanted = {
                "pts": declared_frame["pts"],
                "clock": clock,
                "stream_index": manifest["video_clock"]["stream_index"],
                "size": (manifest["width"], manifest["height"]),
                "rgb_sha256": declared_frame["rgb_sha256"],
            }
            previous = by_video[manifest["source_sha256"]].get(sequence)
            require(
                previous is None or previous == wanted,
                "all overlapping source-frame declarations agree",
            )
            by_video[manifest["source_sha256"]][sequence] = wanted
        annotated_pairs.update((rid, seq) for seq in rows)
        manifests[rid], annotations[rid], frame_rows[rid] = manifest, annotation, rows

    source_samples = {row["sample_id"]: row for row in collection["samples"]}
    samples = {row["sample_id"]: row for row in derived["samples"]}
    require(
        len(source_samples) == len(samples) == 32 and source_samples.keys() == samples.keys(),
        "exact thirty-two selected sample identities",
    )
    require(
        {(row["reference_id"], row["source_sequence"]) for row in samples.values()}
        == {(rid, seq) for rid, seqs in selections.items() for seq in seqs},
        "exact assignment selection set",
    )
    selected_pairs = {(row["reference_id"], row["source_sequence"]) for row in samples.values()}
    omitted_pairs = {
        (row["reference_id"], row["source_sequence"]) for row in collection["omitted_frames"]
    }
    require(
        not selected_pairs & omitted_pairs and selected_pairs | omitted_pairs == annotated_pairs,
        "all original annotation rows remain selected or explicitly omitted",
    )
    require(len(omitted_pairs) == 53, "all fifty-three omitted rows remain omitted")
    require(
        len({row["reference_id"] for row in samples.values()}) == 25,
        "exact selected reference count",
    )
    old_source_samples = {row["sample_id"]: row for row in old_collection["samples"]}
    old_derived_samples = {row["sample_id"]: row for row in old_canvas["samples"]}
    require(
        len(old_source_samples) == len(old_derived_samples) == 24, "closed selected view inventory"
    )
    for sid, previous in old_source_samples.items():
        require(
            source_samples[sid] == previous and samples[sid] == old_derived_samples[sid],
            "all old sample metadata preserved exactly",
        )
        for field in ("source_image", "image", "label"):
            require(
                raw(path_in(COLLECTION, previous[field]))
                == raw(path_in(BASE_COLLECTION, previous[field])),
                "old raw source/crop/label bytes preserved",
            )
        for field in ("image", "label"):
            require(
                raw(path_in(DERIVED, samples[sid][field]))
                == raw(path_in(BASE_CANVAS, old_derived_samples[sid][field])),
                "old canonical image/label bytes preserved",
            )
    grouped = {row["group_id"]: row for row in assignment["source_groups"]}
    require(
        assignment["source_groups"] == collection["source_groups"],
        "immutable source group assignment",
    )
    results = []
    target_counts = {split: Counter() for split in ("train", "val")}
    view_counts, historical, associations = Counter(), Counter(), defaultdict(Counter)
    pair_counts = defaultdict(Counter)
    maximum_errors = Counter()
    view_categories = Counter()
    empty_label_files = []
    expected_files = {"manifest.json", "data.yaml"}
    for sid, sample in samples.items():
        source = source_samples[sid]
        rid, sequence = sample["reference_id"], sample["source_sequence"]
        annotation, manifest = frame_rows[rid][sequence], manifests[rid]
        for key in (
            "sample_id",
            "reference_id",
            "source_sha256",
            "session_id",
            "source_sequence",
            "region",
            "group_id",
            "original_split",
            "split",
            "source_image",
            "source_image_sha256",
            "source_rgb_sha256",
            "objects",
            "class_counts",
        ):
            require(
                canonical(sample[key]) == canonical(source[key]),
                "preserved sample identity: " + sid + "/" + key,
            )
        require(sample["original_split"] == annotation["split"], "historical split preserved")
        require(
            sample["split"] == SOURCE_FILES[sample["source_sha256"]][1],
            "whole original MP4 stays in its assigned split",
        )
        group = grouped[sample["group_id"]]
        require(
            group["split"] == sample["split"]
            and sample["source_sha256"] in group["source_sha256s"],
            "source grouping matches sample",
        )
        require(
            set(annotation["complete_classes"]) == set(CLASSES),
            "both detection classes explicitly complete",
        )
        require(sample["region"] == annotations[rid]["region"], "original annotation ROI")
        full_bytes = raw(path_in(COLLECTION, sample["source_image"]))
        full = pil_rgb(full_bytes)
        require(full.size == (manifest["width"], manifest["height"]), "source image dimensions")
        require(sha(full_bytes) == sample["source_image_sha256"], "full original PNG bytes")
        require(
            sha(full.tobytes()) == sample["source_rgb_sha256"] == annotation["frame_rgb_sha256"],
            "full original RGB binding",
        )
        local = sequence - manifest.get("source_start_frame", 0)
        source_frame = manifest["frames"][local]
        require(
            source_frame["sequence"] == local
            and source_frame["source_name"] == f"video-frame-{sequence:06}",
            "absolute source vs local window sequence",
        )
        require(
            source_frame["sha256"] == sha(full_bytes)
            and source_frame["rgb_sha256"] == sha(full.tobytes()),
            "source manifest binds full original frame",
        )
        clock = Fraction(
            manifest["video_clock"]["numerator"], manifest["video_clock"]["denominator"]
        )
        relative_ms = round((source_frame["pts"] - manifest["frames"][0]["pts"]) * clock * 1000)
        require(
            source_frame["timestamp_ms"] == relative_ms,
            "window timestamp derived from original PTS",
        )
        source_images[(sample["source_sha256"], sequence)] = full.tobytes()
        require(
            by_video[sample["source_sha256"]][sequence]
            == {
                "pts": source_frame["pts"],
                "clock": clock,
                "stream_index": manifest["video_clock"]["stream_index"],
                "size": full.size,
                "rgb_sha256": sha(full.tobytes()),
            },
            "selected PNG agrees with all-window source metadata",
        )
        left, top, right, bottom = sample["region"]
        require(
            all(type(value) is int for value in sample["region"])
            and 0 <= left < right <= full.width
            and 0 <= top < bottom <= full.height,
            "strict in-bounds integer ROI",
        )
        width, height = right - left, bottom - top
        require(
            1 <= width <= 320 and 1 <= height <= 320,
            "every selected ROI fits without rescaling or truncating",
        )
        crop = full.crop((left, top, right, bottom))
        saved_crop_bytes = raw(path_in(COLLECTION, sample["source_crop"]))
        saved_crop = pil_rgb(saved_crop_bytes)
        require(
            saved_crop.size == crop.size and saved_crop.tobytes() == crop.tobytes(),
            "source crop independently reconstructed from full frame",
        )
        require(
            sample["source_crop_sha256"] == sha(saved_crop_bytes)
            and sample["source_crop_rgb_sha256"] == sha(crop.tobytes()),
            "source crop hashes",
        )
        pad_left, pad_top = (320 - width) // 2, (320 - height) // 2
        # Independent oracle: one native-size crop pasted into a constant canvas,
        # then exactly one BILINEAR operation. No project preprocessing imports.
        canvas = Image.new("RGB", (320, 320), (114, 114, 114))
        canvas.paste(crop, (pad_left, pad_top))
        expected = canvas.resize((512, 512), Image.Resampling.BILINEAR)
        png_bytes = raw(path_in(DERIVED, sample["image"]))
        actual = pil_rgb(png_bytes)
        require(
            actual.size == (512, 512) and actual.tobytes() == expected.tobytes(),
            "all derived PNG pixels equal independent single-resize oracle",
        )
        require(sample["canvas_rgb_sha256"] == sha(canvas.tobytes()), "native 320 canvas hash")
        require(
            sample["image_rgb_sha256"] == sha(expected.tobytes())
            and sample["image_sha256"] == sha(png_bytes),
            "derived RGB and PNG file hashes",
        )
        encoded = io.BytesIO()
        expected.save(encoded, format="PNG")
        require(png_bytes == encoded.getvalue(), "entire encoded PNG also matches independent save")
        transform = sample["transform"]
        integer_geometry = {
            "original_width": width,
            "original_height": height,
            "canvas_width": 320,
            "canvas_height": 320,
            "model_width": 512,
            "model_height": 512,
            "pad_left": pad_left,
            "pad_top": pad_top,
            "pad_right": 320 - width - pad_left,
            "pad_bottom": 320 - height - pad_top,
            "content_rect": [pad_left, pad_top, pad_left + width, pad_top + height],
            "outside_region_observed": False,
            "scale_numerator": 8,
            "scale_denominator": 5,
        }
        for key, value in integer_geometry.items():
            require(
                canonical(transform[key]) == canonical(value), "exact discrete geometry: " + key
            )
        near(
            [transform["effective_pad_x"], transform["effective_pad_y"]],
            [float(Fraction(pad_left * 8, 5)), float(Fraction(pad_top * 8, 5))],
            1e-12,
            "fractional effective padding",
        )
        near(
            transform["model_content_rect"],
            [float(Fraction(value * 8, 5)) for value in integer_geometry["content_rect"]],
            1e-12,
            "model content extent",
        )
        require(transform["scale_x"] == transform["scale_y"] == 1.6, "fixed 8/5 geometry scale")
        labels_bytes = raw(path_in(DERIVED, sample["label"]))
        lines = labels_bytes.decode().splitlines()
        require(sha(labels_bytes) == sample["label_sha256"], "saved label hash")
        require(
            len(lines) == len(annotation["objects"]) == len(sample["targets"]) == sample["objects"],
            "all original objects appear exactly once",
        )
        numeric_rows, exact_serialized = [], []
        for obj, target, line in zip(annotation["objects"], sample["targets"], lines, strict=True):
            x1, y1, x2, y2 = obj["bbox"]
            require(
                all(type(value) is int for value in obj["bbox"])
                and left <= x1 < x2 <= right
                and top <= y1 < y2 <= bottom,
                "original integer bbox inside reviewed ROI",
            )
            class_index = CLASSES.index(obj["class_id"])
            require(
                target["class_id"] == obj["class_id"]
                and target["object_id"] == obj["object_id"]
                and type(target["class_index"]) is int
                and target["class_index"] == class_index,
                "original target class and object identity",
            )
            require(target["source_bbox"] == obj["bbox"], "target uses original integer bbox")
            corners = [
                float(Fraction(value * 8, 5))
                for value in (
                    x1 - left + pad_left,
                    y1 - top + pad_top,
                    x2 - left + pad_left,
                    y2 - top + pad_top,
                )
            ]
            # Algebraically independent rational form, not rounded canonical labels.
            normalized = [
                float(Fraction(x1 + x2 - 2 * left + 2 * pad_left, 640)),
                float(Fraction(y1 + y2 - 2 * top + 2 * pad_top, 640)),
                float(Fraction(x2 - x1, 320)),
                float(Fraction(y2 - y1, 320)),
            ]
            maximum_errors["canonical_bbox"] = max(
                maximum_errors["canonical_bbox"],
                near(target["canonical_bbox"], corners, 1e-12, "rational original-to-model bbox"),
            )
            maximum_errors["normalized_xywh"] = max(
                maximum_errors["normalized_xywh"],
                near(target["normalized_xywh"], normalized, 2e-15, "rational normalized target"),
            )
            fields = line.split()
            require(
                len(fields) == 5 and fields[0] == str(class_index), "YOLO class token and row shape"
            )
            numeric = [float(value) for value in fields[1:]]
            maximum_errors["label_values"] = max(
                maximum_errors["label_values"],
                near(numeric, normalized, 2e-15, "saved normalized label vs original annotation"),
            )
            require(
                numeric == target["normalized_xywh"], "label serialization roundtrips saved floats"
            )
            exact_serialized.append(
                str(class_index)
                + " "
                + " ".join(format(value, ".17g") for value in target["normalized_xywh"])
            )
            back = [
                target["canonical_bbox"][i] * 5 / 8
                - (pad_left if i % 2 == 0 else pad_top)
                + (left if i % 2 == 0 else top)
                for i in range(4)
            ]
            maximum_errors["inverse_source_bbox"] = max(
                maximum_errors["inverse_source_bbox"],
                near(back, obj["bbox"], 1e-12, "inverse coordinate reconstruction"),
            )
            target_counts[sample["split"]][obj["class_id"]] += 1
            numeric_rows.append(
                {
                    "object_id": obj["object_id"],
                    "class_id": obj["class_id"],
                    "source_bbox": obj["bbox"],
                    "rational_model_bbox": corners,
                    "rational_normalized_xywh": normalized,
                }
            )
        expected_label_bytes = (
            ("\n".join(exact_serialized) + "\n").encode() if exact_serialized else b""
        )
        require(
            labels_bytes == expected_label_bytes,
            "exact .17g labels, or strictly zero bytes when empty",
        )
        raw_labels = raw(path_in(COLLECTION, source["label"]))
        require(sha(raw_labels) == source["label_sha256"], "source crop label byte hash")
        class_counts = Counter(obj["class_id"] for obj in annotation["objects"])
        require(
            sample["class_counts"] == {name: class_counts[name] for name in CLASSES},
            "actual per-view class counts",
        )
        category = (
            "empty"
            if not annotation["objects"]
            else "body_only"
            if class_counts["player"] and not class_counts["actor_caption"]
            else "caption_only"
            if class_counts["actor_caption"] and not class_counts["player"]
            else "both"
        )
        view_categories[category] += 1
        if not annotation["objects"]:
            require(
                raw_labels == labels_bytes == b"",
                "raw and canonical empty labels are exactly zero bytes",
            )
            empty_label_files.append(
                {
                    "reference_id": rid,
                    "source_label": source["label"],
                    "canonical_label": sample["label"],
                    "bytes": 0,
                    "sha256": sha(b""),
                }
            )
        coverage = annotation["association_coverage"]
        associations[sample["split"]][coverage] += 1
        pair_counts[sample["split"]][coverage] += len(annotation["associations"])
        historical[annotation["split"]] += 1
        view_counts[sample["split"]] += 1
        expected_files.update((sample["image"], sample["label"]))
        results.append(
            {
                "sample_id": sid,
                "reference_id": rid,
                "source_sha256": sample["source_sha256"],
                "source_sequence": sequence,
                "window_local_sequence": local,
                "pts": source_frame["pts"],
                "video_time_base": str(clock),
                "source_timestamp_ms": round(source_frame["pts"] * clock * 1000),
                "window_timestamp_ms": source_frame["timestamp_ms"],
                "split": sample["split"],
                "original_split": annotation["split"],
                "region": sample["region"],
                "native_roi_size": [width, height],
                "source_canvas_padding_ltrb": [
                    pad_left,
                    pad_top,
                    320 - width - pad_left,
                    320 - height - pad_top,
                ],
                "effective_padding_xy": [
                    float(Fraction(pad_left * 8, 5)),
                    float(Fraction(pad_top * 8, 5)),
                ],
                "source_png_sha256": sha(full_bytes),
                "source_rgb_sha256": sha(full.tobytes()),
                "independent_canvas_rgb_sha256": sha(canvas.tobytes()),
                "independent_model_rgb_sha256": sha(expected.tobytes()),
                "derived_png_sha256": sha(png_bytes),
                "derived_label_sha256": sha(labels_bytes),
                "png_pixels_equal": True,
                "png_bytes_equal": True,
                "association_coverage_unchanged": coverage,
                "known_associations_unchanged": annotation["associations"],
                "targets": numeric_rows,
            }
        )
    require(
        set(derived_inventory) == expected_files,
        "exact derived inventory; no omitted or extra images",
    )
    require(dict(view_counts) == {"train": 22, "val": 10}, "actual source split counts")
    require(
        {key: dict(value) for key, value in target_counts.items()}
        == {
            "train": {"player": 27, "actor_caption": 25},
            "val": {"player": 20, "actor_caption": 22},
        },
        "actual original label class counts",
    )
    require(
        receipt["frames"] == 32
        and receipt["split_frames"] == dict(view_counts)
        and receipt["class_counts"] == {key: dict(value) for key, value in target_counts.items()},
        "materializer receipt count claims",
    )
    require(
        len(approval_mapping) == 8
        and view_categories["empty"] == 3
        and view_categories["body_only"] == 2,
        "actual new empty/body-only coverage counts",
    )
    require(
        assembly["roi_views"] == 32
        and assembly["selected_references"] == 25
        and assembly["references"] == 27
        and assembly["split_views"] == dict(view_counts)
        and assembly["class_counts"] == receipt["class_counts"],
        "independent arithmetic agrees with assembly counts",
    )
    require(len(source_images) == 31, "thirty-one physical source frames across thirty-two ROIs")
    require(
        dict(associations["train"]) == {"complete": 14, "partial": 8}
        and dict(associations["val"]) == {"complete": 7, "partial": 3}
        and pair_counts["train"]["complete"] == 21
        and pair_counts["train"]["partial"] == 0
        and pair_counts["val"]["complete"] == 10,
        "old complete pair denominators retained; all eight new pair frames stay partial",
    )
    train_hashes = {
        row["independent_model_rgb_sha256"] for row in results if row["split"] == "train"
    }
    val_hashes = {row["independent_model_rgb_sha256"] for row in results if row["split"] == "val"}
    require(not train_hashes & val_hashes, "no identical derived RGB crossing source splits")

    video_results = []
    for digest, wanted in by_video.items():
        path, split = SOURCE_FILES[digest]
        require(original_video_hash(path) == digest, "actual original MP4 byte hash")
        found, decoded = [], 0
        stream_indices = {row["stream_index"] for row in wanted.values()}
        require(len(stream_indices) == 1, "single original video stream")
        stream_index = stream_indices.pop()
        with av.open(str(path)) as container:
            stream = container.streams[stream_index]
            require(stream.type == "video", "bound stream is a video stream")
            for sequence, frame in enumerate(container.decode(stream)):
                decoded += 1
                if sequence in wanted:
                    row = wanted[sequence]
                    require(
                        frame.pts == row["pts"] and Fraction(frame.time_base) == row["clock"],
                        "fresh original decoder PTS/timebase",
                    )
                    pixels = frame.to_ndarray(format="rgb24")
                    require(
                        pixels.dtype == np.uint8 and pixels.shape == (frame.height, frame.width, 3),
                        "decoded RGB uint8 layout",
                    )
                    require(
                        (frame.width, frame.height) == row["size"]
                        and sha(pixels.tobytes()) == row["rgb_sha256"],
                        "fresh original MP4 decode equals every declared source RGB hash",
                    )
                    if (digest, sequence) in source_images:
                        require(
                            pixels.tobytes() == source_images[(digest, sequence)],
                            "fresh original decoder bytes equal selected full RGB PNG",
                        )
                    found.append(sequence)
                if sequence >= max(wanted):
                    break
        require(
            set(found) == set(wanted), "every selected source frame freshly rebound to original MP4"
        )
        require(original_video_hash(path) == digest, "original MP4 unchanged after decoding")
        video_results.append(
            {
                "source_role": "I" if digest == SOURCE_I else "II",
                "source_sha256": digest,
                "split": split,
                "stream_index": stream_index,
                "decoded_prefix_frames": decoded,
                "declared_unique_frames_compared": len(found),
                "selected_unique_frames_compared": sum(key[0] == digest for key in source_images),
                "source_sequences": found,
                "full_rgb_equal": True,
                "pts_equal": True,
                "original_file_unchanged": True,
            }
        )
        print(
            json.dumps(
                {
                    "source_sha256": digest,
                    "selected_original_frames_verified": len(found),
                    "decoded_prefix_frames": decoded,
                }
            ),
            flush=True,
        )
    require(inventory(COLLECTION) == source_inventory, "entire original collection unchanged")
    require(inventory(DERIVED) == derived_inventory, "entire new derived input tree unchanged")
    for filename, digest in list(seen_files.items()):
        require(
            sha(Path(filename).read_bytes()) == digest,
            "all metadata/reference/source bytes unchanged at completion",
        )
    require(not import_attempts, "no project preprocessing or model runtime imports")
    result = {
        "schema_version": 1,
        "kind": "independent_original_video_source_canvas_input_audit",
        "passed": True,
        "started_at": started,
        "completed_at": datetime.now(UTC).isoformat(),
        "checks_passed": checks,
        "source_collection_manifest_sha256": EXPECTED_COLLECTION,
        "assignment_sha256": EXPECTED_ASSIGNMENT,
        "canonical_input_manifest_sha256": derived_inventory["manifest.json"],
        "canonical_input_receipt_sha256": sha(
            (PREPARATION / "canonical-input-receipt.json").read_bytes()
        ),
        "data_assembly_receipt_sha256": ASSEMBLY_RECEIPT_SHA,
        "production_reference_receipt_sha256": PRODUCTION_RECEIPT_SHA,
        "root_final_review_sha256": APPROVAL_SHA,
        "approved_revision_counts": dict(revision_counts),
        "approved_new_reference_bindings": approval_mapping,
        "empty_label_files": empty_label_files,
        "view_categories": dict(view_categories),
        "physical_source_frames": len(source_images),
        "closed_v3_oracle_source_sha256": OLD_ORACLE_SHA,
        "original_protocol_sha256": OLD_PROTOCOL_SHA,
        "old_references_preserved": 19,
        "total_reference_metadata": 27,
        "selected_references": len({row["reference_id"] for row in results}),
        "views": len(results),
        "split_views": dict(view_counts),
        "objects": sum(sum(value.values()) for value in target_counts.values()),
        "class_counts": {key: dict(value) for key, value in target_counts.items()},
        "historical_selected_splits": dict(historical),
        "association_view_counts": {key: dict(value) for key, value in associations.items()},
        "known_pair_counts_by_coverage": {key: dict(value) for key, value in pair_counts.items()},
        "omitted_rows_unchanged": len(omitted_pairs),
        "model_pngs_compared": len(results),
        "label_files_compared": len(results),
        "model_rgb_pixels_compared": len(results) * 512 * 512,
        "model_rgb_channels_compared": len(results) * 512 * 512 * 3,
        "source_canvas_pixels_reconstructed": len(results) * 320 * 320,
        "rational_label_rows_checked": sum(sum(value.values()) for value in target_counts.values()),
        "coordinate_absolute_error_limits": {
            "canonical_bbox": 1e-12,
            "normalized_xywh": 2e-15,
            "inverse_source_bbox": 1e-12,
        },
        "maximum_observed_absolute_errors": dict(maximum_errors),
        "original_video_checks": video_results,
        "source_inventory": source_inventory,
        "derived_inventory": derived_inventory,
        "all_read_files_sha256": public_read_inventory(),
        "samples": results,
        "dependencies": {name: version(name) for name in ("Pillow", "numpy", "av")},
        "auditor_script_sha256": sha(Path(__file__).read_bytes()),
        "project_helper_calls": 0,
        "forbidden_import_attempts": import_attempts,
        "native_model_constructors": 0,
        "training_calls": 0,
        "export_calls": 0,
        "model_inference_calls": 0,
        "scoring_calls": 0,
        "new_semantic_annotation_review": False,
        "independent_holdout": False,
        "quality_improvement_claimed": False,
        "all_existing_inputs_unchanged": True,
    }
    with REPORT.open("x", encoding="utf-8") as output:
        output.write(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    print(
        json.dumps(
            {
                "path": str(REPORT),
                "sha256": sha(REPORT.read_bytes()),
                "checks_passed": checks,
                "views": len(results),
                "objects": result["objects"],
            }
        ),
        flush=True,
    )


def configure():
    global REPO, COLLECTION, PREPARATION, DERIVED, OUT, REPORT
    global BASE_COLLECTION, BASE_CANVAS, SOURCE_FILES, EXPECTED_COLLECTION, EXPECTED_ASSIGNMENT
    global EXPECTED_DERIVED, OLD_PROTOCOL
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--preparation", type=Path, required=True)
    parser.add_argument("--collection", type=Path, required=True)
    parser.add_argument("--canvas-inputs", type=Path, required=True)
    parser.add_argument("--base-collection", type=Path, required=True)
    parser.add_argument("--base-canvas-inputs", type=Path, required=True)
    parser.add_argument("--source-i-video", type=Path, required=True)
    parser.add_argument("--source-ii-video", type=Path, required=True)
    parser.add_argument("--expected-collection-sha256", required=True)
    parser.add_argument("--expected-assignment-sha256", required=True)
    parser.add_argument("--expected-canvas-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--materialization-notification-received", action="store_true")
    args = parser.parse_args()
    if not args.materialization_notification_received:
        parser.error("Wait for explicit completed materialization notification; no inputs audited")
    REPO, PREPARATION, COLLECTION, DERIVED, BASE_COLLECTION, BASE_CANVAS = (
        value.absolute()
        for value in (
            args.repository,
            args.preparation,
            args.collection,
            args.canvas_inputs,
            args.base_collection,
            args.base_canvas_inputs,
        )
    )
    REPORT = args.output.absolute()
    OUT = REPORT.parent
    require(
        OUT.is_dir() and not REPORT.exists(), "fresh explicit output in an existing audit directory"
    )
    require(
        not any(
            REPORT.is_relative_to(root)
            for root in (REPO, COLLECTION, DERIVED, BASE_COLLECTION, BASE_CANVAS)
        ),
        "output cannot enter repository or any frozen input tree",
    )
    SOURCE_FILES = {
        SOURCE_I: (args.source_i_video.absolute(), "train"),
        SOURCE_II: (args.source_ii_video.absolute(), "val"),
    }
    EXPECTED_COLLECTION = args.expected_collection_sha256
    EXPECTED_ASSIGNMENT = args.expected_assignment_sha256
    EXPECTED_DERIVED = args.expected_canvas_sha256
    require(
        all(
            len(value) == 64 and set(value) <= set("0123456789abcdef")
            for value in (EXPECTED_COLLECTION, EXPECTED_ASSIGNMENT, EXPECTED_DERIVED)
        ),
        "explicit expected input hashes",
    )
    OLD_PROTOCOL = (
        REPO
        / "reports/recording-collections/2026-11-29-fixed-source-canvas-v3/candidate-protocol.json"
    )


if __name__ == "__main__":
    configure()
    try:
        main()
    except BaseException as exc:
        failure = OUT / (
            "input-audit-failure-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + ".json"
        )
        with failure.open("x", encoding="utf-8") as output:
            output.write(
                json.dumps(
                    {
                        "passed": False,
                        "error": str(exc),
                        "traceback": traceback.format_exc(),
                        "checks_before_failure": checks,
                        "existing_inputs_written": False,
                        "forbidden_import_attempts": import_attempts,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
            )
        raise
