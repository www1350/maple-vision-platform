"""An opt-in, read-only continuation strategy with a frozen appearance veto.

This module never searches for a person, creates a detection, reads reference
labels, or recovers an unobserved/reacquired track. It can suspend a continuously
measured geometric hypothesis when its detector confidence briefly falls below
the unchanged selection threshold. Every active frame must also resemble the
original selected body crop and remain distinguishable from every other raw
player candidate. Similarity is not an identity probability: identical clothing
or identical per-cell colour distributions remain unresolved.

The historical ActorSelector and its schemas are unchanged. Callers provide
source-sequence ImageFrames and bind their bytes to the recording separately.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from math import ceil, floor, fsum, sqrt
from typing import Any, Literal

import numpy as np
from PIL import Image

from .actor_selection import (
    ACTOR_INITIALIZATION_ALGORITHM_VERSION,
    ActorAnchor,
    ActorSelectionConfig,
    ActorSelector,
    _checked_belief,
    _digest,
    _track_issue,
)
from .catalog import canonical_json, strict_json
from .scene import ImageFrame
from .state_estimation import (
    BeliefState,
    Box,
    StateConfig,
    TrackBelief,
    _integer,
    _iou,
    _number,
    _predicted_box,
)

ACTOR_CONTINUITY_ALGORITHM_VERSION = "frozen-appearance-bounded-suspension-v1"
APPEARANCE_ALGORITHM_VERSION = "spatial-rgb-histogram-bc-v1"
MAX_FRAME_PIXELS = 8_388_608
SAMPLE_SIDE = 32
GRID_SIDE = 2
HISTOGRAM_BINS = 8
HISTOGRAM_SAMPLES = (SAMPLE_SIDE // GRID_SIDE) ** 2
type ContinuityStatus = Literal["waiting", "selected", "suspended", "invalidated"]


@dataclass(frozen=True)
class ActorContinuityConfig:
    max_suspended_frames: int = 6
    max_suspended_ms: int = 250
    confirmation_frames: int = 2
    min_score: float = 0.90
    min_competitor_margin: float = 0.05
    min_texture_std: float = 3.0

    def __post_init__(self) -> None:
        _integer(self.max_suspended_frames, "max_suspended_frames", 3, 128)
        _integer(self.max_suspended_ms, "max_suspended_ms", 1, 60_000)
        _integer(self.confirmation_frames, "confirmation_frames", 2, 127)
        if self.confirmation_frames >= self.max_suspended_frames:
            raise ValueError("confirmation must fit after at least one suspended observation")
        for name, low, high in (
            ("min_score", 0.0, 1.0),
            ("min_competitor_margin", 0.0, 1.0),
            ("min_texture_std", 1.0, 127.5),
        ):
            value = _number(getattr(self, name), name, low, high)
            if value == 0:
                raise ValueError(f"{name} must be positive")
            object.__setattr__(self, name, value)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "max_suspended_frames": self.max_suspended_frames,
            "max_suspended_ms": self.max_suspended_ms,
            "confirmation_frames": self.confirmation_frames,
            "min_score": self.min_score,
            "min_competitor_margin": self.min_competitor_margin,
            "min_texture_std": self.min_texture_std,
        }

    @classmethod
    def from_dict(cls, value: object) -> ActorContinuityConfig:
        keys = {
            "schema_version",
            "max_suspended_frames",
            "max_suspended_ms",
            "confirmation_frames",
            "min_score",
            "min_competitor_margin",
            "min_texture_std",
        }
        if (
            not isinstance(value, dict)
            or set(value) != keys
            or type(value["schema_version"]) is not int
            or value["schema_version"] != 1
        ):
            raise ValueError("invalid actor continuity configuration")
        return cls(**{key: value[key] for key in keys - {"schema_version"}})


def appearance_contract() -> dict[str, object]:
    """Return the fixed descriptor definition, not learned or mutable state."""
    return {
        "algorithm_version": APPEARANCE_ALGORITHM_VERSION,
        "crop": "floor_left_top_ceil_right_bottom_strict_in_bounds",
        "sampling": "nearest_neighbor",
        "sample_width": SAMPLE_SIDE,
        "sample_height": SAMPLE_SIDE,
        "grid_rows": GRID_SIDE,
        "grid_columns": GRID_SIDE,
        "bins_per_channel": HISTOGRAM_BINS,
        "histogram_order": "row_major_cell_then_rgb",
        "histogram_normalization": "unit_sum_per_cell_channel",
        "similarity": "mean_bhattacharyya_across_twelve_histograms",
        "texture": "sqrt_mean_per_channel_spatial_variance_of_sampled_rgb",
        "competitors": "all_other_current_raw_player_detections_including_low_confidence",
        "template_updates": False,
        "score_is_identity_probability": False,
    }


@dataclass(frozen=True)
class BodyAppearance:
    crop_bbox: tuple[int, int, int, int]
    crop_rgb_sha256: str
    sampled_rgb_sha256: str
    descriptor_sha256: str
    texture_std: float
    histogram_counts: tuple[tuple[int, ...], ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "crop_bbox": list(self.crop_bbox),
            "crop_rgb_sha256": self.crop_rgb_sha256,
            "sampled_rgb_sha256": self.sampled_rgb_sha256,
            "descriptor_sha256": self.descriptor_sha256,
            "texture_std": self.texture_std,
            "histogram_samples": HISTOGRAM_SAMPLES,
            "histogram_counts": [list(histogram) for histogram in self.histogram_counts],
        }


def body_appearance(
    frame: ImageFrame, bbox: Box, *, min_texture_std: float = 3.0
) -> BodyAppearance:
    """Describe only the supplied body box; no search, alignment or template update."""
    if type(frame) is not ImageFrame:
        raise ValueError("body appearance requires an ImageFrame")
    frame.__post_init__()
    if frame.width * frame.height > MAX_FRAME_PIXELS:
        raise ValueError("body appearance exceeds the frame pixel budget")
    threshold = _number(min_texture_std, "min_texture_std", 1.0, 127.5)
    if len(bbox) != 4 or any(
        not isinstance(value, (int, float)) or isinstance(value, bool) for value in bbox
    ):
        raise ValueError("invalid body appearance box")
    x1, y1, x2, y2 = bbox
    if not (0 <= x1 < x2 <= frame.width and 0 <= y1 < y2 <= frame.height):
        raise ValueError("body appearance box is outside the frame")
    bounds = floor(x1), floor(y1), ceil(x2), ceil(y2)
    left, top, right, bottom = bounds
    pixels = np.frombuffer(frame.pixels, dtype=np.uint8).reshape(frame.height, frame.width, 3)
    crop = pixels[top:bottom, left:right].copy()
    sampled_image = Image.fromarray(crop).resize(
        (SAMPLE_SIDE, SAMPLE_SIDE), resample=Image.Resampling.NEAREST
    )
    sampled = np.asarray(sampled_image, dtype=np.uint8)
    values = sampled.astype(np.float64)
    centered = values - values.mean(axis=(0, 1), keepdims=True)
    texture_std = float(np.sqrt(np.mean(centered * centered)))
    if texture_std < threshold:
        raise ValueError("body appearance has insufficient spatial texture")
    histograms = []
    cell_side = SAMPLE_SIDE // GRID_SIDE
    for row in range(GRID_SIDE):
        for column in range(GRID_SIDE):
            cell = sampled[
                row * cell_side : (row + 1) * cell_side,
                column * cell_side : (column + 1) * cell_side,
            ]
            for channel in range(3):
                bins = cell[:, :, channel].reshape(-1) // (256 // HISTOGRAM_BINS)
                histogram = np.bincount(bins, minlength=HISTOGRAM_BINS)
                histograms.append(tuple(int(count) for count in histogram))
    counts = tuple(histograms)
    descriptor = {
        "algorithm_version": APPEARANCE_ALGORITHM_VERSION,
        "histogram_samples": HISTOGRAM_SAMPLES,
        "histogram_counts": [list(histogram) for histogram in counts],
    }
    return BodyAppearance(
        bounds,
        sha256(crop.tobytes()).hexdigest(),
        sha256(sampled.tobytes()).hexdigest(),
        _digest(descriptor),
        texture_std,
        counts,
    )


def appearance_similarity(first: BodyAppearance, second: BodyAppearance) -> float:
    """The mean coefficient of twelve unit-sum cell/channel histograms."""
    if type(first) is not BodyAppearance or type(second) is not BodyAppearance:
        raise ValueError("appearance comparison needs body descriptors")
    coefficients = [
        fsum(sqrt(a * b) for a, b in zip(left, right, strict=True)) / HISTOGRAM_SAMPLES
        for left, right in zip(first.histogram_counts, second.histogram_counts, strict=True)
    ]
    return min(1.0, max(0.0, fsum(coefficients) / 12))


@dataclass(frozen=True)
class ActorContinuitySelection:
    status: ContinuityStatus
    actor_track_id: str | None
    reason: str
    source_id: str
    source_sequence: int
    timestamp_ms: int
    now_ms: int
    epoch: int
    selection_id: str
    belief_sha256: str
    frame_rgb_sha256: str
    confirmation_count: int
    suspended_frames: int
    suspended_ms: int
    suspension_start_sequence: int | None
    candidate_confidence: float | None
    _appearance_json: str | None = field(repr=False)
    _preparation_json: str | None = field(repr=False)

    @property
    def appearance(self) -> dict[str, Any] | None:
        if self._appearance_json is None:
            return None
        value = strict_json(self._appearance_json)
        assert isinstance(value, dict)
        return value

    @property
    def preparation_receipt(self) -> dict[str, Any] | None:
        if self._preparation_json is None:
            return None
        value = strict_json(self._preparation_json)
        assert isinstance(value, dict)
        return value

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "kind": "actor_continuity_selection",
            "algorithm_version": ACTOR_CONTINUITY_ALGORITHM_VERSION,
            "status": self.status,
            "actor_track_id": self.actor_track_id,
            "reason": self.reason,
            "source_id": self.source_id,
            "source_sequence": self.source_sequence,
            "timestamp_ms": self.timestamp_ms,
            "now_ms": self.now_ms,
            "epoch": self.epoch,
            "selection_id": self.selection_id,
            "belief_sha256": self.belief_sha256,
            "frame_rgb_sha256": self.frame_rgb_sha256,
            "confirmation_count": self.confirmation_count,
            "suspended_frames": self.suspended_frames,
            "suspended_ms": self.suspended_ms,
            "suspension_start_sequence": self.suspension_start_sequence,
            "candidate_confidence": self.candidate_confidence,
            "appearance": self.appearance,
            "preparation_receipt": self.preparation_receipt,
            "read_only": True,
            "actionable": False,
            "owner_identity_verified": False,
            "action_execution": "none",
        }


class ActorContinuitySelector:
    """Continue only a current geometric chain with a fixed pixel appearance veto."""

    def __init__(
        self,
        anchor: ActorAnchor,
        config: ActorContinuityConfig | None = None,
        *,
        selection_config: ActorSelectionConfig | None = None,
        state_config: StateConfig | None = None,
    ) -> None:
        if type(anchor) is not ActorAnchor:
            raise ValueError("continuity anchor must be ActorAnchor")
        if config is not None and type(config) is not ActorContinuityConfig:
            raise ValueError("continuity config must be ActorContinuityConfig")
        self.config = ActorContinuityConfig.from_dict((config or ActorContinuityConfig()).to_dict())
        self._anchor_selector = ActorSelector(anchor, selection_config, state_config=state_config)
        self.anchor = self._anchor_selector.anchor
        self.selection_config = self._anchor_selector.config
        self.state_config = self._anchor_selector.state_config
        self._identity_json = canonical_json(
            {
                "algorithm_version": ACTOR_CONTINUITY_ALGORITHM_VERSION,
                "anchor": self.anchor.to_dict(),
                "config": self.config.to_dict(),
                "selection_config": self.selection_config.to_dict(),
                "state_config": self.state_config.to_dict(),
                "appearance": appearance_contract(),
            }
        )
        self.selection_id = sha256(self._identity_json.encode("utf-8")).hexdigest()
        self._source_id: str | None = None
        self._dimensions: tuple[int, int] | None = None
        self._previous: TrackBelief | None = None
        self._selected_epoch: int | None = None
        self._last_now_ms: int | None = None
        self._invalid_reason: str | None = None
        self._template: BodyAppearance | None = None
        self._prepared = False
        self._preparation_json: str | None = None
        self._suspension_start_sequence: int | None = None
        self._suspension_start_ms: int | None = None
        self._suspended_frames = 0
        self._confirmation_count = 0
        self._appearance: dict[str, Any] | None = None
        self._candidate_confidence: float | None = None

    @property
    def identity_metadata(self) -> dict[str, Any]:
        result = strict_json(self._identity_json)
        assert isinstance(result, dict)
        return result

    @property
    def template(self) -> dict[str, object] | None:
        return self._template.to_dict() if self._template is not None else None

    @property
    def preparation_receipt(self) -> dict[str, Any] | None:
        if self._preparation_json is None:
            return None
        result = strict_json(self._preparation_json)
        assert isinstance(result, dict)
        return result

    def prepare_fresh_anchor(self, belief: BeliefState, *, rgb_sha256: str) -> str:
        """Optionally require the unchanged v1 fresh-state boundary at the anchor.

        This does not reset an estimator. Once requested, the original selector
        validates the rebuilt belief before this strategy may select its anchor.
        This explicit request changes the configuration identity at the anchor
        boundary. Already emitted waiting rows retain their previous identity.
        """
        _checked_belief(belief)
        if self._prepared or self._previous is not None or self._template is not None:
            raise ValueError("fresh continuity anchor can only be prepared once")
        if self._invalid_reason is not None:
            return self._invalid_reason
        if self._source_id is not None and belief.observation.source_id != self._source_id:
            self._invalid_reason = "source_changed"
            return self._invalid_reason
        self._prepared = True
        initialization = {
            "mode": "fresh_current_observation",
            "algorithm_version": ACTOR_INITIALIZATION_ALGORITHM_VERSION,
        }
        self._anchor_selector = ActorSelector(
            self.anchor,
            self.selection_config,
            state_config=self.state_config,
            initialization=initialization,
        )
        issue = self._anchor_selector.prepare_fresh_anchor(belief, rgb_sha256=rgb_sha256)
        previous_selection_id = self.selection_id
        identity = self.identity_metadata
        identity["initialization"] = initialization
        self._identity_json = canonical_json(identity)
        self.selection_id = sha256(self._identity_json.encode("utf-8")).hexdigest()
        self._preparation_json = canonical_json(
            {
                "schema_version": 1,
                "kind": "actor_continuity_anchor_preparation",
                "previous_selection_id": previous_selection_id,
                "new_selection_id": self.selection_id,
                "before_belief_sha256": _digest(belief.to_dict()),
                "source_id": belief.observation.source_id,
                "source_sequence": belief.observation.sequence,
                "timestamp_ms": belief.observation.timestamp_ms,
                "now_ms": belief.now_ms,
                "rgb_sha256": rgb_sha256,
                "initialization": initialization,
                "status": "rejected" if issue else "prepared",
                "reason": issue or "fresh_boundary_validation_required",
            }
        )
        if issue:
            self._invalid_reason = issue
        return issue

    def _result(
        self,
        belief: BeliefState,
        frame_hash: str,
        status: ContinuityStatus,
        reason: str,
        actor: TrackBelief | None = None,
    ) -> ActorContinuitySelection:
        observation = belief.observation
        elapsed = (
            max(0, observation.timestamp_ms - self._suspension_start_ms)
            if self._suspension_start_ms is not None
            else 0
        )
        return ActorContinuitySelection(
            status,
            actor.track_id if actor is not None and status == "selected" else None,
            reason,
            observation.source_id,
            observation.sequence,
            observation.timestamp_ms,
            belief.now_ms,
            belief.epoch,
            self.selection_id,
            _digest(belief.to_dict()),
            frame_hash,
            self._confirmation_count,
            self._suspended_frames,
            elapsed,
            self._suspension_start_sequence,
            self._candidate_confidence,
            canonical_json(self._appearance) if self._appearance is not None else None,
            self._preparation_json,
        )

    def _invalidate(
        self, belief: BeliefState, frame_hash: str, reason: str
    ) -> ActorContinuitySelection:
        if self._invalid_reason is None:
            self._invalid_reason = reason
        self._previous = None
        return self._result(belief, frame_hash, "invalidated", self._invalid_reason)

    def _appearance_issue(self, belief: BeliefState, frame: ImageFrame, actor: TrackBelief) -> str:
        evidence: dict[str, Any] = {
            "algorithm_version": APPEARANCE_ALGORITHM_VERSION,
            "template": self._template.to_dict() if self._template is not None else None,
            "candidate": None,
            "candidate_score": None,
            "competitors": [],
            "best_competitor_score": None,
            "competitor_margin": None,
            "min_score": self.config.min_score,
            "min_competitor_margin": self.config.min_competitor_margin,
        }
        self._appearance = evidence
        try:
            candidate = body_appearance(
                frame, actor.bbox, min_texture_std=self.config.min_texture_std
            )
        except ValueError as exc:
            evidence["error"] = str(exc)
            return "actor_appearance_unusable"
        if self._template is None:
            self._template = candidate
            evidence["template"] = candidate.to_dict()
        evidence["candidate"] = candidate.to_dict()
        score = appearance_similarity(self._template, candidate)
        evidence["candidate_score"] = score
        if score < self.config.min_score:
            return "appearance_mismatch"
        scores = []
        others = self._anchor_selector._other_players(actor, belief)
        for index, other in enumerate(others):
            item: dict[str, Any] = {
                "candidate_index": index,
                "bbox": list(other.bbox),
                "confidence": other.confidence,
                "descriptor": None,
                "score": None,
            }
            evidence["competitors"].append(item)
            try:
                descriptor = body_appearance(
                    frame, other.bbox, min_texture_std=self.config.min_texture_std
                )
            except ValueError as exc:
                item["error"] = str(exc)
                return "competitor_appearance_unusable"
            competitor_score = appearance_similarity(self._template, descriptor)
            item["descriptor"], item["score"] = descriptor.to_dict(), competitor_score
            scores.append(competitor_score)
        if scores:
            best = max(scores)
            margin = score - best
            evidence["best_competitor_score"], evidence["competitor_margin"] = best, margin
            if margin < self.config.min_competitor_margin:
                return "appearance_competitor_margin"
        return ""

    def update(self, belief: BeliefState, frame: ImageFrame) -> ActorContinuitySelection:
        """Consume one source-aligned frame; no reference or filesystem inputs exist."""
        _checked_belief(belief)
        if type(frame) is not ImageFrame:
            raise ValueError("continuity needs an ImageFrame")
        frame.__post_init__()
        if frame.width * frame.height > MAX_FRAME_PIXELS:
            raise ValueError("continuity frame exceeds the pixel budget")
        frame_hash = sha256(frame.pixels).hexdigest()
        observation = belief.observation
        self._appearance, self._candidate_confidence = None, None
        if self._invalid_reason is not None:
            return self._result(belief, frame_hash, "invalidated", self._invalid_reason)
        if (frame.sequence, frame.timestamp_ms) != (observation.sequence, observation.timestamp_ms):
            return self._invalidate(belief, frame_hash, "frame_identity_mismatch")
        dimensions = frame.width, frame.height
        if self._dimensions is None:
            self._dimensions = dimensions
        elif dimensions != self._dimensions:
            return self._invalidate(belief, frame_hash, "frame_dimensions_changed")
        if self._source_id is None:
            self._source_id = observation.source_id
        elif observation.source_id != self._source_id:
            return self._invalidate(belief, frame_hash, "source_changed")

        previous = self._previous
        if previous is None:
            original = self._anchor_selector.update(belief, rgb_sha256=frame_hash)
            if original.status == "waiting":
                return self._result(belief, frame_hash, "waiting", original.reason)
            if original.status != "selected":
                return self._invalidate(belief, frame_hash, original.reason)
            actor = next(t for t in belief.tracks if t.track_id == original.actor_track_id)
            self._candidate_confidence = actor.confidence
            issue = self._appearance_issue(belief, frame, actor)
            if issue:
                return self._invalidate(belief, frame_hash, issue)
            self._previous, self._selected_epoch = actor, belief.epoch
            self._last_now_ms = belief.now_ms
            return self._result(belief, frame_hash, "selected", "anchor_selected", actor)

        # All original non-confidence gates remain hard failures. They run even
        # when confidence is low; a confidence hold cannot conceal a competitor.
        if self._last_now_ms is not None and belief.now_ms < self._last_now_ms:
            return self._invalidate(belief, frame_hash, "processing_clock_rollback")
        if belief.epoch != self._selected_epoch:
            return self._invalidate(belief, frame_hash, "belief_epoch_changed")
        if observation.sequence != previous.source_sequence + 1:
            return self._invalidate(belief, frame_hash, "sequence_discontinuity")
        elapsed = observation.timestamp_ms - previous.observed_at_ms
        if elapsed <= 0:
            return self._invalidate(belief, frame_hash, "nonincreasing_frame_time")
        if elapsed > self.selection_config.max_gap_ms:
            return self._invalidate(belief, frame_hash, "frame_time_gap")
        issue = self._anchor_selector._freshness_issue(belief)
        if issue:
            return self._invalidate(belief, frame_hash, issue)
        candidates = [track for track in belief.tracks if track.track_id == previous.track_id]
        if len(candidates) != 1:
            return self._invalidate(belief, frame_hash, "selected_actor_missing")
        actor = candidates[0]
        self._candidate_confidence = actor.confidence
        issue = _track_issue(actor, belief)
        if issue:
            return self._invalidate(belief, frame_hash, issue)
        if actor.association != "matched":
            return self._invalidate(belief, frame_hash, "selected_actor_not_current")
        others = self._anchor_selector._other_players(actor, belief)
        if any(_iou(other.bbox, actor.bbox) > 0 for other in others):
            return self._invalidate(belief, frame_hash, "competing_player_overlap")
        predicted = _predicted_box(previous, observation.timestamp_ms)
        selected_cost = self._anchor_selector._association_cost(predicted, actor.bbox)
        if selected_cost is None:
            return self._invalidate(belief, frame_hash, "selected_actor_motion_exceeds_gate")
        for other in others:
            cost = self._anchor_selector._association_cost(predicted, other.bbox)
            if cost is not None and cost <= selected_cost + self.state_config.ambiguity_margin:
                return self._invalidate(belief, frame_hash, "competing_player_association")
        issue = self._appearance_issue(belief, frame, actor)
        if issue:
            return self._invalidate(belief, frame_hash, issue)

        if self._suspension_start_ms is not None:
            self._suspended_frames += 1
            if self._suspended_frames > self.config.max_suspended_frames:
                return self._invalidate(belief, frame_hash, "suspension_frame_budget_exceeded")
            if observation.timestamp_ms - self._suspension_start_ms > self.config.max_suspended_ms:
                return self._invalidate(belief, frame_hash, "suspension_time_budget_exceeded")
        self._previous, self._last_now_ms = actor, belief.now_ms
        if actor.confidence < self.selection_config.min_confidence:
            if self._suspension_start_ms is None:
                self._suspension_start_ms = observation.timestamp_ms
                self._suspension_start_sequence = observation.sequence
                self._suspended_frames = 1
            self._confirmation_count = 0
            return self._result(belief, frame_hash, "suspended", "suspended_low_confidence")
        if self._suspension_start_ms is None:
            return self._result(belief, frame_hash, "selected", "continued_selected_actor", actor)
        self._confirmation_count += 1
        if self._confirmation_count < self.config.confirmation_frames:
            return self._result(belief, frame_hash, "suspended", "confirming_selected_actor")
        # The returning row retains the just-completed episode's counters. They
        # reset only for the next observation; no suspended frame is backfilled.
        result = self._result(belief, frame_hash, "selected", "confidence_reconfirmed", actor)
        self._suspension_start_ms, self._suspension_start_sequence = None, None
        self._suspended_frames, self._confirmation_count = 0, 0
        return result
