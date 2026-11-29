"""Cross-frame adversarial cases independent of the fresh-anchor fixture suite.

These observations are authored engineering inputs, not saved real-video outputs.
They test that a later apparently suitable anchor cannot erase an earlier failure.
"""

import pytest

from maple_vision.actor_selection import ActorAnchor, ActorSelector
from maple_vision.contracts import Detection, Status
from maple_vision.state_estimation import TemporalStateEstimator
from maple_vision.vision import VisualObservation

INITIALIZATION = {
    "mode": "fresh_current_observation",
    "algorithm_version": "manual-anchor-fresh-state-v1",
}
RGB = "ac" * 32
BODY = (41, 77, 55, 98)
VISIBLE = (
    Detection("player", BODY, 0.91),
    Detection("player", (181, 49, 196, 70), 0.89),
    Detection("rope", (46, 25, 50, 151), 0.88),
)


def observation(sequence, timestamp, *, source="authored-source-a", detections=VISIBLE):
    return VisualObservation(
        sequence=sequence,
        timestamp_ms=timestamp,
        status=Status.UNKNOWN,
        confidence=0.91,
        detections=detections,
        hp_ratio=None,
        mp_ratio=None,
        map_id=None,
        source_id=source,
    )


def estimator(*, epoch_base=0):
    return TemporalStateEstimator(
        retain_detection_hypotheses=True,
        retain_multiple_player_hypotheses=True,
        epoch_base=epoch_base,
    )


def selector(sequence, timestamp):
    return ActorSelector(
        ActorAnchor(
            sequence,
            timestamp,
            RGB,
            BODY,
            "independent authored-observation reviewer",
            "reviewed rectangle; ownership unverified",
        ),
        initialization=INITIALIZATION,
    )


@pytest.mark.parametrize(
    "foreign_detections",
    [(), (Detection("player", BODY, 0.08),)],
    ids=["empty-foreign-frame", "only-low-confidence-foreign-frame"],
)
def test_pending_foreign_source_without_usable_tracks_cannot_be_forgotten(foreign_detections):
    tracking = estimator()
    selected = selector(104, 5120)
    first = tracking.update(observation(101, 5000), now_ms=5000)
    assert selected.update(first, rgb_sha256=RGB).status == "waiting"

    foreign = tracking.update(
        observation(102, 5040, source="authored-source-b", detections=foreign_detections),
        now_ms=5040,
    )
    # No usable measurement means the estimator does not advance its context epoch.
    # Source failure must still be latched by the pending selector itself.
    assert foreign.epoch == first.epoch
    assert not any(track.observed_this_frame for track in foreign.tracks)
    invalidated = selected.update(foreign, rgb_sha256=RGB)
    assert (invalidated.status, invalidated.reason) == ("invalidated", "source_changed")

    returned = tracking.update(observation(103, 5080), now_ms=5080)
    assert selected.update(returned, rgb_sha256=RGB).reason == "source_changed"
    anchor = tracking.update(observation(104, 5120), now_ms=5120)
    assert anchor.reason == "fresh_detection_hypotheses"
    anchor_snapshot = anchor.to_dict()
    assert selected.prepare_fresh_anchor(anchor, rgb_sha256=RGB) == "source_changed"
    assert anchor.to_dict() == anchor_snapshot

    # Even a caller that wrongly ignores the rejected guard cannot revive this selector.
    replacement = estimator(epoch_base=anchor.epoch).update(anchor.observation, now_ms=5120)
    later = selected.update(replacement, rgb_sha256=RGB)
    assert (later.status, later.reason, later.actor_track_id) == (
        "invalidated",
        "source_changed",
        None,
    )
    with pytest.raises(ValueError, match="unique exact anchor"):
        selected.prepare_fresh_anchor(anchor, rgb_sha256=RGB)


def test_pending_clock_rollback_remains_latched_after_time_recovers_before_anchor():
    tracking = estimator()
    selected = selector(204, 8080)
    first = tracking.update(observation(201, 8000), now_ms=8010)
    assert selected.update(first, rgb_sha256=RGB).status == "waiting"

    rolled_back = tracking.update(observation(202, 8005), now_ms=8005)
    assert rolled_back.reason == "clock_rollback"
    assert selected.update(rolled_back, rgb_sha256=RGB).status == "waiting"
    recovered_clock = tracking.update(observation(203, 8040), now_ms=8050)
    assert recovered_clock.reason == "clock_rollback"
    assert selected.update(recovered_clock, rgb_sha256=RGB).status == "waiting"

    anchor = tracking.update(observation(204, 8080), now_ms=8100)
    assert anchor.reason == "clock_rollback"
    assert anchor.observation.timestamp_ms <= anchor.now_ms
    assert anchor.now_ms - anchor.observation.timestamp_ms < 250
    snapshot = anchor.to_dict()
    assert selected.prepare_fresh_anchor(anchor, rgb_sha256=RGB) == "unusable_current_belief"
    assert anchor.to_dict() == snapshot
    invalidated = selected.update(anchor, rgb_sha256=RGB)
    assert (invalidated.status, invalidated.reason) == (
        "invalidated",
        "unusable_current_belief",
    )

    next_frame = tracking.update(observation(205, 8120), now_ms=8140)
    assert next_frame.reason == "clock_rollback"
    assert selected.update(next_frame, rgb_sha256=RGB).reason == "unusable_current_belief"
