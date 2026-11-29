"""Open bounded, source-bound recording results without running their model.

The catalog is a fixed file below the workbench workspace. It is not a path API,
a model registry, or a fresh inference/accuracy verification. Reports are loaded
as immutable display snapshots after their input and artifact bindings agree.
"""

from __future__ import annotations

import copy
import hashlib
import io
import math
import os
import threading
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image

from .catalog import canonical_json
from .contracts import Detection
from .evaluation import _threshold
from .local_files import read_regular
from .movement_hypotheses import MovementConfig
from .recording_actor_evaluation import _labels as actor_labels
from .recording_candidate_evaluation import _object_matches
from .recording_candidates import CandidatePairingConfig
from .recording_dataset import (
    MAX_ANNOTATION_BYTES,
    RECORDING_DETECTION_CLASSES,
    validate_recording_annotations,
)
from .recording_movement_evaluation import (
    MAX_BENCHMARK_BYTES,
    MAX_MANIFEST_BYTES,
    _chunks,
    _document,
    _frame_identity,
    _manifest_hash,
    _manifest_snapshot,
)
from .recording_movement_evaluation import (
    _labels as movement_labels,
)
from .recording_reference_projection import validate_recording_reference_projection
from .recording_tracking import (
    MAX_PREVIEW_BYTES,
    MAX_PREVIEW_FRAMES,
    MAX_REPORT_BYTES,
    MAX_TRACK_BYTES,
    _actor_selection_spec,
    _read_report,
    _source_identity,
    actor_selection_identity,
    validate_actor_initialization_rows,
)
from .recordings import _load_frame, _validated_manifest
from .state_estimation import StateConfig

MAX_CATALOG_BYTES = 64 * 1024
MAX_RESULTS = 32
MAX_DISPLAY_BYTES = 256 * 1024 * 1024
_KINDS = {
    "recording_candidate_benchmark",
    "recording_assigned_candidate_benchmark",
    "recording_actor_benchmark",
    "recording_movement_benchmark",
}
_CHECKS = {
    "source_pixels_checked": True,
    "artifact_bindings_checked": True,
    "inference_performed": False,
    "metrics_recomputed": False,
    "saved_verification_is_current_verification": False,
}


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _same(first: object, second: object, label: str) -> None:
    if canonical_json(first) != canonical_json(second):
        raise ValueError(f"recording result {label} differs from its bound source")


def _text(value: object, label: str, maximum: int = 128) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > maximum
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError(f"invalid recording result {label}")
    return value


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _tree(path: Path) -> None:
    """Reject indirection before any existing source validator reads the tree."""
    count = 0
    for directory, directories, filenames in os.walk(path, followlinks=False):
        for name in (*directories, *filenames):
            count += 1
            child = Path(directory) / name
            if count > 12000 or _linked(child):
                raise ValueError("recording result tree exceeds its limit or contains links")
            if not child.is_dir() and not child.is_file():
                raise ValueError("recording result tree contains a non-regular entry")


def _boxes(values: object, label: str, *, tracks: bool = False) -> list[dict[str, Any]]:
    if not isinstance(values, list) or len(values) > 512:
        raise ValueError(f"invalid recording result {label}")
    identities = set()
    for item in values:
        if not isinstance(item, dict):
            raise ValueError(f"invalid recording result {label}")
        _text(item.get("class_id"), "object class", 64)
        box = item.get("bbox")
        if (
            not isinstance(box, list)
            or len(box) != 4
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
            or not box[0] < box[2]
            or not box[1] < box[3]
            or any(abs(v) > 1_000_000 for v in box)
        ):
            raise ValueError("invalid recording result object bbox")
        confidence = item.get("confidence")
        if (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not 0 <= confidence <= 1
        ):
            raise ValueError("invalid recording result object confidence")
        if tracks:
            identity = _text(item.get("track_id"), "track ID", 128)
            if identity in identities:
                raise ValueError("duplicate recording result track ID")
            identities.add(identity)
            _text(item.get("association"), "track association", 64)
            if any(
                type(item.get(name)) is not bool
                for name in ("observed_this_frame", "identity_uncertain")
            ):
                raise ValueError("invalid recording result track state")
    return values


def _tracking_identity(manifest: dict[str, Any], report: dict[str, Any]) -> None:
    if (
        type(report.get("schema_version")) is not int
        or report["schema_version"] != 1
        or report.get("kind") != "recording_tracking_replay"
        or report.get("mode") != "read_only"
        or report.get("scope") != "single_imported_recording_window"
        or report.get("action_execution") != "none"
        or report.get("session_id") != manifest["session_id"]
        or report.get("source_sha256") != manifest["source_sha256"]
        or type(report.get("retain_detection_hypotheses")) is not bool
        or not isinstance(report.get("detector_metadata"), dict)
    ):
        raise ValueError("unsupported or mismatched recording tracking report")
    _same(report.get("source"), _source_identity(manifest), "source identity")
    config = StateConfig.from_dict(report.get("state_config"))
    identity: dict[str, object] = {
        "recording_manifest": manifest,
        "state_config": config.to_dict(),
        "detector_metadata": report["detector_metadata"],
        "retain_detection_hypotheses": report["retain_detection_hypotheses"],
    }
    if "movement_analysis" in report:
        analysis = report["movement_analysis"]
        if not isinstance(analysis, dict):
            raise ValueError("invalid saved movement analysis")
        identity["movement_hypotheses"] = {
            "algorithm_version": _text(analysis.get("algorithm_version"), "movement version"),
            "config": MovementConfig.from_dict(analysis.get("config")).to_dict(),
        }
    if "actor_selection_analysis" in report:
        analysis = report["actor_selection_analysis"]
        if not isinstance(analysis, dict):
            raise ValueError("invalid saved actor selection analysis")
        specification = _actor_selection_spec(manifest, analysis.get("specification"))
        actor_identity = actor_selection_identity(specification)
        _same(
            analysis.get("algorithm_version"),
            actor_identity["algorithm_version"],
            "actor algorithm version",
        )
        identity["actor_selection"] = actor_identity
    _same(report.get("tracking_window_id"), _sha(canonical_json(identity).encode()), "window ID")


def _rows(manifest: dict[str, Any], report: dict[str, Any], replay: Path) -> list[dict[str, Any]]:
    rows = []
    statuses: Counter[str] = Counter()
    classes: Counter[str] = Counter()
    associations: Counter[str] = Counter()
    selections: Counter[str] = Counter()
    selection_reasons: Counter[str] = Counter()
    movements: Counter[str] = Counter()
    for item, raw in zip(
        manifest["frames"],
        _chunks(replay / "tracks.jsonl", MAX_TRACK_BYTES, lines=True),
        strict=True,
    ):
        row = _document(raw, "saved tracking row")
        expected = _frame_identity(manifest, item)
        _same(
            {key: row.get("frame_rgb_sha256" if key == "rgb_sha256" else key) for key in expected},
            expected,
            "trajectory frame identity",
        )
        for key, value in (
            ("schema_version", 1),
            ("session_id", manifest["session_id"]),
            ("tracking_window_id", report["tracking_window_id"]),
            ("source_sha256", manifest["source_sha256"]),
            ("frame_sha256", item["sha256"]),
            ("source_frame_sha256", item["source_sha256"]),
            ("source_start_frame", manifest.get("source_start_frame", 0)),
            ("source_name", item["source_name"]),
            ("timebase", manifest["timebase"]),
            ("video_clock", manifest.get("video_clock")),
        ):
            _same(row.get(key), value, f"trajectory {key}")
        belief = row.get("belief")
        if not isinstance(belief, dict) or not isinstance(belief.get("observation"), dict):
            raise ValueError("invalid saved belief")
        for key in ("actor_selection", "movement"):
            if (key in row) != (key + "_analysis" in report):
                raise ValueError("saved frame analysis differs from the report configuration")
        observation = belief["observation"]
        for key, value in (
            ("sequence", expected["source_sequence"]),
            ("timestamp_ms", item["timestamp_ms"]),
            ("source_id", f"recording-window:{report['tracking_window_id']}"),
        ):
            _same(observation.get(key), value, f"observation {key}")
        if observation.get("status") not in {"known", "unknown", "stale", "conflicted"}:
            raise ValueError("unsupported saved observation status")
        detections = _boxes(observation.get("detections"), "detections")
        tracks = _boxes(belief.get("tracks"), "tracks", tracks=True)
        statuses[observation["status"]] += 1
        classes.update(d["class_id"] for d in detections)
        associations.update(t["association"] for t in tracks)
        if "actor_selection_analysis" in report:
            selection = row.get("actor_selection")
            if not isinstance(selection, dict) or selection.get("status") not in {
                "waiting",
                "selected",
                "invalidated",
            }:
                raise ValueError("invalid saved actor selection")
            selected_id = selection.get("actor_track_id")
            if selection["status"] == "selected":
                if (
                    sum(
                        t["track_id"] == selected_id
                        and t["observed_this_frame"]
                        and t["class_id"] == "player"
                        for t in tracks
                    )
                    != 1
                ):
                    raise ValueError("saved selection has no unique current player track")
            elif selected_id is not None:
                raise ValueError("saved unselected actor declares a track")
            selections[selection["status"]] += 1
            selection_reasons[_text(selection.get("reason"), "selection reason")] += 1
        if "movement_analysis" in report:
            movement = row.get("movement")
            if not isinstance(movement, dict) or movement.get("state") not in {
                "unknown",
                "near_rope",
                "climbing_candidate",
                "platform_arrival_candidate",
            }:
                raise ValueError("unsupported saved movement state")
            movements[movement["state"]] += 1
        rows.append(row)
    for key, value in (
        ("frames_processed", len(rows)),
        (
            "frames_with_detections",
            sum(bool(r["belief"]["observation"]["detections"]) for r in rows),
        ),
        ("frames_with_tracks", sum(bool(r["belief"]["tracks"]) for r in rows)),
        ("status_counts", dict(statuses)),
        ("detections_by_class", dict(classes)),
        ("association_counts", dict(associations)),
    ):
        _same(report.get(key), value, f"stored {key}")
    if "actor_selection_analysis" in report:
        _same(
            report["actor_selection_analysis"].get("status_counts"),
            dict(selections),
            "selection counts",
        )
        _same(
            report["actor_selection_analysis"].get("reason_counts"),
            dict(selection_reasons),
            "selection reasons",
        )
    if "movement_analysis" in report:
        _same(report["movement_analysis"].get("state_counts"), dict(movements), "movement counts")
    validate_actor_initialization_rows(manifest, report, rows)
    return rows


def _preview(raw: bytes, report: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    spec = report["preview"]
    mapping = spec.get("mapping")
    if (
        not isinstance(mapping, list)
        or not 1 <= len(mapping) <= MAX_PREVIEW_FRAMES
        or any(not isinstance(item, dict) for item in mapping)
    ):
        raise ValueError("invalid saved preview mapping")
    _same(report.get("preview_frames"), len(mapping), "preview count")
    _same(spec.get("sequences"), [item.get("sequence") for item in mapping], "preview sequences")
    with Image.open(io.BytesIO(raw)) as image:
        if image.format != "GIF" or image.size != (spec.get("width"), spec.get("height")):
            raise ValueError("saved preview format or dimensions differ")
        if image.width * image.height > 2 * 1024 * 1024 or getattr(image, "n_frames", 1) != len(
            mapping
        ):
            raise ValueError("saved preview exceeds frame/dimension limits")
        previous = -1
        for index, item in enumerate(mapping):
            sequence = item.get("sequence")
            if type(sequence) is not int or not previous < sequence < len(rows):
                raise ValueError("saved preview mapping is not ordered")
            previous = sequence
            for key in (
                "source_sequence",
                "timestamp_ms",
                "source_timestamp_ms",
                "pts",
                "frame_rgb_sha256",
            ):
                _same(item.get(key), rows[sequence].get(key), f"preview {key}")
            image.seek(index)
            with image.convert("RGB") as rgb:
                _same(item.get("rendered_rgb_sha256"), _sha(rgb.tobytes()), "saved rendered pixels")
            _same(item.get("duration_ms"), image.info.get("duration"), "preview duration")


def _candidate_reference_contract(
    report: dict[str, Any], labels: dict[str, Any], tracking: dict[str, Any]
) -> None:
    """Check label coverage and stored thresholds, without recomputing prediction scores."""
    frames = labels["frames"]
    if any(frame["split"] not in {"evaluation", "excluded"} for frame in frames):
        raise ValueError("saved candidate scoring requires evaluation/excluded references")
    reviewed = [frame for frame in frames if frame["split"] == "evaluation"]
    _same(report.get("reviewed_frames"), len(reviewed), "candidate reviewed frame count")
    metadata = tracking["detector_metadata"]
    identity = metadata.get("region_identity")
    if metadata.get("region_identity_bound") is not True or not isinstance(identity, dict):
        raise ValueError("saved candidate scoring requires a bound detector region")
    _same(identity.get("region"), labels["region"], "candidate detector region")
    model = identity.get("model")
    if not isinstance(model, dict):
        raise ValueError("saved candidate scoring requires its bound model thresholds")
    confidence = _threshold(
        report["candidate_confidence_threshold"], "candidate_confidence_threshold"
    )
    iou = _threshold(report["candidate_iou_threshold"], "candidate_iou_threshold", positive=True)
    _same(
        confidence,
        _threshold(model["confidence_threshold"], "bound_candidate_confidence"),
        "candidate model confidence threshold",
    )
    CandidatePairingConfig.from_dict(report.get("pairing_config"))
    coverage = {
        name: dict(
            Counter(
                "complete_frames" if name in frame["complete_classes"] else "partial_frames"
                for frame in reviewed
            )
        )
        for name in RECORDING_DETECTION_CLASSES
    }
    _same(report.get("class_coverage"), coverage, "candidate reviewed class coverage")
    metrics, known, pairs = (
        report.get("class_metrics_on_complete_frames"),
        report.get("known_reference_coverage"),
        report.get("pair_metrics_on_complete_frames"),
    )
    if (
        not isinstance(metrics, dict)
        or set(metrics) != set(RECORDING_DETECTION_CLASSES)
        or not isinstance(known, dict)
        or set(known) != set(RECORDING_DETECTION_CLASSES)
        or not isinstance(pairs, dict)
    ):
        raise ValueError("saved candidate scoring requires its class and pair coverage")
    for name in RECORDING_DETECTION_CLASSES:
        class_metrics, class_known = metrics[name], known[name]
        if not isinstance(class_metrics, dict) or not isinstance(class_known, dict):
            raise ValueError("invalid saved candidate class coverage")
        for key, expected in (
            ("images", coverage[name].get("complete_frames", 0)),
            ("classes", [name]),
            ("confidence_threshold", confidence),
            ("iou_threshold", iou),
        ):
            _same(class_metrics.get(key), expected, f"candidate {name} {key}")
        micro, per_class = class_metrics.get("micro"), class_metrics.get("per_class")
        if (
            not isinstance(micro, dict)
            or not isinstance(per_class, dict)
            or set(per_class) != {name}
            or not isinstance(per_class[name], dict)
        ):
            raise ValueError("invalid saved candidate metric denominators")
        reference_count = sum(
            item["class_id"] == name
            for frame in reviewed
            if name in frame["complete_classes"]
            for item in frame["objects"]
        )
        _same(micro.get("ground_truth"), reference_count, f"candidate {name} metric denominator")
        _same(
            per_class[name].get("ground_truth"),
            reference_count,
            f"candidate {name} class metric denominator",
        )
        _same(
            class_known.get("reference_objects"),
            sum(item["class_id"] == name for frame in reviewed for item in frame["objects"]),
            f"candidate {name} provided reference count",
        )
    complete_pairs = [
        frame
        for frame in reviewed
        if frame["association_coverage"] == "complete"
        and set(frame["complete_classes"]) == set(RECORDING_DETECTION_CLASSES)
    ]
    for key, expected in (
        ("complete_reference_frames", len(complete_pairs)),
        ("partial_reference_frames", len(reviewed) - len(complete_pairs)),
        ("reference_pairs", sum(len(frame["associations"]) for frame in complete_pairs)),
    ):
        _same(pairs.get(key), expected, f"candidate pair {key}")


class RecordingResults:
    """A fixed-root, explicit catalog of immutable result-display snapshots."""

    def __init__(self, root: Path) -> None:
        self._lock = threading.RLock()
        self.root = Path(root).absolute()
        self._entries: dict[str, dict[str, Any]] = {}
        self._configured = False
        self._error: str | None = None
        self.reload()

    def _path(self, value: object, *, directory: bool = False) -> Path:
        name = _text(value, "relative path", 512)
        relative = PurePosixPath(name)
        if (
            relative.is_absolute()
            or str(relative) != name
            or "\\" in name
            or ":" in name
            or any(part in {".", ".."} for part in relative.parts)
            or _linked(self.root)
            or not self.root.is_dir()
        ):
            raise ValueError("recording result paths must stay inside their explicit catalog root")
        path = self.root
        for part in relative.parts:
            path = path / part
            if _linked(path):
                raise ValueError("recording result paths cannot contain links or junctions")
        if not path.resolve().is_relative_to(self.root.resolve()) or not (
            path.is_dir() if directory else path.is_file()
        ):
            raise ValueError("recording result path is missing or outside its catalog root")
        return path

    def reload(self) -> dict[str, Any]:
        # FastAPI runs these synchronous endpoints in worker threads. Serialize
        # reloads and readers so a delayed valid load cannot publish after a
        # newer failed load, or expose a partially reset snapshot.
        with self._lock:
            return self._reload()

    def _reload(self) -> dict[str, Any]:
        self._entries = {}
        self._error = None
        index = self.root / "index.json"
        self._configured = index.exists() or _linked(index) or _linked(self.root)
        if not self._configured:
            return self.catalog()
        try:
            raw = read_regular(
                self._path("index.json"), MAX_CATALOG_BYTES, "recording result catalog"
            )
            catalog = _document(raw, "recording result catalog")
            if (
                set(catalog) != {"schema_version", "kind", "entries"}
                or type(catalog.get("schema_version")) is not int
                or catalog["schema_version"] != 1
                or catalog.get("kind") != "recording_result_catalog"
                or not isinstance(catalog.get("entries"), list)
                or not 1 <= len(catalog["entries"]) <= MAX_RESULTS
            ):
                raise ValueError("invalid recording result catalog fields or entry count")
            loaded = {}
            budget = 0
            for entry in catalog["entries"]:
                result, consumed = self._load(entry)
                budget += consumed
                if budget > MAX_DISPLAY_BYTES or result["id"] in loaded:
                    raise ValueError(
                        "recording result catalog exceeds its budget or repeats a result"
                    )
                loaded[result["id"]] = result
            if read_regular(self._path("index.json"), MAX_CATALOG_BYTES, "catalog") != raw:
                raise ValueError("recording result catalog changed while loading")
            self._entries = loaded
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            EOFError,
            RecursionError,
            Image.DecompressionBombError,
        ) as exc:
            self._error = str(exc)[:1000]
        return self.catalog()

    def _load(self, entry: object) -> tuple[dict[str, Any], int]:
        if not isinstance(entry, dict) or set(entry) != {
            "title",
            "recording",
            "replay",
            "benchmarks",
        }:
            raise ValueError("invalid recording result entry fields")
        title = _text(entry["title"], "title")
        recording, replay = (
            self._path(entry["recording"], directory=True),
            self._path(entry["replay"], directory=True),
        )
        _tree(recording)
        _tree(replay)
        manifest, manifest_raw = _manifest_snapshot(recording)
        report = _read_report(replay)
        report_raw = read_regular(replay / "report.json", MAX_REPORT_BYTES, "tracking report")
        _same(_document(report_raw, "tracking report"), report, "report snapshot")
        _tracking_identity(manifest, report)
        tracks_raw = read_regular(replay / "tracks.jsonl", MAX_TRACK_BYTES, "tracking rows")
        preview_raw = read_regular(replay / "preview.gif", MAX_PREVIEW_BYTES, "tracking preview")
        hashes = {"tracks.jsonl": _sha(tracks_raw), "preview.gif": _sha(preview_raw)}
        _same(report.get("files"), hashes, "artifact hashes")
        _same(report.get("tracks_sha256"), hashes["tracks.jsonl"], "tracks hash")
        _same(report.get("preview_sha256"), hashes["preview.gif"], "preview hash")
        rows = _rows(manifest, report, replay)
        _preview(preview_raw, report, rows)
        specs = entry["benchmarks"]
        if not isinstance(specs, list) or len(specs) > 4:
            raise ValueError("recording result accepts at most four benchmark reports")
        benchmarks = [
            self._benchmark(
                spec, recording, manifest, manifest_raw, report, report_raw, hashes, rows
            )
            for spec in specs
        ]
        if len({item["kind"] for item in benchmarks}) != len(benchmarks):
            raise ValueError("recording result repeats a benchmark kind")
        _same(_validated_manifest(recording), manifest, "source after loading")
        if (
            read_regular(recording / "manifest.json", MAX_MANIFEST_BYTES, "source manifest")
            != manifest_raw
        ):
            raise ValueError("recording source manifest changed while loading")
        for name, original, maximum in (
            ("report.json", report_raw, MAX_REPORT_BYTES),
            ("tracks.jsonl", tracks_raw, MAX_TRACK_BYTES),
            ("preview.gif", preview_raw, MAX_PREVIEW_BYTES),
        ):
            if read_regular(replay / name, maximum, name) != original:
                raise ValueError("recording result artifacts changed while loading")
        identity = _sha(
            canonical_json(
                {
                    "entry": entry,
                    "report_sha256": _sha(report_raw),
                    "benchmark_hashes": [b["report_sha256"] for b in benchmarks],
                }
            ).encode()
        )
        summaries = [self._frame_summary(row, benchmarks) for row in rows]
        return {
            "id": identity,
            "title": title,
            "entry": entry,
            "manifest": manifest,
            "manifest_raw": manifest_raw,
            "tracking_report": report,
            "rows": rows,
            "preview_sha256": hashes["preview.gif"],
            "benchmarks": benchmarks,
            "frames": summaries,
        }, len(tracks_raw) + len(preview_raw) + len(report_raw) + sum(
            b["bytes"] for b in benchmarks
        )

    def _benchmark(
        self,
        spec: object,
        recording: Path,
        manifest: dict[str, Any],
        manifest_raw: bytes,
        tracking: dict[str, Any],
        tracking_raw: bytes,
        hashes: dict[str, str],
        rows: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not isinstance(spec, dict) or set(spec) not in (
            {"report", "labels"},
            {"report", "labels", "collection", "projection"},
        ):
            raise ValueError("invalid recording benchmark catalog fields")
        report_path, labels_path = self._path(spec["report"]), self._path(spec["labels"])
        raw = read_regular(report_path, MAX_BENCHMARK_BYTES, "saved benchmark")
        labels_raw = read_regular(labels_path, MAX_ANNOTATION_BYTES, "saved benchmark labels")
        report = _document(raw, "saved benchmark")
        kind = report.get("kind")
        if (
            kind not in _KINDS
            or type(report.get("schema_version")) is not int
            or report["schema_version"] != 1
            or report.get("action_execution") != "none"
        ):
            raise ValueError("unsupported saved benchmark report")
        verification = report.get("verification")
        if not isinstance(verification, dict):
            raise ValueError("saved benchmark lacks its original verification record")
        for key, value in (
            ("session_id", manifest["session_id"]),
            ("tracking_window_id", tracking["tracking_window_id"]),
            ("frames_verified", len(rows)),
        ):
            _same(verification.get(key), value, f"saved verification {key}")
        projection_checked = False
        if kind in {"recording_candidate_benchmark", "recording_assigned_candidate_benchmark"}:
            labels = validate_recording_annotations(recording, labels_path)
            _candidate_reference_contract(report, labels, tracking)
            for key, value in (
                ("session_id", manifest["session_id"]),
                ("source_sha256", manifest["source_sha256"]),
                ("tracks_sha256", hashes["tracks.jsonl"]),
                ("labels_sha256", _sha(labels_raw)),
                ("detector_metadata", tracking["detector_metadata"]),
                ("frames_processed", len(rows)),
                ("region", labels["region"]),
            ):
                _same(report.get(key), value, f"candidate {key}")
            if kind == "recording_assigned_candidate_benchmark":
                receipt = report.get("reference_projection")
                if not isinstance(receipt, dict):
                    raise ValueError("assigned candidate report lacks its projection receipt")
                for key, value in (
                    ("projected_annotations_sha256", _sha(labels_raw)),
                    ("source_manifest_file_sha256", _sha(manifest_raw)),
                    ("source_manifest_sha256", _manifest_hash(manifest)),
                    ("session_id", manifest["session_id"]),
                    ("source_sha256", manifest["source_sha256"]),
                    ("region", labels["region"]),
                ):
                    _same(receipt.get(key), value, f"stored projection {key}")
                for key in (
                    "original_annotations_sha256",
                    "projected_annotations_sha256",
                    "collection_manifest_sha256",
                    "assignment_sha256",
                ):
                    _same(report.get(key), receipt.get(key), f"assigned {key}")
                _same(
                    receipt.get("selected_source_sequences"),
                    [f["source_sequence"] for f in labels["frames"] if f["split"] == "evaluation"],
                    "assigned frame coverage",
                )
                if "collection" in spec:
                    collection = self._path(spec["collection"], directory=True)
                    projection = self._path(spec["projection"], directory=True)
                    _tree(collection)
                    _tree(projection)
                    _same(
                        validate_recording_reference_projection(collection, projection),
                        receipt,
                        "complete reference projection",
                    )
                    if (
                        read_regular(
                            projection / "projected-annotations.json",
                            MAX_ANNOTATION_BYTES,
                            "projection labels",
                        )
                        != labels_raw
                    ):
                        raise ValueError("projected label bytes differ from the bound benchmark")
                    projection_checked = True
            elif "collection" in spec:
                raise ValueError("projection paths require an assigned candidate report")
            reference_rows = {f["source_sequence"]: f for f in labels["frames"]}
        else:
            if "collection" in spec:
                raise ValueError("projection paths require an assigned candidate report")
            labels = (actor_labels if kind == "recording_actor_benchmark" else movement_labels)(
                labels_raw, manifest
            )
            _same(
                report.get("source"),
                {
                    "session_id": manifest["session_id"],
                    "source_sha256": manifest["source_sha256"],
                    "manifest_sha256": _manifest_hash(manifest),
                    "timebase": manifest["timebase"],
                    "video_clock": manifest.get("video_clock"),
                },
                "benchmark source",
            )
            bindings = report.get("bindings")
            if not isinstance(bindings, dict):
                raise ValueError("saved benchmark has no input bindings")
            for key, value in (
                ("manifest_raw_sha256", _sha(manifest_raw)),
                ("labels_sha256", _sha(labels_raw)),
                ("tracking_report_sha256", _sha(tracking_raw)),
                ("tracks_sha256", hashes["tracks.jsonl"]),
                ("preview_sha256", hashes["preview.gif"]),
                ("tracking_window_id", tracking["tracking_window_id"]),
                ("detector_metadata", tracking["detector_metadata"]),
                ("state_config", tracking["state_config"]),
            ):
                _same(bindings.get(key), value, f"benchmark {key}")
            required_analysis = (
                "actor_selection_analysis"
                if kind == "recording_actor_benchmark"
                else "movement_analysis"
            )
            if not isinstance(tracking.get(required_analysis), dict):
                raise ValueError("saved benchmark lacks its required tracking analysis")
            for name in ("actor_selection_analysis", "movement_analysis"):
                if (
                    name == required_analysis
                    or name in bindings
                    or (kind == "recording_movement_benchmark" and name in tracking)
                ):
                    _same(bindings.get(name), tracking.get(name), f"benchmark {name}")
            _same(
                bindings.get("actor_iou_threshold"),
                report.get("actor_iou_threshold"),
                "benchmark IoU configuration",
            )
            _threshold(report["actor_iou_threshold"], "actor_iou_threshold", positive=True)
            if kind == "recording_actor_benchmark":
                configuration = {
                    "algorithm_version": _text(
                        report.get("algorithm_version"), "actor benchmark version"
                    ),
                    "detector_metadata": tracking["detector_metadata"],
                    "state_config": tracking["state_config"],
                    "actor_selection_analysis": tracking["actor_selection_analysis"],
                    "actor_iou_threshold": report["actor_iou_threshold"],
                }
                _same(
                    bindings.get("algorithm_version"),
                    configuration["algorithm_version"],
                    "benchmark algorithm version",
                )
                _same(
                    bindings.get("configuration_sha256"),
                    _sha(canonical_json(configuration).encode()),
                    "benchmark configuration hash",
                )
            _same(report.get("frames"), len(rows), "benchmark frame count")
            reference_rows = {f["source_sequence"]: f["review"] for f in labels["frames"]}
        diagnostics = report.get("diagnostics")
        if not isinstance(diagnostics, list) or len(diagnostics) != len(rows):
            raise ValueError("saved benchmark does not inventory every replay frame")
        for diagnostic, row in zip(diagnostics, rows, strict=True):
            if not isinstance(diagnostic, dict):
                raise ValueError("invalid saved benchmark diagnostic")
            _same(diagnostic.get("source_sequence"), row["source_sequence"], "diagnostic frame")
            _same(
                diagnostic.get("frame_rgb_sha256", diagnostic.get("rgb_sha256")),
                row["frame_rgb_sha256"],
                "diagnostic pixels",
            )
            if kind in {"recording_candidate_benchmark", "recording_assigned_candidate_benchmark"}:
                reference = reference_rows.get(row["source_sequence"])
                reviewable = reference is not None and reference["split"] == "evaluation"
                for key, expected in (
                    (
                        "review_status",
                        "evaluation" if reviewable else "excluded" if reference else "unreviewed",
                    ),
                    (
                        "complete_classes",
                        reference["complete_classes"]
                        if reviewable and reference is not None
                        else [],
                    ),
                    ("review_note", reference["note"] if reference else None),
                ):
                    _same(diagnostic.get(key), expected, f"candidate diagnostic {key}")
                spatial = diagnostic.get("spatial_pairing")
                if not isinstance(spatial, dict):
                    raise ValueError(
                        "saved candidate diagnostic requires its pairing configuration"
                    )
                _same(
                    spatial.get("config"), report["pairing_config"], "candidate diagnostic pairing"
                )
                _same(
                    diagnostic.get("detections"),
                    row["belief"]["observation"]["detections"],
                    "diagnostic detections",
                )
            else:
                for key in (
                    "sequence",
                    "source_sequence",
                    "timestamp_ms",
                    "source_timestamp_ms",
                    "pts",
                ):
                    _same(diagnostic.get(key), row.get(key), f"diagnostic {key}")
                if kind == "recording_movement_benchmark" and not isinstance(
                    diagnostic.get("outcomes"), dict
                ):
                    raise ValueError("saved movement diagnostic needs predicate outcomes")
        comparisons = [
            self._reference_comparison(row, reference_rows.get(row["source_sequence"]), report)
            for row in rows
        ]
        if (
            read_regular(report_path, MAX_BENCHMARK_BYTES, "saved benchmark") != raw
            or read_regular(labels_path, MAX_ANNOTATION_BYTES, "saved labels") != labels_raw
        ):
            raise ValueError("saved benchmark changed while loading")
        return {
            "kind": kind,
            "report": report,
            "report_sha256": _sha(raw),
            "references": reference_rows,
            "comparisons": comparisons,
            "checks": {**_CHECKS, "projection_assignment_revalidated": projection_checked},
            "bytes": len(raw) + len(labels_raw),
        }

    @staticmethod
    def _reference_comparison(
        row: dict[str, Any], reference: dict[str, Any] | None, report: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Locate provided reference misses for display; do not replace saved metrics."""
        if report["kind"] not in {
            "recording_candidate_benchmark",
            "recording_assigned_candidate_benchmark",
        }:
            return None
        threshold = _threshold(
            report["candidate_iou_threshold"], "candidate_iou_threshold", positive=True
        )
        confidence = _threshold(
            report["candidate_confidence_threshold"], "candidate_confidence_threshold"
        )
        if reference is None or reference["split"] != "evaluation":
            return None
        predictions = tuple(
            Detection(item["class_id"], tuple(item["bbox"]), item["confidence"])
            for item in row["belief"]["observation"]["detections"]
            if item["confidence"] >= confidence
        )
        matched = set(_object_matches(predictions, reference["objects"], threshold).values())
        return {
            "scope": "display_matching_of_provided_references_only",
            "inference_performed": False,
            "iou_threshold": threshold,
            "confidence_threshold": confidence,
            "unmatched_reference_ids": [
                item["object_id"]
                for item in reference["objects"]
                if item["object_id"] not in matched
            ],
        }

    @staticmethod
    def _frame_summary(row: dict[str, Any], benchmarks: list[dict[str, Any]]) -> dict[str, Any]:
        observation = row["belief"]["observation"]
        issues = []
        if not observation["detections"]:
            issues.append("no_detections")
        if observation["status"] != "known":
            issues.append("observation_unknown")
        if row.get("actor_selection", {}).get("status") in {"waiting", "invalidated"}:
            issues.append("target_unavailable")
        if row.get("movement", {}).get("state") == "unknown":
            issues.append("movement_unknown")
        for benchmark in benchmarks:
            diagnostic = benchmark["report"]["diagnostics"][row["sequence"]]
            comparison = benchmark["comparisons"][row["sequence"]]
            if comparison is not None and comparison["unmatched_reference_ids"]:
                issues.append("unmatched_reference")
            if diagnostic.get("outcome") in {
                "wrong_other_actor",
                "localization_mismatch",
                "missed_visible_target",
                "selected_when_not_visible",
                "ambiguous_reference_match",
            }:
                issues.append(str(diagnostic["outcome"]))
            if benchmark["kind"] == "recording_movement_benchmark" and any(
                value in {"fn", "fp", "abstained_positive"}
                for value in diagnostic.get("outcomes", {}).values()
            ):
                issues.append("movement_reference_mismatch")
        return {
            **{
                key: row[key]
                for key in ("sequence", "source_sequence", "timestamp_ms", "source_timestamp_ms")
            },
            "issues": sorted(set(issues)),
            "target_status": row.get("actor_selection", {}).get("status"),
            "movement_state": row.get("movement", {}).get("state"),
            "detections": len(observation["detections"]),
        }

    def catalog(self) -> dict[str, Any]:
        with self._lock:
            return self._catalog()

    def _catalog(self) -> dict[str, Any]:
        return copy.deepcopy(
            {
                "configured": self._configured,
                "ready": bool(self._entries) and self._error is None,
                "error": self._error,
                "location": str(self.root),
                "inference_performed": False,
                "results": [
                    {
                        "id": e["id"],
                        "title": e["title"],
                        "frames": len(e["rows"]),
                        "source_range": [
                            e["rows"][0]["source_sequence"],
                            e["rows"][-1]["source_sequence"],
                        ],
                        "benchmark_kinds": [b["kind"] for b in e["benchmarks"]],
                    }
                    for e in self._entries.values()
                ],
            }
        )

    def detail(self, identity: str) -> dict[str, Any]:
        with self._lock:
            return self._detail(identity)

    def _detail(self, identity: str) -> dict[str, Any]:
        entry = self._entries[identity]
        return copy.deepcopy(
            {
                "id": identity,
                "title": entry["title"],
                "source": _source_identity(entry["manifest"]),
                "tracking_report": entry["tracking_report"],
                "frames": entry["frames"],
                "checks": _CHECKS,
                "benchmarks": [
                    {
                        "kind": b["kind"],
                        "report": {k: v for k, v in b["report"].items() if k != "diagnostics"},
                        "report_sha256": b["report_sha256"],
                        "checks": b["checks"],
                    }
                    for b in entry["benchmarks"]
                ],
            }
        )

    def frame(self, identity: str, sequence: int) -> dict[str, Any]:
        with self._lock:
            return self._frame(identity, sequence)

    def _frame(self, identity: str, sequence: int) -> dict[str, Any]:
        entry = self._entries[identity]
        if type(sequence) is not int or not 0 <= sequence < len(entry["rows"]):
            raise KeyError("recording result frame")
        row = entry["rows"][sequence]
        return copy.deepcopy(
            {
                "tracking": row,
                "issues": entry["frames"][sequence]["issues"],
                "benchmarks": [
                    {
                        "kind": b["kind"],
                        "diagnostic": b["report"]["diagnostics"][sequence],
                        "reference": b["references"].get(row["source_sequence"]),
                        "display_comparison": b["comparisons"][sequence],
                    }
                    for b in entry["benchmarks"]
                ],
            }
        )

    def image(self, identity: str, sequence: int) -> bytes:
        with self._lock:
            return self._image(identity, sequence)

    def _image(self, identity: str, sequence: int) -> bytes:
        entry = self._entries[identity]
        self.frame(identity, sequence)
        recording = self._path(entry["entry"]["recording"], directory=True)
        manifest_path = self._path(entry["entry"]["recording"] + "/manifest.json")
        if (
            read_regular(manifest_path, MAX_MANIFEST_BYTES, "recording manifest")
            != entry["manifest_raw"]
        ):
            raise ValueError("recording manifest changed after the result snapshot was loaded")
        item = entry["manifest"]["frames"][sequence]
        self._path(entry["entry"]["recording"] + "/" + item["file"])
        return _load_frame(recording, item).png_bytes()

    def preview(self, identity: str) -> bytes:
        with self._lock:
            return self._preview(identity)

    def _preview(self, identity: str) -> bytes:
        entry = self._entries[identity]
        path = self._path(entry["entry"]["replay"] + "/preview.gif")
        raw = read_regular(path, MAX_PREVIEW_BYTES, "saved preview")
        if _sha(raw) != entry["preview_sha256"]:
            raise ValueError("saved preview changed after the result snapshot was loaded")
        return raw
