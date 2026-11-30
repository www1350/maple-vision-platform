"""Audit a reviewed, train-only semantic expansion without loading a model.

The earlier collection and every retained reference are immutable. Independent
position pixels/Fraction targets use the existing non-model oracle; the new
checks prevent an apparently complete negative crop from erasing a previously
reviewed player or caption. Semantic truth still needs original-pixel review.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from audit_recording_position_inputs import (
    CONTRACT,
    MAX_REPORT_BYTES,
    encoded,
    read,
    require_equal,
    sha,
    source_hashes,
)
from audit_recording_position_inputs import run as audit_position_inputs

from maple_vision.catalog import canonical_json
from maple_vision.local_files import publish_new
from maple_vision.recording_canvas_inputs import validate_collection_position_inputs
from maple_vision.recording_collection import validate_recording_collection
from maple_vision.recording_dataset import MAX_ANNOTATION_BYTES, _document, _new_destination

ROOT = Path(__file__).resolve().parents[1]
REVIEW_FIELDS = {
    "schema_version",
    "kind",
    "baseline_collection_manifest_sha256",
    "entries",
    "unchanged_validation",
    "independent_session_evaluation",
}
ENTRY_FIELDS = {
    "sample_id",
    "reference_id",
    "source_sha256",
    "source_sequence",
    "region",
    "annotations_sha256",
    "reviewer",
    "semantic_tags",
    "notes",
}


def document(path: Path) -> dict[str, Any]:
    return _document(read(path, MAX_ANNOTATION_BYTES), "semantic audit input")


def keyed(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    result = {row[key]: row for row in rows}
    if len(result) != len(rows):
        raise ValueError(f"duplicate semantic audit {key}")
    return result


def intersection(a: list[int], b: list[int]) -> tuple[int, int, int, int] | None:
    result = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return result if result[2] > result[0] and result[3] > result[1] else None


def check_expansion(baseline: Path, collection: Path, review_path: Path) -> dict[str, Any]:
    """Rebuild preservation evidence from both validated, self-contained collections."""
    old_receipt = validate_recording_collection(baseline)
    new_receipt = validate_recording_collection(collection)
    old, new = document(baseline / "manifest.json"), document(collection / "manifest.json")
    old_assignment = document(baseline / "assignment.json")
    assignment = document(collection / "assignment.json")
    review = document(review_path)
    if (
        set(review) != REVIEW_FIELDS
        or type(review["schema_version"]) is not int
        or review["schema_version"] != 1
        or review["kind"] != "recording_semantic_counterexample_review"
        or review["unchanged_validation"] is not True
        or review["independent_session_evaluation"] is not False
        or not isinstance(review["entries"], list)
        or not 1 <= len(review["entries"]) <= 64
    ):
        raise ValueError("invalid semantic review contract")
    require_equal(
        review["baseline_collection_manifest_sha256"],
        old_receipt["manifest_sha256"],
        "semantic baseline collection",
    )
    for key in (
        "classes",
        "scope",
        "split_unit",
        "independent_session_evaluation",
        "source_groups",
    ):
        require_equal(new[key], old[key], f"preserved collection {key}")
        require_equal(assignment[key], old_assignment[key], f"preserved assignment {key}")
    previous = keyed(old["samples"], "sample_id")
    current = keyed(new["samples"], "sample_id")
    if not previous.keys() < current.keys():
        raise ValueError("semantic expansion must retain every original sample and add new views")
    byte_checks = 0
    for identity, sample in previous.items():
        require_equal(current[identity], sample, "preserved original sample")
        for field in ("source_image", "image", "label"):
            if read(baseline / sample[field]) != read(collection / sample[field]):
                raise ValueError("semantic expansion changed retained original file bytes")
            byte_checks += 1
    old_refs = keyed(old["references"], "reference_id")
    refs = keyed(new["references"], "reference_id")
    for key in ("references", "selections"):
        new_rows = keyed(assignment[key], "reference_id")
        for row in old_assignment[key]:
            require_equal(new_rows.get(row["reference_id"]), row, f"preserved assignment {key}")
    for rid, reference in old_refs.items():
        require_equal(refs.get(rid), reference, "preserved complete reference")
        for key in ("annotations", "source_manifest", "dataset_manifest"):
            if reference[key] is not None:
                if read(baseline / reference[key]) != read(collection / reference[key]):
                    raise ValueError("semantic expansion changed original reference bytes")
                byte_checks += 1
    require_equal(
        [row for row in new["omitted_frames"] if row["reference_id"] in old_refs],
        old["omitted_frames"],
        "preserved original omission records",
    )
    added = {identity: current[identity] for identity in current.keys() - previous.keys()}
    train_sources = {row["source_sha256"] for row in previous.values() if row["split"] == "train"}
    if any(
        row["split"] != "train" or row["source_sha256"] not in train_sources
        for row in added.values()
    ):
        raise ValueError("semantic counterexamples must stay in an existing training source")
    if {row["reference_id"] for row in added.values()} != refs.keys() - old_refs.keys():
        raise ValueError("each new semantic reference must be explicitly selected")
    if len({row["reference_id"] for row in added.values()}) != len(added):
        raise ValueError("semantic audit expects one reviewed view per new reference")
    for entry in review["entries"]:
        if not isinstance(entry, dict) or set(entry) != ENTRY_FIELDS:
            raise ValueError("invalid semantic review entry")
        if any(
            not isinstance(entry[key], str) or not entry[key].strip()
            for key in ("reviewer", "notes")
        ):
            raise ValueError("semantic review requires an explicit reviewer and explanation")
        tags = entry["semantic_tags"]
        if (
            not isinstance(tags, list)
            or not tags
            or any(not isinstance(tag, str) or not tag.strip() for tag in tags)
            or len(tags) != len(set(tags))
        ):
            raise ValueError("semantic tags must be explicit, nonempty and unique")
    entries = keyed(review["entries"], "sample_id")
    if entries.keys() != added.keys():
        raise ValueError("semantic review does not cover exactly the added training views")
    old_objects: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for reference in old_refs.values():
        annotation = document(baseline / reference["annotations"])
        for frame in annotation["frames"]:
            old_objects.setdefault(
                (annotation["source_sha256"], frame["source_sequence"]), []
            ).extend(frame["objects"])
    retained_object_checks = 0
    review_records = []
    for identity, sample in sorted(added.items()):
        entry = entries[identity]
        rid = sample["reference_id"]
        for key in ("sample_id", "reference_id", "source_sha256", "source_sequence", "region"):
            require_equal(entry[key], sample[key], f"semantic review {key}")
        require_equal(
            entry["annotations_sha256"], refs[rid]["annotations_sha256"], "review annotation hash"
        )
        expected_id = sha(
            canonical_json(
                {key: sample[key] for key in ("source_sha256", "source_sequence", "region")}
            ).encode()
        )
        require_equal(identity, expected_id, "semantic sample identity")
        annotation = document(collection / refs[rid]["annotations"])
        frames = [
            row
            for row in annotation["frames"]
            if row["source_sequence"] == sample["source_sequence"]
        ]
        if len(frames) != 1 or set(frames[0]["complete_classes"]) != {"player", "actor_caption"}:
            raise ValueError("semantic counterexample must completely review both classes")
        frame = frames[0]
        geometry = {(obj["class_id"], tuple(obj["bbox"])) for obj in frame["objects"]}
        for obj in old_objects.get((sample["source_sha256"], sample["source_sequence"]), []):
            clipped = intersection(obj["bbox"], sample["region"])
            if clipped is not None:
                if (obj["class_id"], clipped) not in geometry:
                    raise ValueError(
                        "new semantic crop erases or changes a retained reviewed object"
                    )
                retained_object_checks += 1
        review_records.append(
            {
                "sample_id": identity,
                "reference_id": rid,
                "source_sequence": sample["source_sequence"],
                "class_counts": sample["class_counts"],
                "semantic_tags": entry["semantic_tags"],
                "association_coverage": frame["association_coverage"],
                "retained_reviewed_objects_preserved": True,
            }
        )
    counts = Counter(row["split"] for row in current.values())
    return {
        "baseline_collection_manifest_sha256": old_receipt["manifest_sha256"],
        "collection_manifest_sha256": new_receipt["manifest_sha256"],
        "semantic_review_sha256": sha(read(review_path)),
        "samples": {
            "baseline": len(previous),
            "candidate": len(current),
            "added_train": len(added),
            "train": counts["train"],
            "val": counts["val"],
        },
        "preserved_file_checks": byte_checks,
        "retained_object_checks": retained_object_checks,
        "added_views": review_records,
        "original_validation_unchanged": True,
        "original_omissions_unchanged": True,
        "semantic_truth_automatically_proven": False,
    }


def run(
    baseline: Path, collection: Path, project_inputs: Path, review: Path, output: Path
) -> dict[str, Any]:
    destination = _new_destination(output, baseline, collection, project_inputs, review)
    destination.mkdir(parents=True)
    initial_sources = source_hashes()
    initial_script_sha = sha(read(Path(__file__)))
    before = check_expansion(baseline, collection, review)
    pixels = audit_position_inputs(collection, project_inputs, destination / "position-oracle.json")
    require_equal(
        check_expansion(baseline, collection, review),
        before,
        "semantic inputs unchanged during audit",
    )
    receipt = validate_collection_position_inputs(collection, project_inputs)
    require_equal(
        pixels["canonical_input_manifest_sha256"],
        receipt["manifest_sha256"],
        "audited canonical input identity",
    )
    sources = source_hashes()
    sources["scripts/audit_recording_semantic_inputs.py"] = sha(read(Path(__file__)))
    require_equal(
        sources,
        {**initial_sources, "scripts/audit_recording_semantic_inputs.py": initial_script_sha},
        "semantic audit source unchanged",
    )
    committed_sources = {
        ("src/" + key.replace(".", "/") + ".py" if key.startswith("maple_vision.") else key): value
        for key, value in sources.items()
    }
    checks = (
        before["preserved_file_checks"]
        + before["retained_object_checks"]
        + len(pixels["base_samples"])
        + len(pixels["variants"])
        + len(before["added_views"])
    )
    result = {
        "schema_version": 1,
        "kind": "recording_semantic_input_audit",
        "created_at": datetime.now(UTC).isoformat(),
        "passed": True,
        "input_contract": CONTRACT,
        **before,
        "canonical_manifest_sha256": receipt["manifest_sha256"],
        "source_sha256": committed_sources,
        "checks": {"passed": checks, "failed": 0},
        "failures": [],
        "position_oracle": {
            "path": "position-oracle.json",
            "sha256": sha(read(destination / "position-oracle.json", MAX_REPORT_BYTES)),
            "base_frames": pixels["base_frames"],
            "variant_frames": pixels["variant_frames"],
        },
        "evidence_boundaries": pixels["evidence_boundaries"],
    }
    publish_new(
        destination / "audit.json", encoded(result), MAX_REPORT_BYTES, "semantic input audit"
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "collection", "project_inputs", "review", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    result = run(args.baseline, args.collection, args.project_inputs, args.review, args.output)
    print(canonical_json({key: result[key] for key in ("passed", "checks", "samples")}))


if __name__ == "__main__":
    main()
