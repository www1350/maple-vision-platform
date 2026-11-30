"""Authored pixels exercise an appearance veto and bounded confidence holds.

No game frames, reference labels, trained models or saved experiment outputs are
read. Geometry-only continuity cannot distinguish a replacement with identical
appearance; the explicit counterexample below preserves that limitation.
"""

import hashlib
import json
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from maple_vision.actor_continuity import (
    ActorContinuityConfig,
    ActorContinuitySelector,
    appearance_contract,
    appearance_similarity,
    body_appearance,
)
from maple_vision.actor_selection import ActorAnchor, ActorSelectionConfig, ActorSelector
from maple_vision.contracts import Detection, Status
from maple_vision.scene import ImageFrame
from maple_vision.state_estimation import StateConfig, TemporalStateEstimator
from maple_vision.vision import VisualObservation

BOX = (40.0, 24.0, 72.0, 56.0)
OTHER = (160.0, 24.0, 192.0, 56.0)
SOURCE = "authored-coloured-actor-continuity"


def pattern(kind):
    yy, xx = np.indices((32, 32))
    if kind == "flat":
        return np.full((32, 32, 3), 100, dtype=np.uint8)
    palettes = {
        "a": ((32, 64, 96), (96, 128, 160)),
        "a_permuted": ((96, 128, 160), (32, 64, 96)),
        "b": ((160, 192, 224), (224, 32, 64)),
    }
    colors = np.asarray(palettes[kind], dtype=np.uint8)
    return colors[(xx + yy) % 2]


def sample(
    sequence,
    *,
    box=BOX,
    confidence=0.95,
    kind="a",
    present=True,
    others=(),
    timestamp_ms=None,
    source=SOURCE,
):
    pixels = np.full((112, 256, 3), 4, dtype=np.uint8)
    detections = []
    if present:
        detections.append(Detection("player", box, confidence))
    for bbox, texture, _ in ((box, kind, confidence), *others):
        x1, y1, x2, y2 = (int(v) for v in bbox)
        if 0 <= x1 < x2 <= 256 and 0 <= y1 < y2 <= 112:
            patch = Image.fromarray(pattern(texture)).resize(
                (x2 - x1, y2 - y1), Image.Resampling.NEAREST
            )
            pixels[y1:y2, x1:x2] = np.asarray(patch)
    detections.extend(Detection("player", bbox, conf) for bbox, _, conf in others)
    timestamp = sequence * 40 if timestamp_ms is None else timestamp_ms
    frame = ImageFrame(sequence, timestamp, 256, 112, pixels.tobytes())
    observation = VisualObservation(
        sequence=sequence,
        timestamp_ms=timestamp,
        status=Status.UNKNOWN,
        confidence=0.95,
        detections=tuple(detections),
        hp_ratio=None,
        mp_ratio=None,
        map_id=None,
        source_id=source,
    )
    return frame, observation


def anchor(frame, box=BOX):
    return ActorAnchor(
        frame.sequence,
        frame.timestamp_ms,
        hashlib.sha256(frame.pixels).hexdigest(),
        box,
        "authored test reviewer",
        "actor A; no ownership claim",
    )


def tracker(config=None, **kwargs):
    return TemporalStateEstimator(
        config,
        retain_detection_hypotheses=True,
        retain_multiple_player_hypotheses=True,
        **kwargs,
    )


def begin(*, config=None, selection_config=None, frame=None, observation=None):
    if frame is None:
        frame, observation = sample(0)
    state = tracker()
    selector = ActorContinuitySelector(anchor(frame), config, selection_config=selection_config)
    belief = state.update(observation, observation.timestamp_ms)
    selected = selector.update(belief, frame)
    assert selected.status == "selected"
    return state, selector, selected


def advance(state, selector, sequence, *, now_ms=None, **kwargs):
    frame, observation = sample(sequence, **kwargs)
    belief = state.update(observation, observation.timestamp_ms if now_ms is None else now_ms)
    return selector.update(belief, frame), belief, frame


def test_defaults_match_the_frozen_protocol_and_are_detached():
    root = Path(__file__).parents[1]
    fixed = json.loads((root / "engineering/actor-continuity-v1.json").read_text())[
        "fixed_configuration"
    ]
    config = ActorContinuityConfig()
    data = config.to_dict()
    for key in ("max_suspended_frames", "max_suspended_ms", "confirmation_frames"):
        assert data[key] == fixed[key]
    for key in ("min_score", "min_competitor_margin", "min_texture_std"):
        assert data[key] == fixed["appearance"][key]
    assert ActorSelectionConfig().min_confidence == fixed["selection_min_confidence"] == 0.7
    assert StateConfig().min_confidence == fixed["state_min_confidence"] == 0.5
    assert ActorContinuityConfig.from_dict(data) == config
    data["min_score"] = 0.1
    assert config.min_score == 0.9
    with pytest.raises(FrozenInstanceError):
        config.min_score = 0.1
    contract = appearance_contract()
    assert contract["sample_width"] == contract["sample_height"] == 32
    assert contract["grid_rows"] == contract["grid_columns"] == 2
    assert contract["bins_per_channel"] == 8
    assert contract["template_updates"] is False


@pytest.mark.parametrize(
    "change",
    [
        {"max_suspended_frames": True},
        {"max_suspended_ms": 0},
        {"confirmation_frames": 1},
        {"confirmation_frames": 6},
        {"min_score": float("nan")},
        {"min_competitor_margin": 0},
        {"min_texture_std": float("inf")},
    ],
)
def test_invalid_continuity_configuration_is_rejected(change):
    with pytest.raises(ValueError):
        ActorContinuityConfig(**change)


def test_descriptor_counts_and_similarity_have_a_hand_calculated_oracle():
    frame, _ = sample(0)
    first = body_appearance(frame, BOX)
    expected = (
        (0, 128, 0, 128, 0, 0, 0, 0),
        (0, 0, 128, 0, 128, 0, 0, 0),
        (0, 0, 0, 128, 0, 128, 0, 0),
    )
    assert first.histogram_counts == expected * 4
    assert first.texture_std == 32.0
    second_frame, _ = sample(1, kind="b")
    second = body_appearance(second_frame, BOX)
    assert appearance_similarity(first, first) == 1.0
    assert appearance_similarity(first, second) == 0.0
    pixels = np.frombuffer(frame.pixels, dtype=np.uint8).reshape(112, 256, 3).copy()
    pixels[40:56, 40:72] = pattern("b")[16:32]
    mixed = body_appearance(replace(frame, pixels=pixels.tobytes()), BOX)
    assert appearance_similarity(first, mixed) == 0.5
    assert first.descriptor_sha256 != second.descriptor_sha256


def test_crop_rounding_is_explicit_and_out_of_bounds_is_never_clipped():
    frame, _ = sample(0)
    descriptor = body_appearance(frame, (40.1, 24.1, 71.9, 55.9))
    assert descriptor.crop_bbox == (40, 24, 72, 56)
    for box in ((-0.1, 24, 72, 56), (40, 24, 256.1, 56), (40, 24, float("nan"), 56)):
        with pytest.raises(ValueError):
            body_appearance(frame, box)
    flat_frame, _ = sample(0, kind="flat")
    with pytest.raises(ValueError, match="texture"):
        body_appearance(flat_frame, BOX)


def test_suspension_preserves_threshold_and_requires_two_consecutive_confirmations():
    state, selector, first = begin()
    outputs = []
    for sequence, confidence in enumerate((0.69, 0.7, 0.69, 0.7, 0.7), 1):
        output, _, _ = advance(state, selector, sequence, confidence=confidence)
        outputs.append(output)
    assert [value.status for value in outputs] == ["suspended"] * 4 + ["selected"]
    assert [value.confirmation_count for value in outputs] == [0, 1, 0, 1, 2]
    assert [value.suspended_frames for value in outputs] == [1, 2, 3, 4, 5]
    assert [value.suspended_ms for value in outputs] == [0, 40, 80, 120, 160]
    assert all(value.actor_track_id is None for value in outputs[:-1])
    assert outputs[-1].actor_track_id == first.actor_track_id
    assert outputs[-1].reason == "confidence_reconfirmed"
    resumed, _, _ = advance(state, selector, 6, confidence=0.7)
    assert resumed.status == "selected"
    assert resumed.suspended_frames == resumed.confirmation_count == resumed.suspended_ms == 0
    for output in (first, *outputs, resumed):
        data = output.to_dict()
        assert data["actionable"] is data["owner_identity_verified"] is False
        assert data["read_only"] is True and data["action_execution"] == "none"


def test_exact_confidence_boundary_is_selected_without_a_hold():
    state, selector, _ = begin()
    selected, _, _ = advance(state, selector, 1, confidence=0.7)
    assert selected.status == "selected"
    assert selected.reason == "continued_selected_actor"
    held, _, _ = advance(state, selector, 2, confidence=np.nextafter(0.7, 0).item())
    assert held.status == "suspended" and held.actor_track_id is None


def test_suspension_frame_budget_does_not_restart_on_intermittent_confirmation():
    state, selector, _ = begin()
    for sequence, confidence in enumerate((0.6, 0.9, 0.6, 0.9, 0.6, 0.9), 1):
        output, _, _ = advance(
            state, selector, sequence, confidence=confidence, timestamp_ms=sequence * 10
        )
        assert output.status == "suspended"
    ended, _, _ = advance(state, selector, 7, confidence=0.9, timestamp_ms=70)
    assert ended.reason == "suspension_frame_budget_exceeded"
    assert ended.status == "invalidated" and ended.actor_track_id is None
    assert ended.suspended_frames == 7
    repeated, _, _ = advance(state, selector, 8, confidence=0.99, timestamp_ms=80)
    assert repeated.reason == ended.reason and repeated.status == "invalidated"


@pytest.mark.parametrize("last_time, expected", [(251, "selected"), (252, "invalidated")])
def test_elapsed_suspension_budget_boundary_includes_confirmation(last_time, expected):
    state, selector, _ = begin()
    advance(state, selector, 1, confidence=0.6, timestamp_ms=1)
    advance(state, selector, 2, confidence=0.9, timestamp_ms=126)
    output, _, _ = advance(state, selector, 3, confidence=0.9, timestamp_ms=last_time)
    assert output.status == expected
    assert output.suspended_ms == last_time - 1
    if expected == "invalidated":
        assert output.reason == "suspension_time_budget_exceeded"


def test_same_track_same_box_with_a_visually_different_person_is_terminal():
    state, selector, first = begin()
    original_template = selector.template
    output, belief, _ = advance(state, selector, 1, kind="b")
    same_track = next(track for track in belief.tracks if track.track_id == first.actor_track_id)
    assert same_track.observed_this_frame and same_track.association == "matched"
    assert same_track.bbox == BOX and not same_track.identity_uncertain
    assert output.status == "invalidated" and output.reason == "appearance_mismatch"
    assert output.appearance["candidate_score"] == 0.0
    assert selector.template == original_template
    returned, _, _ = advance(state, selector, 2, kind="a")
    assert returned.status == "invalidated" and returned.reason == output.reason
    assert selector.template == original_template


def test_an_indistinguishable_replacement_is_an_explicit_unresolved_limit():
    state, selector, first = begin()
    original = selector.template
    output, _, _ = advance(state, selector, 1, kind="a_permuted")
    # All pixels within each cell are permuted. This descriptor intentionally
    # cannot infer that a different person owns the same colour distribution.
    assert output.status == "selected" and output.actor_track_id == first.actor_track_id
    assert output.appearance["candidate_score"] == 1.0
    assert output.appearance["candidate"]["sampled_rgb_sha256"] != original["sampled_rgb_sha256"]
    assert output.to_dict()["owner_identity_verified"] is False
    assert selector.template == original


@pytest.mark.parametrize("confidence", [0.95, 0.49])
def test_an_appearance_tie_with_a_distant_raw_player_is_rejected(confidence):
    state, selector, _ = begin()
    output, _, _ = advance(state, selector, 1, others=((OTHER, "a", confidence),))
    assert output.status == "invalidated" and output.reason == "appearance_competitor_margin"
    assert output.appearance["best_competitor_score"] == 1.0
    assert output.appearance["competitor_margin"] == 0.0


def test_distinct_other_player_passes_but_unusable_competitor_cannot_be_ignored():
    state, selector, _ = begin()
    output, _, _ = advance(state, selector, 1, others=((OTHER, "b", 0.49),))
    assert output.status == "selected"
    assert output.appearance["competitor_margin"] == 1.0
    output, _, _ = advance(state, selector, 2, others=((OTHER, "flat", 0.49),))
    assert output.status == "invalidated" and output.reason == "competitor_appearance_unusable"


def test_low_confidence_never_bypasses_overlap_or_better_raw_association():
    cases = (
        (BOX, (65.0, 24.0, 97.0, 56.0), "competing_player_overlap"),
        ((70.0, 24.0, 102.0, 56.0), (40.0, 24.0, 64.0, 56.0), "competing_player_association"),
    )
    for actor_box, competitor_box, expected in cases:
        state, selector, _ = begin()
        output, _, _ = advance(
            state,
            selector,
            1,
            box=actor_box,
            confidence=0.6,
            others=((competitor_box, "b", 0.49),),
        )
        assert output.status == "invalidated" and output.reason == expected
        assert output.suspended_frames == 0


def test_a_missing_measurement_is_terminal_even_when_the_same_track_returns():
    state, selector, first = begin()
    output, _, _ = advance(state, selector, 1, confidence=0.49, others=((OTHER, "b", 0.95),))
    assert output.status == "invalidated" and output.reason == "selected_actor_not_current"
    returned, belief, _ = advance(state, selector, 2)
    track = next(track for track in belief.tracks if track.track_id == first.actor_track_id)
    assert track.association == "reacquired" and track.observed_this_frame
    assert returned.status == "invalidated" and returned.actor_track_id is None


def test_explicit_ambiguous_and_reacquired_flags_cannot_resume_a_hold():
    for association, uncertain, reason in (
        ("reacquired", False, "selected_actor_reacquired"),
        ("ambiguous", True, "selected_actor_ambiguous"),
    ):
        state, selector, _ = begin()
        advance(state, selector, 1, confidence=0.6)
        frame, observation = sample(2)
        belief = state.update(observation, observation.timestamp_ms)
        changed = replace(
            belief,
            tracks=tuple(
                replace(track, association=association, identity_uncertain=uncertain)
                for track in belief.tracks
            ),
        )
        output = selector.update(changed, frame)
        assert output.status == "invalidated" and output.reason == reason


@pytest.mark.parametrize(
    "case, reason",
    [
        ("source", "source_changed"),
        ("epoch", "belief_epoch_changed"),
        ("sequence", "sequence_discontinuity"),
        ("stale", "stale_frame"),
        ("future", "future_frame"),
        ("gap", "frame_time_gap"),
        ("frame_sequence", "frame_identity_mismatch"),
        ("frame_timestamp", "frame_identity_mismatch"),
    ],
)
def test_source_time_and_pixel_identity_boundaries_fail_closed(case, reason):
    state, selector, _ = begin()
    sequence = 2 if case == "sequence" else 1
    timestamp = 251 if case == "gap" else 40
    frame, observation = sample(sequence, timestamp_ms=timestamp)
    belief = state.update(observation, timestamp)
    if case == "source":
        belief = replace(belief, observation=replace(observation, source_id="another-source"))
    elif case == "epoch":
        belief = replace(belief, epoch=belief.epoch + 1)
    elif case == "stale":
        belief = replace(belief, now_ms=timestamp + 251)
    elif case == "future":
        belief = replace(belief, now_ms=timestamp - 1)
    elif case == "frame_sequence":
        frame = replace(frame, sequence=99)
    elif case == "frame_timestamp":
        frame = replace(frame, timestamp_ms=999)
    output = selector.update(belief, frame)
    assert output.status == "invalidated" and output.reason == reason


def test_anchor_rgb_mismatch_and_anchor_out_of_bounds_never_make_a_template():
    frame, observation = sample(0)
    state = tracker()
    belief = state.update(observation, 0)
    wrong = replace(anchor(frame), rgb_sha256="f" * 64)
    selector = ActorContinuitySelector(wrong)
    output = selector.update(belief, frame)
    assert output.reason == "anchor_rgb_mismatch" and selector.template is None
    outside = (240.0, 24.0, 272.0, 56.0)
    malformed = replace(observation, detections=(Detection("player", outside, 0.95),))
    state = tracker()
    selector = ActorContinuitySelector(anchor(frame, outside))
    output = selector.update(state.update(malformed, 0), frame)
    assert output.status == "invalidated" and output.reason == "actor_appearance_unusable"
    assert selector.template is None


def test_optional_fresh_preparation_requires_the_full_rebuilt_boundary():
    frame, observation = sample(0)
    before = tracker().update(observation, 0)
    selector = ActorContinuitySelector(anchor(frame))
    assert selector.prepare_fresh_anchor(before, rgb_sha256=anchor(frame).rgb_sha256) == ""
    rejected = selector.update(before, frame)
    assert rejected.reason == "anchor_initialization_mismatch"
    selector = ActorContinuitySelector(anchor(frame))
    assert selector.prepare_fresh_anchor(before, rgb_sha256=anchor(frame).rgb_sha256) == ""
    after = tracker(epoch_base=before.epoch).update(observation, 0)
    accepted = selector.update(after, frame)
    assert accepted.status == "selected"
    with pytest.raises(ValueError, match="once"):
        selector.prepare_fresh_anchor(before, rgb_sha256=anchor(frame).rgb_sha256)


def test_fresh_preparation_binds_its_mode_without_rewriting_waiting_evidence():
    current_frame, current_observation = sample(1)
    selected_anchor = anchor(current_frame)
    direct = ActorContinuitySelector(selected_anchor)
    selector = ActorContinuitySelector(selected_anchor)
    state = tracker()
    first_frame, first_observation = sample(0)
    waiting = selector.update(state.update(first_observation, 0), first_frame)
    old_document = waiting.to_dict()
    assert waiting.status == "waiting" and waiting.preparation_receipt is None
    assert waiting.selection_id == direct.selection_id
    before = state.update(current_observation, current_observation.timestamp_ms)
    assert selector.prepare_fresh_anchor(before, rgb_sha256=selected_anchor.rgb_sha256) == ""
    receipt = selector.preparation_receipt
    assert receipt["previous_selection_id"] == direct.selection_id
    assert receipt["new_selection_id"] == selector.selection_id != direct.selection_id
    assert receipt["source_sequence"] == selected_anchor.source_sequence
    assert receipt["initialization"]["mode"] == "fresh_current_observation"
    assert selector.identity_metadata["initialization"] == receipt["initialization"]
    after = tracker(epoch_base=before.epoch).update(current_observation, before.now_ms)
    selected = selector.update(after, current_frame)
    assert selected.status == "selected"
    assert selected.selection_id == selector.selection_id
    assert selected.preparation_receipt == receipt
    receipt["initialization"]["mode"] = "forged"
    assert selector.preparation_receipt["initialization"]["mode"] == "fresh_current_observation"
    assert waiting.to_dict() == old_document


def test_evidence_is_detached_and_old_selector_keeps_its_terminal_semantics():
    state, selector, _ = begin()
    frozen = selector.template
    output, belief, frame = advance(state, selector, 1)
    data = output.to_dict()
    data["appearance"]["template"]["histogram_counts"][0][0] = 100000
    selector.identity_metadata["config"]["min_score"] = 0.1
    assert selector.template == frozen
    assert output.to_dict()["appearance"]["template"] == frozen
    assert output.frame_rgb_sha256 == hashlib.sha256(frame.pixels).hexdigest()
    assert selector.config.min_score == 0.9

    initial, observation = sample(0)
    old_state = tracker()
    old = ActorSelector(anchor(initial))
    old.update(old_state.update(observation, 0), rgb_sha256=anchor(initial).rgb_sha256)
    held_frame, held_observation = sample(1, confidence=0.6)
    rejected = old.update(
        old_state.update(held_observation, held_observation.timestamp_ms),
        rgb_sha256=hashlib.sha256(held_frame.pixels).hexdigest(),
    )
    assert rejected.status == "invalidated" and rejected.reason == "selected_actor_low_confidence"
    assert "kind" not in rejected.to_dict()
