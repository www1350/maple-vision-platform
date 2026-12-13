"""Saved event views preserve original action, observation, image and stop boundaries."""

import hashlib
import json
from pathlib import Path

import pytest

from maple_vision import lab, saved_run_events
from maple_vision.offline_stop import OfflineStopController
from maple_vision.runtime_pipeline import RuntimeConfig
from maple_vision.saved_run_events import (
    project_event_catalog,
    project_event_detail,
    read_event_frame,
)
from maple_vision.saved_run_evidence import SavedRunEvidenceConflict, capture_saved_run
from maple_vision.simulation import Simulator
from maple_vision.vision import PixelPerception

IDENTITY = "b" * 32


def _files(root: Path) -> dict[str, tuple[int, str]]:
    return {
        str(path.relative_to(root)): (
            path.stat().st_size,
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in root.rglob("*")
        if path.is_file()
    }


def _produce(root, *, steps=18, boundary=None, fault="none"):
    root.mkdir()
    controller = None
    if boundary is not None:
        controller = OfflineStopController(IDENTITY, root / "original-stop-request.json")
        if boundary == 0:
            assert controller.request()

    def after_row(row):
        if controller is not None and row["sequence"] + 1 == boundary:
            assert controller.request()

    run = root / "run"
    lab._execute_episode(
        run,
        lab.RunConfig(job="assassin", max_steps=steps, record_stride=8, fault=fault),
        runtime=RuntimeConfig(),
        stop_controller=controller,
        trace_consumer=after_row,
    )
    receipt = capture_saved_run(run, IDENTITY, None).receipt
    return run, receipt


def _forbid_production(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("saved event read attempted execution, inference or replay")

    for name in ["run_episode", "_execute_episode", "verify_run", "verify_perception"]:
        monkeypatch.setattr(lab, name, forbidden)
    monkeypatch.setattr(Simulator, "__init__", forbidden)
    monkeypatch.setattr(PixelPerception, "observe", forbidden)


def _detail(run, receipt, event_id):
    return project_event_detail(run, receipt, event_id, receipt["registration_sha256"])


def _authored_replace(run, name, raw):
    """Seal an authored negative; its subsequent receipt belongs only to that fixture."""
    (run / name).write_bytes(raw)
    manifest = json.loads((run / "manifest.json").read_bytes())
    manifest["files"][name] = hashlib.sha256(raw).hexdigest()
    (run / "manifest.json").write_bytes(lab.canonical(manifest) + b"\n")


def test_real_saved_actions_images_and_terminal_are_read_without_production(tmp_path, monkeypatch):
    run, receipt = _produce(tmp_path / "case")
    original = _files(run.parent)
    rows = [json.loads(line) for line in (run / "trace.jsonl").read_bytes().splitlines()]
    summary = json.loads((run / "summary.json").read_bytes())
    _forbid_production(monkeypatch)

    catalog = project_event_catalog(run, receipt, limit=32)
    assert catalog["attempt_id"] == IDENTITY
    assert catalog["producer"]["real_client_result"] is False
    assert catalog["trace_rows"] == len(rows) == 18
    assert catalog["event_count"] == 19
    assert all(value == 0 for value in catalog["operations_performed"].values())
    assert [item["sequence"] for item in catalog["events"]] == list(range(19))

    first = _detail(run, receipt, "action-000000")
    assert first["decision"] == rows[0]["decision"]
    assert first["execution"] == rows[0]["execution"]
    assert first["before"]["observation"] == rows[0]["observation"]
    assert first["after"]["observation"] == rows[1]["observation"]
    assert first["raw_trace_row"] == rows[0]
    assert first["before"]["frame"]["trace_pixels_matched"] is True
    assert first["after"]["frame"] == {"available": False, "reason": "not_saved"}
    assert (
        read_event_frame(run, receipt, "action-000000", "before", receipt["registration_sha256"])
        == (run / "frames/000000.png").read_bytes()
    )
    with pytest.raises(KeyError):
        read_event_frame(run, receipt, "action-000000", "after", receipt["registration_sha256"])

    seventh = _detail(run, receipt, "action-000007")
    assert seventh["before"]["frame"]["available"] is False
    assert seventh["after"]["frame"]["path"] == "frames/000008.png"
    assert (
        seventh["after"]["frame"]["sha256"]
        == hashlib.sha256((run / "frames/000008.png").read_bytes()).hexdigest()
    )

    last = _detail(run, receipt, "action-000017")
    assert last["after"]["observation"] == summary["perception_evidence"]["terminal"]["observation"]
    assert last["after"]["frame"]["path"] == "final.png"
    assert last["after"]["frame"]["trace_pixels_matched"] is None
    terminal = _detail(run, receipt, "terminal")
    assert terminal["event"]["sequence"] == 18
    assert terminal["execution"] is None and terminal["raw_trace_row"] is None
    assert terminal["stop_evidence"] is None
    assert terminal["previous_action_event_id"] == "action-000017"
    assert terminal["before"]["frame"] == {"available": False, "reason": "no_additional_action"}
    assert terminal["after"] == last["after"]
    assert _files(run.parent) == original


def test_filtered_pages_preserve_all_original_event_positions_and_denominators(tmp_path):
    run, receipt = _produce(tmp_path / "case")
    full = project_event_catalog(run, receipt, limit=32)
    for category in ["all", "attack", "navigation", "other", "terminal"]:
        expected = [x for x in full["events"] if category == "all" or x["category"] == category]
        actual = []
        for offset in range(0, len(expected) + 3, 3):
            page = project_event_catalog(run, receipt, offset=offset, limit=3, category=category)
            assert page["trace_rows"] == 18 and page["event_count"] == 19
            assert page["page"]["matching_events"] == len(expected)
            actual.extend(page["events"])
        assert actual == expected
    assert receipt["attempt_denominator_contribution"] == 1


def test_actual_jump_attack_is_an_attack_event_without_claiming_its_effect(tmp_path):
    run, receipt = _produce(tmp_path / "case")
    catalog = project_event_catalog(run, receipt, limit=32)
    jumping = [row for row in catalog["events"] if row["action_kind"] == "jump_attack"]
    assert jumping, "the actual fixture must exercise its jump-attack action"
    attacks = project_event_catalog(run, receipt, category="attack", limit=32)
    for event in jumping:
        assert event["category"] == "attack" and event in attacks["events"]
        original = _detail(run, receipt, event["event_id"])["raw_trace_row"]
        assert event["visual_effect"] == original["visual_effect"]
        assert event["execution_accepted"] == original["execution"]["accepted"]


@pytest.mark.parametrize("boundary", [0, 1, 5])
def test_original_stop_is_a_terminal_boundary_not_an_added_action(tmp_path, monkeypatch, boundary):
    run, receipt = _produce(tmp_path / "case", steps=8, boundary=boundary)
    original = _files(run.parent)
    _forbid_production(monkeypatch)
    catalog = project_event_catalog(run, receipt)
    assert catalog["trace_rows"] == boundary and catalog["event_count"] == boundary + 1
    detail = _detail(run, receipt, "terminal")
    assert detail["event"]["reason"] == "operator_stop"
    assert detail["event"]["sequence"] == boundary
    assert detail["execution"] is None
    assert detail["before"]["observation"] is None
    assert detail["before"]["frame"]["available"] is False
    stop = detail["stop_evidence"]
    assert stop["request"] == json.loads((run / "stop-request.json").read_bytes())
    assert stop["control"] == json.loads((run / "stop-control.json").read_bytes())
    assert stop["request"]["boundary_sequence"] == boundary
    assert stop["request"]["timestamp_ms"] == boundary * 50
    assert (
        stop["request_sha256"]
        == hashlib.sha256((run / "stop-request.json").read_bytes()).hexdigest()
    )
    assert (
        stop["control_sha256"]
        == hashlib.sha256((run / "stop-control.json").read_bytes()).hexdigest()
    )
    assert detail["previous_action_event_id"] == (
        f"action-{boundary - 1:06d}" if boundary else None
    )
    assert (
        read_event_frame(run, receipt, "terminal", "after", receipt["registration_sha256"])
        == (run / "final.png").read_bytes()
    )
    assert _files(run.parent) == original


def test_duplicate_observation_sequence_is_not_replaced_with_action_boundary(tmp_path):
    run, receipt = _produce(tmp_path / "case", steps=32, fault="duplicate_frames")
    rows = [json.loads(line) for line in (run / "trace.jsonl").read_bytes().splitlines()]
    repeated = next(
        index for index, row in enumerate(rows) if row["observation"]["sequence"] != index
    )
    detail = _detail(run, receipt, f"action-{repeated:06d}")
    assert detail["event"]["sequence"] == repeated
    assert detail["event"]["observation_sequence"] == rows[repeated]["observation"]["sequence"]
    assert detail["event"]["observation_sequence"] != repeated
    assert detail["before"]["boundary_sequence"] == repeated
    assert detail["before"]["observation"] == rows[repeated]["observation"]


def test_unknown_visual_effect_stays_separate_from_simulator_acceptance(tmp_path):
    run, receipt = _produce(tmp_path / "case")
    rows = [json.loads(line) for line in (run / "trace.jsonl").read_bytes().splitlines()]
    index = next(
        i
        for i, row in enumerate(rows)
        if row["visual_effect"] == "unknown" and row["execution"]["accepted"]
    )
    detail = _detail(run, receipt, f"action-{index:06d}")
    assert detail["event"]["visual_effect"] == "unknown"
    assert detail["event"]["execution_accepted"] is True
    assert detail["execution"] == rows[index]["execution"]


@pytest.mark.parametrize("name", ["trace.jsonl", "frames/000000.png", "summary.json"])
def test_changed_registered_original_is_refused_without_rebinding(tmp_path, name):
    run, receipt = _produce(tmp_path / "case")
    original_registration = json.dumps(receipt, sort_keys=True)
    path = run / name
    path.write_bytes(path.read_bytes() + b" ")
    changed = _files(run.parent)
    with pytest.raises(SavedRunEvidenceConflict):
        _detail(run, receipt, "action-000000")
    assert json.dumps(receipt, sort_keys=True) == original_registration
    assert _files(run.parent) == changed


@pytest.mark.parametrize("sequence", [False, 0.0, 1])
def test_authored_wrong_action_position_does_not_link_unrelated_frames(tmp_path, sequence):
    run, _ = _produce(tmp_path / "case")
    rows = [json.loads(line) for line in (run / "trace.jsonl").read_bytes().splitlines()]
    rows[0]["sequence"] = sequence
    _authored_replace(run, "trace.jsonl", b"".join(lab.canonical(row) + b"\n" for row in rows))
    receipt = capture_saved_run(run, IDENTITY, None).receipt
    with pytest.raises(ValueError, match="original row position"):
        project_event_catalog(run, receipt)


def test_authored_sealed_png_trace_pixel_mismatch_is_not_displayed(tmp_path):
    run, _ = _produce(tmp_path / "case")
    rows = [json.loads(line) for line in (run / "trace.jsonl").read_bytes().splitlines()]
    rows[0]["frame_sha256"] = "0" * 64
    _authored_replace(run, "trace.jsonl", b"".join(lab.canonical(row) + b"\n" for row in rows))
    receipt = capture_saved_run(run, IDENTITY, None).receipt
    with pytest.raises(SavedRunEvidenceConflict, match="PNG pixels"):
        _detail(run, receipt, "action-000000")


def test_frame_bytes_are_rechecked_after_detail_validation(tmp_path, monkeypatch):
    run, receipt = _produce(tmp_path / "case")
    original = _files(run.parent)
    reader = saved_run_events._run_file
    reads = 0

    def changed_second_read(root, name, *args):
        nonlocal reads
        data = reader(root, name, *args)
        if name == "frames/000000.png":
            reads += 1
            if reads == 2:
                return data[:-1] + bytes([data[-1] ^ 1])
        return data

    monkeypatch.setattr(saved_run_events, "_run_file", changed_second_read)
    with pytest.raises(SavedRunEvidenceConflict, match="changed after"):
        read_event_frame(run, receipt, "action-000000", "before", receipt["registration_sha256"])
    assert reads == 2 and _files(run.parent) == original


@pytest.mark.parametrize(
    "event_id", ["action-000018", "action-1", "../summary.json", "terminal/after"]
)
def test_unknown_or_path_like_event_id_cannot_select_evidence(tmp_path, event_id):
    run, receipt = _produce(tmp_path / "case")
    with pytest.raises(KeyError):
        _detail(run, receipt, event_id)


def test_wrong_registration_and_strict_query_types_are_refused(tmp_path):
    run, receipt = _produce(tmp_path / "case")
    with pytest.raises(SavedRunEvidenceConflict, match="registration differs"):
        project_event_detail(run, receipt, "terminal", "0" * 64)
    for kwargs in [{"offset": True}, {"limit": False}, {"limit": 33}, {"category": "live"}]:
        with pytest.raises(ValueError):
            project_event_catalog(run, receipt, **kwargs)
