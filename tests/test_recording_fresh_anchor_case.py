"""Bounded runner probes with authored pixels; no real case or native model.

The small fixture substitutes registration's fixed real-case identities and Git
receipt. Actual track/state/actor-benchmark APIs and their internal verification
are exercised unchanged. This proves runner wiring, never game identity quality.
"""

import copy
import importlib.util
import json
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from maple_vision.catalog import canonical_json
from maple_vision.contracts import Detection
from maple_vision.recording_actor_evaluation import (
    benchmark_actor_recording,
    create_actor_label_template,
)
from maple_vision.recording_tracking import create_recording_actor_selection, track_recording
from maple_vision.recordings import _load_frame, import_recording

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify_recording_fresh_anchor_case.py"
SPEC = importlib.util.spec_from_file_location("fresh_anchor_case_fixture", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
case = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(case)

ACTOR = (20, 30, 32, 50)
OTHER = (65, 30, 77, 50)
COUNT = 8
START = 5
ANCHOR = START + 3


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_bytes())


class AuthoredDetector:
    """Deliberately misses a visible actor before anchoring and after selection."""

    def detect(self, frame):
        result = [Detection("player", OTHER, 0.93)]
        if frame.sequence not in (1, 2, 5):
            result.append(Detection("player", ACTOR, 0.97))
        result.append(Detection("player", (45, 1, 51, 8), 0.1))
        result.append(Detection("actor_caption", (17, 52, 38, 60), 0.8))
        return tuple(result)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    source, run, repo = (tmp_path / name for name in ("pixels", "closed-fixture", "source-repo"))
    source.mkdir()
    for index in range(START + COUNT):
        image = Image.new("RGB", (100, 80), (12 + index, 19, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 30, 31, 49), fill=(230, 60, 90))
        draw.rectangle((65, 30, 76, 49), fill=(40, 200, 210))
        image.save(source / f"{index:04d}.png")
        image.close()
    import_recording(
        source,
        run / case.RECORDING,
        source_uri="urn:self:fresh-case-fixture",
        permission="self_authored",
        license="CC0",
        fps=20,
        start_frame=START,
        max_frames=COUNT,
    )
    selection = create_recording_actor_selection(
        run / case.RECORDING,
        repo / case.SELECTION,
        source_sequence=ANCHOR,
        bbox=ACTOR,
        reviewer="fixture-author",
        subject="authored red actor",
    )
    labels = create_actor_label_template(run / case.RECORDING, repo / case.LABELS)
    labels.update(
        domain="authored_fixture",
        reviewer="independent-fixture-reference",
        subject="visible fixture actor; last two references uncertain",
    )
    for row in labels["frames"]:
        uncertain = row["sequence"] >= 6
        row["review"] = {
            "visibility": "uncertain" if uncertain else "visible",
            "actor_bbox": None if uncertain else list(ACTOR),
            "other_actors": [{"actor_id": "cyan", "bbox": list(OTHER)}],
            "note": "authored uncertain reference" if uncertain else "",
        }
    write(repo / case.LABELS, labels)
    track_recording(
        run / case.RECORDING,
        run / case.TRACKING,
        AuthoredDetector(),
        actor_selection=selection,
        preview_stride=1,
        preview_max_frames=COUNT,
    )
    benchmark_actor_recording(
        run / case.RECORDING,
        run / case.TRACKING,
        repo / case.LABELS,
        run / case.BASELINE,
        AuthoredDetector(),
    )
    write(repo / case.ORIGINAL_PROTOCOL, {"fixture": True})
    for name in ("recording-model.json", "onnx-manifest.json"):
        write(run / "model" / name, {"fixture_metadata_only": True})
    summary = {
        "status": "completed",
        "files_sha256": {
            path.relative_to(run).as_posix(): case.sha(path.read_bytes())
            for path in sorted(run.rglob("*"))
            if path.is_file()
        },
    }
    write(run / "summary.json", summary)
    manifest = read(run / case.RECORDING / "manifest.json")
    fixed = copy.deepcopy(case.CASE)
    fixed.update(
        source_start_frame=START,
        frames=COUNT,
        anchor_source_sequence=ANCHOR,
        source_sha256=manifest["source_sha256"],
        labels_sha256=case.sha((repo / case.LABELS).read_bytes()),
        selection_sha256=case.sha((repo / case.SELECTION).read_bytes()),
        summary_sha256=case.sha((run / "summary.json").read_bytes()),
        reference_counts={
            "full": {"frames": 8, "visible": 6, "uncertain": 2},
            "before_anchor": {"frames": 3, "visible": 3, "uncertain": 0},
            "anchor": {"frames": 1, "visible": 1, "uncertain": 0},
            "strictly_after_anchor": {"frames": 4, "visible": 2, "uncertain": 2},
        },
    )
    monkeypatch.setattr(case, "CASE", fixed)
    monkeypatch.setattr(case, "ROOT", repo)
    monkeypatch.setattr(
        case,
        "source_snapshot",
        lambda: {
            "commit": "a" * 40,
            "tree": "b" * 40,
            "script_sha256": "c" * 64,
            "files_sha256": {},
            "clean": True,
            "test_stub": True,
        },
    )
    monkeypatch.setattr(
        case,
        "original_metadata",
        lambda *_: {
            "test_stub": True,
            "model_bytes_read": False,
            "new_replay_model_identity_bound": False,
        },
    )
    return {
        "run": run,
        "repo": repo,
        "manifest": manifest,
        "protocol": tmp_path / "registration.json",
        "output": tmp_path / "new-attempt",
    }


def registered(fixture):
    return case.register(fixture["run"], fixture["protocol"], fixture["output"])


def test_register_only_validates_and_freezes_without_creating_output(fixture, monkeypatch):
    from maple_vision.actor_selection import ActorSelector
    from maple_vision.state_estimation import TemporalStateEstimator

    def forbidden(*args, **kwargs):
        pytest.fail("registration updated state, constructed a cache, or scored references")

    monkeypatch.setattr(TemporalStateEstimator, "update", forbidden)
    monkeypatch.setattr(ActorSelector, "prepare_fresh_anchor", forbidden)
    monkeypatch.setattr(case.SavedObservationDetector, "__init__", forbidden)
    receipt = registered(fixture)
    assert receipt["saved_lookup_calls"] == receipt["state_update_calls"] == 0
    assert receipt["scoring_calls"] == receipt["native_model_calls"] == 0
    assert not fixture["output"].exists()
    protocol = read(fixture["protocol"])
    old = read(fixture["repo"] / case.SELECTION)
    assert protocol["selection_v2"] == {
        **old,
        "schema_version": 2,
        "initialization": case.INITIALIZATION,
    }
    assert read(fixture["repo"] / case.SELECTION) == old
    assert protocol["budget"]["saved_lookup_calls"] == COUNT * 2
    assert protocol["budget"]["state_update_calls_maximum"] == COUNT * 2 + 2


def test_two_actual_fixture_passes_preserve_all_observations_and_strict_denominators(fixture):
    receipt = registered(fixture)
    summary = case.execute(fixture["protocol"], receipt["protocol_sha256"])
    witness = read(fixture["output"] / "call-witness.json")
    assert summary["counts"] == {
        "track_recording_invocations": 1,
        "benchmark_actor_recording_invocations": 1,
        "verify_recording_tracking_invocations": 1,
        "state_update_calls": 18,
        "fresh_initialization_attempts": 2,
        "saved_lookup_calls": 16,
        "native_model_calls": 0,
    }
    assert [(r["pass"], r["source_sequence"]) for r in witness["saved_lookups"]] == [
        (name, sequence)
        for name in ("track", "benchmark_verify")
        for sequence in range(START, START + COUNT)
    ]
    checks = witness["observation_checks"]
    assert len(checks) == COUNT * 2 and all(r["equal_except_source_id"] for r in checks)
    assert [r["row_sha256"] for r in checks[:COUNT]] == [r["row_sha256"] for r in checks[COUNT:]]
    events = witness["initialization_events"]
    assert [row["pass"] for row in events] == ["track", "benchmark_verify"]
    assert events[0]["event"] == events[1]["event"]
    assert events[0]["event"]["source_sequence"] == ANCHOR
    assert events[0]["event"]["status"] == "rebuilt"
    assert events[0]["event"]["movement_restarted"] is False
    assert summary["full_window"]["visible"] == 6
    assert summary["full_window"]["correct_target_frames"] == 2
    assert summary["before_anchor"]["selection_status_counts"] == {"waiting": 3}
    assert summary["anchor"]["correct_target_frames"] == 1
    assert summary["strictly_after_anchor"]["visible"] == 2
    assert summary["strictly_after_anchor"]["correct_target_frames"] == 1
    assert summary["strictly_after_anchor"]["uncertain"] == 2
    assert summary["strictly_after_anchor"]["outcomes"]["reference_uncertain"] == 2
    assert summary["first_failure"]["source_sequence"] == START + 5
    assert summary["model_identity_bound"] is False
    assert summary["identity_acceptance_established"] is False
    assert summary["deployment_promoted"] is False
    inputs = read(fixture["output"] / "input-verification.json")
    assert inputs["before"] == inputs["after"]
    inventory = read(fixture["output"] / "output-inventory.json")
    assert inventory["excluded_self"] not in inventory["files_sha256"]
    for name, digest in inventory["files_sha256"].items():
        assert case.sha((fixture["output"] / name).read_bytes()) == digest
    with pytest.raises(FileExistsError, match="no resume or retry"):
        case.execute(fixture["protocol"], receipt["protocol_sha256"])


@pytest.mark.parametrize("field", ["rgb", "sequence", "timestamp", "dimensions", "repeat"])
def test_cache_refuses_wrong_identity_out_of_order_and_duplicate_reads(fixture, field):
    rows = case.load_rows(fixture["run"] / case.TRACKING / "tracks.jsonl")
    cache = case.SavedObservationDetector(case.cache_frames(fixture["manifest"], rows))
    frame = _load_frame(fixture["run"] / case.RECORDING, fixture["manifest"]["frames"][0])
    if field == "rgb":
        frame = replace(frame, pixels=bytes([frame.pixels[0] ^ 1]) + frame.pixels[1:])
    elif field == "sequence":
        frame = replace(frame, sequence=1)
    elif field == "timestamp":
        frame = replace(frame, timestamp_ms=frame.timestamp_ms + 1)
    elif field == "dimensions":
        frame = replace(frame, width=80, height=100)
    else:
        actual = cache.detect(frame)
        assert actual == AuthoredDetector().detect(frame)
        assert [d.confidence for d in actual] == [0.93, 0.97, 0.1, 0.8]
    count = len(cache.lookups)
    with pytest.raises(ValueError, match="exact ordered cached frame"):
        cache.detect(frame)
    assert len(cache.lookups) == count
    assert set(case.SavedObservationDetector.__slots__) == {"_frames", "lookups"}


@pytest.mark.parametrize("target", ["tracks", "manifest", "labels", "mode", "budget", "runtime"])
def test_registered_mutation_is_rejected_before_attempt_and_zero_lookups(
    fixture, monkeypatch, target
):
    receipt = registered(fixture)
    if target in {"mode", "budget", "runtime"}:
        protocol = read(fixture["protocol"])
        if target == "mode":
            protocol["selection_v2"]["initialization"]["mode"] = "legacy"
        elif target == "budget":
            protocol["budget"]["native_model_calls"] = False
        else:
            protocol["runtime"]["python"] = "other"
        write(fixture["protocol"], protocol)
        # Even supplying the changed file's hash cannot change the fixed contract.
        receipt["protocol_sha256"] = case.sha(fixture["protocol"].read_bytes())
    else:
        path = {
            "tracks": fixture["run"] / case.TRACKING / "tracks.jsonl",
            "manifest": fixture["run"] / case.RECORDING / "manifest.json",
            "labels": fixture["repo"] / case.LABELS,
        }[target]
        path.write_bytes(path.read_bytes() + b" ")
    monkeypatch.setattr(
        case.SavedObservationDetector, "detect", lambda *_: pytest.fail("lookup before validation")
    )
    with pytest.raises((ValueError, FileNotFoundError)):
        case.execute(fixture["protocol"], receipt["protocol_sha256"])
    assert not fixture["output"].exists()


def test_common_rewrite_of_old_outputs_cannot_escape_frozen_summary_file_map(fixture):
    rows = case.load_rows(fixture["run"] / case.TRACKING / "tracks.jsonl")
    rows[0]["belief"]["observation"]["detections"][0]["confidence"] = 0.92
    tracks = fixture["run"] / case.TRACKING / "tracks.jsonl"
    tracks.write_text("".join(canonical_json(row) + "\n" for row in rows), encoding="utf-8")
    report_path = fixture["run"] / case.TRACKING / "report.json"
    report = read(report_path)
    report["tracks_sha256"] = case.sha(tracks.read_bytes())
    write(report_path, report)
    actor_path = fixture["run"] / case.BASELINE
    actor = read(actor_path)
    actor["bindings"]["tracks_sha256"] = report["tracks_sha256"]
    actor["bindings"]["tracking_report_sha256"] = case.sha(report_path.read_bytes())
    write(actor_path, actor)
    with pytest.raises(ValueError, match="closed summary file"):
        registered(fixture)
    assert not fixture["protocol"].exists() and not fixture["output"].exists()


@pytest.mark.parametrize("fail_at", [2, COUNT + 2])
def test_failed_first_or_benchmark_pass_is_preserved_and_never_resumed(
    fixture, monkeypatch, fail_at
):
    receipt = registered(fixture)
    original = case.SavedObservationDetector.detect
    calls = []

    def injected(self, frame):
        calls.append(frame.sequence)
        if len(calls) == fail_at:
            raise RuntimeError("authored bounded failure")
        return original(self, frame)

    monkeypatch.setattr(case.SavedObservationDetector, "detect", injected)
    with pytest.raises(RuntimeError, match="authored bounded failure"):
        case.execute(fixture["protocol"], receipt["protocol_sha256"])
    failure = read(fixture["output"] / "attempt-failure.json")
    assert failure["status"] == "failed" and failure["automatic_resume_or_retry"] is False
    assert failure["partial_witness"]["counts"]["saved_lookup_calls"] == fail_at - 1
    assert not (fixture["output"] / "summary.json").exists()
    assert (fixture["output"] / "attempt-start.json").is_file()
    with pytest.raises(FileExistsError):
        case.execute(fixture["protocol"], receipt["protocol_sha256"])
    assert len(calls) == fail_at


def test_uncertain_only_scope_has_null_recall_not_success():
    row = {
        "source_sequence": case.CASE["anchor_source_sequence"] + 1,
        "reference_visibility": "uncertain",
        "outcome": "reference_uncertain",
        "selection": {"status": "invalidated"},
    }
    result = case.result_scopes({"diagnostics": [row]})["strictly_after_anchor"]
    assert result["target_recall"] is None and result["correct_target_frames"] == 0


@pytest.mark.parametrize("timestamp", ["not-a-time", "future"])
def test_registration_time_must_precede_attempt_in_utc(fixture, timestamp):
    registered(fixture)
    protocol = read(fixture["protocol"])
    protocol["registered_at"] = (
        (datetime.now(UTC) + timedelta(days=1)).isoformat() if timestamp == "future" else timestamp
    )
    write(fixture["protocol"], protocol)
    with pytest.raises(ValueError, match="valid past UTC timestamp"):
        case.execute(fixture["protocol"], case.sha(fixture["protocol"].read_bytes()))
    assert not fixture["output"].exists()


def test_original_metadata_links_are_checked_without_opening_a_model(tmp_path, monkeypatch):
    from maple_vision.actor_cue import _source

    repo, run = tmp_path / "repo", tmp_path / "closed"
    write(repo / case.ORIGINAL_PROTOCOL, {"fixture_registered": True})
    protocol_sha = case.sha((repo / case.ORIGINAL_PROTOCOL).read_bytes())
    model_sha = "a" * 64
    onnx = {"model_sha256": model_sha, "class_names": ["player", "actor_caption"]}
    write(run / "model/onnx-manifest.json", onnx)
    envelope = {
        "model_sha256": model_sha,
        "onnx_manifest_sha256": case.sha((run / "model/onnx-manifest.json").read_bytes()),
    }
    write(run / "model/recording-model.json", envelope)
    envelope_sha = case.sha((run / "model/recording-model.json").read_bytes())
    summary = {
        "status": "completed",
        "model_sha256": model_sha,
        "recording_model_contract_sha256": envelope_sha,
        "proof": {"protocol_sha256": protocol_sha},
    }
    write(run / "summary.json", summary)
    manifest = {
        "session_id": "b" * 64,
        "source_sha256": "c" * 64,
        "width": 100,
        "height": 80,
        "frame_count": 8,
        "source_start_frame": 5,
        "timebase": "fixture",
    }
    metadata = {
        "model_identity_bound": True,
        "model_sha256": model_sha,
        "region_identity": {
            "source": _source(manifest),
            "recording_model_contract": envelope,
            "recording_model_contract_sha256": envelope_sha,
            "model": {"manifest": onnx, "loaded_model_sha256": model_sha},
        },
    }
    report = {"model_identity_bound": True, "detector_metadata": metadata}
    monkeypatch.setattr(case, "ROOT", repo)
    monkeypatch.setattr(
        case,
        "CASE",
        {
            **case.CASE,
            "original_model_sha256": model_sha,
            "original_protocol_sha256": protocol_sha,
            "summary_sha256": case.sha((run / "summary.json").read_bytes()),
        },
    )
    proof = case.original_metadata(run, report, manifest)
    assert proof["model_bytes_read"] is False
    assert proof["original_model_file_reverified"] is False
    assert proof["new_replay_model_identity_bound"] is False
    assert not (run / "model/model.onnx").exists()
    wrong = copy.deepcopy(report)
    wrong["detector_metadata"]["region_identity"]["model"]["manifest"]["model_sha256"] = "f" * 64
    with pytest.raises(ValueError, match="original raw ONNX manifest"):
        case.original_metadata(run, wrong, manifest)
    wrong = copy.deepcopy(report)
    wrong["detector_metadata"]["region_identity"]["source"]["source_start_frame"] = 6
    with pytest.raises(ValueError, match="original detector source"):
        case.original_metadata(run, wrong, manifest)


def test_fixed_real_case_constants_have_one_bounded_strategy_not_a_parameter_search():
    assert case.CASE["frames"] == 85
    assert case.CASE["anchor_source_sequence"] == 2231
    assert case.budget()["saved_lookup_calls"] == 170
    assert case.budget()["state_update_calls_maximum"] == 172
    assert case.CASE["reference_counts"]["strictly_after_anchor"] == {
        "frames": 73,
        "visible": 48,
        "uncertain": 25,
    }


def test_native_guard_forbids_imports_in_a_fresh_process():
    code = f"""
import importlib.util
from pathlib import Path
spec = importlib.util.spec_from_file_location('guard_probe', {str(SCRIPT)!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
with module.native_guard():
    for name in ('torch', 'ultralytics', 'onnx', 'onnxruntime'):
        try:
            __import__(name)
        except RuntimeError as error:
            assert 'native import forbidden' in str(error)
        else:
            raise AssertionError(name)
print('four native imports blocked; no model constructed')
"""
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert "four native imports blocked" in result.stdout
