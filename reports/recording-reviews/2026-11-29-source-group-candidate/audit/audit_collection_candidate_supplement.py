"""Add bounded CSV/checkpoint facts and full-window detection counts to the audit.

Reads existing JSON, CSV and JSONL only. Does not load checkpoints, images,
project modules or model libraries. Preserves the original arithmetic audit.
"""

import argparse
import csv
import hashlib
import io
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

READ = {}
CHECKS = []


def read(path):
    if path.is_symlink():
        raise ValueError("symlink in supplemental audit input")
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if path in READ and READ[path] != sha:
        raise ValueError("supplemental input changed")
    READ[path] = sha
    return raw


def load(path):
    return json.loads(read(path))


def check(name, actual, expected):
    if actual != expected:
        raise ValueError("supplemental check failed: " + name)
    CHECKS.append(name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", "--repository", dest="root", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--initial-audit", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--completed-result-notification-received", action="store_true")
    args = parser.parse_args()
    if not args.completed_result_notification_received:
        parser.error("wait for the owner's completed-summary notification before auditing")
    root, run = args.root.resolve(), args.run.resolve()
    initial, output = args.initial_audit.resolve(), args.output.resolve()
    if output.is_relative_to(root) or output.is_relative_to(run) or output == initial:
        parser.error("output must be a new file outside the repository, run, and initial audit")
    if output.exists():
        parser.error("audit output already exists; use a new filename")
    if not (run / "summary.json").is_file():
        parser.error("completed summary.json is absent; no audit was performed")
    audit = load(initial)
    check("initial_audit_passed", audit["audit_passed"], True)
    check("initial_audit_no_failures", audit["failures"], [])
    summary = load(run / "summary.json")
    if summary.get("status") != "completed":
        parser.error("only an existing completed summary may be audited")
    check(
        "completed_summary_unchanged",
        READ[run / "summary.json"],
        audit["provenance"]["summary_sha256"],
    )
    receipt = load(run / "training-receipt.json")
    check(
        "receipt_unchanged",
        READ[run / "training-receipt.json"],
        audit["provenance"]["training_receipt_sha256"],
    )
    training = load(run / "training/training.json")
    check(
        "training_report_unchanged",
        READ[run / "training/training.json"],
        summary["files_sha256"]["training/training.json"],
    )
    export = load(run / "model/export.json")
    check(
        "export_report_unchanged",
        READ[run / "model/export.json"],
        summary["files_sha256"]["model/export.json"],
    )
    csv_path = run / "training/run/results.csv"
    rows = [
        {k.strip(): v.strip() for k, v in row.items()}
        for row in csv.DictReader(io.StringIO(read(csv_path).decode()))
    ]
    check("csv_unchanged", READ[csv_path], audit["training"]["results_csv_sha256"])
    check("csv_epoch_sequence", [int(row["epoch"]) for row in rows], list(range(1, 201)))
    native_columns = [key for key in rows[0] if key.startswith("metrics/")]
    native_ranges = {}
    for column in native_columns:
        values = [float(row[column]) for row in rows]
        maximum = max(values)
        native_ranges[column] = {
            "minimum": min(values),
            "maximum": maximum,
            "epochs_tied_at_maximum": [
                int(row["epoch"]) for row, value in zip(rows, values) if value == maximum
            ],
        }
        check("all_native_epochs_zero/" + column, set(values), {0.0})
    for key, expected in (("metrics_validation_split", receipt["native_validation_metrics"]),):
        check("final_native_metrics_consistent", training[key], expected)
    check(
        "summary_native_metrics_consistent",
        summary["native_validation_metrics"],
        receipt["native_validation_metrics"],
    )
    check(
        "export_used_best_checkpoint",
        export["weights_sha256"],
        audit["model"]["best_checkpoint_sha256"],
    )
    check(
        "registered_checkpoint_selection",
        training["settings"]["checkpoint_selection"],
        "best_validation_fitness_within_fixed_epoch_budget",
    )
    for name, document in (("training", training), ("receipt", receipt)):
        check(
            "no_recorded_best_epoch/" + name,
            any(key in document for key in ("best_epoch", "selected_epoch", "checkpoint_epoch")),
            False,
        )

    window_counts = {}
    for split in ("train", "val", "legacy"):
        prefix = "evaluation/" + split + "-tracking/"
        report_path = run / (prefix + "report.json")
        tracks_path = run / (prefix + "tracks.jsonl")
        report = load(report_path)
        tracks = [json.loads(line) for line in read(tracks_path).splitlines()]
        check(
            split + "/report_unchanged",
            READ[report_path],
            summary["files_sha256"][prefix + "report.json"],
        )
        check(
            split + "/tracks_unchanged",
            READ[tracks_path],
            summary["files_sha256"][prefix + "tracks.jsonl"],
        )
        class_counts = Counter()
        observed = []
        for row in tracks:
            candidates = row["belief"]["observation"]["detections"]
            class_counts.update(candidate["class_id"] for candidate in candidates)
            if candidates:
                observed.append(
                    {
                        "source_sequence": row["source_sequence"],
                        "detections_by_class": dict(
                            Counter(candidate["class_id"] for candidate in candidates)
                        ),
                        "minimum_confidence": min(
                            candidate["confidence"] for candidate in candidates
                        ),
                        "maximum_confidence": max(
                            candidate["confidence"] for candidate in candidates
                        ),
                    }
                )
        check(split + "/detection_frame_count", len(observed), report["frames_with_detections"])
        check(split + "/class_counts", dict(class_counts), report["detections_by_class"])
        window_counts[split] = {
            "frames": len(tracks),
            "frames_with_detections": len(observed),
            "detections_by_class": dict(class_counts),
            "frames_with_retained_tracks": report["frames_with_tracks"],
            "source_frames_with_detections": [row["source_sequence"] for row in observed],
            "non_training_detection_details": observed if split != "train" else None,
            "complete_scoring_frames": 30 if split == "train" else 6 if split == "val" else 0,
            "unreviewed_frame_detections_are_not_accuracy_scores": True,
        }

    audit["full_window_observation_counts"] = window_counts
    legacy = audit["legacy_actor"]
    full_correct = legacy["all_frame_outcomes"].get("correct_target", 0)
    check("legacy_visible_denominator_split", legacy["visible"], legacy["post_anchor_visible"] + 12)
    check(
        "legacy_uncertain_denominator_split", legacy["uncertain"], legacy["post_anchor_uncertain"]
    )
    legacy["full_window_reference_match"] = {
        "source_start": 2220,
        "source_end": 2304,
        "frames": 85,
        "correct": full_correct,
        "visible": 60,
        "fraction": full_correct / 60,
        "uncertain": 25,
        "scope": "all_window_visible_frames_including_waiting_and_anchor",
    }
    legacy["post_anchor_reference_match"] = {
        "source_start": 2232,
        "source_end": 2304,
        "frames": 73,
        "correct": legacy["post_anchor_correct"],
        "visible": 48,
        "fraction": legacy["post_anchor_reference_match_fraction"],
        "uncertain": 25,
        "scope": "strictly_after_source_frame_2231_excluding_calibration_and_earlier_frames",
    }
    legacy["pre_or_at_anchor"] = {
        "source_start": 2220,
        "source_end": 2231,
        "frames": 12,
        "visible": 12,
        "uncertain": 0,
        "contains_anchor_frame": True,
        "waiting_frames": 11,
        "anchor_frames": 1,
    }
    legacy["denominator_explanation"] = (
        "The viewer's full-window result is 0/60 visible frames. The experiment's "
        "post-anchor result is 0/48 visible frames plus 25 uncertain frames. The "
        "difference is exactly 12 visible frames 2220-2231, including 11 waiting "
        "frames and anchor 2231. These are different intervals of the same result, "
        "not contradictory scores or discarded post-anchor failures."
    )
    audit["native_checkpoint_selection"] = {
        "registered_selection": training["settings"]["checkpoint_selection"],
        "export_used_best_pt_sha256": export["weights_sha256"],
        "best_checkpoint_epoch": None,
        "best_checkpoint_epoch_status": (
            "not_recorded_in_saved_receipts_and_not_uniquely_identifiable_from_csv"
        ),
        "reason": (
            "CSV has no best-checkpoint marker or fitness column; all four "
            "native detection metrics tie at zero in all 200 epochs. No "
            "checkpoint was loaded or probed."
        ),
        "native_csv_columns": native_ranges,
        "final_native_best_validation_metrics": training["metrics_validation_split"],
        "native_validation_is_project_screening": False,
        "best_and_last_encoded_file_sha256_equal": audit["model"]["best_checkpoint_sha256"]
        == audit["model"]["last_checkpoint_sha256"],
        "checkpoint_parameter_equality_checked": False,
        (
            "distinct_file_hashes_do_not_identify_checkpoint_epoch_or_establi"
            "sh_parameter_difference"
        ): True,
    }
    audit["timing"] = {
        "csv_final_elapsed_seconds": float(rows[-1]["time"]),
        "training_wrapper_wall_seconds": training["wall_seconds"],
        "complete_attempt_elapsed_seconds": (
            datetime.fromisoformat(summary["completed_at"])
            - datetime.fromisoformat(summary["started_at"])
        ).total_seconds(),
        "timers_have_different_scopes": True,
    }
    audit["interpretation"] = {
        "training_fit": (
            "At the fixed project threshold, all 60 body references, 60 "
            "caption references and 60 complete pairs match in the 30 "
            "correlated Forest I training ROI frames."
        ),
        "source_transfer_result": (
            "This candidate failed to transfer to the six previously exposed "
            "Forest II development-validation ROI frames: body, caption and "
            "complete-pair recall are all zero; precision is undefined "
            "because there are no predictions on those six frames."
        ),
        "whole_window_distinction": (
            "The entire 211-frame Forest II window is not zero-detection: "
            "seven other frames contain seven player boxes. Legacy85 "
            "contains two player boxes on one frame. Neither window has "
            "caption detections, and the legacy actor remains invalidated "
            "from the anchor."
        ),
        "not_a_generalization_estimate": (
            "This is an observed failure on these fixed sources and ROIs, "
            "not an estimate for unseen sessions, all maps or the full "
            "screen."
        ),
        "causal_limit": (
            "Source assignment, canonical preprocessing and reg_max changed "
            "together; effective update count and sample composition also "
            "differ from historical experiments. This result does not "
            "isolate a cause or a remedy."
        ),
        "no_promotion": (
            "The experiment is complete and its numerical audit passes, "
            "while the development quality gate fails. Preserve the "
            "candidate as failed; no automatic deployment or repetition "
            "follows."
        ),
    }
    for path, expected in list(READ.items()):
        check("supplement_final_read_hash", hashlib.sha256(path.read_bytes()).hexdigest(), expected)
    audit["supplement"] = {
        "created_at_utc": datetime.now(UTC).isoformat(),
        "initial_audit_sha256": READ[initial],
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "checks_performed": len(CHECKS),
        "all_supplement_inputs_rehashed_at_end": len(READ),
        "models_loaded": 0,
        "model_inference_calls": 0,
        "training_runs": 0,
        "initial_audit_script_schema_changes_required": False,
        "presentation_revision": 2,
        "revision_reason": (
            "Explicit whole-window 0/60 versus post-anchor 0/48 denominator "
            "explanation; original experiment and original audit preserved."
        ),
    }
    raw = (
        json.dumps(audit, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode()
        + b"\n"
    )
    for marker in (
        b"/workspace/",
        b"/tmp/",
        b"oai-library://",
        b"chatgpt.com/library?",
        b"sandbox:",
    ):
        if marker in raw:
            raise ValueError("private path or link marker in public output")
    with output.open("xb") as stream:
        stream.write(raw)
    print(
        json.dumps(
            {
                "final_audit_sha256": hashlib.sha256(raw).hexdigest(),
                "initial_checks": audit["checks_performed"],
                "supplemental_checks": len(CHECKS),
                "audit_passed": audit["audit_passed"],
                "development_quality_gate_passed": audit["development_screening"]["passed"],
                "best_checkpoint_epoch": None,
                "window_detection_frames": {
                    key: value["frames_with_detections"] for key, value in window_counts.items()
                },
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
