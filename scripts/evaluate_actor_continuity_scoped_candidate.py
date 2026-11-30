"""Execute the separately registered motion-scoped follow-up with three replays.

This developer entry never trains, runs inference, alters the input archive, or
promotes a model. Its output is private evidence; publish a reviewed numeric
summary separately. All references are already development-exposed.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from time import perf_counter

REGISTERED_INPUTS = {
    "recordings/legacy-85/manifest.json": (
        "eaf796d2cf3da46f58544f29d019f8e14daa2cad33fae712d7d638a8be128cbe"
    ),
    "evaluation/legacy-85/tracking/report.json": (
        "f8cf7e873aece10eed771e4e086785280f1652e4c883cea16097cf098020eaa9"
    ),
    "evaluation/legacy-85/tracking/tracks.jsonl": (
        "5b21db7a15ba2d91e53afe931ac59d431320a95fb719b5fa604c050226faebfc"
    ),
    "viewer-labels/legacy-actor.json": (
        "e8fa567e93d4e2cf832c386f4451a5bb43ed1470ab01083fe505e1b1b8dd2d7c"
    ),
    "evaluation/legacy-85/actor.json": (
        "e4acfde31f3221256f44a7445531e79431c9305aae1563c6238e5d3f9649b619"
    ),
    "summary.json": "e410c838786607d462b6921391904d4b6873043301a7ae5408d875c80ac5591c",
}


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def write(path: Path, value: object) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")


def inventory(root: Path) -> dict[str, str]:
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("registered input must not contain symlinks")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = sha(path)
    return result


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def run(input_root: Path, output: Path) -> dict[str, object]:
    repo = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(repo / "src"))
    from maple_vision.actor_continuity import ActorContinuityConfig, ActorContinuitySelector
    from maple_vision.actor_selection import ActorSelector
    from maple_vision.catalog import canonical_json
    from maple_vision.onnx_detector import OnnxDetector
    from maple_vision.recording_actor_continuity import (
        analyze_recording_actor_continuity,
        benchmark_recording_actor_continuity,
        verify_recording_actor_continuity,
    )
    from maple_vision.recording_candidates import RecordingRegionDetector
    from maple_vision.state_estimation import TemporalStateEstimator
    from maple_vision.vision import PixelPerception

    if output.resolve().is_relative_to(input_root.resolve()):
        raise ValueError("candidate output must be outside the original inputs")
    output.mkdir(parents=True, exist_ok=False)
    source_paths = git(repo, "ls-files", "src/maple_vision").splitlines()
    source_paths = [path for path in source_paths if path.endswith(".py")]
    source_paths += [
        "scripts/evaluate_actor_continuity_scoped_candidate.py",
        "engineering/actor-continuity-scoped-v1.json",
    ]
    source_files = {}
    for name in sorted(source_paths):
        raw = (repo / name).read_bytes()
        committed = subprocess.check_output(["git", "-C", str(repo), "show", f"HEAD:{name}"])
        if raw != committed:
            raise ValueError("candidate source is not committed unchanged: " + name)
        source_files[name] = hashlib.sha256(raw).hexdigest()
    before = inventory(input_root)
    for name, expected in REGISTERED_INPUTS.items():
        if before.get(name) != expected:
            raise ValueError("registered v6 input differs: " + name)
    protocol = json.loads((repo / "engineering/actor-continuity-scoped-v1.json").read_text())
    expected_config = {
        "schema_version": 1,
        "max_suspended_frames": 6,
        "max_suspended_ms": 250,
        "confirmation_frames": 2,
        "min_score": 0.9,
        "min_competitor_margin": 0.05,
        "min_texture_std": 3.0,
    }
    if ActorContinuityConfig().to_dict() != expected_config:
        raise ValueError("default candidate differs from registered configuration")
    provenance = {
        "implementation_commit": git(repo, "rev-parse", "HEAD"),
        "implementation_tree": git(repo, "rev-parse", "HEAD^{tree}"),
        "source_files": source_files,
        "source_files_sha256": hashlib.sha256(canonical_json(source_files).encode()).hexdigest(),
        "protocol_sha256": sha(repo / "engineering/actor-continuity-scoped-v1.json"),
        "registered_input_hashes": REGISTERED_INPUTS,
        "input_file_count": len(before),
        "python": sys.version,
        "runtime": {name: importlib.metadata.version(name) for name in ("numpy", "Pillow")},
        "protocol_id": protocol["protocol_id"],
        "independent_holdout": False,
    }
    write(output / "provenance.json", provenance)
    write(output / "input-inventory-before.json", before)
    counters: Counter[str] = Counter()

    def instrument(cls, method, counter, *, forbidden=False):
        original = getattr(cls, method)

        def counted(*args, **kwargs):
            counters[counter] += 1
            if forbidden:
                raise AssertionError("registered saved-observation run invoked " + counter)
            return original(*args, **kwargs)

        setattr(cls, method, counted)

    instrument(ActorContinuitySelector, "update", "continuity_updates")
    instrument(ActorSelector, "update", "legacy_selector_updates_including_anchor_helper")
    instrument(TemporalStateEstimator, "update", "state_updates_including_fresh_anchor")
    instrument(OnnxDetector, "detect", "onnx_model_calls", forbidden=True)
    instrument(RecordingRegionDetector, "detect", "region_detector_calls", forbidden=True)
    instrument(PixelPerception, "observe", "pixel_perception_calls", forbidden=True)
    recording = input_root / "recordings/legacy-85"
    replay = input_root / "evaluation/legacy-85/tracking"
    labels = input_root / "viewer-labels/legacy-actor.json"
    started = perf_counter()
    try:
        # Exactly three complete fresh selector instances: analyze, verify, and
        # the benchmark's mandatory prediction recomputation before label access.
        prediction = analyze_recording_actor_continuity(
            recording, replay, output / "prediction.json", strategy="motion_scoped_appearance"
        )
        verification = verify_recording_actor_continuity(
            recording, replay, output / "prediction.json"
        )
        if verification != prediction:
            raise AssertionError("second candidate replay differed")
        benchmark = benchmark_recording_actor_continuity(
            recording, replay, output / "prediction.json", labels, output / "benchmark.json"
        )
        if counters["continuity_updates"] != 255:
            raise AssertionError(
                "candidate replay budget was not exactly three full 85-frame passes"
            )
        if benchmark["sections"]["all_frames"]["metrics"]["visible_target_frames"] != 60:
            raise AssertionError("full visible denominator changed")
        if benchmark["sections"]["strict_post_anchor"]["metrics"]["visible_target_frames"] != 48:
            raise AssertionError("post-anchor denominator changed")
        if benchmark["sections"]["all_frames"]["coverage"].get("uncertain") != 25:
            raise AssertionError("uncertain reference count changed")
        after = inventory(input_root)
        if after != before:
            raise AssertionError("original v6 input archive changed")
        write(output / "input-inventory-after.json", after)
        receipt = {
            "status": "completed_development_only",
            "elapsed_seconds": perf_counter() - started,
            "candidate_replays": 3,
            "frames_per_replay": 85,
            "observed_calls": dict(sorted(counters.items())),
            "new_model_calls": 0,
            "three_prediction_sequences_identical": True,
            "original_inputs_unchanged": True,
            "input_file_count": len(before),
            "provenance_sha256": sha(output / "provenance.json"),
            "prediction_sha256": sha(output / "prediction.json"),
            "benchmark_sha256": sha(output / "benchmark.json"),
            "model_promoted": False,
            "ready_for_user_acceptance": False,
            "torch_imported": "torch" in sys.modules,
            "onnxruntime_imported": "onnxruntime" in sys.modules,
        }
        write(output / "execution-receipt.json", receipt)
        summary = {
            "kind": "actor_continuity_scoped_development_summary",
            "strategy": "motion_scoped_appearance",
            "schema_version": 1,
            "protocol_id": protocol["protocol_id"],
            "provenance": provenance,
            "execution": receipt,
            "config": prediction["config"],
            "status_counts": prediction["status_counts"],
            "reason_counts": prediction["reason_counts"],
            "first_invalidated": prediction["first_invalidated"],
            "sections": benchmark["sections"],
            "longest_contiguous_correct_frames": benchmark["longest_contiguous_correct_frames"],
            "frames": [
                {
                    "source_sequence": row["source_sequence"],
                    "status": row["selection"]["status"],
                    "reason": row["selection"]["reason"],
                    "confidence": row["selection"]["candidate_confidence"],
                    "appearance_score": (row["selection"]["appearance"] or {}).get(
                        "candidate_score"
                    ),
                    "competitor_margin": (row["selection"]["appearance"] or {}).get(
                        "competitor_margin"
                    ),
                    "outcome": scored["outcome"],
                    "reference_visibility": scored["reference_visibility"],
                }
                for row, scored in zip(prediction["frames"], benchmark["frames"], strict=True)
            ],
            "model_promoted": False,
            "ready_for_user_acceptance": False,
            "independent_holdout": False,
            "old_v6_result_unchanged": True,
        }
        write(output / "summary.json", summary)
        return summary
    except BaseException as exc:
        write(
            output / "failure.json",
            {
                "type": type(exc).__name__,
                "error": str(exc),
                "observed_calls": dict(counters),
                "elapsed_seconds": perf_counter() - started,
                "accepted": False,
            },
        )
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.input_root, args.output)
    print(
        json.dumps(
            {
                key: result[key]
                for key in (
                    "status_counts",
                    "reason_counts",
                    "first_invalidated",
                    "sections",
                    "ready_for_user_acceptance",
                )
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
