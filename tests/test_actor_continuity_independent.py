"""Black-box counterexamples for the separately registered continuity mode.

These authored pixels and trajectories are independent of the implementation,
game recordings, and identity references. The tests use only public contracts.
An indistinguishable replacement is explicitly an observability limitation,
not a successful identity check or a hidden label supplied to the selector.
"""

import hashlib
from dataclasses import replace

import numpy as np
import pytest

from maple_vision.actor_continuity import ActorContinuityConfig, ActorContinuitySelector
from maple_vision.actor_selection import ActorAnchor, ActorSelectionConfig, ActorSelector
from maple_vision.contracts import Detection, Status
from maple_vision.scene import ImageFrame
from maple_vision.state_estimation import StateConfig, TemporalStateEstimator
from maple_vision.vision import VisualObservation

SOURCE = "independent-continuity-counterexample"
START_SEQUENCE = 100
BODY = (16, 16, 48, 48)
FAR_BODY = (104, 16, 136, 48)


def _sprite(kind="original"):
    """Authored spatial appearance; no production descriptor is consulted."""
    yy, xx = np.indices((32, 32))
    checker = ((xx + yy) % 2 * 16).astype(np.uint8)
    tile = np.empty((32, 32, 3), dtype=np.uint8)
    if kind == "flat":
        # Different RGB channels are not spatial texture.
        tile[:] = (20, 130, 220)
        return tile
    if kind == "different":
        tile[:] = (8, 8, 8)
        tile += checker[:, :, None]
        return tile
    colors = ((72, 104, 136), (104, 168, 200), (168, 200, 72), (200, 72, 104))
    for index, color in enumerate(colors):
        y, x = divmod(index, 2)
        tile[y * 16 : (y + 1) * 16, x * 16 : (x + 1) * 16] = color
    tile += checker[:, :, None]
    if kind == "spatial_swap":
        return np.roll(tile, 16, axis=0)
    if kind in {"small_drift", "large_drift"}:
        # Per spatial cell: 1/8 or 1/4 of pixels move to a disjoint bin.
        # Against the frozen original, BC is sqrt(7/8) or sqrt(3/4).
        columns = 2 if kind == "small_drift" else 4
        changed = xx % 16 < columns
        tile[changed] = _sprite("different")[changed]
    return tile


def _inputs(
    sequence,
    timestamp_ms,
    *,
    box=BODY,
    confidence=0.95,
    appearance="original",
    present=True,
    others=(),
    source=SOURCE,
):
    pixels = np.empty((80, 160, 3), dtype=np.uint8)
    pixels[:] = (244, 244, 244)
    detections = []
    actors = [(box, confidence, appearance)] if present else []
    actors.extend(others)
    for actor_box, actor_confidence, actor_appearance in actors:
        detections.append(Detection("player", actor_box, actor_confidence))
        left, top, right, bottom = (int(value) for value in actor_box)
        assert right - left == bottom - top == 32
        visible_left, visible_top = max(left, 0), max(top, 0)
        visible_right, visible_bottom = min(right, 160), min(bottom, 80)
        if visible_left < visible_right and visible_top < visible_bottom:
            pixels[visible_top:visible_bottom, visible_left:visible_right] = _sprite(
                actor_appearance
            )[
                visible_top - top : visible_bottom - top,
                visible_left - left : visible_right - left,
            ]
    frame = ImageFrame(sequence, timestamp_ms, 160, 80, pixels.tobytes())
    observation = VisualObservation(
        sequence=sequence,
        timestamp_ms=timestamp_ms,
        status=Status.UNKNOWN,
        confidence=max((item.confidence for item in detections), default=0),
        detections=tuple(detections),
        hp_ratio=None,
        mp_ratio=None,
        map_id=None,
        source_id=source,
    )
    return observation, frame


def _tracker():
    return TemporalStateEstimator(
        StateConfig(),
        retain_detection_hypotheses=True,
        retain_multiple_player_hypotheses=True,
    )


def _anchor(frame, box=BODY):
    return ActorAnchor(
        source_sequence=frame.sequence,
        timestamp_ms=frame.timestamp_ms,
        rgb_sha256=hashlib.sha256(frame.pixels).hexdigest(),
        bbox=box,
        reviewer="independent authored-pixel test",
        subject="fixture actor A; ownership remains unverified",
    )


def _payload(selector, belief, frame):
    before = belief.to_dict()
    pixels = frame.pixels
    result = selector.update(belief, frame).to_dict()
    assert belief.to_dict() == before
    assert frame.pixels == pixels
    assert result["read_only"] is True
    assert result["actionable"] is False
    assert result["owner_identity_verified"] is False
    assert result["action_execution"] == "none"
    if result["status"] != "selected":
        assert result["actor_track_id"] is None
    return result


class _Run:
    def __init__(self):
        self.estimator = _tracker()
        self.sequence = START_SEQUENCE
        self.timestamp_ms = 0
        observation, frame = _inputs(self.sequence, self.timestamp_ms)
        self.belief = self.estimator.update(observation, self.timestamp_ms)
        self.frame = frame
        self.anchor = _anchor(frame)
        self.selector = ActorContinuitySelector(
            self.anchor,
            ActorContinuityConfig(),
            selection_config=ActorSelectionConfig(),
            state_config=StateConfig(),
        )
        self.initial = _payload(self.selector, self.belief, frame)
        assert self.initial["status"] == "selected"
        self.actor_id = self.initial["actor_track_id"]

    def prepare(self, *, timestamp_ms=None, sequence=None, now_ms=None, **changes):
        self.sequence = self.sequence + 1 if sequence is None else sequence
        self.timestamp_ms = self.timestamp_ms + 33 if timestamp_ms is None else timestamp_ms
        observation, self.frame = _inputs(self.sequence, self.timestamp_ms, **changes)
        self.belief = self.estimator.update(
            observation, self.timestamp_ms if now_ms is None else now_ms
        )
        return self.belief, self.frame

    def step(self, **changes):
        belief, frame = self.prepare(**changes)
        return _payload(self.selector, belief, frame)


def _terminal(run, result):
    assert result["status"] == "invalidated"
    assert result["actor_track_id"] is None
    # Restoring high confidence and original pixels cannot revive a hard failure.
    assert run.step()["status"] == "invalidated"


def _phase(result):
    # The public enum keeps confirming observations suspended; the episode
    # counter distinguishes confirmation without granting a selected identity.
    if result["status"] == "suspended" and result["confirmation_count"]:
        assert result["confirmation_count"] == 1
        assert result["reason"] == "confirming_selected_actor"
        assert result["actor_track_id"] is None
        return "confirming"
    return result["status"]


def test_low_confidence_abstains_and_two_consecutive_original_gate_observations_resume():
    run = _Run()
    assert run.step(confidence=0.699999)["status"] == "suspended"
    assert _phase(run.step(confidence=0.7)) == "confirming"
    resumed = run.step(confidence=0.7)
    assert resumed["status"] == "selected"
    assert resumed["actor_track_id"] == run.actor_id
    assert resumed["confirmation_count"] == 2


def test_a_new_low_observation_breaks_confirmation_without_retroactive_success():
    run = _Run()
    outputs = [run.step(confidence=confidence) for confidence in (0.6, 0.95, 0.6, 0.95, 0.95)]
    assert [_phase(item) for item in outputs] == [
        "suspended",
        "confirming",
        "suspended",
        "confirming",
        "selected",
    ]
    assert all(item["actor_track_id"] is None for item in outputs[:-1])
    assert [item["confirmation_count"] for item in outputs] == [0, 1, 0, 1, 2]


@pytest.mark.parametrize("intermittent_confirmation", [False, True])
def test_six_frame_budget_is_not_reset_by_one_intermediate_good_observation(
    intermittent_confirmation,
):
    run = _Run()
    for index in range(1, 7):
        confidence = 0.95 if intermittent_confirmation and index % 2 == 0 else 0.6
        assert _phase(run.step(confidence=confidence)) in {"suspended", "confirming"}
    _terminal(run, run.step(confidence=0.6))


def test_elapsed_budget_is_measured_from_first_suspension_not_previous_frame():
    run = _Run()
    assert run.step(timestamp_ms=100, confidence=0.6)["status"] == "suspended"
    assert run.step(timestamp_ms=350, confidence=0.6)["status"] == "suspended"
    _terminal(run, run.step(timestamp_ms=351, confidence=0.95))


def test_intermediate_confirmation_does_not_restart_the_elapsed_budget():
    run = _Run()
    assert run.step(timestamp_ms=100, confidence=0.6)["status"] == "suspended"
    assert _phase(run.step(timestamp_ms=200, confidence=0.95)) == "confirming"
    assert run.step(timestamp_ms=300, confidence=0.6)["status"] == "suspended"
    _terminal(run, run.step(timestamp_ms=400, confidence=0.95))


@pytest.mark.parametrize("confidence", [0.6, 0.95])
@pytest.mark.parametrize("replacement", ["different", "spatial_swap"])
def test_different_appearance_at_same_position_and_same_track_id_is_terminal(
    confidence, replacement
):
    run = _Run()
    belief, frame = run.prepare(confidence=confidence, appearance=replacement)
    target = next(item for item in belief.tracks if item.track_id == run.actor_id)
    assert target.association == "matched"
    assert target.bbox == BODY
    assert target.observed_this_frame and not target.identity_uncertain
    _terminal(run, _payload(run.selector, belief, frame))


def test_frozen_appearance_does_not_drift_towards_a_replacement():
    run = _Run()
    assert run.step(appearance="small_drift")["status"] == "selected"
    # A moving template would find this close to the previous frame, but its
    # similarity to the frozen anchor is sqrt(3/4), below the fixed 0.90 gate.
    _terminal(run, run.step(appearance="large_drift"))


def test_low_confidence_never_masks_a_raw_low_confidence_overlapping_competitor():
    run = _Run()
    # Only one column overlaps. The target remains visually close to the anchor;
    # the different competitor is below the state track gate, but still raw evidence.
    belief, frame = run.prepare(confidence=0.6, others=(((47, 16, 79, 48), 0.26, "different"),))
    target = next(item for item in belief.tracks if item.track_id == run.actor_id)
    assert target.association == "matched" and not target.identity_uncertain
    assert len([item for item in belief.tracks if item.observed_this_frame]) == 1
    assert len(belief.observation.detections) == 2
    _terminal(run, _payload(run.selector, belief, frame))


def test_low_confidence_never_masks_equal_predicted_association_without_box_overlap():
    run = _Run()
    assert run.step(box=(32, 16, 64, 48))["status"] == "selected"
    # Previous velocity predicts x=48. Both candidates are 17 pixels from that
    # prediction; their boxes do not overlap. The competitor is excluded from
    # state tracking by 0.26 confidence, not from selector competition checks.
    belief, frame = run.prepare(
        box=(65, 16, 97, 48),
        confidence=0.6,
        others=(((31, 16, 63, 48), 0.26, "different"),),
    )
    target = next(item for item in belief.tracks if item.track_id == run.actor_id)
    assert target.association == "matched" and not target.identity_uncertain
    _terminal(run, _payload(run.selector, belief, frame))


@pytest.mark.parametrize("confidence", [0.6, 0.95])
def test_equal_appearance_elsewhere_vetoes_identity_even_below_state_gate(confidence):
    run = _Run()
    _terminal(
        run,
        run.step(confidence=confidence, others=((FAR_BODY, 0.26, "original"),)),
    )


def test_a_different_far_person_does_not_block_stable_selected_actor():
    run = _Run()
    for _ in range(3):
        result = run.step(others=((FAR_BODY, 0.99, "different"),))
        assert result["status"] == "selected"
        assert result["actor_track_id"] == run.actor_id


@pytest.mark.parametrize("missing_confidence", [None, 0.499999])
def test_missing_current_measurement_cannot_resume_when_same_track_number_reappears(
    missing_confidence,
):
    run = _Run()
    assert run.step(confidence=0.6)["status"] == "suspended"
    changes = (
        {"present": False} if missing_confidence is None else {"confidence": missing_confidence}
    )
    result = run.step(**changes)
    assert result["status"] == "invalidated"
    belief, frame = run.prepare()
    track = next(item for item in belief.tracks if item.track_id == run.actor_id)
    assert track.association == "reacquired"
    assert _payload(run.selector, belief, frame)["status"] == "invalidated"


@pytest.mark.parametrize("issue", ["reacquired", "identity_uncertain", "unbound_measurement"])
def test_current_measurement_must_be_bound_and_unambiguous_even_during_low_confidence(issue):
    run = _Run()
    belief, frame = run.prepare(confidence=0.6)
    original = next(item for item in belief.tracks if item.track_id == run.actor_id)
    if issue == "reacquired":
        changed = replace(original, association="reacquired")
    elif issue == "identity_uncertain":
        changed = replace(original, identity_uncertain=True, candidate_ids=("track-1-999",))
    else:
        changed = replace(original, confidence=0.61)
    belief = replace(
        belief,
        tracks=tuple(changed if item.track_id == run.actor_id else item for item in belief.tracks),
    )
    _terminal(run, _payload(run.selector, belief, frame))


@pytest.mark.parametrize(
    "fault", ["source", "epoch", "gap", "duplicate", "frame_time_backwards", "stale", "future"]
)
def test_temporal_and_source_failures_are_terminal_while_suspended(fault):
    run = _Run()
    assert run.step(confidence=0.6)["status"] == "suspended"
    if fault == "source":
        belief, frame = run.prepare(source="independent-foreign-source")
    elif fault == "gap":
        belief, frame = run.prepare(sequence=run.sequence + 2)
    elif fault == "duplicate":
        belief, frame = run.belief, run.frame
    elif fault == "frame_time_backwards":
        belief, frame = run.prepare(timestamp_ms=run.timestamp_ms - 1)
    elif fault == "stale":
        belief, frame = run.prepare(now_ms=run.timestamp_ms + 33 + 251)
    elif fault == "future":
        belief, frame = run.prepare(now_ms=run.timestamp_ms + 33 - 1)
    else:
        belief, frame = run.prepare()
        belief = replace(belief, epoch=belief.epoch + 1)
    _terminal(run, _payload(run.selector, belief, frame))


def test_processing_clock_rollback_is_rejected_even_with_fresh_increasing_source_time():
    run = _Run()
    assert run.step(timestamp_ms=33, now_ms=100, confidence=0.6)["status"] == "suspended"
    # Neither observation is future/stale; only the processing clock regresses.
    _terminal(run, run.step(timestamp_ms=66, now_ms=90))


@pytest.mark.parametrize("fault", ["frame_sequence", "frame_time", "anchor_pixels"])
def test_frame_identity_mismatch_cannot_create_a_selection(fault):
    observation, frame = _inputs(START_SEQUENCE, 0)
    anchor = _anchor(frame)
    belief = _tracker().update(observation, 0)
    selector = ActorContinuitySelector(anchor)
    if fault == "frame_sequence":
        frame = replace(frame, sequence=START_SEQUENCE + 1)
    elif fault == "frame_time":
        frame = replace(frame, timestamp_ms=1)
    else:
        _, frame = _inputs(START_SEQUENCE, 0, appearance="different")
    try:
        result = _payload(selector, belief, frame)
    except ValueError:
        return  # A malformed image/belief binding may be rejected at the API boundary.
    assert result["status"] == "invalidated"


@pytest.mark.parametrize("problem", ["untextured", "out_of_bounds"])
def test_an_unusable_anchor_crop_is_rejected(problem):
    box = (144, 16, 176, 48) if problem == "out_of_bounds" else BODY
    appearance = "flat" if problem == "untextured" else "original"
    observation, frame = _inputs(START_SEQUENCE, 0, box=box, appearance=appearance)
    belief = _tracker().update(observation, 0)
    selector = ActorContinuitySelector(_anchor(frame, box))
    try:
        result = _payload(selector, belief, frame)
    except ValueError:
        return
    assert result["status"] == "invalidated"


def test_historical_selector_keeps_its_original_permanent_low_confidence_failure():
    run = _Run()
    historical = ActorSelector(run.anchor)
    assert (
        historical.update(
            run.belief, rgb_sha256=hashlib.sha256(run.frame.pixels).hexdigest()
        ).status
        == "selected"
    )
    new_statuses = []
    for confidence in (0.6, 0.95, 0.95):
        belief, frame = run.prepare(confidence=confidence)
        old = historical.update(belief, rgb_sha256=hashlib.sha256(frame.pixels).hexdigest())
        assert old.status == "invalidated"
        assert old.reason == "selected_actor_low_confidence"
        new_statuses.append(_phase(_payload(run.selector, belief, frame)))
    assert new_statuses == ["suspended", "confirming", "selected"]


def test_pixel_identical_replacement_is_unobservable_not_a_verified_identity_success():
    uninterrupted, indistinguishable_replacement = _Run(), _Run()
    # The second imagined world changes who is present, but supplies exactly
    # the same permitted pixels and observations. No hidden reference identity
    # enters either selector; a deterministic vision system cannot distinguish it.
    for confidence in (0.6, 0.95, 0.95):
        left = uninterrupted.step(confidence=confidence)
        right = indistinguishable_replacement.step(confidence=confidence)
        assert uninterrupted.frame.pixels == indistinguishable_replacement.frame.pixels
        assert uninterrupted.belief.to_dict() == indistinguishable_replacement.belief.to_dict()
        assert left == right
        assert right["owner_identity_verified"] is False
        assert right["action_execution"] == "none"
    assert right["status"] == "selected"
    # This last selection remains an appearance-constrained hypothesis. This
    # assertion documents the counterexample; it does not claim actor identity.
