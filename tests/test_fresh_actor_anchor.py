"""Explicit fresh anchors reset a segment; they never recover an old identity.

All observations and pixels here are independently authored engineering fixtures.
No real recording, learned detector, saved candidate result or model score is used.
"""

import hashlib
import json
import shutil
from copy import deepcopy
from dataclasses import replace

import numpy as np
import pytest
from PIL import Image, ImageDraw

from maple_vision.actor_selection import (
    ActorAnchor,
    ActorSelector,
    actor_initialization_spec,
    validate_actor_selection,
    validate_fresh_actor_belief,
)
from maple_vision.catalog import canonical_json
from maple_vision.contracts import Detection, Status
from maple_vision.movement_hypotheses import MovementConfig
from maple_vision.recording_tracking import (
    build_recording_actor_selection,
    track_recording,
    validate_actor_initialization_rows,
    verify_recording_tracking,
)
from maple_vision.recordings import import_recording
from maple_vision.state_estimation import StateConfig, TemporalStateEstimator
from maple_vision.vision import VisualObservation

FRESH = {
    "mode": "fresh_current_observation",
    "algorithm_version": "manual-anchor-fresh-state-v1",
}
ACTOR = (40, 70, 52, 90)
OTHER = (130, 70, 142, 90)


def _sha(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _rgb(sequence):
    return f"{sequence + 1:064x}"


def _observation(sequence, *, present=True, extra=(), source="authored-anchor", **changes):
    detections = [Detection("player", OTHER, 0.94)]
    if present:
        detections.append(Detection("player", ACTOR, 0.96))
    return VisualObservation(
        sequence=sequence,
        timestamp_ms=sequence * 50,
        status=Status.UNKNOWN,
        confidence=0.96,
        detections=tuple(detections) + tuple(extra),
        hp_ratio=None,
        mp_ratio=None,
        map_id=None,
        source_id=source,
        **changes,
    )


def _anchor(sequence=3):
    return ActorAnchor(sequence, sequence * 50, _rgb(sequence), ACTOR, "fixture review", "A")


def _tracker(*, epoch_base=0):
    return TemporalStateEstimator(
        retain_detection_hypotheses=True,
        retain_multiple_player_hypotheses=True,
        epoch_base=epoch_base,
    )


def _warmup(selector, tracker):
    for sequence in range(3):
        frame = _observation(sequence, present=sequence != 2)
        belief = tracker.update(frame, frame.timestamp_ms)
        assert selector.update(belief, rgb_sha256=_rgb(sequence)).status == "waiting"


def _initialize(selector, before):
    assert selector.prepare_fresh_anchor(before, rgb_sha256=_rgb(3)) == ""
    tracker = _tracker(epoch_base=before.epoch)
    after = tracker.update(before.observation, before.now_ms)
    selected = selector.update(after, rgb_sha256=_rgb(3))
    return tracker, after, selected


def test_fresh_anchor_starts_new_epoch_while_legacy_reacquired_anchor_stays_rejected():
    original = _tracker()
    legacy, fresh = ActorSelector(_anchor()), ActorSelector(_anchor(), initialization=FRESH)
    for sequence in range(3):
        belief = original.update(_observation(sequence, present=sequence != 2), sequence * 50)
        assert legacy.update(belief, rgb_sha256=_rgb(sequence)).status == "waiting"
        assert fresh.update(belief, rgb_sha256=_rgb(sequence)).status == "waiting"
    before = original.update(_observation(3), 150)
    old_actor = next(track for track in before.tracks if track.bbox == ACTOR)
    assert old_actor.association == "reacquired"
    assert legacy.update(before, rgb_sha256=_rgb(3)).status == "invalidated"
    _, after, selected = _initialize(fresh, before)
    assert selected.status == "selected"
    assert selected.selection_id != legacy.selection_id
    assert after.epoch == before.epoch + 1
    assert after.observation == before.observation
    assert after.now_ms == before.now_ms
    assert {track.track_id for track in before.tracks}.isdisjoint(
        track.track_id for track in after.tracks
    )
    assert {track.bbox for track in after.tracks} == {ACTOR, OTHER}
    assert all(track.velocity_px_per_second is None for track in after.tracks)
    assert all(track.association == "new" for track in after.tracks)
    assert validate_actor_selection(selected, after).bbox == ACTOR
    # A renamed reason or refreshed digest cannot exempt an old reacquired track.
    forged = replace(
        selected,
        actor_track_id=old_actor.track_id,
        epoch=before.epoch,
        belief_sha256=_sha(before.to_dict()),
    )
    with pytest.raises(ValueError, match="unambiguous current"):
        validate_actor_selection(forged, before)


def test_mode_alone_or_epoch_change_without_clearing_history_cannot_select():
    for fake_reset in (False, True):
        tracker, selector = _tracker(), ActorSelector(_anchor(), initialization=FRESH)
        _warmup(selector, tracker)
        before = tracker.update(_observation(3), 150)
        if fake_reset:
            assert selector.prepare_fresh_anchor(before, rgb_sha256=_rgb(3)) == ""
            belief = replace(before, epoch=before.epoch + 1)
        else:
            belief = before
        result = selector.update(belief, rgb_sha256=_rgb(3))
        assert result.status == "invalidated"
        assert result.reason == (
            "anchor_initialization_mismatch" if fake_reset else "anchor_initialization_required"
        )


@pytest.mark.parametrize(
    "extra,confidence",
    [
        ((Detection("player", ACTOR, 0.96),), 0.96),
        ((Detection("player", (42, 70, 54, 90), 0.95),), 0.96),
        ((Detection("player", (50, 70, 62, 90), 0.30),), 0.96),
        ((), 0.69),
    ],
)
def test_current_duplicates_overlap_low_confidence_and_raw_competitors_still_fail(
    extra, confidence
):
    tracker, selector = _tracker(), ActorSelector(_anchor(), initialization=FRESH)
    _warmup(selector, tracker)
    frame = _observation(3, present=False, extra=(Detection("player", ACTOR, confidence),) + extra)
    before = tracker.update(frame, 150)
    _, after, selected = _initialize(selector, before)
    assert selected.status == "invalidated"
    assert after.observation.detections == frame.detections
    assert validate_actor_selection(selected, after) is None
    assert any(track.bbox == OTHER and track.observed_this_frame for track in after.tracks)


@pytest.mark.parametrize("failure", ["rgb", "time", "future", "stale", "clock", "source"])
def test_original_source_and_time_failure_is_checked_before_reset_and_latched(failure):
    tracker, selector = _tracker(), ActorSelector(_anchor(), initialization=FRESH)
    _warmup(selector, tracker)
    frame, now, rgb = _observation(3), 150, _rgb(3)
    if failure == "rgb":
        rgb = "f" * 64
    elif failure == "time":
        frame = replace(frame, timestamp_ms=151)
        now = 151
    elif failure == "future":
        now = 149
    elif failure == "stale":
        now = 401
    elif failure == "clock":
        now = 99
    elif failure == "source":
        frame = replace(frame, source_id="other-source")
    before = tracker.update(frame, now)
    document = before.to_dict()
    reason = selector.prepare_fresh_anchor(before, rgb_sha256=rgb)
    assert reason
    result = selector.update(before, rgb_sha256=rgb)
    assert result.status == "invalidated" and result.reason == reason
    assert before.to_dict() == document
    later = tracker.update(_observation(4), 200 if now < 200 else 450)
    assert selector.update(later, rgb_sha256=_rgb(4)).status == "invalidated"
    with pytest.raises(ValueError, match="unique exact anchor"):
        selector.prepare_fresh_anchor(before, rgb_sha256=_rgb(3))


def test_pending_source_change_before_anchor_cannot_be_cured_by_returning_to_original_source():
    tracker, selector = _tracker(), ActorSelector(_anchor(), initialization=FRESH)
    for sequence, source in enumerate(("authored-anchor", "other", "authored-anchor")):
        belief = tracker.update(_observation(sequence, source=source), sequence * 50)
        result = selector.update(belief, rgb_sha256=_rgb(sequence))
    assert result.status == "invalidated" and result.reason == "source_changed"
    before = tracker.update(_observation(3), 150)
    assert before.reason == "fresh_detection_hypotheses"
    assert selector.prepare_fresh_anchor(before, rgb_sha256=_rgb(3)) == "source_changed"
    assert selector.update(before, rgb_sha256=_rgb(3)).status == "invalidated"


def test_anchor_rebuild_clears_invisible_terrain_velocities_and_all_cached_fields():
    tracker, selector = _tracker(), ActorSelector(_anchor(), initialization=FRESH)
    old_terrain = Detection("platform", (10, 120, 90, 126), 0.95)
    for sequence in range(3):
        frame = _observation(sequence, extra=(old_terrain,))
        belief = tracker.update(frame, frame.timestamp_ms)
        selector.update(belief, rgb_sha256=_rgb(sequence))
    before = tracker.update(_observation(3), 150)
    assert any(
        track.class_id == "platform" and not track.observed_this_frame for track in before.tracks
    )
    _, after, selected = _initialize(selector, before)
    assert selected.status == "selected"
    assert all(track.class_id == "player" for track in after.tracks)
    assert all(field.value is None for field in after.fields)
    assert after.last_accepted_sequence is after.last_accepted_timestamp_ms is None
    validate_fresh_actor_belief(before.to_dict(), after.to_dict(), StateConfig())


def test_one_post_anchor_dropout_ends_chain_even_when_current_body_returns():
    tracker, selector = _tracker(), ActorSelector(_anchor(), initialization=FRESH)
    _warmup(selector, tracker)
    before = tracker.update(_observation(3), 150)
    tracker, _, selected = _initialize(selector, before)
    assert selected.status == "selected"
    belief = tracker.update(_observation(4, present=False), 200)
    assert selector.update(belief, rgb_sha256=_rgb(4)).status == "invalidated"
    returned = tracker.update(_observation(5), 250)
    assert any(
        track.bbox == ACTOR and track.association == "reacquired" for track in returned.tracks
    )
    assert selector.update(returned, rgb_sha256=_rgb(5)).status == "invalidated"
    with pytest.raises(ValueError):
        selector.prepare_fresh_anchor(returned, rgb_sha256=_rgb(5))


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"mode": "fresh_current_observation"},
        FRESH | {"extra": 1},
        FRESH | {"algorithm_version": "unknown"},
        FRESH | {"mode": "reacquire"},
    ],
)
def test_unknown_or_partial_initialization_is_rejected(value):
    with pytest.raises(ValueError, match="unsupported actor initialization"):
        actor_initialization_spec(value)
    with pytest.raises(ValueError):
        ActorSelector(_anchor(), initialization=value)


@pytest.mark.parametrize("epoch", [-1, True, 1.0, None, 2**53])
def test_epoch_base_requires_an_explicit_bounded_integer(epoch):
    with pytest.raises(ValueError, match="state epoch base"):
        _tracker(epoch_base=epoch)


COLORS = {"actor": (240, 30, 200), "other": (60, 230, 70), "rope": (230, 190, 20)}


class CountingPixelDetector:
    """Only color pixels determine detections; the counter is external evidence."""

    def __init__(self):
        self.calls = []

    def detect(self, frame):
        self.calls.append(frame.sequence)
        rgb = np.frombuffer(frame.pixels, dtype=np.uint8).reshape(frame.height, frame.width, 3)
        result = []
        for name, color in COLORS.items():
            ys, xs = np.nonzero(np.all(rgb == color, axis=2))
            if len(xs):
                result.append(
                    Detection(
                        "rope" if name == "rope" else "player",
                        (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1),
                        0.95,
                    )
                )
        return tuple(result)


@pytest.fixture(scope="module")
def pixel_segment(tmp_path_factory):
    root = tmp_path_factory.mktemp("fresh-pixel-segment")
    source = root / "source"
    source.mkdir()
    start, count = 5, 12
    for sequence in range(start + count):
        local = max(0, sequence - start)
        image = Image.new("RGB", (200, 160), (12, 15, 22))
        draw = ImageDraw.Draw(image)
        draw.rectangle((45, 20, 47, 130), fill=COLORS["rope"])
        if local not in {2, 9}:
            draw.rectangle((40, 70 - 2 * local, 51, 89 - 2 * local), fill=COLORS["actor"])
        draw.rectangle((130, 70, 141, 89), fill=COLORS["other"])
        image.save(source / f"{sequence:04d}.png")
        image.close()
    recording = root / "recording"
    import_recording(
        source,
        recording,
        source_uri="urn:self:fresh-anchor-fixture",
        permission="self_authored",
        license="CC0",
        fps=20,
        start_frame=start,
        max_frames=count,
    )
    manifest = json.loads((recording / "manifest.json").read_text())
    common = {
        "source_sequence": start + 3,
        "bbox": (40, 64, 52, 84),
        "reviewer": "authored pixel review",
        "subject": "magenta visible figure",
    }
    specification = build_recording_actor_selection(recording, **common, initialization=FRESH)
    detector = CountingPixelDetector()
    replay = root / "replay"
    state_inputs = []
    original_update = TemporalStateEstimator.update

    def measured_update(estimator, observation, now_ms):
        state_inputs.append((observation, now_ms))
        return original_update(estimator, observation, now_ms)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(TemporalStateEstimator, "update", measured_update)
        report = track_recording(
            recording,
            replay,
            detector,
            actor_selection=specification,
            movement_config=MovementConfig(),
            preview_max_frames=2,
        )
    rows = [json.loads(line) for line in (replay / "tracks.jsonl").read_text().splitlines()]
    calls = {"detector": detector.calls, "state_inputs": state_inputs}
    return recording, replay, manifest, common, specification, report, rows, calls


def test_recording_fresh_segment_replays_once_per_frame_and_never_automatically_recovers(
    pixel_segment, tmp_path
):
    recording, replay, manifest, common, spec, report, rows, calls = pixel_segment
    assert calls["detector"] == list(range(12))
    assert len(calls["state_inputs"]) == 13
    anchor_inputs = [item for item in calls["state_inputs"] if item[0].sequence == 8]
    assert len(anchor_inputs) == 2
    assert anchor_inputs[0][0] is anchor_inputs[1][0]
    assert anchor_inputs[0][1] == anchor_inputs[1][1]
    assert spec["schema_version"] == 2 and spec["initialization"] == FRESH
    assert [row["actor_selection"]["status"] for row in rows] == ["waiting"] * 3 + [
        "selected"
    ] * 6 + ["invalidated"] * 3
    event = rows[3]["actor_initialization"]
    before, after = event["before_belief"], rows[3]["belief"]
    assert event["before_epoch"] + 1 == event["after_epoch"] == after["epoch"]
    assert before["observation"] == after["observation"]
    assert any(track["association"] == "reacquired" for track in before["tracks"])
    assert all(track["association"] == "new" for track in after["tracks"])
    assert all(track["velocity_px_per_second"] is None for track in after["tracks"])
    assert rows[3]["movement"]["state"] == "unknown"
    assert all(
        frame["source_sequence"] >= 8
        for row in rows[3:]
        for frame in row["movement"]["evidence_frames"]
    )
    assert sum("actor_initialization" in row for row in rows) == 1
    assert report["actor_selection_analysis"]["initialization_events"] == [event]
    validate_actor_initialization_rows(manifest, report, rows)
    fresh_detector = CountingPixelDetector()
    assert verify_recording_tracking(recording, replay, fresh_detector)["verified"]
    assert fresh_detector.calls == list(range(12))
    legacy = build_recording_actor_selection(recording, **common)
    assert legacy["schema_version"] == 1 and "initialization" not in legacy
    legacy_report = track_recording(
        recording,
        tmp_path / "legacy",
        CountingPixelDetector(),
        actor_selection=legacy,
        movement_config=MovementConfig(),
        preview_max_frames=2,
    )
    assert legacy_report["actor_selection_analysis"]["status_counts"] == {
        "waiting": 3,
        "invalidated": 9,
    }
    assert "initialization_events" not in legacy_report["actor_selection_analysis"]
    assert legacy_report["tracking_window_id"] != report["tracking_window_id"]


@pytest.mark.parametrize(
    "forgery",
    ["event_reason", "old_epoch", "filtered_observation", "selection_id", "movement_reset"],
)
def test_semantic_verification_rejects_rehashed_fresh_event_forgery(
    pixel_segment, tmp_path, forgery
):
    recording, original, _, _, _, original_report, original_rows, _ = pixel_segment
    replay = tmp_path / "forged"
    shutil.copytree(original, replay)
    report, rows = deepcopy(original_report), deepcopy(original_rows)
    event = rows[3]["actor_initialization"]
    if forgery == "event_reason":
        event["reason"] = "claimed_same_old_identity"
    elif forgery == "old_epoch":
        event["before_epoch"] = event["after_epoch"]
        event["before_belief"]["epoch"] = event["after_epoch"]
    elif forgery == "filtered_observation":
        event["before_belief"]["observation"]["detections"].pop()
    elif forgery == "selection_id":
        event["selection_id"] = rows[3]["actor_selection"]["selection_id"] = "f" * 64
    else:
        event["movement_restarted"] = False
    event["before_belief_sha256"] = _sha(event["before_belief"])
    analysis = report["actor_selection_analysis"]
    analysis["initialization_events"] = [event]
    analysis["initialization_events_sha256"] = _sha([event])
    encoded = "".join(canonical_json(row) + "\n" for row in rows).encode()
    (replay / "tracks.jsonl").write_bytes(encoded)
    report["tracks_sha256"] = report["files"]["tracks.jsonl"] = hashlib.sha256(encoded).hexdigest()
    (replay / "report.json").write_text(canonical_json(report) + "\n")
    with pytest.raises(ValueError, match="trajectory mismatch"):
        verify_recording_tracking(recording, replay, CountingPixelDetector())


def test_movement_disabled_still_discards_segment_history_without_claiming_restart(
    pixel_segment, tmp_path
):
    recording, _, manifest, _, spec, _, _, _ = pixel_segment
    replay = tmp_path / "without-movement"
    report = track_recording(
        recording, replay, CountingPixelDetector(), actor_selection=spec, preview_max_frames=2
    )
    rows = [json.loads(line) for line in (replay / "tracks.jsonl").read_text().splitlines()]
    event = rows[3]["actor_initialization"]
    assert event["discarded_history"] == [
        "tracks",
        "velocities",
        "fields",
        "accepted_watermarks",
        "movement",
    ]
    assert event["movement_restarted"] is False
    assert "movement_analysis" not in report and all("movement" not in row for row in rows)
    validate_actor_initialization_rows(manifest, report, rows)
