"""Register, then replay ONE frozen legacy observation diagnostic without a model.

Registration validates bytes and references only. Execution uses two fresh caches:
track_recording once, then benchmark_actor_recording's own full verification once.
This is saved-observation state replay, not new pixel/model inference or promotion.
The private protocol and output must be outside the clean implementation checkout.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.abc
import importlib.metadata
import json
import platform
import subprocess
import sys
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve().relative_to(ROOT).as_posix()
REVIEW = "reports/recording-reviews/2026-11-29-dead-forest-ii-candidates"
LABELS = f"{REVIEW}/legacy-actor-labels.json"
SELECTION = f"{REVIEW}/legacy-actor-selection.json"
RECORDING = "recordings/legacy-85"
TRACKING = "evaluation/legacy-85/tracking"
BASELINE = "evaluation/legacy-85/actor.json"
ORIGINAL_PROTOCOL = (
    "reports/recording-collections/2026-11-29-coverage-expansion-v4/candidate-protocol.json"
)
INITIALIZATION = {
    "mode": "fresh_current_observation",
    "algorithm_version": "manual-anchor-fresh-state-v1",
}
CASE = {
    "source_start_frame": 2220,
    "frames": 85,
    "anchor_source_sequence": 2231,
    "source_sha256": "dd4ccde5c8c05bcfda4823c8b4b818b52b35e56e000694ecdefde90dccc33040",
    "labels_sha256": "e8fa567e93d4e2cf832c386f4451a5bb43ed1470ab01083fe505e1b1b8dd2d7c",
    "selection_sha256": "2bd6fc55dd2a1e45e29edccc1082277f0336b5a00cbdf86c98a6aaad4095a358",
    "summary_sha256": "00db4eced71c69679df4d0bcecae96562fa2d5e9d62a15ad97494741323c0f2a",
    "original_model_sha256": "c3a02c68285314b54b77f465f933eb9d02b5db8d30b2d47f53e89d9ab392dcfb",
    "original_protocol_sha256": "2b68acf4d05965291084e086091c81e6ba9b1c7377c3253729805a018fef330c",
    "original_training_source": {
        "commit": "7aeea8260cbccac89e9d2c84be1d1eda802ae107",
        "tree": "a350d0106e0f8d9c72f846f2d003e70ae0179da7",
    },
    "reference_counts": {
        "full": {"frames": 85, "visible": 60, "uncertain": 25},
        "before_anchor": {"frames": 11, "visible": 11, "uncertain": 0},
        "anchor": {"frames": 1, "visible": 1, "uncertain": 0},
        "strictly_after_anchor": {"frames": 73, "visible": 48, "uncertain": 25},
    },
    "reference_semantics": "unchanged provisional visible-extent development reference",
    "independent_holdout": False,
}
NATIVE = frozenset({"torch", "ultralytics", "onnx", "onnxruntime"})
MAX_BYTES = 256 * 1024 * 1024


def encoded(value: Any) -> bytes:
    from maple_vision.catalog import canonical_json

    return canonical_json(value).encode("utf-8")


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def same(actual: Any, expected: Any, label: str) -> None:
    # Canonical bytes deliberately distinguish bool/int and extra fields.
    if encoded(actual) != encoded(expected):
        raise ValueError(f"fresh anchor contract differs: {label}")


def no_links(path: Path) -> Path:
    path = path.absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("diagnostic paths cannot contain symlinks")
    if path != path.resolve():
        raise ValueError("diagnostic paths must be normalized absolute paths")
    return path


def raw(path: Path, limit: int = MAX_BYTES) -> bytes:
    from maple_vision.local_files import read_regular

    return read_regular(no_links(path), limit, "fresh anchor bound input")


def read(path: Path, limit: int = MAX_BYTES) -> Any:
    from maple_vision.catalog import strict_json

    return strict_json(raw(path, limit).decode("utf-8"))


def write(path: Path, value: Any) -> None:
    from maple_vision.local_files import publish_new

    publish_new(no_links(path), encoded(value) + b"\n", MAX_BYTES, "fresh anchor evidence")


class _NoNative(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in NATIVE:
            raise RuntimeError(
                f"native import forbidden in saved-observation diagnostic: {fullname}"
            )
        return None


@contextmanager
def native_guard():
    if any(name.split(".")[0] in NATIVE for name in sys.modules):
        raise RuntimeError("use a fresh process without imported native model runtimes")
    guard = _NoNative()
    sys.meta_path.insert(0, guard)
    try:
        yield
    finally:
        sys.meta_path.remove(guard)


def source_snapshot() -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()

    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("register/run requires the exact clean committed implementation")
    if Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT:
        raise ValueError("runner is not in its implementation repository")
    import maple_vision

    if Path(maple_vision.__file__).resolve().parent != ROOT / "src/maple_vision":
        raise ValueError("imported production package is outside the frozen source checkout")
    files = git("ls-files", "src/maple_vision", SCRIPT, "pyproject.toml").splitlines()
    files = [name for name in files if name.endswith(".py") or name == "pyproject.toml"]
    if SCRIPT not in files:
        raise ValueError("diagnostic script must be committed before registration")
    return {
        "commit": git("rev-parse", "HEAD"),
        "tree": git("rev-parse", "HEAD^{tree}"),
        "script": SCRIPT,
        "script_sha256": sha(raw(ROOT / SCRIPT)),
        "files_sha256": {name: sha(raw(ROOT / name)) for name in sorted(files)},
        "clean": True,
    }


def runtime_snapshot() -> dict[str, Any]:
    return {
        "python": sys.version,
        "executable": str(Path(sys.executable).resolve()),
        "platform": platform.platform(),
        "dependencies": {name: importlib.metadata.version(name) for name in ("Pillow", "numpy")},
    }


def scopes(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    anchor = CASE["anchor_source_sequence"]
    return {
        "full": rows,
        "before_anchor": [r for r in rows if r["source_sequence"] < anchor],
        "anchor": [r for r in rows if r["source_sequence"] == anchor],
        "strictly_after_anchor": [r for r in rows if r["source_sequence"] > anchor],
    }


def derive_selection(manifest: dict[str, Any], old: dict[str, Any]) -> dict[str, Any]:
    from maple_vision.recording_tracking import _actor_selection_spec

    same(old.get("schema_version"), 1, "old selection schema")
    same(_actor_selection_spec(manifest, old), old, "old normalized selection")
    result = copy.deepcopy(old)
    result.update(schema_version=2, initialization=dict(INITIALIZATION))
    same(_actor_selection_spec(manifest, result), result, "derived selection")
    return result


def original_metadata(run: Path, report: dict[str, Any], manifest: dict[str, Any]):
    """Validate metadata links only; deliberately never open the ONNX/weight files."""
    from maple_vision.actor_cue import _source

    envelope = read(run / "model/recording-model.json", 1024 * 1024)
    onnx = read(run / "model/onnx-manifest.json", 1024 * 1024)
    summary = read(run / "summary.json")
    same(sha(raw(run / "summary.json")), CASE["summary_sha256"], "closed v4 summary")
    same(summary.get("status"), "completed", "closed v4 status")
    same(
        sha(raw(ROOT / ORIGINAL_PROTOCOL)),
        CASE["original_protocol_sha256"],
        "original registered protocol",
    )
    same(
        summary["proof"]["protocol_sha256"],
        CASE["original_protocol_sha256"],
        "original result protocol binding",
    )
    digest = CASE["original_model_sha256"]
    for value in (
        summary.get("model_sha256"),
        envelope.get("model_sha256"),
        onnx.get("model_sha256"),
    ):
        same(value, digest, "original model metadata hash")
    envelope_sha = sha(raw(run / "model/recording-model.json"))
    same(summary.get("recording_model_contract_sha256"), envelope_sha, "summary envelope")
    same(
        envelope.get("onnx_manifest_sha256"),
        sha(raw(run / "model/onnx-manifest.json")),
        "ONNX metadata",
    )
    metadata = report["detector_metadata"]
    region = metadata["region_identity"]
    same(report.get("model_identity_bound"), True, "original report model binding")
    same(metadata.get("model_identity_bound"), True, "original detector model binding")
    same(metadata.get("model_sha256"), digest, "original detector model")
    same(region.get("source"), _source(manifest), "original detector source")
    same(region.get("recording_model_contract"), envelope, "original detector envelope")
    same(region.get("recording_model_contract_sha256"), envelope_sha, "original envelope bytes")
    same(region["model"].get("manifest"), onnx, "original raw ONNX manifest")
    same(region["model"].get("loaded_model_sha256"), digest, "original recorded loaded model")
    return {
        "original_model_sha256": digest,
        "recording_model_contract_sha256": envelope_sha,
        "onnx_manifest_sha256": sha(raw(run / "model/onnx-manifest.json")),
        "original_detector_metadata": metadata,
        "model_bytes_read": False,
        "original_model_file_reverified": False,
        "new_replay_model_identity_bound": False,
        "original_training_source": CASE["original_training_source"],
        "original_protocol_sha256": CASE["original_protocol_sha256"],
        "scope": "saved metadata and original report binding, not a new native model verification",
    }


def load_rows(path: Path) -> list[dict[str, Any]]:
    from maple_vision.catalog import strict_json

    lines = raw(path).splitlines()
    if len(lines) != CASE["frames"] or any(len(line) > 2 * 1024 * 1024 for line in lines):
        raise ValueError("saved observations differ from the bounded complete window")
    return [strict_json(line.decode("utf-8")) for line in lines]


def cache_frames(manifest: dict[str, Any], rows: list[dict[str, Any]]) -> tuple:
    """Extract immutable pixel identity and all saved detections; no review or anchor."""
    from maple_vision.contracts import Detection
    from maple_vision.recording_tracking import _original_time

    cache = []
    for item, row in zip(manifest["frames"], rows, strict=True):
        sequence = manifest.get("source_start_frame", 0) + item["sequence"]
        expected = {
            "sequence": item["sequence"],
            "source_sequence": sequence,
            "timestamp_ms": item["timestamp_ms"],
            "source_timestamp_ms": _original_time(manifest, item),
            "frame_sha256": item["sha256"],
            "frame_rgb_sha256": item["rgb_sha256"],
            "source_sha256": manifest["source_sha256"],
            "session_id": manifest["session_id"],
            "pts": item.get("pts"),
            "video_clock": manifest.get("video_clock"),
            "timebase": manifest["timebase"],
            "source_start_frame": manifest.get("source_start_frame", 0),
            "source_name": item["source_name"],
            "source_frame_sha256": item["source_sha256"],
        }
        same({key: row.get(key) for key in expected}, expected, "saved row frame identity")
        observation = row["belief"]["observation"]
        detections = tuple(
            Detection(d["class_id"], tuple(d["bbox"]), d["confidence"])
            for d in observation["detections"]
        )
        if len(detections) > 128 or any(
            d.bbox[2] > manifest["width"] or d.bbox[3] > manifest["height"] for d in detections
        ):
            raise ValueError("saved detection exceeds original frame or observation budget")
        players = [d for d in detections if d.class_id == "player"]
        expected_observation = {
            "sequence": sequence,
            "timestamp_ms": item["timestamp_ms"],
            "status": "unknown",
            "confidence": players[0].confidence if len(players) == 1 else 0.0,
            "detections": [
                {"class_id": d.class_id, "bbox": list(d.bbox), "confidence": d.confidence}
                for d in detections
            ],
            "hp_ratio": None,
            "mp_ratio": None,
            "map_id": None,
            "dialogue_visible": False,
            "source_id": f"recording-window:{row['tracking_window_id']}",
        }
        same(observation, expected_observation, "complete original detector-only observation")
        cache.append(
            (
                item["sequence"],
                sequence,
                item["timestamp_ms"],
                manifest["width"],
                manifest["height"],
                item["rgb_sha256"],
                detections,
            )
        )
    return tuple(cache)


class SavedObservationDetector:
    """Strict one-pass cache. Constructor has no labels, selection, or model handle."""

    __slots__ = ("_frames", "lookups")

    def __init__(self, frames: tuple):
        self._frames = frames
        self.lookups: list[dict[str, Any]] = []

    def detect(self, frame):
        index = len(self.lookups)
        if index >= len(self._frames):
            raise ValueError("saved lookup budget exceeded; cache cannot resume or repeat")
        local, source, timestamp, width, height, digest, detections = self._frames[index]
        same(
            [frame.sequence, frame.timestamp_ms, frame.width, frame.height, sha(frame.pixels)],
            [local, timestamp, width, height, digest],
            "exact ordered cached frame",
        )
        self.lookups.append(
            {
                "sequence": local,
                "source_sequence": source,
                "timestamp_ms": timestamp,
                "width": width,
                "height": height,
                "rgb_sha256": digest,
                "detections_sha256": sha(
                    encoded(
                        [
                            {
                                "class_id": d.class_id,
                                "bbox": list(d.bbox),
                                "confidence": d.confidence,
                            }
                            for d in detections
                        ]
                    )
                ),
            }
        )
        return detections


def input_snapshot(run: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    from maple_vision.recording_actor_evaluation import _labels
    from maple_vision.recording_tracking import _source_identity
    from maple_vision.recordings import _validated_manifest
    from maple_vision.state_estimation import StateConfig

    run = no_links(run)
    unvalidated = read(run / RECORDING / "manifest.json", 16 * 1024 * 1024)
    same(unvalidated.get("frame_count"), CASE["frames"], "complete fixed window")
    same(unvalidated.get("source_start_frame", 0), CASE["source_start_frame"], "fixed window start")
    same(unvalidated.get("source_sha256"), CASE["source_sha256"], "original video identity")
    manifest = _validated_manifest(run / RECORDING)
    old = read(ROOT / SELECTION, 1024 * 1024)
    same(sha(raw(ROOT / SELECTION)), CASE["selection_sha256"], "frozen v1 selection")
    same(old["anchor"]["source_sequence"], CASE["anchor_source_sequence"], "unchanged anchor")
    selection = derive_selection(manifest, old)
    labels_raw = raw(ROOT / LABELS)
    same(sha(labels_raw), CASE["labels_sha256"], "frozen visible-extent references")
    labels = _labels(labels_raw, manifest)
    counts = {}
    for name, rows in scopes(labels["frames"]).items():
        coverage = Counter(r["review"]["visibility"] if r["review"] else "unreviewed" for r in rows)
        if any(coverage[k] for k in ("unreviewed", "not_visible")):
            raise ValueError("fixed reference coverage changed")
        counts[name] = {
            "frames": len(rows),
            "visible": coverage["visible"],
            "uncertain": coverage["uncertain"],
        }
    same(counts, CASE["reference_counts"], "unchanged reference denominators")
    report = read(run / TRACKING / "report.json", 1024 * 1024)
    same(report["source"], _source_identity(manifest), "original tracking source")
    same(report["actor_selection_analysis"]["specification"], old, "original tracking selection")
    same(report["perception_mode"], "detector_only", "original observation adapter")
    if "movement_analysis" in report:
        raise ValueError("fixed legacy case has no movement analysis")
    config = StateConfig.from_dict(report["state_config"])
    same(config.to_dict(), report["state_config"], "original state configuration")
    for name in ("tracks", "preview"):
        suffix = "jsonl" if name == "tracks" else "gif"
        same(sha(raw(run / TRACKING / f"{name}.{suffix}")), report[f"{name}_sha256"], f"old {name}")
    rows = load_rows(run / TRACKING / "tracks.jsonl")
    for row in rows:
        same(row["tracking_window_id"], report["tracking_window_id"], "original window")
    cache = cache_frames(manifest, rows)
    baseline = read(run / BASELINE)
    for field, digest in {
        "manifest_raw_sha256": sha(raw(run / RECORDING / "manifest.json")),
        "labels_sha256": sha(labels_raw),
        "tracking_report_sha256": sha(raw(run / TRACKING / "report.json")),
        "tracks_sha256": report["tracks_sha256"],
        "preview_sha256": report["preview_sha256"],
        "tracking_window_id": report["tracking_window_id"],
    }.items():
        same(baseline["bindings"][field], digest, "historical actor binding " + field)
    same(baseline["actor_iou_threshold"], 0.5, "unchanged actor scoring threshold")
    same(baseline["bindings"]["state_config"], config.to_dict(), "historical state config")
    same(
        baseline["bindings"]["detector_metadata"],
        report["detector_metadata"],
        "historical metadata",
    )
    proof = original_metadata(run, report, manifest)
    paths = {"source/" + name: ROOT / name for name in (LABELS, SELECTION, ORIGINAL_PROTOCOL)}
    names = [
        f"{RECORDING}/manifest.json",
        f"{TRACKING}/tracks.jsonl",
        f"{TRACKING}/report.json",
        f"{TRACKING}/preview.gif",
        BASELINE,
        "summary.json",
        "model/recording-model.json",
        "model/onnx-manifest.json",
    ]
    names.extend(f"{RECORDING}/{item['file']}" for item in manifest["frames"])
    paths.update({"run/" + name: run / name for name in names})
    inventory = {name: sha(raw(path)) for name, path in sorted(paths.items())}
    summary = read(run / "summary.json")
    same(sha(raw(run / "summary.json")), CASE["summary_sha256"], "closed summary inventory")
    for alias, digest in inventory.items():
        if alias.startswith("run/") and alias != "run/summary.json":
            same(summary["files_sha256"].get(alias[4:]), digest, "closed summary file " + alias)
    contract = {
        "inputs": {"run_root": str(run), "files_sha256": inventory},
        "case": copy.deepcopy(CASE),
        "selection_v2": selection,
        "state_config": config.to_dict(),
        "actor_iou_threshold": 0.5,
        "preview": {
            "stride": report["preview"]["requested_stride"],
            "max_frames": report["preview"]["max_frames"],
        },
        "movement_enabled": False,
        "original_model_metadata": proof,
    }
    return contract, {"manifest": manifest, "rows": rows, "cache": cache, "paths": paths}


def budget() -> dict[str, int]:
    count = CASE["frames"]
    return {
        "track_calls": count,
        "benchmark_verify_calls": count,
        "saved_lookup_calls": count * 2,
        "native_model_calls": 0,
        "fresh_initialization_attempts": 2,
        "state_update_calls_maximum": count * 2 + 2,
        "track_recording_invocations": 1,
        "benchmark_actor_recording_invocations": 1,
        "verify_recording_tracking_invocations": 1,
    }


def contract(run: Path, protocol_path: Path, output: Path):
    run, protocol_path, output = map(no_links, (run, protocol_path, output))
    if output == protocol_path or protocol_path.is_relative_to(output):
        raise ValueError("protocol must be outside the registered output")
    for path in (output, protocol_path):
        if any(path.is_relative_to(parent) for parent in (ROOT, run)):
            raise ValueError("new evidence must be outside frozen source and input run")
    source = source_snapshot()
    bound, loaded = input_snapshot(run)
    return {
        "schema_version": 1,
        "kind": "recording_fresh_actor_anchor_protocol",
        "registered_protocol": str(protocol_path),
        "registered_output": str(output),
        "implementation": source,
        "runtime": runtime_snapshot(),
        **bound,
        "budget": budget(),
        "strategy": dict(INITIALIZATION),
        "attempt_count": 1,
        "execution_mode": "saved_observation_state_replay",
        "automatic_resume_or_retry": False,
        "new_model_inference": False,
        "parameter_search": False,
        "reference_changes_allowed": False,
        "identity_acceptance_established": False,
        "deployment_promoted": False,
    }, loaded


def register(run: Path, protocol_path: Path, output: Path) -> dict[str, Any]:
    if protocol_path.exists() or output.exists():
        raise FileExistsError("registration and attempt destinations must be new")
    document, _ = contract(run, protocol_path, output)
    same(source_snapshot(), document["implementation"], "source unchanged during registration")
    document["registered_at"] = datetime.now(UTC).isoformat()
    write(protocol_path, document)
    return {
        "registered": True,
        "protocol_sha256": sha(raw(protocol_path)),
        "saved_lookup_calls": 0,
        "state_update_calls": 0,
        "scoring_calls": 0,
        "native_model_calls": 0,
        "registered_output": str(output),
    }


class Witness:
    """Count actual Python entries/yields without replacing the production state code."""

    def __init__(self, old_rows: list[dict[str, Any]]):
        self.old_rows = old_rows
        self.phase = ""
        self.counts: Counter[str] = Counter()
        self.observation_checks: list[dict[str, Any]] = []
        self.initialization_events: list[dict[str, Any]] = []
        self.caches: dict[str, SavedObservationDetector] = {}

    @contextmanager
    def observe(self):
        from maple_vision import recording_actor_evaluation as actors
        from maple_vision import recording_tracking as tracking
        from maple_vision.actor_selection import ActorSelector
        from maple_vision.state_estimation import TemporalStateEstimator

        if sys.getprofile() is not None:
            raise ValueError("diagnostic requires exclusive bounded call instrumentation")
        targets = {
            TemporalStateEstimator.update.__code__: (
                "state_update_calls",
                budget()["state_update_calls_maximum"],
            ),
            ActorSelector.prepare_fresh_anchor.__code__: ("fresh_initialization_attempts", 2),
            tracking.track_recording.__code__: ("track_recording_invocations", 1),
            actors.benchmark_actor_recording.__code__: ("benchmark_actor_recording_invocations", 1),
            tracking.verify_recording_tracking.__code__: (
                "verify_recording_tracking_invocations",
                1,
            ),
        }

        def profile(frame, event, arg):
            code = frame.f_code
            if event == "call" and code in targets:
                name, maximum = targets[code]
                self.counts[name] += 1
                if self.counts[name] > maximum:
                    raise ValueError("registered call budget exceeded: " + name)
            if (
                code is tracking._tracked_frames.__code__
                and event == "return"
                and isinstance(arg, tuple)
            ):
                row = arg[0]
                index = row["sequence"]
                actual = copy.deepcopy(row["belief"]["observation"])
                original = self.old_rows[index]["belief"]["observation"]
                new_source = actual.pop("source_id")
                same(
                    new_source,
                    "recording-window:" + row["tracking_window_id"],
                    "new observation source",
                )
                same(
                    actual,
                    {k: v for k, v in original.items() if k != "source_id"},
                    "all observation fields except new source_id",
                )
                self.observation_checks.append(
                    {
                        "pass": self.phase,
                        "sequence": index,
                        "source_sequence": row["source_sequence"],
                        "original_observation_sha256": sha(encoded(original)),
                        "new_observation_sha256": sha(encoded(row["belief"]["observation"])),
                        "new_source_id": new_source,
                        "row_sha256": sha(encoded(row)),
                        "equal_except_source_id": True,
                    }
                )
                if "actor_initialization" in row:
                    self.initialization_events.append(
                        {"pass": self.phase, "event": copy.deepcopy(row["actor_initialization"])}
                    )

        sys.setprofile(profile)
        try:
            yield
        finally:
            sys.setprofile(None)

    def document(self):
        lookups = [
            {"pass": name, **row} for name, cache in self.caches.items() for row in cache.lookups
        ]
        return {
            "schema_version": 1,
            "kind": "fresh_actor_anchor_call_witness",
            "counts": {
                **dict(self.counts),
                "saved_lookup_calls": len(lookups),
                "native_model_calls": 0,
            },
            "saved_lookups": lookups,
            "observation_checks": self.observation_checks,
            "initialization_events": self.initialization_events,
            "measurement": "actual cache successes, Python function entries and generator yields",
        }


def result_scopes(report: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for name, rows in scopes(report["diagnostics"]).items():
        visible = sum(r["reference_visibility"] == "visible" for r in rows)
        correct = sum(r["outcome"] == "correct_target" for r in rows)
        invalid = next((r for r in rows if r["selection"]["status"] == "invalidated"), None)
        missed = next(
            (
                r
                for r in rows
                if r["reference_visibility"] == "visible" and r["outcome"] != "correct_target"
            ),
            None,
        )
        result[name] = {
            "frames": len(rows),
            "visible": visible,
            "uncertain": sum(r["reference_visibility"] == "uncertain" for r in rows),
            "correct_target_frames": correct,
            "target_recall": correct / visible if visible else None,
            "selection_status_counts": dict(Counter(r["selection"]["status"] for r in rows)),
            "outcomes": dict(Counter(r["outcome"] for r in rows)),
            "first_invalidated_selection": invalid,
            "first_visible_not_correct": missed,
        }
    return result


def execute(protocol_path: Path, protocol_sha256: str) -> dict[str, Any]:
    from maple_vision.recording_actor_evaluation import benchmark_actor_recording
    from maple_vision.recording_tracking import track_recording
    from maple_vision.state_estimation import StateConfig

    same(sha(raw(protocol_path)), protocol_sha256, "explicit registered protocol SHA256")
    document = read(protocol_path)
    output, run = Path(document["registered_output"]), Path(document["inputs"]["run_root"])
    if output.exists() or output.is_symlink():
        raise FileExistsError("one diagnostic attempt already exists; no resume or retry")
    expected, loaded = contract(run, protocol_path, output)
    registered_at = document.get("registered_at")
    if not isinstance(registered_at, str) or not registered_at:
        raise ValueError("registration timestamp is required")
    try:
        registered_time = datetime.fromisoformat(registered_at)
        if (
            registered_time.tzinfo is None
            or registered_time.utcoffset().total_seconds() != 0
            or registered_time > datetime.now(UTC)
        ):
            raise ValueError("registration must be in UTC before execution")
    except (ValueError, AttributeError) as exc:
        raise ValueError("registration must have a valid past UTC timestamp") from exc
    same(document, {**expected, "registered_at": registered_at}, "frozen registration")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.mkdir()  # Exclusive one-attempt reservation, including failed attempts.
    started = datetime.now(UTC).isoformat()
    write(
        output / "attempt-start.json",
        {
            "protocol_sha256": protocol_sha256,
            "started_at": started,
            "one_attempt_reserved": True,
            "automatic_resume_or_retry": False,
        },
    )
    witness = Witness(loaded["rows"])
    phase = "tracking"
    try:
        write(output / "actor-selection.json", document["selection_v2"])
        with witness.observe():
            witness.phase = "track"
            detector = SavedObservationDetector(loaded["cache"])
            witness.caches[witness.phase] = detector
            track_recording(
                run / RECORDING,
                output / "tracking",
                detector,
                state_config=StateConfig.from_dict(document["state_config"]),
                actor_selection=document["selection_v2"],
                preview_stride=document["preview"]["stride"],
                preview_max_frames=document["preview"]["max_frames"],
            )
            phase = "actor_benchmark"
            witness.phase = "benchmark_verify"
            detector = SavedObservationDetector(loaded["cache"])
            witness.caches[witness.phase] = detector
            actor = benchmark_actor_recording(
                run / RECORDING,
                output / "tracking",
                ROOT / LABELS,
                output / "actor.json",
                detector,
                actor_iou_threshold=document["actor_iou_threshold"],
            )
        evidence = witness.document()
        expected_counts = {
            key: value
            for key, value in budget().items()
            if key not in {"track_calls", "benchmark_verify_calls", "state_update_calls_maximum"}
        }
        rebuilt = sum(
            row["event"]["status"] == "rebuilt" for row in evidence["initialization_events"]
        )
        expected_counts["state_update_calls"] = CASE["frames"] * 2 + rebuilt
        same(evidence["counts"], expected_counts, "actual completed call budget")
        for name, cache in witness.caches.items():
            same(len(cache.lookups), CASE["frames"], name + " complete cached pass")
            checks = [r for r in evidence["observation_checks"] if r["pass"] == name]
            same(
                [r["sequence"] for r in checks],
                list(range(CASE["frames"])),
                name + " complete observations",
            )
        same(len(evidence["initialization_events"]), 2, "two observed initialization attempts")
        same(
            evidence["initialization_events"][0]["event"],
            evidence["initialization_events"][1]["event"],
            "recomputed initialization event",
        )
        same(actor["verification"]["model_identity_bound"], False, "custom cache is not a model")
        same(
            actor["verification"]["frames_verified"], CASE["frames"], "benchmark full verification"
        )
        phase = "final_input_check"
        after = {name: sha(raw(path)) for name, path in loaded["paths"].items()}
        same(after, document["inputs"]["files_sha256"], "all bound inputs unchanged")
        same(source_snapshot(), document["implementation"], "frozen source unchanged")
        same(sha(raw(protocol_path)), protocol_sha256, "protocol unchanged")
        write(
            output / "input-verification.json",
            {
                "before": document["inputs"]["files_sha256"],
                "after": after,
                "unchanged": True,
                "implementation_unchanged": True,
                "protocol_sha256": protocol_sha256,
            },
        )
        write(output / "call-witness.json", evidence)
        scoped = result_scopes(actor)
        summary = {
            "schema_version": 1,
            "kind": "recording_fresh_actor_anchor_result",
            "status": "completed",
            "started_at": started,
            "completed_at": datetime.now(UTC).isoformat(),
            "protocol_sha256": protocol_sha256,
            "implementation": document["implementation"],
            "runtime": document["runtime"],
            "execution_mode": document["execution_mode"],
            "counts": evidence["counts"],
            "original_model_metadata": document["original_model_metadata"],
            "full_window": scoped["full"],
            "before_anchor": scoped["before_anchor"],
            "anchor": scoped["anchor"],
            "strictly_after_anchor": scoped["strictly_after_anchor"],
            "first_failure": scoped["full"]["first_invalidated_selection"],
            "initialization_events": evidence["initialization_events"],
            "model_identity_bound": False,
            "native_model_inference_performed": False,
            "source_pixel_model_inference_performed": False,
            "inputs_unchanged": True,
            "reference_semantics": CASE["reference_semantics"],
            "independent_holdout": False,
            "identity_acceptance_established": False,
            "deployment_promoted": False,
            "baseline_actor_sha256": document["inputs"]["files_sha256"]["run/" + BASELINE],
            "actor_report_sha256": sha(raw(output / "actor.json")),
            "call_witness_sha256": sha(raw(output / "call-witness.json")),
            "input_verification_sha256": sha(raw(output / "input-verification.json")),
            "limitations": [
                "calibration anchor is excluded from strictly-after-anchor scores",
                "uncertain references are neither successful identity matches nor negative targets",
                "cached observations cannot establish new pixel inference or model binding",
                "new replay is not real-world identity acceptance or product completion",
            ],
        }
        write(output / "summary.json", summary)
        write(
            output / "output-inventory.json",
            {
                "files_sha256": {
                    p.relative_to(output).as_posix(): sha(raw(p))
                    for p in sorted(output.rglob("*"))
                    if p.is_file()
                },
                "excluded_self": "output-inventory.json",
            },
        )
        return summary
    except BaseException as exc:
        after_failure: dict[str, str | None] = {}
        for name, path in loaded["paths"].items():
            try:
                after_failure[name] = sha(raw(path))
            except (OSError, ValueError):
                after_failure[name] = None
        try:
            source_unchanged = encoded(source_snapshot()) == encoded(document["implementation"])
            protocol_unchanged = sha(raw(protocol_path)) == protocol_sha256
        except (OSError, ValueError, subprocess.CalledProcessError):
            source_unchanged = protocol_unchanged = False
        write(
            output / "attempt-failure.json",
            {
                "status": "failed",
                "phase": phase,
                "protocol_sha256": protocol_sha256,
                "started_at": started,
                "failed_at": datetime.now(UTC).isoformat(),
                "error_type": type(exc).__name__,
                "error": str(exc),
                "partial_witness": witness.document(),
                "inputs_before": document["inputs"]["files_sha256"],
                "inputs_after": after_failure,
                "inputs_unchanged": after_failure == document["inputs"]["files_sha256"],
                "implementation_unchanged": source_unchanged,
                "protocol_unchanged": protocol_unchanged,
                "automatic_resume_or_retry": False,
                "successful_results_claimed": False,
            },
        )
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    registration = commands.add_parser("register", help="freeze inputs; no state update or scoring")
    registration.add_argument("--run-root", type=Path, required=True)
    registration.add_argument("--protocol", type=Path, required=True)
    registration.add_argument("--output", type=Path, required=True)
    execution = commands.add_parser("run", help="one registered attempt; failure is permanent")
    execution.add_argument("--protocol", type=Path, required=True)
    execution.add_argument("--protocol-sha256", required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT / "src"))
    with native_guard():
        result = (
            register(args.run_root, args.protocol, args.output)
            if args.command == "register"
            else execute(args.protocol, args.protocol_sha256)
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
