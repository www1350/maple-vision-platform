"""Reproduce the frozen, source-conditioned real-recording cue case locally.

The private original is required. No frame, label, or prediction is downloaded,
and no game window is opened. The 85-frame case is a development observation,
not a held-out session, a model-promotion gate, or an action-success claim.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from maple_vision.actor_cue import CueMatchConfig, FrozenCueDetector, create_recording_actor_cue
from maple_vision.catalog import canonical_json, strict_json
from maple_vision.local_files import read_regular
from maple_vision.onnx_detector import OnnxDetector
from maple_vision.recording_actor_evaluation import benchmark_actor_recording
from maple_vision.recording_tracking import create_recording_actor_selection, track_recording
from maple_vision.recordings import import_recording
from maple_vision.vision import Detector

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "reports/recording-reviews/2026-11-28-dead-forest-ii-cue"


def _sha(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("case inputs must be regular files, not symlinks")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write(path: Path, value: object) -> None:
    with path.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _implementation_hashes() -> dict[str, str]:
    paths = [Path(__file__).resolve(), *sorted((ROOT / "src/maple_vision").glob("*.py"))]
    return {path.relative_to(ROOT).as_posix(): _sha(path) for path in paths}


def _summarize(benchmark: dict[str, Any], anchor: int) -> dict[str, object]:
    after = [row for row in benchmark["diagnostics"] if row["source_sequence"] > anchor]
    outcomes = Counter(row["outcome"] for row in after)
    # Uncertainty and unreviewed rows cannot become implicit successes or negatives.
    visible = sum(row["reference_visibility"] == "visible" for row in after)
    correct = outcomes["correct_target"]
    return {
        "all_frame_metrics": benchmark["metrics"],
        "all_frame_outcomes": benchmark["outcomes"],
        "post_anchor": {
            "frames": len(after),
            "visible_target_frames": visible,
            "correct_target_frames": correct,
            "target_recall": correct / visible if visible else None,
            "outcome_counts": dict(sorted(outcomes.items())),
        },
        "continuity": benchmark["continuity"],
    }


def run(source: Path, output: Path, *, case: Path | None = None) -> dict[str, object]:
    implementation_hashes = _implementation_hashes()
    case = CASE if case is None else case
    protocol_path = case / "evaluation-protocol.json"
    labels_path = case / "actor-labels.json"
    freeze_path = case / "reference-freeze.json"
    frozen = strict_json(read_regular(freeze_path, 64 * 1024, "reference freeze").decode())
    expected_files = {"actor-labels.json", "evaluation-protocol.json", "source-manifest.json"}
    if not isinstance(frozen, dict) or set(frozen.get("files", {})) != expected_files:
        raise ValueError("reference freeze must bind all case inputs")
    for name, expected_hash in frozen["files"].items():
        if _sha(case / name) != expected_hash:
            raise ValueError(f"frozen case input differs: {name}")
    protocol = strict_json(read_regular(protocol_path, 64 * 1024, "case protocol").decode())
    input_hashes = {
        "protocol": _sha(protocol_path),
        "labels": _sha(labels_path),
        "reference_freeze": _sha(freeze_path),
        "source_manifest": _sha(case / "source-manifest.json"),
    }
    if _sha(source) != protocol["source"]["sha256"]:
        raise ValueError("source video differs from the reviewed case")
    if output.exists() or output.is_symlink():
        raise FileExistsError("case output must not already exist")
    output.mkdir(parents=True)
    recording = output / "recording"
    settings = protocol["import"]
    imported = import_recording(
        source,
        recording,
        source_uri=settings["source_uri"],
        permission=settings["permission"],
        license=settings["license"],
        presentation_time=settings["presentation_time"],
        start_frame=settings["start_frame"],
        max_frames=settings["max_frames"],
    )
    if imported["session_id"] != settings["session_id"]:
        raise ValueError(
            "decoded session differs from the frozen reference; inspect decoder versions"
        )
    if _sha(recording / "manifest.json") != input_hashes["source_manifest"]:
        raise ValueError("imported manifest differs from the frozen source manifest")
    anchor = protocol["anchor"]
    cue_path = output / "actor-cue.json"
    cue = create_recording_actor_cue(
        recording,
        cue_path,
        source_sequence=anchor["source_sequence"],
        actor_bbox=tuple(anchor["actor_bbox"]),
        cue_bbox=tuple(anchor["cue_bbox"]),
        reviewer=anchor["reviewer"],
        subject=anchor["subject"],
        config=CueMatchConfig(**protocol["matching"]["config"]),
    )
    saved_cue = case / "actor-cue.json"
    if saved_cue.exists() and canonical_json(cue) != canonical_json(
        strict_json(read_regular(saved_cue, 64 * 1024, "frozen cue").decode())
    ):
        raise ValueError("regenerated cue differs from the recorded calibration")
    selection = create_recording_actor_selection(
        recording,
        output / "actor-selection.json",
        source_sequence=anchor["source_sequence"],
        bbox=tuple(anchor["actor_bbox"]),
        reviewer=anchor["reviewer"],
        subject=anchor["subject"],
    )
    results = {}
    for variant in ("synthetic_palette", "supplied_synthetic_lifecycle_onnx", "frozen_rgb_cue"):

        def detector() -> Detector | None:
            if variant == "frozen_rgb_cue":
                return FrozenCueDetector(recording, cue_path)
            if variant == "supplied_synthetic_lifecycle_onnx":
                return OnnxDetector(
                    ROOT / "examples/lifecycle-model/model.onnx",
                    ROOT / "examples/lifecycle-model/manifest.json",
                )
            return None

        replay = output / variant
        track_recording(
            recording,
            replay,
            detector=detector(),
            actor_selection=selection,
            preview_stride=1,
            preview_max_frames=85,
        )
        score_path = output / f"{variant}-benchmark.json"
        score = benchmark_actor_recording(
            recording,
            replay,
            labels_path,
            score_path,
            detector=detector(),
            actor_iou_threshold=protocol["evaluation"]["actor_iou_threshold"],
        )
        results[variant] = {
            **_summarize(score, anchor["source_sequence"]),
            "benchmark_sha256": _sha(score_path),
            "tracking_report_sha256": _sha(replay / "report.json"),
            "tracks_sha256": _sha(replay / "tracks.jsonl"),
            "preview_sha256": _sha(replay / "preview.gif"),
        }
        print(json.dumps({"variant": variant, "post_anchor": results[variant]["post_anchor"]}))
    if input_hashes != {
        "protocol": _sha(protocol_path),
        "labels": _sha(labels_path),
        "reference_freeze": _sha(freeze_path),
        "source_manifest": _sha(case / "source-manifest.json"),
    }:
        raise ValueError("case inputs changed during evaluation")
    if _implementation_hashes() != implementation_hashes:
        raise ValueError("implementation files changed during evaluation")
    summary = {
        "schema_version": 1,
        "kind": "source_conditioned_actor_cue_case",
        "scope": protocol["scope"],
        "source_sha256": protocol["source"]["sha256"],
        "session_id": imported["session_id"],
        "input_sha256": input_hashes,
        "cue_sha256": _sha(cue_path),
        "calibration_frames": [anchor["source_sequence"]],
        "results": results,
        "implementation_files_sha256": implementation_hashes,
        "implementation_files_unchanged_during_evaluation": True,
        "identity_on_uncertain_frames_established": False,
        "automatic_reidentification_implemented": False,
        "held_out_session_evaluated": False,
        "action_execution": "none",
        "limitations": protocol["limitations"],
    }
    _write(output / "summary.json", summary)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case", type=Path, default=CASE, help="directory of frozen case inputs")
    args = parser.parse_args()
    run(args.source, args.output, case=args.case)


if __name__ == "__main__":
    main()
