"""Source-bound region inference and conservative body/caption spatial evidence.

Candidate correspondence is a geometric hypothesis, not character identity.
The model sees only pixels; review annotations are used by separate evaluators.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .actor_cue import _snapshot, _source, _unchanged
from .catalog import canonical_json, strict_json
from .contracts import Detection
from .onnx_detector import ModelManifest, OnnxDetector
from .scene import ImageFrame

CANDIDATE_CLASSES = ("player", "actor_caption")
REGION_ALGORITHM = "recording-region-onnx-v1"
PAIRING_ALGORITHM = "unique-caption-below-player-v1"
MAX_CANDIDATES = 128


def _region(value: object, width: int, height: int) -> tuple[int, int, int, int]:
    if (
        not isinstance(value, tuple)
        or len(value) != 4
        or any(type(number) is not int for number in value)
        or not 0 <= value[0] < value[2] <= width
        or not 0 <= value[1] < value[3] <= height
    ):
        raise ValueError("detector region must be an integer xyxy tuple within the recording")
    return value


def _model_identity(detector: OnnxDetector) -> dict[str, object]:
    if detector.loaded_model_sha256 != detector.manifest.model_sha256:
        raise ValueError("region model manifest differs from loaded model bytes")
    return {
        "manifest": asdict(detector.manifest),
        "loaded_model_sha256": detector.loaded_model_sha256,
        "confidence_threshold": detector.confidence_threshold,
        "nms_iou_threshold": detector.iou_threshold,
        "runtime_settings": detector.runtime_settings,
    }


@dataclass(frozen=True, init=False)
class RecordingRegionDetector:
    """Apply an ONNX detector to a frozen region and return original-image boxes."""

    _detector: OnnxDetector
    _region: tuple[int, int, int, int]
    _size: tuple[int, int]
    _frames: tuple[tuple[int, str], ...]
    _model_json: str
    _identity_json: str

    def __init__(
        self,
        recording: Path,
        model: Path,
        manifest: Path,
        *,
        region: tuple[int, int, int, int],
        confidence_threshold: float = 0.25,
        iou_threshold: float = 0.45,
    ) -> None:
        source, raw = _snapshot(Path(recording))
        region = _region(region, source["width"], source["height"])
        detector = OnnxDetector(
            model,
            manifest,
            confidence_threshold=confidence_threshold,
            iou_threshold=iou_threshold,
        )
        if detector.manifest.scope != "authorized_recordings":
            raise ValueError("region candidate inference requires authorized_recordings scope")
        if detector.manifest.class_names != CANDIDATE_CLASSES:
            raise ValueError("region candidate model requires player/actor_caption class order")
        model_identity = _model_identity(detector)
        identity = {
            "schema_version": 1,
            "algorithm_version": REGION_ALGORITHM,
            "source": _source(source),
            "region": list(region),
            "model": model_identity,
            "max_candidates": MAX_CANDIDATES,
            "output_coordinates": "original_recording_pixels",
            "outside_region_observed": False,
            "identity_verified": False,
        }
        _unchanged(Path(recording), source, raw)
        object.__setattr__(self, "_detector", detector)
        object.__setattr__(self, "_region", region)
        object.__setattr__(self, "_size", (source["width"], source["height"]))
        object.__setattr__(
            self,
            "_frames",
            tuple((item["timestamp_ms"], item["rgb_sha256"]) for item in source["frames"]),
        )
        object.__setattr__(self, "_model_json", canonical_json(model_identity))
        object.__setattr__(self, "_identity_json", canonical_json(identity))

    def _check_model(self) -> None:
        if canonical_json(_model_identity(self._detector)) != self._model_json:
            raise ValueError("region model inference identity changed")

    @property
    def manifest(self) -> ModelManifest:
        self._check_model()
        return self._detector.manifest

    @property
    def identity_metadata(self) -> dict[str, Any]:
        self._check_model()
        value: dict[str, Any] = strict_json(self._identity_json)
        return value

    def detect(self, frame: ImageFrame) -> tuple[Detection, ...]:
        self._check_model()
        if (
            not isinstance(frame, ImageFrame)
            or (frame.width, frame.height) != self._size
            or not 0 <= frame.sequence < len(self._frames)
            or (frame.timestamp_ms, hashlib.sha256(frame.pixels).hexdigest())
            != self._frames[frame.sequence]
        ):
            raise ValueError("region inference frame differs from the bound recording")
        left, top, right, bottom = self._region
        pixels = frame.to_image().crop(self._region).tobytes()
        cropped = ImageFrame(frame.sequence, frame.timestamp_ms, right - left, bottom - top, pixels)
        predictions = self._detector.detect(cropped)
        if len(predictions) > MAX_CANDIDATES:
            raise ValueError("region candidate count exceeds the recording observation budget")
        if any(
            detection.class_id not in CANDIDATE_CLASSES
            or detection.bbox[2] > cropped.width
            or detection.bbox[3] > cropped.height
            for detection in predictions
        ):
            raise ValueError("region model returned an invalid candidate")
        self._check_model()
        return tuple(
            Detection(
                detection.class_id,
                (
                    detection.bbox[0] + left,
                    detection.bbox[1] + top,
                    detection.bbox[2] + left,
                    detection.bbox[3] + top,
                ),
                detection.confidence,
            )
            for detection in predictions
        )


@dataclass(frozen=True)
class CandidatePairingConfig:
    min_confidence: float = 0.25
    min_vertical_gap: float = -2.0
    max_vertical_gap: float = 32.0
    max_horizontal_center_offset_ratio: float = 0.75

    def __post_init__(self) -> None:
        for name, minimum, maximum in (
            ("min_confidence", 0.0, 1.0),
            ("min_vertical_gap", -32.0, 0.0),
            ("max_vertical_gap", 0.0, 128.0),
            ("max_horizontal_center_offset_ratio", 0.0, 2.0),
        ):
            value = getattr(self, name)
            if (
                type(value) not in (int, float)
                or not math.isfinite(value)
                or not minimum <= value <= maximum
            ):
                raise ValueError(f"invalid candidate pairing {name}")

    def to_dict(self) -> dict[str, object]:
        return {"schema_version": 1, **asdict(self)}

    @classmethod
    def from_dict(cls, value: object) -> CandidatePairingConfig:
        if (
            not isinstance(value, dict)
            or set(value) != set(cls().to_dict())
            or type(value["schema_version"]) is not int
            or value["schema_version"] != 1
        ):
            raise ValueError("invalid candidate pairing configuration")
        return cls(**{key: item for key, item in value.items() if key != "schema_version"})


def pair_actor_candidates(
    detections: tuple[Detection, ...], *, config: CandidatePairingConfig | None = None
) -> dict[str, Any]:
    """Return only unique mutual spatial pairs; never infer identity or OCR text."""
    config = CandidatePairingConfig() if config is None else config
    if not isinstance(config, CandidatePairingConfig):
        raise ValueError("candidate pairing requires CandidatePairingConfig")
    if (
        not isinstance(detections, tuple)
        or len(detections) > MAX_CANDIDATES
        or any(not isinstance(item, Detection) for item in detections)
    ):
        raise ValueError("candidate pairing requires a bounded Detection tuple")
    players = [
        index
        for index, item in enumerate(detections)
        if item.class_id == "player" and item.confidence >= config.min_confidence
    ]
    captions = [
        index
        for index, item in enumerate(detections)
        if item.class_id == "actor_caption" and item.confidence >= config.min_confidence
    ]
    forward: dict[int, list[int]] = {index: [] for index in players}
    backward: dict[int, list[int]] = {index: [] for index in captions}
    for player_index in players:
        body = detections[player_index].bbox
        body_center = (body[0] + body[2]) / 2
        for caption_index in captions:
            caption = detections[caption_index].bbox
            gap = caption[1] - body[3]
            center_difference = abs((caption[0] + caption[2]) / 2 - body_center)
            if (
                config.min_vertical_gap <= gap <= config.max_vertical_gap
                and caption[0] <= body_center <= caption[2]
                and center_difference
                <= config.max_horizontal_center_offset_ratio * (body[2] - body[0])
            ):
                forward[player_index].append(caption_index)
                backward[caption_index].append(player_index)
    relations = []
    for player_index in players:
        choices = forward[player_index]
        unique = len(choices) == 1 and len(backward[choices[0]]) == 1
        if unique:
            reason = "unique_mutual_geometry"
        elif not choices:
            reason = "no_caption"
        elif len(choices) > 1:
            reason = "multiple_captions"
        else:
            reason = "competing_players"
        relations.append(
            {
                "player_index": player_index,
                "caption_index": choices[0] if unique else None,
                "candidate_caption_indices": choices,
                "status": "spatial_hypothesis" if unique else "unknown",
                "reason": reason,
            }
        )
    return {
        "schema_version": 1,
        "algorithm_version": PAIRING_ALGORITHM,
        "scope": "body_caption_geometry_only",
        "identity_verified": False,
        "ocr_performed": False,
        "config": config.to_dict(),
        "player_indices": players,
        "caption_indices": captions,
        "relations": relations,
        "caption_competition": [
            {"caption_index": index, "candidate_player_indices": backward[index]}
            for index in captions
        ],
    }
