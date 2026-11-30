"""Execute one frozen eight-frame OCR diagnostic; never resume or retry it.

This entry reads the reference semantically only after all primary extractions
and fresh-instance recomputations. Manual line crops are a separate diagnostic,
not replacements for model detections. No text matching rule is invented here.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import re
import subprocess
import sys
from collections import Counter
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import patch

PROTOCOL = "engineering/actor-text-evidence-v1.json"
AMENDMENT = "engineering/actor-text-evidence-v1-amendment.json"
PROTOCOL_SHA256 = "e5d75ca8f04af59158e1631378adff725142c70c385545e0b76431015fe24a72"
AMENDMENT_SHA256 = "ca37d56f15c1b227851bcee9888d76cee6da3fc9b962f1b7df66f6ca6b29c004"
REFERENCE_SHA256 = "55d8b3b8fbf888030183def04effa49553fbbe56bcaa8c99c92912e98252dc91"
SCRIPT = "scripts/run_actor_text_diagnostic.py"
MAX_REFERENCE_BYTES = 8 * 1024 * 1024
PHASES = ("primary", "recompute", "oracle")


def _bytes(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _file_sha(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected an existing regular file: " + str(path))
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _write(path: Path, value: object, *, raw: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = value if raw else _bytes(value) + b"\n"
    if not isinstance(data, bytes):
        raise TypeError("raw evidence must be bytes")
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _json(raw: bytes) -> Any:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def nonfinite(value):
        raise ValueError("non-finite JSON number: " + value)

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=nonfinite)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _check_snapshot_hashes(inputs, group: dict[str, Any]) -> None:
    for raw, expected in (
        (inputs.manifest_raw, group["manifest_raw_sha256"]),
        (inputs.report_raw, group["tracking_report_sha256"]),
        (inputs.tracks_raw, group["tracks_sha256"]),
    ):
        _require(_sha(raw) == expected, "captured input snapshot differs from protocol")


def _git(repo: Path, *arguments: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repo), *arguments], stderr=subprocess.PIPE)


def _source_snapshot(repo: Path, requested: str) -> dict[str, Any]:
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    _require(
        bool(re.fullmatch(r"[0-9a-f]{40}", requested)) and head == requested,
        "source-commit must equal exact HEAD",
    )
    _require(
        not _git(repo, "status", "--porcelain", "--untracked-files=no"), "tracked checkout is dirty"
    )
    files = {}
    for entry in _git(repo, "ls-tree", "-r", "-z", "HEAD").split(b"\0"):
        if not entry:
            continue
        metadata, raw_name = entry.split(b"\t", 1)
        mode, kind, blob = metadata.decode().split()
        name = raw_name.decode("utf-8")
        path = repo / name
        _require(
            kind == "blob" and mode in {"100644", "100755"},
            "source tree contains a nonregular tracked entry",
        )
        _require(
            not path.is_symlink() and path.resolve().is_relative_to(repo),
            "source path escaped checkout",
        )
        raw = path.read_bytes()
        actual_blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        _require(actual_blob == blob, "tracked bytes differ from HEAD: " + name)
        files[name] = _sha(raw)
    _require(
        SCRIPT in files and PROTOCOL in files and AMENDMENT in files,
        "entry and protocols must be committed",
    )
    _require(
        _git(repo, "rev-parse", "HEAD").decode().strip() == head, "HEAD changed while freezing"
    )
    _require(
        not _git(repo, "status", "--porcelain", "--untracked-files=no"),
        "tracked checkout changed while freezing",
    )
    return {
        "commit": head,
        "tree": _git(repo, "rev-parse", "HEAD^{tree}").decode().strip(),
        "tracked_files_sha256": files,
        "tracked_file_count": len(files),
        "tracked_files_map_sha256": _sha(_bytes(files)),
        "tracked_clean": True,
    }


def _loaded_source(repo: Path, frozen: dict[str, Any]) -> None:
    package = sys.modules.get("maple_vision")
    expected = repo / "src/maple_vision"
    _require(
        package is not None and Path(package.__file__).resolve() == expected / "__init__.py",
        "wrong maple_vision package checkout imported",
    )
    _require(
        [Path(path).resolve() for path in package.__path__] == [expected],
        "wrong package search path",
    )
    for name, module in tuple(sys.modules.items()):
        if name == "maple_vision" or name.startswith("maple_vision."):
            path = Path(module.__file__).resolve()
            _require(
                path.is_relative_to(expected), "loaded module escaped frozen checkout: " + name
            )
            relative = path.relative_to(repo).as_posix()
            _require(
                _file_sha(path) == frozen["tracked_files_sha256"].get(relative),
                "loaded module differs from frozen source: " + name,
            )


def _summarize(evidence: list[dict[str, Any]]) -> dict[str, Any]:
    captions = [caption for frame in evidence for caption in frame["caption_candidates"]]
    lines = [line for caption in captions for line in caption["lines"]]
    words = [word for caption in captions for word in caption["words"]]
    confidence = [word["confidence"] for word in words if word["confidence"] is not None]
    return {
        "frames": len(evidence),
        "caption_candidates": len(captions),
        "frame_status_counts": dict(Counter(frame["status"] for frame in evidence)),
        "caption_status_counts": dict(Counter(caption["ocr_status"] for caption in captions)),
        "caption_text_status_counts": dict(Counter(caption["text_status"] for caption in captions)),
        "failed_or_unexecuted_caption_candidates": sum(
            caption["ocr_status"] != "success" for caption in captions
        ),
        "blank_unknown_captions": sum(
            caption["text_status"] == "blank_unknown" for caption in captions
        ),
        "nonempty_machine_captions": sum(
            any(word["text"].strip() for word in caption["words"]) for caption in captions
        ),
        "lines": len(lines),
        "words": len(words),
        "nonempty_machine_lines": sum(
            any(text.strip() for text in line["text_parts"]) for line in lines
        ),
        "empty_machine_lines": sum(
            not any(text.strip() for text in line["text_parts"]) for line in lines
        ),
        "nonempty_machine_words": sum(bool(word["text"].strip()) for word in words),
        "rejected_words": sum(word["coordinate_status"] != "inside_content" for word in words),
        "geometry_spatial_hypotheses": sum(
            caption["associated_player_index"] is not None for caption in captions
        ),
        "geometry_ambiguous_captions": sum(
            bool(caption["candidate_player_indices"]) and caption["associated_player_index"] is None
            for caption in captions
        ),
        "geometry_unpaired_captions": sum(
            caption["candidate_player_indices"] == [] for caption in captions
        ),
        "geometry_uncomputed_captions": sum(
            caption["candidate_player_indices"] is None for caption in captions
        ),
        "uncalibrated_word_confidence": {
            "count": len(confidence),
            "unset_count": len(words) - len(confidence),
            "minimum": min(confidence) if confidence else None,
            "maximum": max(confidence) if confidence else None,
            "mean": sum(confidence) / len(confidence) if confidence else None,
        },
        **{
            key: sum(frame[key] for frame in evidence)
            for key in ("ocr_calls", "metadata_calls", "processed_pixels")
        },
        "text_correctness_verified": False,
        "accuracy": None,
        "accuracy_denominator": None,
        "accuracy_not_evaluated_due_no_matching_protocol": True,
    }


def _reference_frames(
    reference: object, expected: dict[tuple[str, int, str], dict[str, Any]]
) -> dict[tuple[str, int, str], dict[str, Any]]:
    _require(
        isinstance(reference, dict) and isinstance(reference.get("frames"), list),
        "reference must contain frames",
    )
    _require(len(reference["frames"]) == 8, "reference must retain all eight frozen frames")
    result, total = {}, 0
    for frame in reference["frames"]:
        _require(isinstance(frame, dict), "invalid reference frame")
        key = (
            frame.get("original_video_sha256"),
            frame.get("source_sequence"),
            frame.get("recording_manifest_sha256"),
        )
        _require(
            type(key[1]) is int and key in expected and key not in result,
            "duplicate or foreign reference frame",
        )
        bound = expected[key]
        for name in ("png_sha256", "rgb_sha256", "width", "height"):
            _require(
                type(frame.get(name)) is type(bound[name]) and frame[name] == bound[name],
                "reference frame identity differs: " + name,
            )
        _require(isinstance(frame.get("groups"), list), "reference groups missing")
        manual, seen = [], set()
        for group_index, group in enumerate(frame["groups"]):
            _require(
                isinstance(group, dict) and isinstance(group.get("lines"), list),
                "invalid reference lines",
            )
            for line_index, line in enumerate(group["lines"]):
                _require(isinstance(line, dict), "invalid reference line")
                identifier = line.get("line_id")
                _require(
                    isinstance(identifier, str)
                    and 0 < len(identifier) <= 256
                    and (group_index, identifier) not in seen,
                    "duplicate or invalid reference line ID",
                )
                seen.add((group_index, identifier))
                box = line.get("bbox_xyxy")
                _require(
                    isinstance(box, list)
                    and len(box) == 4
                    and all(type(value) in (int, float) and math.isfinite(value) for value in box),
                    "invalid manual line bbox",
                )
                _require(
                    0 <= box[0] < box[2] <= bound["width"]
                    and 0 <= box[1] < box[3] <= bound["height"],
                    "manual line outside source image",
                )
                _require(
                    line.get("exact_text") is None
                    or (
                        isinstance(line["exact_text"], str) and 0 < len(line["exact_text"]) <= 4096
                    ),
                    "invalid exact transcription",
                )
                _require(
                    isinstance(line.get("readability"), str) and bool(line["readability"]),
                    "missing line readability",
                )
                _require(
                    type(line.get("unique_nickname_verified")) is bool and "role" in line,
                    "missing manual line uncertainty metadata",
                )
                manual.append(
                    {
                        **line,
                        "caption_index": len(manual),
                        "group_index": group_index,
                        "line_index": line_index,
                    }
                )
        _require(len(manual) <= 16, "manual lines exceed the fixed per-frame budget")
        total += len(manual)
        result[key] = {"frame": frame, "manual_lines": manual}
    _require(
        set(result) == set(expected) and total <= 128,
        "manual reference coverage or total budget differs",
    )
    return result


class _Log:
    def __init__(self, output: Path) -> None:
        self.output = output
        self.phase = "preflight"
        self.stage = "preflight"
        self.number = 0
        self.calls = {phase: Counter() for phase in PHASES}
        self.frames = {phase: set() for phase in PHASES}
        self.instances: list[Any] = []
        self.reference_semantically_read = False
        self.forbidden_calls = 0
        self.expected_frames: set[tuple[str, int]] = set()
        self.expected_contexts: dict[tuple[str, int], dict[str, Any]] = {}
        self.expected_version: str | None = None
        _write(output / "events.jsonl", b"", raw=True)

    def event(self, event: str, **fields: Any) -> None:
        self.number += 1
        entry = {
            "event_number": self.number,
            "utc": datetime.now(UTC).isoformat(),
            "phase": self.phase,
            "stage": self.stage,
            "event": event,
            **fields,
        }
        with (self.output / "events.jsonl").open("ab") as stream:
            stream.write(_bytes(entry) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())

    def execute(self, phase: str, name: str, callback):
        self.phase, self.stage = phase, name
        started = perf_counter()
        before = {key: dict(value) for key, value in self.calls.items()}
        prefix = self.output / "receipts" / name
        _write(
            prefix.with_suffix(".started.json"),
            {
                "status": "started",
                "phase": phase,
                "stage": name,
                "calls_before": before,
                "reference_semantically_read": self.reference_semantically_read,
            },
        )
        self.event("stage_started")
        print(json.dumps({"stage": name, "status": "started"}), flush=True)
        try:
            value = callback()
        except BaseException as exc:
            _write(
                prefix.with_suffix(".failed.json"),
                {
                    "status": "failed",
                    "phase": phase,
                    "stage": name,
                    "exception_type": type(exc).__name__,
                    "error": str(exc)[:2000],
                    "elapsed_seconds": perf_counter() - started,
                    "calls_after": {key: dict(item) for key, item in self.calls.items()},
                },
            )
            self.event("stage_failed", exception_type=type(exc).__name__)
            raise
        _write(
            prefix.with_suffix(".completed.json"),
            {
                "status": "completed",
                "phase": phase,
                "stage": name,
                "elapsed_seconds": perf_counter() - started,
                "calls_before": before,
                "calls_after": {key: dict(item) for key, item in self.calls.items()},
            },
        )
        self.event("stage_completed")
        print(json.dumps({"stage": name, "status": "completed"}), flush=True)
        return value


def _instrument(stack: ExitStack, log: _Log, core, repo: Path, frozen: dict[str, Any]) -> None:
    from maple_vision.actor_selection import ActorSelector
    from maple_vision.onnx_detector import OnnxDetector
    from maple_vision.recording_candidates import RecordingRegionDetector
    from maple_vision.state_estimation import TemporalStateEstimator
    from maple_vision.vision import PixelPerception

    def forbidden(*args, **kwargs):
        log.forbidden_calls += 1
        raise AssertionError("this diagnostic forbids old detector/state/selector execution")

    for cls, method in (
        (ActorSelector, "update"),
        (TemporalStateEstimator, "update"),
        (OnnxDetector, "__init__"),
        (OnnxDetector, "detect"),
        (RecordingRegionDetector, "detect"),
        (PixelPerception, "observe"),
    ):
        stack.enter_context(patch.object(cls, method, forbidden))
    native, extract = core._run_command, core.ActorTextEvidenceExtractor.extract

    def command(arguments, *, data, timeout_seconds):
        _require(log.phase in PHASES, "native call outside registered phase")
        counter = "metadata_calls" if arguments[1:] == ["--version"] else "ocr_calls"
        limit = 8 if counter == "metadata_calls" else 128
        _require(log.calls[log.phase][counter] < limit, "native invocation budget exhausted")
        log.calls[log.phase][counter] += 1
        serial = sum(sum(counts.values()) for counts in log.calls.values())
        log.event(
            "native_started",
            native_id=serial,
            counter=counter,
            argv=arguments,
            input_png_sha256=_sha(data) if data is not None else None,
        )
        try:
            raw = native(arguments, data=data, timeout_seconds=timeout_seconds)
        except BaseException as exc:
            log.event("native_failed", native_id=serial, exception_type=type(exc).__name__)
            raise
        path = (
            log.output
            / "native-output"
            / f"{serial:04d}.{'tsv' if counter == 'ocr_calls' else 'version.txt'}"
        )
        _write(path, raw, raw=True)
        log.event(
            "native_completed",
            native_id=serial,
            output_file=path.relative_to(log.output).as_posix(),
            output_sha256=_sha(raw),
        )
        return raw

    def extraction(instance, frame, observation, *, source_context):
        _require(log.phase in PHASES, "frame extraction outside registered phase")
        key = (source_context.source_id, source_context.source_sequence)
        _require(
            key in log.expected_frames and key not in log.frames[log.phase],
            "foreign or repeated frame extraction",
        )
        _require(
            any(instance is registered for registered in log.instances),
            "unregistered extractor instance",
        )
        expected_context = log.expected_contexts[key]
        actual_context = source_context.to_dict()
        for field, expected in expected_context.items():
            if field == "observation_sha256" and log.phase == "oracle":
                continue  # The core binds the newly constructed manual observation itself.
            _require(
                _bytes(actual_context.get(field)) == _bytes(expected),
                "preflight frame binding differs before native invocation: " + field,
            )
        log.frames[log.phase].add(key)
        before = log.calls[log.phase].copy()
        log.event("frame_started", source_id=key[0], source_sequence=key[1])
        value = extract(instance, frame, observation, source_context=source_context)
        if value["engine_version"] is not None:
            _require(
                value["engine_version"] == log.expected_version,
                "native version differs from protocol",
            )
        for name in ("ocr_calls", "metadata_calls"):
            _require(
                value[name] == log.calls[log.phase][name] - before[name],
                "returned native counters differ from observed calls",
            )
        log.event(
            "frame_completed",
            source_id=key[0],
            source_sequence=key[1],
            status=value["status"],
            ocr_calls=value["ocr_calls"],
            metadata_calls=value["metadata_calls"],
        )
        return value

    stack.enter_context(patch.object(core, "_run_command", command))
    stack.enter_context(patch.object(core.ActorTextEvidenceExtractor, "extract", extraction))
    _loaded_source(repo, frozen)


def run(args: argparse.Namespace) -> dict[str, Any]:
    repo = Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    recordings, tracking = args.recordings_root.resolve(), args.tracking_root.resolve()
    _require(
        not output.is_relative_to(recordings) and not output.is_relative_to(tracking),
        "output must be outside the protected recording/tracking inputs",
    )
    _require(
        not args.reference.resolve().is_relative_to(output),
        "reference cannot be inside the new output",
    )
    output.mkdir(parents=True, exist_ok=False)
    _write(
        output / "execution-start.json",
        {
            "schema_version": 1,
            "kind": "actor_text_diagnostic_execution_start",
            "status": "started",
            "utc": datetime.now(UTC).isoformat(),
            "requested_source_commit": args.source_commit,
            "script_sha256": _file_sha(Path(__file__).resolve()),
            "protocol_sha256": PROTOCOL_SHA256,
            "amendment_sha256": AMENDMENT_SHA256,
            "reference_sha256": REFERENCE_SHA256,
            "candidate_count": 1,
            "automatic_retry": False,
            "primary_frame_extractions": 8,
            "fresh_instance_recomputation_frames": 8,
            "manual_line_crop_budget": 128,
            "reference_pre_execution_access": "hash_only",
            "reference_semantic_read": False,
            "coordinator_knew_aggregate_unreadability_after_algorithm_freeze": True,
            "blind_evaluation": False,
            "independent_holdout": False,
            "owner_identity_verified": False,
            "ready_for_user_acceptance": False,
        },
    )
    log = _Log(output)
    summary: dict[str, Any] = {
        "schema_version": 1,
        "kind": "actor_text_diagnostic_summary",
        "status": "failed",
        "execution_completed": False,
        "operational_success": False,
        "owner_identity_verified": False,
        "ready_for_user_acceptance": False,
        "model_promoted": False,
        "action_execution": "none",
        "blind_evaluation": False,
        "coordinator_knew_aggregate_unreadability_after_algorithm_freeze": True,
    }
    try:
        frozen = _source_snapshot(repo, args.source_commit)
        _require(
            frozen["tracked_files_sha256"][PROTOCOL] == PROTOCOL_SHA256,
            "original protocol bytes differ",
        )
        _require(
            frozen["tracked_files_sha256"][AMENDMENT] == AMENDMENT_SHA256, "amendment bytes differ"
        )
        _write(output / "source-freeze.json", frozen)
        protocol = _json((repo / PROTOCOL).read_bytes())
        amendment = _json((repo / AMENDMENT).read_bytes())
        log.expected_version = protocol["runtime"]["observed_version"]
        _require(
            amendment["parent_protocol_sha256"] == PROTOCOL_SHA256
            and amendment["change"]["max_raw_geometry_candidates_per_frame"] == 128,
            "amendment binding differs",
        )
        _require(_file_sha(args.reference) == REFERENCE_SHA256, "fixed reference byte hash differs")
        _require(
            args.reference.stat().st_size <= MAX_REFERENCE_BYTES, "reference byte budget exceeded"
        )
        log.event("reference_hash_checked_without_semantic_read", sha256=REFERENCE_SHA256)
        sys.path.insert(0, str(repo / "src"))
        import maple_vision.actor_text_evidence as core
        from maple_vision.contracts import Detection, Status
        from maple_vision.recording_actor_continuity import _observation
        from maple_vision.recording_actor_text import (
            _inputs,
            analyze_recording_actor_text,
            verify_recording_actor_text,
        )
        from maple_vision.recording_movement_evaluation import _frame_identity
        from maple_vision.recordings import _load_frame
        from maple_vision.vision import VisualObservation

        _loaded_source(repo, frozen)
        config = core.ActorTextEvidenceConfig(language="chi_sim+eng")
        _require(
            config.to_dict()
            == {
                "schema_version": 1,
                "language": "chi_sim+eng",
                "scale": 4,
                "border_pixels": 10,
                "psm": 6,
                "max_caption_crops": 16,
                "max_processed_pixels": 4194304,
                "timeout_seconds": 5.0,
            },
            "fixed OCR configuration differs",
        )
        runtime_paths = {
            "binary": args.ocr_binary.resolve(),
            **{
                name: args.tessdata_dir.resolve() / (name + ".traineddata")
                for name in ("chi_sim", "eng")
            },
        }
        runtime_hashes = {
            "binary": protocol["runtime"]["binary_sha256"],
            **protocol["runtime"]["traineddata_sha256"],
        }

        def check_runtime():
            _require(
                {name: _file_sha(path) for name, path in runtime_paths.items()} == runtime_hashes,
                "frozen runtime file bytes differ",
            )

        check_runtime()
        snapshots, bindings, expected_reference = {}, [], {}
        groups = protocol["inputs"]
        _require(
            len(groups) == 3 and sum(len(group["frames"]) for group in groups) == 8,
            "fixed group/frame count differs",
        )
        for group in groups:
            name = group["recording_name"]
            _require(bool(re.fullmatch(r"[a-z0-9_-]+", name)), "invalid fixed recording name")
            recording, replay = recordings / name, tracking / name / "tracking"
            for path, expected in (
                (recording / "manifest.json", group["manifest_raw_sha256"]),
                (replay / "report.json", group["tracking_report_sha256"]),
                (replay / "tracks.jsonl", group["tracks_sha256"]),
            ):
                _require(_file_sha(path) == expected, "fixed input bytes differ: " + str(path))
            inputs = _inputs(recording, replay)
            _check_snapshot_hashes(inputs, group)
            _require(
                inputs.manifest["source_sha256"] == group["source_sha256"],
                "original video hash differs",
            )
            snapshots[name] = inputs
            frames = []
            for registered in group["frames"]:
                item = inputs.manifest["frames"][registered["sequence"]]
                identity = _frame_identity(inputs.manifest, item)
                for field in ("sequence", "source_sequence", "timestamp_ms", "pts", "rgb_sha256"):
                    _require(
                        type(identity[field]) is type(registered[field])
                        and identity[field] == registered[field],
                        "registered frame identity differs: " + field,
                    )
                _require(item["sha256"] == registered["file_sha256"], "registered PNG hash differs")
                frame = _load_frame(recording, item)
                row = inputs.rows[registered["sequence"]]
                observed = _observation(row["belief"]["observation"])
                frame_key = (observed.source_id, registered["source_sequence"])
                log.expected_frames.add(frame_key)
                log.expected_contexts[frame_key] = core.ActorTextFrameContext(
                    observed.source_id,
                    group["source_sha256"],
                    group["manifest_raw_sha256"],
                    registered["source_sequence"],
                    frame.timestamp_ms,
                    frame.width,
                    frame.height,
                    _sha(frame.pixels),
                    core.actor_text_observation_sha256(observed),
                ).to_dict()
                bound = {
                    **identity,
                    "png_sha256": _file_sha(recording / item["file"]),
                    "width": frame.width,
                    "height": frame.height,
                    "observation_sha256": core.actor_text_observation_sha256(observed),
                    "source_context": log.expected_contexts[frame_key],
                }
                frames.append(bound)
                expected_reference[
                    (
                        group["source_sha256"],
                        registered["source_sequence"],
                        group["manifest_raw_sha256"],
                    )
                ] = bound
            bindings.append(
                {
                    "recording_name": name,
                    "source_sha256": group["source_sha256"],
                    "manifest_raw_sha256": group["manifest_raw_sha256"],
                    "tracking_report_sha256": group["tracking_report_sha256"],
                    "tracks_sha256": group["tracks_sha256"],
                    "frames": frames,
                }
            )
        _require(
            len(log.expected_frames) == len(expected_reference) == 8,
            "fixed frame identities are not unique",
        )
        _write(output / "input-bindings.json", bindings)
        _write(
            output / "runtime-binding.json",
            {
                "file_hashes": runtime_hashes,
                "files": {name: str(path) for name, path in runtime_paths.items()},
                "configuration": config.to_dict(),
                "python": sys.version,
                "packages": {
                    name: importlib.metadata.version(name) for name in ("Pillow", "numpy")
                },
                "full_dynamic_library_attestation": False,
            },
        )

        def protected_unchanged():
            _require(
                _source_snapshot(repo, args.source_commit) == frozen,
                "frozen source changed during execution",
            )
            _loaded_source(repo, frozen)
            check_runtime()
            _require(_file_sha(args.reference) == REFERENCE_SHA256, "reference bytes changed")
            for inputs in snapshots.values():
                inputs.unchanged()

        def fresh():
            instance = core.ActorTextEvidenceExtractor(
                binary=runtime_paths["binary"],
                tessdata_dir=args.tessdata_dir.resolve(),
                config=config,
            )
            log.instances.append(instance)
            log.event(
                "fresh_extractor_constructed",
                instance_number=len(log.instances),
                identity_sha256=_sha(_bytes(instance.identity_metadata)),
            )
            return instance

        primary, recomputed, oracle = [], [], []
        with ExitStack() as stack:
            _instrument(stack, log, core, repo, frozen)
            for group in groups:
                name = group["recording_name"]
                inputs = snapshots[name]
                result = log.execute(
                    "primary",
                    "primary-" + name,
                    lambda group=group, name=name, inputs=inputs: analyze_recording_actor_text(
                        inputs.recording,
                        inputs.replay,
                        output / "primary" / (name + ".json"),
                        extractor=fresh(),
                        source_sequences=[item["source_sequence"] for item in group["frames"]],
                    ),
                )
                primary.extend(item["evidence"] for item in result["frames"])
            _require(
                len(primary) == 8 and len(log.frames["primary"]) == 8,
                "primary extraction did not retain eight frames",
            )
            for group in groups:
                name = group["recording_name"]
                inputs = snapshots[name]
                result = log.execute(
                    "recompute",
                    "recompute-" + name,
                    lambda name=name, inputs=inputs: verify_recording_actor_text(
                        inputs.recording,
                        inputs.replay,
                        output / "primary" / (name + ".json"),
                        extractor=fresh(),
                    ),
                )
                _write(output / "recomputed" / (name + ".json"), result)
                recomputed.extend(item["evidence"] for item in result["frames"])
            _require(
                len(recomputed) == 8
                and len(log.frames["recompute"]) == 8
                and primary == recomputed,
                "fresh recomputation differs",
            )
            protected_unchanged()

            def read_reference():
                _require(
                    len(log.frames["primary"]) == len(log.frames["recompute"]) == 8,
                    "reference read preceded complete primary passes",
                )
                log.reference_semantically_read = True
                log.event("reference_semantic_read_started", primary_frames=8, recomputed_frames=8)
                raw = args.reference.read_bytes()
                _require(
                    len(raw) <= MAX_REFERENCE_BYTES and _sha(raw) == REFERENCE_SHA256,
                    "reference byte binding changed at semantic read",
                )
                reference = _json(raw)
                reviewed = _reference_frames(reference, expected_reference)
                _write(output / "reference" / "review.json", raw, raw=True)
                return reviewed

            reviewed = log.execute(
                "reference", "reference-after-primary-and-recompute", read_reference
            )
            reference_lines = [line for item in reviewed.values() for line in item["manual_lines"]]
            for group in groups:
                name, inputs = group["recording_name"], snapshots[group["recording_name"]]
                for registered in group["frames"]:
                    key = (
                        group["source_sha256"],
                        registered["source_sequence"],
                        group["manifest_raw_sha256"],
                    )
                    lines = reviewed[key]["manual_lines"]
                    item = inputs.manifest["frames"][registered["sequence"]]
                    frame = replace(
                        _load_frame(inputs.recording, item), sequence=registered["source_sequence"]
                    )
                    original = _observation(
                        inputs.rows[registered["sequence"]]["belief"]["observation"]
                    )
                    observed = VisualObservation(
                        frame.sequence,
                        frame.timestamp_ms,
                        Status.UNKNOWN,
                        0.0,
                        tuple(
                            Detection("actor_caption", tuple(line["bbox_xyxy"]), 1.0)
                            for line in lines
                        ),
                        None,
                        None,
                        None,
                        source_id=original.source_id,
                    )
                    context = core.ActorTextFrameContext(
                        original.source_id,
                        group["source_sha256"],
                        group["manifest_raw_sha256"],
                        frame.sequence,
                        frame.timestamp_ms,
                        frame.width,
                        frame.height,
                        _sha(frame.pixels),
                        core.actor_text_observation_sha256(observed),
                    )
                    result = log.execute(
                        "oracle",
                        f"oracle-{name}-{frame.sequence}",
                        lambda frame=frame, observed=observed, context=context: fresh().extract(
                            frame, observed, source_context=context
                        ),
                    )
                    _write(
                        output / "manual-line-oracle" / f"{name}-{frame.sequence}.json",
                        {
                            "kind": "manual_line_crop_oracle",
                            "source_sequence": frame.sequence,
                            "reference_sha256": REFERENCE_SHA256,
                            "manual_line_mapping": lines,
                            "evidence": result,
                            "included_in_primary_metrics": False,
                            "role_or_transcription_passed_to_extractor": False,
                        },
                    )
                    oracle.append(result)
            _require(
                all(len(log.frames[phase]) == 8 for phase in PHASES) and len(log.instances) == 14,
                "fixed extraction/instance budget differs",
            )
            protected_unchanged()
        metrics = {
            phase: _summarize(values)
            for phase, values in zip(PHASES, (primary, recomputed, oracle), strict=True)
        }
        for phase, result in metrics.items():
            for counter in ("ocr_calls", "metadata_calls"):
                _require(
                    result[counter] == log.calls[phase][counter],
                    "aggregate invocation counter differs",
                )
        operational = all(
            frame["status"] in {"completed", "no_captions"}
            for frame in [*primary, *recomputed, *oracle]
        )
        summary.update(
            {
                "status": "completed" if operational else "completed_with_ocr_failures",
                "execution_completed": True,
                "operational_success": operational,
                "source_commit": frozen["commit"],
                "source_tree": frozen["tree"],
                "protocol_sha256": PROTOCOL_SHA256,
                "amendment_sha256": AMENDMENT_SHA256,
                "reference_sha256": REFERENCE_SHA256,
                "metrics": metrics,
                "reference": {
                    "frames": 8,
                    "manual_lines": len(reference_lines),
                    "transcribed_reference_lines": sum(
                        line["exact_text"] is not None for line in reference_lines
                    ),
                    "readability_counts": dict(
                        Counter(line["readability"] for line in reference_lines)
                    ),
                    "accuracy": None,
                    "accuracy_denominator": None,
                    "accuracy_not_evaluated_due_no_matching_protocol": True,
                },
                "source_runtime_and_input_bytes_unchanged": True,
                "manual_oracle_included_in_primary_metrics": False,
                "full_dynamic_library_attestation": False,
            }
        )
    except BaseException as exc:
        summary.update(
            {"status": "failed", "exception_type": type(exc).__name__, "error": str(exc)[:2000]}
        )
        log.event("execution_failed", exception_type=type(exc).__name__)
    summary.update(
        {
            "observed_native_invocations": {
                phase: {name: log.calls[phase][name] for name in ("ocr_calls", "metadata_calls")}
                for phase in PHASES
            },
            "frame_extractions": {phase: len(log.frames[phase]) for phase in PHASES},
            "fresh_extractor_instances": len(log.instances),
            "reference_semantically_read": log.reference_semantically_read,
            "forbidden_old_runtime_calls": log.forbidden_calls,
            "automatic_retry": False,
        }
    )
    _write(output / "summary.json", summary)
    log.event("execution_sealed", status=summary["status"])
    files = {
        path.relative_to(output).as_posix(): _file_sha(path)
        for path in sorted(output.rglob("*"))
        if path.is_file()
    }
    _write(
        output / "execution-receipt.json",
        {
            "schema_version": 1,
            "kind": "actor_text_diagnostic_execution_receipt",
            "status": summary["status"],
            "execution_completed": summary["execution_completed"],
            "operational_success": summary["operational_success"],
            "text_correctness_verified": False,
            "owner_identity_verified": False,
            "source_commit": args.source_commit,
            "protocol_sha256": PROTOCOL_SHA256,
            "amendment_sha256": AMENDMENT_SHA256,
            "reference_sha256": REFERENCE_SHA256,
            "files_sha256": files,
            "inventory_excludes_this_receipt": True,
            "automatic_retry": False,
        },
    )
    return {
        "status": summary["status"],
        "execution_completed": summary["execution_completed"],
        "operational_success": summary["operational_success"],
        "output": str(output),
        "execution_receipt_sha256": _file_sha(output / "execution-receipt.json"),
        "native_invocations": summary["observed_native_invocations"],
        "owner_identity_verified": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for option in (
        "recordings-root",
        "tracking-root",
        "tessdata-dir",
        "ocr-binary",
        "reference",
        "output",
    ):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    args = parser.parse_args()
    result = run(args)
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if result["operational_success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
