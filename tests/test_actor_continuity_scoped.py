"""Authored differential cases for the separately registered motion scope.

These tests read no game recording, reference labels or experiment output. The
historical selector and its test matrices are retained unchanged.
"""

import hashlib
from dataclasses import replace

import pytest
from test_actor_continuity import BOX, OTHER, anchor, sample, tracker

from maple_vision.actor_continuity import (
    ACTOR_CONTINUITY_ALGORITHM_VERSION,
    ActorContinuityConfig,
    ActorContinuitySelector,
)
from maple_vision.actor_continuity_scoped import (
    ACTOR_CONTINUITY_SCOPED_ALGORITHM_VERSION,
    MotionScopedActorContinuitySelection,
    MotionScopedActorContinuitySelector,
    motion_scope_contract,
)
from maple_vision.catalog import canonical_json
from maple_vision.contracts import Detection
from maple_vision.state_estimation import StateConfig


def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def start(*, others=(), state_config=None, box=BOX, anchor_box=None):
    frame, observation = sample(0, box=box, others=others)
    state = tracker(state_config)
    selector = MotionScopedActorContinuitySelector(
        anchor(frame, box if anchor_box is None else anchor_box), state_config=state_config
    )
    belief = state.update(observation, frame.timestamp_ms)
    return state, selector, selector.update(belief, frame), belief, frame


def step(state, selector, sequence, **kwargs):
    frame, observation = sample(sequence, **kwargs)
    belief = state.update(observation, frame.timestamp_ms)
    return selector.update(belief, frame), belief


def test_remote_identical_actor_is_excluded_without_changing_the_global_selector():
    state, selector, selected, belief, frame = start(others=((OTHER, "a", 0.95),))
    old_before = ActorContinuitySelector(anchor(frame)).update(belief, frame).to_dict()
    assert selected.status == "selected"
    assert isinstance(selected, MotionScopedActorContinuitySelection)
    assert selected.to_dict()["algorithm_version"] == ACTOR_CONTINUITY_SCOPED_ALGORITHM_VERSION
    assert old_before["algorithm_version"] == ACTOR_CONTINUITY_ALGORITHM_VERSION
    assert old_before["reason"] == "appearance_competitor_margin"
    scope = selected.appearance["competitor_scope"]
    assert scope["included_candidates"] == []
    assert scope["predicted_bbox"] == list(BOX)
    excluded = scope["excluded_candidates"]
    assert len(excluded) == 1
    assert excluded[0] == {
        "raw_detection_index": 1,
        "original_other_index": 0,
        "bbox": list(OTHER),
        "confidence": 0.95,
        "predicted_bbox": list(BOX),
        "center_distance": 120.0,
        "max_match_distance": 48.0,
        "association_cost": None,
        "appearance_evaluated": False,
        "reason": "outside_original_association_gate",
    }
    assert selected.to_dict()["owner_identity_verified"] is False
    assert selected.to_dict()["action_execution"] == "none"
    assert selector.identity_metadata["appearance"]["competitor_scope"] == motion_scope_contract()
    assert selector.selection_id == digest(selector.identity_metadata)
    assert selected.belief_sha256 == digest(belief.to_dict())
    filtered = replace(
        belief,
        observation=replace(belief.observation, detections=(belief.observation.detections[0],)),
    )
    assert selected.belief_sha256 != digest(filtered.to_dict())
    original = canonical_json(belief.to_dict())
    prior = selected.to_dict()
    step(state, selector, 1, others=((OTHER, "a", 0.95),))
    assert canonical_json(belief.to_dict()) == original
    assert selected.to_dict() == prior
    old_after = ActorContinuitySelector(anchor(frame)).update(belief, frame).to_dict()
    assert old_after == old_before


@pytest.mark.parametrize("distance,eligible", [(47.0, True), (48.0, True), (48.000001, False)])
@pytest.mark.parametrize("confidence", [0.95, 0.1])
def test_inclusive_distance_boundary_keeps_low_confidence_raw_competitors(
    distance, eligible, confidence
):
    other = (BOX[0] + distance, BOX[1], BOX[2] + distance, BOX[3])
    _, _, result, _, _ = start(others=((other, "a", confidence),))
    scope = result.appearance["competitor_scope"]
    if eligible:
        assert result.reason == "appearance_competitor_margin"
        assert result.actor_track_id is None
        assert scope["excluded_candidates"] == []
        assert scope["included_candidates"][0]["appearance_evaluated"] is True
        if distance == 48:
            assert scope["included_candidates"][0]["association_cost"] == 1.25
    else:
        assert result.status == "selected"
        assert scope["included_candidates"] == []
        assert scope["excluded_candidates"][0]["confidence"] == confidence


def test_gate_uses_bound_state_configuration_without_a_second_distance_threshold():
    other = (88.0, 24.0, 120.0, 56.0)
    _, selector, result, _, _ = start(
        others=((other, "a", 0.1),), state_config=StateConfig(max_match_distance=47.0)
    )
    assert result.status == "selected"
    assert result.appearance["competitor_scope"]["max_match_distance"] == 47.0
    assert selector.identity_metadata["state_config"]["max_match_distance"] == 47.0


def test_anchor_prediction_uses_selected_detection_not_reviewed_anchor_box():
    body = (80.0, 24.0, 112.0, 56.0)
    reviewed = (88.0, 24.0, 120.0, 56.0)
    other = (132.0, 24.0, 164.0, 56.0)
    _, _, result, _, _ = start(box=body, anchor_box=reviewed, others=((other, "a", 0.1),))
    assert result.status == "selected"
    assert result.appearance["competitor_scope"]["predicted_bbox"] == list(body)
    assert result.appearance["competitor_scope"]["excluded_candidates"][0]["center_distance"] == 52


@pytest.mark.parametrize(
    "other,eligible,distance",
    [
        ((124.0, 24.0, 156.0, 56.0), True, 44.0),
        ((12.0, 24.0, 44.0, 56.0), False, 68.0),
    ],
)
def test_continuation_scope_uses_previous_velocity_prediction(other, eligible, distance):
    state, selector, initial, _, _ = start()
    assert initial.status == "selected"
    moved = (60.0, 24.0, 92.0, 56.0)
    result, _ = step(state, selector, 1, box=moved)
    assert result.status == "selected"
    result, _ = step(state, selector, 2, box=moved, others=((other, "a", 0.1),))
    scope = result.appearance["competitor_scope"]
    assert scope["predicted_bbox"] == [80.0, 24.0, 112.0, 56.0]
    assert scope["prediction_basis"] == "previous_track_velocity_prediction_at_current_timestamp"
    group = scope["included_candidates"] if eligible else scope["excluded_candidates"]
    assert group[0]["center_distance"] == distance
    assert result.status == ("invalidated" if eligible else "selected")


@pytest.mark.parametrize("at_anchor", [True, False])
def test_full_geometry_rejects_far_center_overlap_before_appearance_scope(at_anchor):
    wide = (65.0, 24.0, 201.0, 56.0)
    if at_anchor:
        _, _, result, _, _ = start(others=((wide, "a", 0.1),))
        assert result.reason == "anchor_competing_player"
    else:
        state, selector, _, _, _ = start()
        result, _ = step(state, selector, 1, confidence=0.6, others=((wide, "a", 0.1),))
        assert result.reason == "competing_player_overlap"
    assert result.status == "invalidated"
    assert result.actor_track_id is None
    assert result.appearance is None


def test_near_raw_competition_is_checked_before_low_confidence_suspension():
    state, selector, _, _, _ = start()
    near = (88.0, 24.0, 120.0, 56.0)
    result, _ = step(state, selector, 1, confidence=0.6, others=((near, "a", 0.1),))
    assert result.status == "invalidated"
    assert result.reason == "appearance_competitor_margin"
    assert result.appearance["competitors"][0]["confidence"] == 0.1
    assert result.actor_track_id is None


def test_scope_receipt_retains_raw_indices_duplicate_competitors_and_nonplayers():
    frame, observation = sample(
        0, others=((OTHER, "a", 0.1), (OTHER, "a", 0.1), ((88.0, 24.0, 120.0, 56.0), "b", 0.1))
    )
    observation = replace(
        observation,
        detections=(
            Detection("monster", (4.0, 4.0, 20.0, 20.0), 0.9),
            *observation.detections,
        ),
    )
    state = tracker()
    belief = state.update(observation, frame.timestamp_ms)
    result = MotionScopedActorContinuitySelector(anchor(frame)).update(belief, frame)
    assert result.status == "selected"
    scope = result.appearance["competitor_scope"]
    assert [item["raw_detection_index"] for item in scope["excluded_candidates"]] == [2, 3]
    assert [item["original_other_index"] for item in scope["excluded_candidates"]] == [0, 1]
    assert scope["included_candidates"][0]["raw_detection_index"] == 4
    comparison = result.appearance["competitors"][0]
    assert comparison["candidate_index"] == 0
    assert comparison["raw_detection_index"] == 4
    assert comparison["original_other_index"] == 2
    assert result.belief_sha256 == digest(belief.to_dict())
    scope["excluded_candidates"][0]["bbox"][0] = 0
    assert result.appearance["competitor_scope"]["excluded_candidates"][0]["bbox"] == list(OTHER)


def test_same_track_and_box_with_different_appearance_remain_terminal():
    state, selector, initial, _, _ = start()
    result, belief = step(state, selector, 1, kind="b", others=((OTHER, "a", 0.1),))
    assert belief.tracks[0].track_id == initial.actor_track_id
    assert belief.tracks[0].bbox == BOX
    assert result.reason == "appearance_mismatch"
    assert result.appearance["candidate_score"] == 0.0
    assert (
        result.appearance["competitor_scope"]["excluded_candidates"][0]["appearance_evaluated"]
        is False
    )
    later, _ = step(state, selector, 2)
    assert later.status == "invalidated"
    assert later.reason == result.reason


def test_unchanged_suspension_confirmation_and_frozen_template():
    state, selector, initial, _, _ = start()
    template = selector.template
    for sequence, confidence, reason, status, count in (
        (1, 0.6, "suspended_low_confidence", "suspended", 0),
        (2, 0.95, "confirming_selected_actor", "suspended", 1),
        (3, 0.95, "confidence_reconfirmed", "selected", 2),
    ):
        result, _ = step(
            state, selector, sequence, confidence=confidence, others=((OTHER, "a", 0.1),)
        )
        assert (result.reason, result.status, result.confirmation_count) == (reason, status, count)
        assert result.actor_track_id == (initial.actor_track_id if status == "selected" else None)
        assert result.to_dict()["algorithm_version"] == ACTOR_CONTINUITY_SCOPED_ALGORITHM_VERSION
        assert selector.template == template
    assert selector.config.to_dict() == ActorContinuityConfig().to_dict()


def test_lost_measurement_cannot_be_recovered_by_motion_scope():
    state, selector, _, _, _ = start()
    result, _ = step(state, selector, 1, present=False, others=((OTHER, "b", 0.95),))
    assert result.reason == "selected_actor_not_current"
    later, _ = step(state, selector, 2)
    assert later.reason == result.reason
    assert later.status == "invalidated"
    assert later.actor_track_id is None


def test_fresh_preparation_preserves_new_scope_and_does_not_rewrite_waiting_identity():
    at_anchor, anchor_observation = sample(2, others=((OTHER, "a", 0.1),))
    selector = MotionScopedActorContinuitySelector(anchor(at_anchor))
    state = tracker()
    frame, observation = sample(0)
    waiting = selector.update(state.update(observation, frame.timestamp_ms), frame)
    old_id, old_row = selector.selection_id, waiting.to_dict()
    frame, observation = sample(1)
    selector.update(state.update(observation, frame.timestamp_ms), frame)
    before = state.update(anchor_observation, at_anchor.timestamp_ms)
    assert selector.prepare_fresh_anchor(before, rgb_sha256=anchor(at_anchor).rgb_sha256) == ""
    metadata = selector.identity_metadata
    assert metadata["algorithm_version"] == ACTOR_CONTINUITY_SCOPED_ALGORITHM_VERSION
    assert metadata["appearance"]["competitor_scope"] == motion_scope_contract()
    assert selector.selection_id == digest(metadata) != old_id
    assert selector.preparation_receipt["previous_selection_id"] == old_id
    assert selector.preparation_receipt["new_selection_id"] == selector.selection_id
    assert selector.preparation_receipt["before_belief_sha256"] == digest(before.to_dict())
    fresh = tracker(epoch_base=before.epoch)
    belief = fresh.update(anchor_observation, at_anchor.timestamp_ms)
    selected = selector.update(belief, at_anchor)
    assert selected.status == "selected"
    assert selected.selection_id == selector.selection_id
    assert selected.preparation_receipt == selector.preparation_receipt
    assert waiting.to_dict() == old_row
    assert waiting.selection_id == old_id
    assert waiting.to_dict()["algorithm_version"] == ACTOR_CONTINUITY_SCOPED_ALGORITHM_VERSION
    metadata["appearance"]["competitor_scope"]["confidence_filter"] = True
    assert (
        selector.identity_metadata["appearance"]["competitor_scope"]["confidence_filter"] is False
    )
