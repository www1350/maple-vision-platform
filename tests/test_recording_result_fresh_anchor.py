"""Read and challenge an independently authored fresh-segment result archive.

The saved states and event below are written directly. No tracking, detector or
state-estimator helper generates this fixture, including its new epoch boundary.
"""

from collections import Counter
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from test_recording_result_viewer import (
    ACTOR_VERSION,
    ORIGIN,
    _archive,
    _digest,
    _ready,
    _sha,
    _snapshot,
    _write,
)

from maple_vision.catalog import canonical_json
from maple_vision.recording_result_viewer import RecordingResults
from maple_vision.workbench_api import create_app

INITIALIZATION = {
    "mode": "fresh_current_observation",
    "algorithm_version": "manual-anchor-fresh-state-v1",
}


def _save(archive):
    """Refresh ordinary hashes so a challenged semantic binding must be checked."""
    root, rows, report = archive["root"], archive["rows"], archive["report"]
    raw = b"".join((canonical_json(row) + "\n").encode() for row in rows)
    (root / "replay" / "tracks.jsonl").write_bytes(raw)
    report["tracks_sha256"] = _sha(raw)
    report["files"]["tracks.jsonl"] = _sha(raw)
    analysis = report["actor_selection_analysis"]
    events = [row["actor_initialization"] for row in rows if "actor_initialization" in row]
    analysis["initialization_events"] = deepcopy(events)
    analysis["initialization_events_sha256"] = _digest(events)
    report["association_counts"] = dict(
        Counter(t["association"] for row in rows for t in row["belief"]["tracks"])
    )
    _write(root / "replay" / "report.json", report)


def _fresh_archive(tmp_path):
    archive = _archive(tmp_path)
    manifest, report, rows = archive["manifest"], archive["report"], archive["rows"]
    analysis = report["actor_selection_analysis"]
    specification = analysis["specification"]
    specification["schema_version"] = 2
    specification["initialization"] = deepcopy(INITIALIZATION)
    window_id = _digest(
        {
            "recording_manifest": manifest,
            "state_config": report["state_config"],
            "detector_metadata": report["detector_metadata"],
            "retain_detection_hypotheses": True,
            "actor_selection": {
                "algorithm_version": ACTOR_VERSION,
                "specification": specification,
                "retain_multiple_player_hypotheses": True,
            },
        }
    )
    selection_id = _digest(
        {
            "algorithm_version": ACTOR_VERSION,
            "anchor": specification["anchor"],
            "config": specification["config"],
            "state_config": report["state_config"],
            "initialization": INITIALIZATION,
        }
    )
    report["tracking_window_id"] = window_id
    analysis["schema_version"] = 2
    analysis["identity_scope"] = "explicit_anchor_fresh_epoch_then_uninterrupted_geometric_track"
    before = None
    for index, row in enumerate(rows):
        row["tracking_window_id"] = window_id
        source_id = f"recording-window:{window_id}"
        belief = row["belief"]
        belief["observation"]["source_id"] = source_id
        for track in belief["tracks"]:
            track["source_id"] = source_id
        if index == 0:
            before = deepcopy(belief)
        belief["epoch"] = 2
        for track in belief["tracks"]:
            track["track_id"] = track["track_id"].replace("track-1-", "track-2-")
        selection = row["actor_selection"]
        selection["source_id"] = source_id
        selection["selection_id"] = selection_id
        selection["epoch"] = 2
        selection["belief_sha256"] = _digest(belief)
        if selection["actor_track_id"] is not None:
            selection["actor_track_id"] = "track-2-1"
    assert before is not None
    anchor_row = rows[0]
    anchor_row["actor_initialization"] = {
        "schema_version": 1,
        "kind": "recording_actor_anchor_initialization",
        "initialization": deepcopy(INITIALIZATION),
        "selection_specification_sha256": _digest(specification),
        "selection_id": selection_id,
        "source_id": f"recording-window:{window_id}",
        "source_sequence": 5,
        "timestamp_ms": 0,
        "rgb_sha256": manifest["frames"][0]["rgb_sha256"],
        "status": "rebuilt",
        "reason": "fresh_state_initialized",
        "before_belief": before,
        "before_belief_sha256": _digest(before),
        "after_belief_sha256": _digest(anchor_row["belief"]),
        "observation_sha256": _digest(anchor_row["belief"]["observation"]),
        "before_epoch": 1,
        "after_epoch": 2,
        "discarded_history": ["tracks", "velocities", "fields", "accepted_watermarks", "movement"],
        "movement_restarted": False,
        "perception_calls_for_frame": 1,
        "new_perception_calls_for_initialization": 0,
        "selection_status": "selected",
        "selection_reason": "anchor_selected",
        "read_only": True,
        "actionable": False,
        "owner_identity_verified": False,
    }
    _save(archive)
    return archive


@pytest.fixture
def fresh_archive(tmp_path):
    return _fresh_archive(tmp_path)


def test_fresh_saved_result_keeps_event_and_all_players_without_running_state(
    fresh_archive, monkeypatch
):
    def forbidden(*args, **kwargs):
        raise AssertionError("Viewing a fresh segment must not regenerate tracking or inference")

    monkeypatch.setattr("maple_vision.onnx_detector.OnnxDetector.__init__", forbidden)
    monkeypatch.setattr("maple_vision.state_estimation.TemporalStateEstimator.update", forbidden)
    monkeypatch.setattr("maple_vision.recording_tracking.track_recording", forbidden)
    monkeypatch.setattr("maple_vision.recording_tracking.verify_recording_tracking", forbidden)
    root = fresh_archive["root"]
    before = _snapshot(root)
    service = RecordingResults(root)
    identity = _ready(service)
    detail = service.detail(identity)
    assert detail["tracking_report"] == fresh_archive["report"]
    assert detail["checks"]["inference_performed"] is False
    assert detail["checks"]["metrics_recomputed"] is False
    first = service.frame(identity, 0)["tracking"]
    assert first["actor_initialization"]["before_epoch"] == 1
    assert first["belief"]["epoch"] == 2
    assert {t["track_id"] for t in first["belief"]["tracks"]} == {"track-2-1", "track-2-2"}
    assert service.frame(identity, 1)["tracking"]["actor_selection"]["status"] == "invalidated"
    assert service.frame(identity, 2)["tracking"]["actor_selection"]["status"] == "invalidated"
    with TestClient(create_app(fresh_archive["workspace"]), base_url=ORIGIN) as client:
        http_detail = client.get(f"/api/recording-results/{identity}")
        assert http_detail.status_code == 200
        assert http_detail.json()["tracking_report"] == detail["tracking_report"]
        reloaded = client.post("/api/recording-results/reload", json={}, headers={"Origin": ORIGIN})
        assert reloaded.status_code == 200
        assert reloaded.json()["ready"]
    assert _snapshot(root) == before


@pytest.mark.parametrize(
    "variant",
    [
        "missing_event",
        "repeated_event",
        "before_epoch",
        "after_epoch",
        "before_observation",
        "old_track_id",
        "old_velocity",
        "reacquired_track",
        "observation_digest",
        "extra_perception",
        "wrong_selection_id",
        "movement_claim",
        "unknown_mode",
        "schema_downgrade",
    ],
)
def test_rehashing_does_not_hide_invalid_fresh_initialization(fresh_archive, variant):
    rows, report = fresh_archive["rows"], fresh_archive["report"]
    row = rows[0]
    event = row["actor_initialization"]
    if variant == "missing_event":
        del row["actor_initialization"]
    elif variant == "repeated_event":
        rows[1]["actor_initialization"] = deepcopy(event)
    elif variant in {"before_epoch", "after_epoch"}:
        event[variant] = 1 if variant == "after_epoch" else 9
    elif variant == "before_observation":
        event["before_belief"]["observation"]["detections"].pop()
        event["before_belief_sha256"] = _digest(event["before_belief"])
    elif variant == "old_track_id":
        row["belief"]["tracks"][0]["track_id"] = "track-1-1"
        row["actor_selection"]["actor_track_id"] = "track-1-1"
    elif variant == "old_velocity":
        row["belief"]["tracks"][0]["velocity_px_per_second"] = [6.0, 0.0]
    elif variant == "reacquired_track":
        row["belief"]["tracks"][0]["association"] = "reacquired"
    elif variant == "observation_digest":
        event["observation_sha256"] = "0" * 64
    elif variant == "extra_perception":
        event["new_perception_calls_for_initialization"] = 1
    elif variant == "wrong_selection_id":
        for item in rows:
            item["actor_selection"]["selection_id"] = "0" * 64
        event["selection_id"] = "0" * 64
    elif variant == "movement_claim":
        event["movement_restarted"] = True
    elif variant == "unknown_mode":
        report["actor_selection_analysis"]["specification"]["initialization"]["mode"] = "auto"
    elif variant == "schema_downgrade":
        report["actor_selection_analysis"]["specification"]["schema_version"] = 1
    else:
        raise AssertionError(variant)
    # The attacker can update unkeyed outer and after-state hashes. The event
    # still has to agree with its registered mode and actual current state.
    row["actor_selection"]["belief_sha256"] = _digest(row["belief"])
    if "actor_initialization" in row:
        event["after_belief_sha256"] = _digest(row["belief"])
    _save(fresh_archive)
    catalog = RecordingResults(fresh_archive["root"]).catalog()
    assert catalog["ready"] is False, variant
    assert catalog["results"] == []
    assert catalog["error"]
