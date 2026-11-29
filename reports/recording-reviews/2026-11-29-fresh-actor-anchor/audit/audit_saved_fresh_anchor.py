"""Audit a completed fresh-anchor case using only existing saved data.

No project module is imported. The only subprocess operation is read-only Git
object retrieval. This file never loads a detector/model, estimates state, invokes
the production scorer, changes a reference or writes into either experiment.
"""

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path, PurePosixPath

from saved_actor_arithmetic import analyze

KIND = "independent_saved_fresh_actor_anchor_audit"
INITIALIZATION = {
    "mode": "fresh_current_observation",
    "algorithm_version": "manual-anchor-fresh-state-v1",
}
CORE_SHA256 = {
    "src/maple_vision/actor_selection.py": (
        "2ad7b59ca3ca5357818e0e1f20b8d7b0517058a26ed7f670c064627bb11c9c07"
    ),
    "src/maple_vision/recording_tracking.py": (
        "90974bdcb41d143c6ad21c5f9de570ba3abe10d3df196ef5d696a3f89c562587"
    ),
    "src/maple_vision/state_estimation.py": (
        "50bba908691d28d507415cd3cd0142f846c3455d3836bdf1932b873afc0df932"
    ),
}
LABELS_SHA256 = "e8fa567e93d4e2cf832c386f4451a5bb43ed1470ab01083fe505e1b1b8dd2d7c"
SELECTION_SHA256 = "2bd6fc55dd2a1e45e29edccc1082277f0336b5a00cbdf86c98a6aaad4095a358"
ORIGINAL_PROTOCOL_SHA256 = "2b68acf4d05965291084e086091c81e6ba9b1c7377c3253729805a018fef330c"
ORIGINAL_TRAINING_SOURCE = {
    "commit": "7aeea8260cbccac89e9d2c84be1d1eda802ae107",
    "tree": "a350d0106e0f8d9c72f846f2d003e70ae0179da7",
}
MAX_READ_BYTES = 64 * 1024 * 1024


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object member")
        result[key] = value
    return result


def parse(raw):
    def invalid_constant(value):
        raise ValueError("nonfinite JSON constant: " + value)

    return json.loads(raw, object_pairs_hook=strict_object, parse_constant=invalid_constant)


def relative(root, value):
    part = PurePosixPath(value)
    if not value or part.is_absolute() or ".." in part.parts or str(part) != value:
        raise ValueError("unsafe relative inventory path")
    path = root.joinpath(*part.parts)
    for parent in (path, *path.parents):
        if parent == root.parent:
            break
        if parent.is_symlink():
            raise ValueError("symlink in immutable audit input")
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("missing or escaping immutable audit input")
    return path


def source_alias(repository, closed_run, alias):
    if alias.startswith("run/"):
        return relative(closed_run, alias.removeprefix("run/"))
    if alias.startswith("source/"):
        return relative(repository, alias.removeprefix("source/"))
    raise ValueError("unsupported registered input alias")


class Audit:
    def __init__(self):
        self.failures = []
        self.read_files = {}

    def equal(self, label, actual, expected):
        if canonical(actual) != canonical(expected):
            self.failures.append(
                {
                    "check": label,
                    "actual_value_sha256": digest(actual),
                    "expected_value_sha256": digest(expected),
                }
            )

    def require(self, label, condition):
        self.equal(label, bool(condition), True)

    def raw(self, path):
        if (
            path.is_symlink()
            or not path.is_file()
            or not 0 <= path.stat().st_size <= MAX_READ_BYTES
        ):
            raise ValueError("audit input is not a bounded regular file")
        raw = path.read_bytes()
        measured = hashlib.sha256(raw).hexdigest()
        if path in self.read_files:
            self.equal("input changed between reads", measured, self.read_files[path])
        else:
            self.read_files[path] = measured
        return raw

    def document(self, path):
        return parse(self.raw(path))

    def rows(self, path):
        rows = [parse(line) for line in self.raw(path).splitlines()]
        self.equal("saved trace frame count", len(rows), 85)
        return rows

    def sha(self, path):
        return hashlib.sha256(self.raw(path)).hexdigest()

    def recheck(self):
        for path, expected in tuple(self.read_files.items()):
            self.equal("final read-file identity", self.sha(path), expected)


def replace_source(value, before, after):
    if isinstance(value, dict):
        return {
            key: after
            if key == "source_id" and item == before
            else replace_source(item, before, after)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [replace_source(item, before, after) for item in value]
    return value


def check_reset(audit, before, after, config):
    audit.equal("reset retained exact observation", after["observation"], before["observation"])
    audit.equal("reset retained current processing time", after["now_ms"], before["now_ms"])
    audit.equal("new epoch follows old epoch", after["epoch"], before["epoch"] + 1)
    audit.require(
        "original temporal gate was usable",
        before["reason"] in {"fresh_observation", "fresh_detection_hypotheses"},
    )
    observation = after["observation"]
    audit.require(
        "original frame not future/stale",
        0 <= before["now_ms"] - observation["timestamp_ms"] <= config["max_age_ms"],
    )
    old_ids = {track["track_id"] for track in before["tracks"]}
    audit.require(
        "old track IDs discarded", not old_ids & {track["track_id"] for track in after["tracks"]}
    )

    def measured(item):
        return canonical({key: item[key] for key in ("class_id", "bbox", "confidence")}).decode()

    audit.equal(
        "all qualified current raw detections retained",
        sorted(Counter(measured(track) for track in after["tracks"]).items()),
        sorted(
            Counter(
                measured(det)
                for det in observation["detections"]
                if det["confidence"] >= config["min_confidence"]
            ).items()
        ),
    )
    for track in after["tracks"]:
        audit.require(
            "new epoch track ID", track["track_id"].startswith(f"track-{after['epoch']}-")
        )
        audit.equal("new track has no candidates", track["candidate_ids"], [])
        audit.equal("new track has no velocity", track["velocity_px_per_second"], None)
        audit.require(
            "new track not continued/reacquired", track["association"] in {"new", "ambiguous"}
        )
        audit.equal(
            "new ambiguity remains explicit",
            track["identity_uncertain"],
            track["association"] == "ambiguous",
        )
        audit.equal("new track current", track["observed_this_frame"], True)
        for key, expected in (
            ("source_id", observation["source_id"]),
            ("source_sequence", observation["sequence"]),
            ("observed_at_ms", observation["timestamp_ms"]),
        ):
            audit.equal("new track current " + key, track[key], expected)
    audit.equal(
        "field inventory preserved",
        [field["name"] for field in after["fields"]],
        [field["name"] for field in before["fields"]],
    )
    for field in after["fields"]:
        if field["observed_this_frame"]:
            for key, expected in (
                ("source_id", observation["source_id"]),
                ("source_sequence", observation["sequence"]),
                ("observed_at_ms", observation["timestamp_ms"]),
            ):
                audit.equal("new field current " + key, field[key], expected)
        else:
            audit.equal(
                "unobserved fresh field is unknown",
                field,
                {
                    "name": field["name"],
                    "value": None,
                    "confidence": 0.0,
                    "status": "unknown",
                    "source_id": None,
                    "source_sequence": None,
                    "observed_at_ms": None,
                    "expires_at_ms": None,
                    "observed_this_frame": False,
                },
            )
    accepted = (
        (observation["sequence"], observation["timestamp_ms"])
        if after["reason"] == "fresh_observation"
        else (None, None)
    )
    audit.equal(
        "fresh accepted watermarks",
        [after["last_accepted_sequence"], after["last_accepted_timestamp_ms"]],
        list(accepted),
    )


def check_trace(audit, labels, old_rows, rows, report, selection, state_config):
    expected_sequences = list(range(2220, 2305))
    audit.equal(
        "complete source sequence range",
        [row["source_sequence"] for row in rows],
        expected_sequences,
    )
    audit.equal(
        "unchanged source cache range",
        [row["source_sequence"] for row in old_rows],
        expected_sequences,
    )
    selection_id = digest(
        {
            "algorithm_version": "geometric-selected-actor-v1",
            "anchor": selection["anchor"],
            "config": selection["config"],
            "state_config": state_config,
            "initialization": INITIALIZATION,
        }
    )
    new_source = "recording-window:" + report["tracking_window_id"]
    events = []
    terminal_reason = None
    post_epoch = None
    chosen_track = None
    for reference, old, row in zip(labels["frames"], old_rows, rows, strict=True):
        sequence = row["source_sequence"]
        for key, expected in reference.items():
            if key != "review":
                audit.equal(
                    "label/source frame binding " + str(sequence) + " " + key,
                    row["frame_rgb_sha256" if key == "rgb_sha256" else key],
                    expected,
                )
        observation = row["belief"]["observation"]
        old_observation = old["belief"]["observation"]
        audit.equal(
            "unfiltered cached observation " + str(sequence),
            observation,
            dict(old_observation, source_id=new_source),
        )
        state = row["actor_selection"]
        belief = row["belief"]
        for key, expected in (
            ("selection_id", selection_id),
            ("source_id", new_source),
            ("source_sequence", sequence),
            ("timestamp_ms", observation["timestamp_ms"]),
            ("now_ms", belief["now_ms"]),
            ("epoch", belief["epoch"]),
            ("belief_sha256", digest(belief)),
            ("read_only", True),
            ("actionable", False),
            ("owner_identity_verified", False),
            ("action_execution", "none"),
        ):
            audit.equal("selection binding " + str(sequence) + " " + key, state[key], expected)
        if sequence < 2231:
            audit.equal("selection waits before anchor", state["status"], "waiting")
        else:
            audit.require(
                "no waiting/retry after exact anchor",
                state["status"] in {"selected", "invalidated"},
            )
        if state["status"] == "selected":
            if chosen_track is None:
                chosen_track = state["actor_track_id"]
            audit.equal("selected identity never restarts", state["actor_track_id"], chosen_track)
            tracks = [t for t in belief["tracks"] if t["track_id"] == chosen_track]
            if len(tracks) != 1:
                raise ValueError("selected track is missing or repeated")
            track = tracks[0]
            audit.equal(
                "selected track has no identity uncertainty", track["identity_uncertain"], False
            )
            audit.equal("selected track has no alternative candidates", track["candidate_ids"], [])
            audit.equal(
                "selected track association remains strict",
                track["association"],
                "new" if sequence == 2231 else "matched",
            )
            audit.require(
                "selected track exceeds unchanged selection confidence",
                track["confidence"] >= selection["config"]["min_confidence"],
            )
            audit.equal(
                "selected track unique raw measurement",
                sum(
                    all(track[key] == detection[key] for key in ("class_id", "bbox", "confidence"))
                    for detection in observation["detections"]
                ),
                1,
            )
        if terminal_reason is not None:
            audit.equal(
                "selection never restarts",
                [state["status"], state["reason"]],
                ["invalidated", terminal_reason],
            )
        elif state["status"] == "invalidated":
            terminal_reason = state["reason"]
        audit.equal("one exact anchor event", "actor_initialization" in row, sequence == 2231)
        before = row.get("actor_initialization", {}).get("before_belief", belief)
        if sequence <= 2231:
            audit.equal(
                "old pre-anchor state preserved " + str(sequence),
                before,
                replace_source(old["belief"], old_observation["source_id"], new_source),
            )
        if sequence == 2231:
            event = row["actor_initialization"]
            events.append(event)
            for key, expected in (
                ("initialization", INITIALIZATION),
                ("selection_id", selection_id),
                ("source_id", new_source),
                ("source_sequence", sequence),
                ("timestamp_ms", observation["timestamp_ms"]),
                ("rgb_sha256", row["frame_rgb_sha256"]),
                ("before_belief_sha256", digest(before)),
                ("after_belief_sha256", digest(belief)),
                ("observation_sha256", digest(observation)),
                ("before_epoch", before["epoch"]),
                ("after_epoch", belief["epoch"]),
                ("perception_calls_for_frame", 1),
                ("new_perception_calls_for_initialization", 0),
                ("selection_status", state["status"]),
                ("selection_reason", state["reason"]),
                ("selection_specification_sha256", digest(selection)),
                ("actionable", False),
                ("read_only", True),
                ("owner_identity_verified", False),
            ):
                audit.equal("fresh event " + key, event[key], expected)
            if event["status"] == "rebuilt":
                audit.equal("actual rebuilt reason", event["reason"], "fresh_state_initialized")
                audit.equal(
                    "actual discarded history",
                    event["discarded_history"],
                    ["tracks", "velocities", "fields", "accepted_watermarks", "movement"],
                )
                audit.equal(
                    "movement reset only when enabled",
                    event["movement_restarted"],
                    "movement_analysis" in report,
                )
                check_reset(audit, before, belief, state_config)
            elif event["status"] == "rejected":
                audit.equal("rejected request retains state", before, belief)
                audit.equal("rejected request discards nothing", event["discarded_history"], [])
                audit.equal(
                    "rejected request does not restart movement", event["movement_restarted"], False
                )
                audit.equal("rejected request selection", state["status"], "invalidated")
                audit.equal("rejected request reason", event["reason"], state["reason"])
            else:
                audit.require("recognized actual rebuild outcome", False)
            post_epoch = belief["epoch"]
        elif sequence > 2231:
            audit.equal("no post-anchor epoch restart", belief["epoch"], post_epoch)
    analysis = report["actor_selection_analysis"]
    audit.equal("report exact selection v2", analysis["specification"], selection)
    audit.equal("report initializer event sequence", analysis["initialization_events"], events)
    audit.equal(
        "report initializer event SHA", analysis["initialization_events_sha256"], digest(events)
    )
    audit.equal(
        "report explicit geometric scope",
        analysis["identity_scope"],
        "explicit_anchor_fresh_epoch_then_uninterrupted_geometric_track",
    )
    return events


def check_implementation(audit, repository, implementation):
    def git(*arguments):
        return subprocess.check_output(["git", "-C", str(repository), *arguments])

    commit = implementation["commit"]
    audit.equal(
        "registered implementation tree",
        git("rev-parse", commit + "^{tree}").decode().strip(),
        implementation["tree"],
    )
    audit.equal("registered source was clean", implementation["clean"], True)
    for name, expected in implementation["files_sha256"].items():
        part = PurePosixPath(name)
        if (
            part.is_absolute()
            or ".." in part.parts
            or not (name.endswith(".py") or name == "pyproject.toml")
        ):
            raise ValueError("unsupported implementation source binding")
        actual = hashlib.sha256(git("show", commit + ":" + name)).hexdigest()
        audit.equal("committed implementation " + name, actual, expected)
    for name, expected in CORE_SHA256.items():
        audit.equal(
            "previously independently reviewed core " + name,
            implementation["files_sha256"][name],
            expected,
        )
    audit.equal(
        "registered runner script SHA",
        implementation["script_sha256"],
        implementation["files_sha256"][implementation["script"]],
    )


def input_documents(audit, repository, closed_run, protocol):
    aliases = protocol["inputs"]["files_sha256"]
    audit.equal("registered closed run root", str(closed_run), protocol["inputs"]["run_root"])
    actual = {}
    paths = {}
    fixed = {
        "labels": (
            "source/reports/recording-reviews/2026-11-29-dead-forest-ii-candidates/"
            "legacy-actor-labels.json"
        ),
        "selection": (
            "source/reports/recording-reviews/2026-11-29-dead-forest-ii-candidates/"
            "legacy-actor-selection.json"
        ),
        "old_protocol": (
            "source/reports/recording-collections/2026-11-29-coverage-expansion-v4/"
            "candidate-protocol.json"
        ),
        "manifest": "run/recordings/legacy-85/manifest.json",
        "old_tracks": "run/evaluation/legacy-85/tracking/tracks.jsonl",
        "old_tracking_report": "run/evaluation/legacy-85/tracking/report.json",
        "old_preview": "run/evaluation/legacy-85/tracking/preview.gif",
        "old_actor_report": "run/evaluation/legacy-85/actor.json",
        "old_summary": "run/summary.json",
        "envelope": "run/model/recording-model.json",
        "onnx_manifest": "run/model/onnx-manifest.json",
    }
    allowed = set(fixed.values()) | {
        f"run/recordings/legacy-85/frames/{sequence:06d}.png" for sequence in range(85)
    }
    if set(aliases) != allowed:
        raise ValueError("registered subset differs from the explicitly permitted 96 inputs")
    for alias, expected in aliases.items():
        path = source_alias(repository, closed_run, alias)
        paths[alias] = path
        actual[alias] = audit.sha(path)
        audit.equal("registered immutable input " + alias, actual[alias], expected)
    documents = {
        name: audit.rows(paths[alias]) if name == "old_tracks" else audit.document(paths[alias])
        for name, alias in fixed.items()
        if name != "old_preview"
    }
    expected_aliases = set(fixed.values()) | {
        "run/recordings/legacy-85/" + frame["file"] for frame in documents["manifest"]["frames"]
    }
    audit.equal("only agreed closed input subset read", sorted(aliases), sorted(expected_aliases))
    audit.equal("original label raw bytes", actual[fixed["labels"]], LABELS_SHA256)
    audit.equal("original selection raw bytes", actual[fixed["selection"]], SELECTION_SHA256)
    documents["input_files_sha256"] = actual
    documents["input_aliases"] = fixed
    return documents


def check_model_metadata(audit, documents, protocol):
    old, envelope, onnx = (documents[name] for name in ("old_summary", "envelope", "onnx_manifest"))
    metadata = documents["old_tracking_report"]["detector_metadata"]
    proof = protocol["original_model_metadata"]
    files = documents["input_files_sha256"]
    envelope_sha = files["run/model/recording-model.json"]
    onnx_sha = files["run/model/onnx-manifest.json"]
    model_sha = protocol["case"]["original_model_sha256"]
    audit.equal("closed result SHA", files["run/summary.json"], protocol["case"]["summary_sha256"])
    audit.equal("closed result completed", old["status"], "completed")
    old_protocol_alias = documents["input_aliases"]["old_protocol"]
    audit.equal("original protocol raw SHA", files[old_protocol_alias], ORIGINAL_PROTOCOL_SHA256)
    audit.equal(
        "old result bound original protocol",
        old["proof"]["protocol_sha256"],
        ORIGINAL_PROTOCOL_SHA256,
    )
    audit.equal(
        "original source declaration",
        protocol["case"]["original_training_source"],
        ORIGINAL_TRAINING_SOURCE,
    )
    for alias, actual in files.items():
        if alias.startswith("run/") and alias != "run/summary.json":
            audit.equal(
                "closed summary binds reused subset " + alias,
                actual,
                old["files_sha256"][alias.removeprefix("run/")],
            )
    for value in (
        old["model_sha256"],
        envelope["model_sha256"],
        onnx["model_sha256"],
        metadata["model_sha256"],
    ):
        audit.equal("original model hash metadata chain", value, model_sha)
    audit.equal(
        "old summary envelope binding", old["recording_model_contract_sha256"], envelope_sha
    )
    audit.equal("envelope ONNX metadata binding", envelope["onnx_manifest_sha256"], onnx_sha)
    region = metadata["region_identity"]
    audit.equal("original recorded envelope", region["recording_model_contract"], envelope)
    audit.equal(
        "original recorded envelope SHA", region["recording_model_contract_sha256"], envelope_sha
    )
    audit.equal("original recorded ONNX metadata", region["model"]["manifest"], onnx)
    audit.equal("original recorded loaded hash", region["model"]["loaded_model_sha256"], model_sha)
    audit.equal(
        "protocol original-model metadata",
        proof,
        {
            "original_model_sha256": model_sha,
            "recording_model_contract_sha256": envelope_sha,
            "onnx_manifest_sha256": onnx_sha,
            "original_detector_metadata": metadata,
            "model_bytes_read": False,
            "original_model_file_reverified": False,
            "new_replay_model_identity_bound": False,
            "original_training_source": ORIGINAL_TRAINING_SOURCE,
            "original_protocol_sha256": ORIGINAL_PROTOCOL_SHA256,
            "scope": (
                "saved metadata and original report binding, not a new native model verification"
            ),
        },
    )


def check_witness(audit, witness, rows, old_rows, manifest, events, protocol):
    audit.equal("witness kind", witness["kind"], "fresh_actor_anchor_call_witness")
    expected_lookups, expected_checks = [], []
    for phase in ("track", "benchmark_verify"):
        for frame, old, row in zip(manifest["frames"], old_rows, rows, strict=True):
            observation = row["belief"]["observation"]
            expected_lookups.append(
                {
                    "pass": phase,
                    "sequence": frame["sequence"],
                    "source_sequence": row["source_sequence"],
                    "timestamp_ms": frame["timestamp_ms"],
                    "width": manifest["width"],
                    "height": manifest["height"],
                    "rgb_sha256": frame["rgb_sha256"],
                    "detections_sha256": digest(old["belief"]["observation"]["detections"]),
                }
            )
            expected_checks.append(
                {
                    "pass": phase,
                    "sequence": row["sequence"],
                    "source_sequence": row["source_sequence"],
                    "original_observation_sha256": digest(old["belief"]["observation"]),
                    "new_observation_sha256": digest(observation),
                    "new_source_id": observation["source_id"],
                    "row_sha256": digest(row),
                    "equal_except_source_id": True,
                }
            )
    audit.equal("all ordered successful cached reads", witness["saved_lookups"], expected_lookups)
    audit.equal(
        "both complete saved observation yields", witness["observation_checks"], expected_checks
    )
    expected_events = [
        {"pass": phase, "event": events[0]} for phase in ("track", "benchmark_verify")
    ]
    audit.equal("two observed anchor attempts", witness["initialization_events"], expected_events)
    expected_budget = {
        "track_calls": 85,
        "benchmark_verify_calls": 85,
        "saved_lookup_calls": 170,
        "native_model_calls": 0,
        "fresh_initialization_attempts": 2,
        "state_update_calls_maximum": 172,
        "track_recording_invocations": 1,
        "benchmark_actor_recording_invocations": 1,
        "verify_recording_tracking_invocations": 1,
    }
    audit.equal("registered one-case budget", protocol["budget"], expected_budget)
    expected_counts = {
        key: value
        for key, value in expected_budget.items()
        if key not in {"track_calls", "benchmark_verify_calls", "state_update_calls_maximum"}
    }
    expected_counts["state_update_calls"] = 170 + sum(
        item["event"]["status"] == "rebuilt" for item in expected_events
    )
    audit.equal("actual instrumented budget", witness["counts"], expected_counts)
    return expected_counts


def runner_scope(diagnostics):
    result = {}
    for name, entries in {
        "full_window": diagnostics,
        "before_anchor": [d for d in diagnostics if d["source_sequence"] < 2231],
        "anchor": [d for d in diagnostics if d["source_sequence"] == 2231],
        "strictly_after_anchor": [d for d in diagnostics if d["source_sequence"] > 2231],
    }.items():
        visible = sum(d["reference_visibility"] == "visible" for d in entries)
        correct = sum(d["outcome"] == "correct_target" for d in entries)
        result[name] = {
            "frames": len(entries),
            "visible": visible,
            "uncertain": sum(d["reference_visibility"] == "uncertain" for d in entries),
            "correct_target_frames": correct,
            "target_recall": correct / visible if visible else None,
            "selection_status_counts": dict(Counter(d["selection"]["status"] for d in entries)),
            "outcomes": dict(Counter(d["outcome"] for d in entries)),
            "first_invalidated_selection": next(
                (d for d in entries if d["selection"]["status"] == "invalidated"), None
            ),
            "first_visible_not_correct": next(
                (
                    d
                    for d in entries
                    if d["reference_visibility"] == "visible" and d["outcome"] != "correct_target"
                ),
                None,
            ),
        }
    return result


def audit_case(audit, args):
    protocol_sha = audit.sha(args.protocol)
    audit.equal("explicit registered protocol hash", protocol_sha, args.expected_protocol_sha256)
    protocol = audit.document(args.protocol)
    audit.equal("protocol kind", protocol["kind"], "recording_fresh_actor_anchor_protocol")
    audit.equal("protocol schema", protocol["schema_version"], 1)
    audit.equal("registered output destination", protocol["registered_output"], str(args.run))
    audit.equal(
        "registered protocol destination", protocol["registered_protocol"], str(args.protocol)
    )
    for key, expected in {
        "strategy": INITIALIZATION,
        "attempt_count": 1,
        "execution_mode": "saved_observation_state_replay",
        "automatic_resume_or_retry": False,
        "new_model_inference": False,
        "parameter_search": False,
        "reference_changes_allowed": False,
        "identity_acceptance_established": False,
        "deployment_promoted": False,
        "movement_enabled": False,
    }.items():
        audit.equal("registered constraint " + key, protocol[key], expected)
    check_implementation(audit, args.repository, protocol["implementation"])
    summary_path = relative(args.run, "summary.json")
    summary_sha = audit.sha(summary_path)
    audit.equal("explicit completed summary hash", summary_sha, args.expected_summary_sha256)
    summary = audit.document(summary_path)
    audit.equal("completed summary kind", summary["kind"], "recording_fresh_actor_anchor_result")
    audit.equal("completed summary state", summary["status"], "completed")
    audit.equal("completed summary protocol", summary["protocol_sha256"], protocol_sha)
    notification = audit.document(args.completion_notification)
    audit.require(
        "completion notification binds exact result",
        args.expected_summary_sha256 in canonical(notification).decode(),
    )
    audit.require(
        "no failed attempt result substituted", not (args.run / "attempt-failure.json").exists()
    )
    inputs = input_documents(audit, args.repository, args.closed_run, protocol)
    labels, manifest, old_rows = (inputs[name] for name in ("labels", "manifest", "old_tracks"))
    old_report = inputs["old_tracking_report"]
    audit.equal("fixed window start", manifest["source_start_frame"], 2220)
    audit.equal("fixed complete frame count", manifest["frame_count"], 85)
    audit.equal("original video SHA", manifest["source_sha256"], protocol["case"]["source_sha256"])
    audit.equal("label manifest canonical SHA", labels["manifest_sha256"], digest(manifest))
    audit.equal("label session identity", labels["session_id"], manifest["session_id"])
    selection = {**inputs["selection"], "schema_version": 2, "initialization": INITIALIZATION}
    audit.equal(
        "only v2 initialization differs from old selection", protocol["selection_v2"], selection
    )
    audit.equal(
        "original state thresholds retained", protocol["state_config"], old_report["state_config"]
    )
    audit.equal(
        "original actor IoU threshold retained",
        protocol["actor_iou_threshold"],
        inputs["old_actor_report"]["actor_iou_threshold"],
    )
    audit.equal("fixed actor IoU", protocol["actor_iou_threshold"], 0.5)
    check_model_metadata(audit, inputs, protocol)
    rows = audit.rows(relative(args.run, "tracking/tracks.jsonl"))
    report = audit.document(relative(args.run, "tracking/report.json"))
    actor = audit.document(relative(args.run, "actor.json"))
    witness = audit.document(relative(args.run, "call-witness.json"))
    input_receipt = audit.document(relative(args.run, "input-verification.json"))
    attempt = audit.document(relative(args.run, "attempt-start.json"))
    audit.equal("single attempt protocol", attempt["protocol_sha256"], protocol_sha)
    audit.equal("single attempt reservation", attempt["one_attempt_reserved"], True)
    audit.equal("single attempt no automatic retry", attempt["automatic_resume_or_retry"], False)
    audit.equal(
        "saved selection bytes",
        audit.document(relative(args.run, "actor-selection.json")),
        selection,
    )
    for key, expected in {
        "before": inputs["input_files_sha256"],
        "after": inputs["input_files_sha256"],
        "unchanged": True,
        "implementation_unchanged": True,
        "protocol_sha256": protocol_sha,
    }.items():
        audit.equal("input verification " + key, input_receipt[key], expected)
    for row, item in zip(rows, manifest["frames"], strict=True):
        source_ms = round(
            Fraction(item["pts"])
            * Fraction(manifest["video_clock"]["numerator"], manifest["video_clock"]["denominator"])
            * 1000
        )
        for key, expected in {
            "sequence": item["sequence"],
            "source_sequence": 2220 + item["sequence"],
            "timestamp_ms": item["timestamp_ms"],
            "source_timestamp_ms": source_ms,
            "frame_sha256": item["sha256"],
            "frame_rgb_sha256": item["rgb_sha256"],
            "source_sha256": manifest["source_sha256"],
            "session_id": manifest["session_id"],
            "pts": item["pts"],
            "video_clock": manifest["video_clock"],
            "timebase": manifest["timebase"],
            "tracking_window_id": report["tracking_window_id"],
        }.items():
            audit.equal(
                "complete saved frame binding " + str(item["sequence"]) + " " + key,
                row[key],
                expected,
            )
    window_identity = {
        "recording_manifest": manifest,
        "state_config": protocol["state_config"],
        "detector_metadata": report["detector_metadata"],
        "retain_detection_hypotheses": True,
        "actor_selection": {
            "algorithm_version": "geometric-selected-actor-v1",
            "specification": selection,
            "retain_multiple_player_hypotheses": True,
        },
    }
    audit.equal("new window identity", report["tracking_window_id"], digest(window_identity))
    for value in (
        report["model_identity_bound"],
        report["detector_metadata"]["model_identity_bound"],
        actor["verification"]["model_identity_bound"],
    ):
        audit.equal("cache never claims native model binding", value, False)
    audit.equal("cache has no model SHA", report["detector_metadata"]["model_sha256"], None)
    events = check_trace(audit, labels, old_rows, rows, report, selection, protocol["state_config"])
    counts = check_witness(audit, witness, rows, old_rows, manifest, events, protocol)
    computed = analyze(labels, rows, threshold=protocol["actor_iou_threshold"], anchor=2231)
    fixed_denominators = {
        "full_window": (85, 60, 25),
        "before_anchor": (11, 11, 0),
        "anchor": (1, 1, 0),
        "strictly_after_anchor": (73, 48, 25),
    }
    for name, expected in fixed_denominators.items():
        part = computed[name]
        audit.equal(
            "fixed denominator " + name,
            [part["frames"], part["coverage"]["visible"], part["coverage"]["uncertain"]],
            list(expected),
        )
        registered_name = "full" if name == "full_window" else name
        audit.equal(
            "protocol denominator " + name,
            protocol["case"]["reference_counts"][registered_name],
            {"frames": expected[0], "visible": expected[1], "uncertain": expected[2]},
        )
    for key in (
        "frames",
        "coverage",
        "selection_status_counts",
        "outcomes",
        "metrics",
        "continuity",
    ):
        audit.equal("independent actor arithmetic " + key, actor[key], computed["full_window"][key])
    audit.equal(
        "all independent per-frame diagnostics", actor["diagnostics"], computed["diagnostics"]
    )
    audit.equal(
        "actor report threshold", actor["actor_iou_threshold"], protocol["actor_iou_threshold"]
    )
    for key, expected in {
        "manifest_raw_sha256": inputs["input_files_sha256"][
            "run/recordings/legacy-85/manifest.json"
        ],
        "labels_sha256": LABELS_SHA256,
        "tracking_report_sha256": audit.sha(relative(args.run, "tracking/report.json")),
        "tracks_sha256": audit.sha(relative(args.run, "tracking/tracks.jsonl")),
        "preview_sha256": audit.sha(relative(args.run, "tracking/preview.gif")),
        "tracking_window_id": report["tracking_window_id"],
    }.items():
        audit.equal("actor report byte binding " + key, actor["bindings"][key], expected)
    for key in ("tracks_sha256", "preview_sha256"):
        audit.equal("tracking report raw binding " + key, report[key], actor["bindings"][key])
    for key, expected in {
        "frames_verified": 85,
        "actor_selection_recomputed": True,
        "verified": True,
        "trajectory_recomputed": True,
        "preview_recomputed": True,
        "original_source_file_redecoded": False,
    }.items():
        audit.equal(
            "stored cache verification receipt " + key, actor["verification"][key], expected
        )
    scoped = runner_scope(computed["diagnostics"])
    for key, value in scoped.items():
        audit.equal("independent summary scope " + key, summary[key], value)
    audit.equal(
        "summary first failure",
        summary["first_failure"],
        scoped["full_window"]["first_invalidated_selection"],
    )
    for key, expected in {
        "implementation": protocol["implementation"],
        "runtime": protocol["runtime"],
        "execution_mode": "saved_observation_state_replay",
        "counts": counts,
        "original_model_metadata": protocol["original_model_metadata"],
        "initialization_events": witness["initialization_events"],
        "model_identity_bound": False,
        "native_model_inference_performed": False,
        "source_pixel_model_inference_performed": False,
        "inputs_unchanged": True,
        "independent_holdout": False,
        "identity_acceptance_established": False,
        "deployment_promoted": False,
        "baseline_actor_sha256": inputs["input_files_sha256"][
            "run/evaluation/legacy-85/actor.json"
        ],
        "actor_report_sha256": audit.sha(relative(args.run, "actor.json")),
        "call_witness_sha256": audit.sha(relative(args.run, "call-witness.json")),
        "input_verification_sha256": audit.sha(relative(args.run, "input-verification.json")),
    }.items():
        audit.equal("completed result evidence " + key, summary[key], expected)
    output_paths = list(args.run.rglob("*"))
    if any(path.is_symlink() for path in output_paths):
        raise ValueError("new run contains a symlink")
    allowed_outputs = {
        "attempt-start.json",
        "actor-selection.json",
        "tracking/report.json",
        "tracking/tracks.jsonl",
        "tracking/preview.gif",
        "actor.json",
        "call-witness.json",
        "input-verification.json",
        "summary.json",
        "output-inventory.json",
    }
    files = {path.relative_to(args.run).as_posix(): path for path in output_paths if path.is_file()}
    if set(files) != allowed_outputs:
        raise ValueError("new run inventory differs from the registered evidence outputs")
    inventory = {name: audit.sha(path) for name, path in sorted(files.items())}
    saved_inventory = audit.document(relative(args.run, "output-inventory.json"))
    audit.equal(
        "output inventory excluded self", saved_inventory["excluded_self"], "output-inventory.json"
    )
    audit.equal(
        "output inventory exact bytes",
        saved_inventory["files_sha256"],
        {key: value for key, value in inventory.items() if key != "output-inventory.json"},
    )
    return {
        "provenance": {
            "protocol_sha256": protocol_sha,
            "summary_sha256": summary_sha,
            "completion_notification_sha256": audit.sha(args.completion_notification),
            "implementation_commit": protocol["implementation"]["commit"],
            "implementation_tree": protocol["implementation"]["tree"],
            "closed_v4_summary_sha256": inputs["input_files_sha256"]["run/summary.json"],
            "original_labels_sha256": LABELS_SHA256,
        },
        "input_files_sha256": inputs["input_files_sha256"],
        "run_files_sha256": inventory,
        "computed_metrics": computed,
        "observed_budget": counts,
        "initialization_events": events,
    }


def parser():
    value = argparse.ArgumentParser(description=__doc__)
    for name in (
        "repository",
        "closed-run",
        "protocol",
        "run",
        "output",
        "completion-notification",
    ):
        value.add_argument("--" + name, type=Path, required=True)
    value.add_argument("--expected-protocol-sha256", required=True)
    value.add_argument("--expected-summary-sha256", required=True)
    value.add_argument("--completed-result-notification-received", action="store_true")
    return value


def main():
    args = parser().parse_args()
    if not args.completed_result_notification_received:
        raise SystemExit("Refusing result reads before the explicit completed-result notification")
    for name in (
        "repository",
        "closed_run",
        "protocol",
        "run",
        "output",
        "completion_notification",
    ):
        setattr(args, name, getattr(args, name).resolve())
    if args.output.exists() or args.output.is_symlink():
        raise SystemExit("Refusing to replace an existing independent result")
    if any(
        args.output.is_relative_to(root) for root in (args.repository, args.closed_run, args.run)
    ):
        raise SystemExit("Independent audit output must be outside source and experiment inputs")
    audit = Audit()
    result = {}
    scripts = (Path(__file__), Path(__file__).with_name("saved_actor_arithmetic.py"))
    script_sha256 = {path.name: audit.sha(path) for path in scripts}
    try:
        result = audit_case(audit, args)
        audit.recheck()
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        IndexError,
        subprocess.CalledProcessError,
    ) as error:
        audit.failures.append(
            {
                "check": "completed-result schema or input inspection",
                "error_type": type(error).__name__,
                "message_sha256": hashlib.sha256(str(error).encode()).hexdigest(),
            }
        )
    output = {
        "schema_version": 1,
        "kind": KIND,
        "completed_at_utc": datetime.now(UTC).isoformat(),
        "audit_passed": not audit.failures,
        "failures": audit.failures,
        **result,
        "audit_scripts_sha256": script_sha256,
        "scope": "Independent saved-file arithmetic and provenance for the registered state replay",
        "production_scorer_invoked": False,
        "state_estimator_invoked": False,
        "native_model_invoked": False,
        "reference_or_threshold_changes": False,
        "independent_holdout": False,
        "identity_acceptance_established": False,
        "limitations": [
            "This audits a replay of already saved observations, not fresh pixel/native inference.",
            "The original model metadata chain is bound, but weights are not opened or reverified.",
            (
                "The 60 visible full-window frames include the 11 pre-anchor frames and the "
                "anchor; strict post-anchor uses 48 visible frames. The 25 uncertain references "
                "are not successes or negatives."
            ),
            (
                "Function and cache-call budgets are checked against saved ordered runtime "
                "witnesses; this auditor does not rerun the state machine."
            ),
            (
                "Passing this audit means saved evidence and independent arithmetic agree, "
                "not an official client task, verified ownership or product acceptance."
            ),
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(output, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps({"audit_passed": output["audit_passed"], "failures": audit.failures}))
    if audit.failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
