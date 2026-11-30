"""Opt-in appearance competition within the unchanged motion association gate.

Only appearance comparisons are scoped. The inherited selector evaluates every
hard geometric gate against the complete current observation and hashes that
same complete belief. Distant candidates are recorded as excluded, not as
visually distinguished. This remains a geometric continuity hypothesis, never
authenticated ownership or recovery after a missing/reacquired measurement.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from math import hypot
from typing import Any

from .actor_continuity import (
    ActorContinuityConfig,
    ActorContinuitySelection,
    ActorContinuitySelector,
    ContinuityStatus,
    appearance_contract,
)
from .actor_selection import ActorAnchor, ActorSelectionConfig, _measurement
from .catalog import canonical_json
from .scene import ImageFrame
from .state_estimation import BeliefState, StateConfig, TrackBelief, _center, _predicted_box

ACTOR_CONTINUITY_SCOPED_ALGORITHM_VERSION = "frozen-appearance-motion-scoped-suspension-v1"


def motion_scope_contract() -> dict[str, object]:
    """Declare a fixed comparison scope; no additional tunable threshold exists."""
    return {
        "algorithm_version": "original-motion-association-appearance-scope-v1",
        "eligible": "original_actor_selector_association_cost_is_not_none",
        "anchor_prediction": "current_selected_detection_bbox",
        "continuation_prediction": "previous_track_velocity_prediction_at_current_timestamp",
        "distance_gate": "unchanged_state_config_max_match_distance_inclusive",
        "confidence_filter": False,
        "hard_geometry_observation": "all_original_current_raw_detections",
        "excluded_means_visually_distinguished": False,
    }


def scoped_appearance_contract() -> dict[str, object]:
    result = appearance_contract()
    result["competitors"] = (
        "motion_eligible_other_current_raw_player_detections_including_low_confidence"
    )
    result["competitor_scope"] = motion_scope_contract()
    return result


@dataclass(frozen=True)
class MotionScopedActorContinuitySelection(ActorContinuitySelection):
    def to_dict(self) -> dict[str, object]:
        result = super().to_dict()
        result["algorithm_version"] = ACTOR_CONTINUITY_SCOPED_ALGORITHM_VERSION
        return result


class MotionScopedActorContinuitySelector(ActorContinuitySelector):
    """Restrict only appearance competitors; inherit every original hard gate."""

    def __init__(
        self,
        anchor: ActorAnchor,
        config: ActorContinuityConfig | None = None,
        *,
        selection_config: ActorSelectionConfig | None = None,
        state_config: StateConfig | None = None,
    ) -> None:
        super().__init__(
            anchor, config, selection_config=selection_config, state_config=state_config
        )
        identity = self.identity_metadata
        identity["algorithm_version"] = ACTOR_CONTINUITY_SCOPED_ALGORITHM_VERSION
        identity["appearance"] = scoped_appearance_contract()
        self._identity_json = canonical_json(identity)
        self.selection_id = sha256(self._identity_json.encode("utf-8")).hexdigest()

    def _result(
        self,
        belief: BeliefState,
        frame_hash: str,
        status: ContinuityStatus,
        reason: str,
        actor: TrackBelief | None = None,
    ) -> MotionScopedActorContinuitySelection:
        original = super()._result(belief, frame_hash, status, reason, actor)
        return MotionScopedActorContinuitySelection(**vars(original))

    def _appearance_issue(self, belief: BeliefState, frame: ImageFrame, actor: TrackBelief) -> str:
        previous = self._previous
        predicted = (
            actor.bbox
            if previous is None
            else _predicted_box(previous, belief.observation.timestamp_ms)
        )
        px, py = _center(predicted)
        included: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        excluded_raw_indices: set[int] = set()
        other_index = 0
        for raw_index, detection in enumerate(belief.observation.detections):
            if detection.class_id != "player" or _measurement(actor, detection):
                continue
            cx, cy = _center(detection.bbox)
            cost = self._anchor_selector._association_cost(predicted, detection.bbox)
            item = {
                "raw_detection_index": raw_index,
                "original_other_index": other_index,
                "bbox": list(detection.bbox),
                "confidence": detection.confidence,
                "predicted_bbox": list(predicted),
                "center_distance": hypot(cx - px, cy - py),
                "max_match_distance": self.state_config.max_match_distance,
                "association_cost": cost,
                "appearance_evaluated": False,
                "reason": (
                    "outside_original_association_gate"
                    if cost is None
                    else "eligible_original_association_gate"
                ),
            }
            other_index += 1
            if cost is None:
                excluded.append(item)
                excluded_raw_indices.add(raw_index)
            else:
                included.append(item)

        # This local copy is consumed only by the inherited appearance method.
        # update(), hard gates, tracks and result hashing retain the full belief.
        appearance_belief = replace(
            belief,
            observation=replace(
                belief.observation,
                detections=tuple(
                    detection
                    for index, detection in enumerate(belief.observation.detections)
                    if index not in excluded_raw_indices
                ),
            ),
        )
        issue = super()._appearance_issue(appearance_belief, frame, actor)
        assert self._appearance is not None
        for comparison in self._appearance["competitors"]:
            decision = included[comparison["candidate_index"]]
            comparison["raw_detection_index"] = decision["raw_detection_index"]
            comparison["original_other_index"] = decision["original_other_index"]
            decision["appearance_evaluated"] = comparison["score"] is not None
        self._appearance["competitor_scope"] = {
            "contract": motion_scope_contract(),
            "prediction_basis": (
                "current_selected_detection_bbox"
                if previous is None
                else "previous_track_velocity_prediction_at_current_timestamp"
            ),
            "predicted_bbox": list(predicted),
            "max_match_distance": self.state_config.max_match_distance,
            "included_candidates": included,
            "excluded_candidates": excluded,
        }
        return issue
