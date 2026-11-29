"""Read saved geometry evidence only; do not construct or import any model."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

EXPECTED_ARCHITECTURE = "a6f3f8eed1fe2b8addec124a48f797231725dbaff56ce38c0bcc30fc555e4b17"
EXPECTED_INPUT_AUDIT = "44279854ecfed382e196d8087ae7ed94bae34a1811203045a46e257f5a76f21a"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preparation", type=Path, required=True)
    parser.add_argument("--input-audit", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.preparation.resolve()
    output = args.output.resolve()
    if output.exists() or not output.parent.is_dir():
        raise ValueError("output must be new and its parent must already exist")
    reads = {}
    checks = 0

    def check(condition, label):
        nonlocal checks
        checks += 1
        if not condition:
            raise AssertionError(label)

    def load(path, logical_name):
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        reads[logical_name] = (path, digest)
        return json.loads(raw), digest

    audit, audit_sha = load(args.input_audit, "input-audit.json")
    report, report_sha = load(root / "architecture-audit.json", "architecture-audit.json")
    check(audit_sha == EXPECTED_INPUT_AUDIT, "completed independent input audit identity")
    check(report_sha == EXPECTED_ARCHITECTURE, "notified saved architecture audit identity")
    check(audit["passed"] is True, "input audit passed")
    check(report["input_contract"] == "project_canvas320_v1", "fixed source canvas contract")
    bindings = [
        (
            "collection/manifest.json",
            "collection_manifest_sha256",
            "source_collection_manifest_sha256",
        ),
        ("collection/assignment.json", "assignment_sha256", "assignment_sha256"),
        (
            "project-inputs/manifest.json",
            "canonical_input_manifest_sha256",
            "canonical_input_manifest_sha256",
        ),
    ]
    for relative, report_key, audit_key in bindings:
        _, digest = load(root / relative, relative)
        check(digest == report[report_key] == audit[audit_key], "actual bound input " + relative)

    check(report["frames"] == audit["views"] == 32, "all views counted including empty views")
    check(report["frame_split_counts"] == audit["split_views"], "identical split counts")
    check(
        len(report["references"]) == audit["total_reference_metadata"] == 27,
        "all reference metadata",
    )
    architecture = report["architecture"]
    check(architecture["strides"] == [4.0, 8.0], "saved strides")
    check(architecture["reg_max"] == 16, "saved DFL support")
    check(architecture["observed_model_constructors"] == 1, "reported zero-audit constructor count")
    check(
        len(architecture["observed_zero_model_forwards"]) == 2,
        "reported constructor and explicit zero forwards",
    )
    check(
        all(row["all_zero"] for row in architecture["observed_zero_model_forwards"]),
        "reported zero inputs",
    )
    boundary = report["evidence_boundaries"]
    for key in ["optimizer_steps", "real_image_model_forwards", "training_attempts"]:
        check(boundary[key] == 0, "saved execution boundary " + key)
    for key in ["accuracy_measured", "actual_positive_assignment_measured", "model_weights_saved"]:
        check(boundary[key] is False, "saved claim boundary " + key)

    expected = {}
    for sample in audit["samples"]:
        for target in sample["targets"]:
            key = (sample["sample_id"], target["object_id"])
            check(key not in expected, "unique independently audited target")
            expected[key] = (sample, target)
    records = report["records"]
    check(len(records) == len(expected) == 94, "complete target denominator")
    seen = set()
    group_counts = Counter()
    group_capacities = defaultdict(list)
    maximum_corner_error = 0.0
    witnesses = 0
    for record in records:
        key = (record["sample_id"], record["object_id"])
        check(key in expected and key not in seen, "exact target identity without duplicates")
        seen.add(key)
        sample, target = expected[key]
        for field in [
            "reference_id",
            "source_sha256",
            "source_sequence",
            "region",
            "split",
            "original_split",
        ]:
            check(record[field] == sample[field], "target source identity " + field)
        check(record["class_id"] == target["class_id"], "target class")
        check(record["source_bbox"] == target["source_bbox"], "approved original target bbox")
        canonical = record["canonical_bbox_float64"]
        check(
            all(
                abs(x - y) <= 1e-9
                for x, y in zip(canonical, target["rational_model_bbox"], strict=True)
            ),
            "rational canvas coordinates",
        )
        native = record["native_loss_box_xyxy_float32"]
        error = max(abs(x - y) for x, y in zip(canonical, native, strict=True))
        check(error <= 0.0001, "native float32 target agrees with independent rational geometry")
        check(
            abs(error - record["maximum_native_vs_canonical_corner_difference_pixels"]) <= 1e-12,
            "stored target error",
        )
        maximum_corner_error = max(maximum_corner_error, error)
        capacity = record["capacity"]
        check(set(capacity["by_stride"]) == {"4", "8"}, "both stored feature levels")
        total_unclipped = 0
        for stride_text, row in capacity["by_stride"].items():
            stride = int(stride_text)
            count = row["training_unclipped_anchors"]
            check(isinstance(count, int) and count >= 0, "stored capacity count")
            total_unclipped += count
            witness = row["first_unclipped_witness"]
            check((witness is None) == (count == 0), "capacity witness availability")
            if witness is None:
                continue
            witnesses += 1
            x, y = witness["pixel_xy"]
            gx, gy = witness["grid_xy"]
            check(x == gx * stride and y == gy * stride, "witness grid placement")
            check((gx - 0.5).is_integer() and (gy - 0.5).is_integer(), "half-cell anchor centers")
            distances = [
                (x - native[0]) / stride,
                (y - native[1]) / stride,
                (native[2] - x) / stride,
                (native[3] - y) / stride,
            ]
            check(
                all(math.isfinite(value) and 0 <= value <= 14.99 + 1e-6 for value in distances),
                "unclipped representability witness",
            )
            check(
                all(
                    abs(x - y) < 2e-6
                    for x, y in zip(distances, witness["ltrb_stride_units_float32"], strict=True)
                ),
                "stored witness distances",
            )
        check(
            total_unclipped == capacity["training_unclipped_anchors"] > 0,
            "target has at least one representable anchor",
        )
        group = record["split"] + "/" + record["class_id"]
        group_counts[group] += 1
        group_capacities[group].append(total_unclipped)
    check(seen == set(expected), "all and only independently audited targets covered")
    expected_counts = {
        split + "/" + class_id: count
        for split, classes in audit["class_counts"].items()
        for class_id, count in classes.items()
    }
    check(dict(group_counts) == expected_counts, "all split/class denominators")
    for group, counts in group_capacities.items():
        row = report["by_split_and_class"][group]
        check(
            row["objects"] == row["with_training_unclipped_anchor"] == len(counts),
            "group target coverage",
        )
        check(row["minimum_unclipped_anchors"] == min(counts), "group minimum capacity")
        check(row["maximum_unclipped_anchors"] == max(counts), "group maximum capacity")
    check(
        report["overall"]["objects"] == report["overall"]["with_training_unclipped_anchor"] == 94,
        "overall capacity denominator",
    )
    check(
        maximum_corner_error == report["maximum_native_vs_canonical_corner_difference_pixels"],
        "maximum target error",
    )
    for path, digest in reads.values():
        check(
            hashlib.sha256(path.read_bytes()).hexdigest() == digest, "read input remained unchanged"
        )
    result = {
        "schema_version": 1,
        "kind": "independent_saved_zero_architecture_binding_review",
        "passed": True,
        "completed_at": datetime.now(UTC).isoformat(),
        "checks_passed": checks,
        "input_audit_sha256": audit_sha,
        "architecture_audit_sha256": report_sha,
        "auditor_script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "read_files_sha256": {name: digest for name, (_, digest) in reads.items()},
        "views": 32,
        "targets_compared": len(records),
        "targets_with_saved_valid_geometry_witness": len(records),
        "saved_witnesses_independently_checked": witnesses,
        "split_class_counts": dict(group_counts),
        "maximum_native_corner_error_pixels": maximum_corner_error,
        "model_constructors_in_this_review": 0,
        "model_forwards_in_this_review": 0,
        "training_steps_in_this_review": 0,
        "limitations": [
            "This reads existing zero-input architecture evidence; "
            "it does not repeat native execution.",
            "Witness geometry and target binding establish representability only, "
            "not learned accuracy or positive assignment.",
            "Saved anchor counts and mask digests are not reconstructed "
            "in this bounded binding review.",
            "The source-group development validation is not an independent holdout.",
        ],
    }
    with output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        handle.write("\n")
    print(
        json.dumps(
            {
                "passed": True,
                "checks_passed": checks,
                "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
            }
        )
    )


if __name__ == "__main__":
    main()
