"""Source-bound, original-feature optical flow for read-only actor hypotheses.

Only points found inside one reviewed actor box are seeded. A point that is
rejected is never replaced; loss is terminal. Correspondence and retained-point
fractions do not establish an actor's identity, ownership or actionability.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass, fields, replace
from math import isfinite
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from .actor_cue import (
    MAX_FRAME_PIXELS,
    MAX_SPECIFICATION_BYTES,
    _box,
    _bytes,
    _dimensions,
    _sha,
    _snapshot,
    _source,
    _text,
    _unchanged,
)
from .catalog import strict_json
from .contracts import Detection
from .local_files import publish_new, read_regular
from .recordings import _integer, _load_frame
from .scene import ImageFrame

ACTOR_FLOW_ALGORITHM_VERSION = "frozen-origin-lk-v1"
MAX_FEATURES = 128
_SPEC_FIELDS = {
    "schema_version",
    "kind",
    "algorithm_version",
    "source",
    "anchor",
    "config",
    "seed_count",
    "seed_points_sha256",
}
_ANCHOR_FIELDS = {
    "sequence",
    "source_sequence",
    "timestamp_ms",
    "pts",
    "rgb_sha256",
    "actor_bbox",
    "reviewer",
    "subject",
}


def _number(value: object, name: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError(f"invalid actor flow {name}")
    try:
        result = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"invalid actor flow {name}") from exc
    if not isfinite(result) or not low <= result <= high:
        raise ValueError(f"invalid actor flow {name}")
    return result


@dataclass(frozen=True)
class ActorFlowConfig:
    max_features: int = 64
    quality_level: float = 0.01
    min_distance: float = 2.0
    block_size: int = 3
    window_size: int = 15
    pyramid_levels: int = 2
    max_iterations: int = 30
    epsilon: float = 0.01
    min_eigenvalue: float = 0.0001
    min_points: int = 6
    min_retained_fraction: float = 0.5
    max_forward_backward_error: float = 1.0
    max_patch_error: float = 25.0
    max_translation_residual: float = 1.5
    min_spread_fraction: float = 0.2
    max_step_pixels: float = 32.0
    max_frame_gap_ms: int = 100

    def __post_init__(self) -> None:
        integers = {
            "max_features": (3, MAX_FEATURES),
            "block_size": (3, 15),
            "window_size": (3, 63),
            "pyramid_levels": (0, 4),
            "max_iterations": (1, 100),
            "min_points": (3, MAX_FEATURES),
            "max_frame_gap_ms": (1, 60000),
        }
        for name, (low, high) in integers.items():
            _integer(getattr(self, name), f"actor flow {name}", low, high)
        if self.block_size % 2 != 1 or self.window_size % 2 != 1:
            raise ValueError("actor flow block_size and window_size must be odd")
        if self.min_points > self.max_features:
            raise ValueError("actor flow min_points exceeds max_features")
        numbers = {
            "quality_level": (1e-6, 1.0),
            "min_distance": (0.5, 128.0),
            "epsilon": (1e-6, 1.0),
            "min_eigenvalue": (1e-8, 1.0),
            "min_retained_fraction": (1e-6, 1.0),
            "max_forward_backward_error": (0.01, 16.0),
            "max_patch_error": (0.01, 255.0),
            "max_translation_residual": (0.01, 32.0),
            "min_spread_fraction": (1e-6, 1.0),
            "max_step_pixels": (0.01, 512.0),
        }
        for name, (float_low, float_high) in numbers.items():
            object.__setattr__(
                self, name, _number(getattr(self, name), name, float_low, float_high)
            )

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            **{field.name: getattr(self, field.name) for field in fields(self)},
        }

    @classmethod
    def from_dict(cls, value: object) -> ActorFlowConfig:
        names = {field.name for field in fields(cls)}
        if (
            not isinstance(value, dict)
            or set(value) != names | {"schema_version"}
            or type(value["schema_version"]) is not int
            or value["schema_version"] != 1
        ):
            raise ValueError("invalid actor flow configuration schema or fields")
        return cls(**{name: value[name] for name in names})


def _opencv() -> Any:
    try:
        return importlib.import_module("cv2")
    except ImportError as exc:
        raise ValueError(
            "actor flow needs optional OpenCV; install maple-vision-platform[video]"
        ) from exc


def _runtime(cv2: Any) -> dict[str, object]:
    return {
        "opencv": str(cv2.__version__),
        "opencv_build_sha256": _sha(cv2.getBuildInformation().encode("utf-8")),
        "opencv_threads": int(cv2.getNumThreads()),
        "opencv_optimized": bool(cv2.useOptimized()),
        "opencv_opencl": bool(cv2.ocl.useOpenCL()),
        "numpy": np.__version__,
        "point_dtype": "float32",
        "identity_point_encoding": "little_endian_float32_xy_row_major",
        "translation_dtype": "float64",
    }


def _gray(frame: ImageFrame, cv2: Any) -> bytes:
    rgb = np.frombuffer(frame.pixels, dtype=np.uint8).reshape(frame.height, frame.width, 3)
    return bytes(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).tobytes())


def _points(raw: bytes) -> NDArray[np.float32]:
    return np.frombuffer(raw, dtype="<f4").astype(np.float32).reshape(-1, 2)


def _point_bytes(points: NDArray[np.float32]) -> bytes:
    return points.astype("<f4").tobytes()


def _seeds(
    frame: ImageFrame, actor: tuple[int, int, int, int], config: ActorFlowConfig, cv2: Any
) -> tuple[bytes, bytes, int]:
    gray = _gray(frame, cv2)
    mask = np.zeros((frame.height, frame.width), dtype=np.uint8)
    x1, y1, x2, y2 = actor
    mask[y1:y2, x1:x2] = 255
    found = cv2.goodFeaturesToTrack(
        np.frombuffer(gray, dtype=np.uint8).reshape(frame.height, frame.width),
        maxCorners=config.max_features,
        qualityLevel=config.quality_level,
        minDistance=config.min_distance,
        mask=mask,
        blockSize=config.block_size,
        useHarrisDetector=False,
    )
    if found is None:
        return gray, b"", 0
    points = np.asarray(found, dtype=np.float32).reshape(-1, 2)
    if (
        len(points) > config.max_features
        or not np.isfinite(points).all()
        or not ((points[:, 0] >= x1) & (points[:, 0] < x2)).all()
        or not ((points[:, 1] >= y1) & (points[:, 1] < y2)).all()
    ):
        raise ValueError("OpenCV returned invalid actor flow seed points")
    # Canonical source feature IDs do not depend on OpenCV's output ordering.
    points = points[np.lexsort((points[:, 0], points[:, 1]))]
    return gray, _point_bytes(points), len(points)


def _specification(
    recording: Path, manifest: dict[str, Any], value: object, cv2: Any
) -> tuple[dict[str, Any], bytes, bytes, ActorFlowConfig]:
    if (
        not isinstance(value, dict)
        or set(value) != _SPEC_FIELDS
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["kind"] != "recording_actor_flow"
        or value["algorithm_version"] != ACTOR_FLOW_ALGORITHM_VERSION
        or _bytes(value["source"]) != _bytes(_source(manifest))
    ):
        raise ValueError("actor flow specification source, schema or algorithm differs")
    anchor = value["anchor"]
    if not isinstance(anchor, dict) or set(anchor) != _ANCHOR_FIELDS:
        raise ValueError("invalid actor flow anchor fields")
    local = _integer(anchor["sequence"], "flow local sequence", 0, manifest["frame_count"] - 1)
    source_sequence = _integer(anchor["source_sequence"], "flow source sequence", 0, 2**53)
    timestamp = _integer(anchor["timestamp_ms"], "flow anchor timestamp", 0, 2**63 - 1)
    pts = anchor["pts"]
    if pts is not None:
        _integer(pts, "flow anchor PTS", -(2**63), 2**63 - 1)
    item = manifest["frames"][local]
    if (
        source_sequence != manifest.get("source_start_frame", 0) + local
        or timestamp != item["timestamp_ms"]
        or pts != item.get("pts")
        or anchor["rgb_sha256"] != item["rgb_sha256"]
    ):
        raise ValueError("actor flow anchor frame identity differs from recording")
    width, height = _dimensions(manifest["width"], manifest["height"])
    actor = _box(anchor["actor_bbox"], width, height, "actor_bbox")
    reviewer = _text(anchor["reviewer"], "reviewer")
    subject = _text(anchor["subject"], "subject")
    config = ActorFlowConfig.from_dict(value["config"])
    gray, seeds, count = _seeds(_load_frame(recording, item), actor, config, cv2)
    _integer(value["seed_count"], "flow seed count", 0, config.max_features)
    if value["seed_count"] != count or value["seed_points_sha256"] != _sha(seeds):
        raise ValueError("actor flow seed identity differs from the source calibration")
    result = {
        "schema_version": 1,
        "kind": "recording_actor_flow",
        "algorithm_version": ACTOR_FLOW_ALGORITHM_VERSION,
        "source": _source(manifest),
        "anchor": {
            "sequence": local,
            "source_sequence": source_sequence,
            "timestamp_ms": timestamp,
            "pts": pts,
            "rgb_sha256": item["rgb_sha256"],
            "actor_bbox": list(actor),
            "reviewer": reviewer,
            "subject": subject,
        },
        "config": config.to_dict(),
        "seed_count": count,
        "seed_points_sha256": _sha(seeds),
    }
    return result, gray, seeds, config


def build_recording_actor_flow(
    recording: Path,
    *,
    source_sequence: int,
    actor_bbox: tuple[int, int, int, int],
    reviewer: str,
    subject: str,
    config: ActorFlowConfig | None = None,
) -> dict[str, Any]:
    """Bind a source calibration, retaining insufficient texture as a quality failure."""
    recording = Path(recording)
    manifest, manifest_raw = _snapshot(recording)
    _integer(source_sequence, "flow source sequence", 0, 2**53)
    local = source_sequence - manifest.get("source_start_frame", 0)
    if not 0 <= local < manifest["frame_count"]:
        raise ValueError("actor flow anchor is outside the recording window")
    if config is not None and type(config) is not ActorFlowConfig:
        raise ValueError("actor flow config must be ActorFlowConfig")
    selected_config = config or ActorFlowConfig()
    actor = _box(actor_bbox, manifest["width"], manifest["height"], "actor_bbox")
    cv2 = _opencv()
    runtime = _bytes(_runtime(cv2))
    item = manifest["frames"][local]
    _, seeds, count = _seeds(_load_frame(recording, item), actor, selected_config, cv2)
    document, _, _, _ = _specification(
        recording,
        manifest,
        {
            "schema_version": 1,
            "kind": "recording_actor_flow",
            "algorithm_version": ACTOR_FLOW_ALGORITHM_VERSION,
            "source": _source(manifest),
            "anchor": {
                "sequence": local,
                "source_sequence": source_sequence,
                "timestamp_ms": item["timestamp_ms"],
                "pts": item.get("pts"),
                "rgb_sha256": item["rgb_sha256"],
                "actor_bbox": list(actor),
                "reviewer": reviewer,
                "subject": subject,
            },
            "config": selected_config.to_dict(),
            "seed_count": count,
            "seed_points_sha256": _sha(seeds),
        },
        cv2,
    )
    _unchanged(recording, manifest, manifest_raw)
    if _bytes(_runtime(cv2)) != runtime:
        raise ValueError("OpenCV runtime changed while constructing actor flow calibration")
    return document


def create_recording_actor_flow(
    recording: Path,
    output: Path,
    *,
    source_sequence: int,
    actor_bbox: tuple[int, int, int, int],
    reviewer: str,
    subject: str,
    config: ActorFlowConfig | None = None,
) -> dict[str, Any]:
    recording, output = Path(recording), Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"actor flow calibration already exists: {output}")
    if output.resolve().is_relative_to(recording.resolve()):
        raise ValueError("write actor flow calibration outside the recording")
    document = build_recording_actor_flow(
        recording,
        source_sequence=source_sequence,
        actor_bbox=actor_bbox,
        reviewer=reviewer,
        subject=subject,
        config=config,
    )
    publish_new(output, _bytes(document) + b"\n", MAX_SPECIFICATION_BYTES, "actor flow calibration")
    return document


@dataclass(frozen=True)
class _FlowState:
    status: str = "waiting"
    reason: str = "awaiting_anchor"
    last_sequence: int | None = None
    last_timestamp_ms: int | None = None
    previous_gray: bytes | None = None
    point_ids: tuple[int, ...] = ()
    point_bytes: bytes = b""
    translation: tuple[float, float] | None = None
    quality_json: bytes = b"{}"
    first_failure_json: bytes | None = None


@dataclass(frozen=True, init=False, repr=False, eq=False)
class ActorFlowDetector:
    """One sequential, non-recovering original-feature tracking session.

    Static identity and runtime storage use immutable values. Fresh instances
    must be used for each tracking/reinference pass; even pre-anchor calls consume
    an instance. The corner mask bounds feature centers, not LK's image support.
    """

    _cv2: Any
    _metadata_json: bytes
    _runtime_json: bytes
    _width: int
    _height: int
    _source_start: int
    _anchor_sequence: int
    _anchor_timestamp_ms: int
    _anchor_rgb_sha256: str
    _anchor_gray: bytes
    _actor_bbox: tuple[int, int, int, int]
    _seed_bytes: bytes
    _seed_count: int
    _config: ActorFlowConfig
    _state: _FlowState
    _fresh: bool

    def __init__(self, recording: Path, specification: Path) -> None:
        recording, specification = Path(recording), Path(specification)
        raw = read_regular(specification, MAX_SPECIFICATION_BYTES, "actor flow specification")
        value = strict_json(raw.decode("utf-8"))
        manifest, manifest_raw = _snapshot(recording)
        cv2 = _opencv()
        runtime = _runtime(cv2)
        document, gray, seeds, config = _specification(recording, manifest, value, cv2)
        _unchanged(recording, manifest, manifest_raw)
        if read_regular(specification, MAX_SPECIFICATION_BYTES, "actor flow specification") != raw:
            raise ValueError("actor flow specification changed during construction")
        if _bytes(runtime) != _bytes(_runtime(cv2)):
            raise ValueError("OpenCV runtime changed while constructing actor flow detector")
        anchor = document["anchor"]
        metadata = {
            "scope": "source_bound_recording_flow",
            "method": "original_shi_tomasi_features_forward_backward_pyramidal_lucas_kanade",
            "algorithm_version": ACTOR_FLOW_ALGORITHM_VERSION,
            "specification": document,
            "specification_sha256": _sha(_bytes(document)),
            "seed_count": document["seed_count"],
            "seed_points_sha256": _sha(seeds),
            "seed_order": "y_then_x",
            "corner_mask_scope": "feature_centers_only; LK_windows_and_pyramids_read_surroundings",
            "score_semantics": "retained_original_feature_fraction_not_identity_probability",
            "actor_box_method": "source_box_plus_median_original_feature_displacement",
            "feature_replenishment": False,
            "automatic_reidentification": False,
            "failure_recovery": False,
            "opencv_lk_flags": 0,
            "patch_error_semantics": "mean_L1; read_only_for_status_1_in_both_directions",
            "consensus": "Euclidean_residual_about_componentwise_median; no_refit_or_interpolation",
            "runtime": runtime,
            "limits": {"max_frame_pixels": MAX_FRAME_PIXELS, "max_features": MAX_FEATURES},
        }
        values = {
            "_cv2": cv2,
            "_metadata_json": _bytes(metadata),
            "_runtime_json": _bytes(runtime),
            "_width": manifest["width"],
            "_height": manifest["height"],
            "_source_start": manifest.get("source_start_frame", 0),
            "_anchor_sequence": anchor["sequence"],
            "_anchor_timestamp_ms": anchor["timestamp_ms"],
            "_anchor_rgb_sha256": anchor["rgb_sha256"],
            "_anchor_gray": gray,
            "_actor_bbox": tuple(anchor["actor_bbox"]),
            "_seed_bytes": seeds,
            "_seed_count": document["seed_count"],
            "_config": config,
            "_state": _FlowState(),
            "_fresh": True,
        }
        for name, value in values.items():
            object.__setattr__(self, name, value)

    @property
    def identity_metadata(self) -> dict[str, object]:
        result = strict_json(self._metadata_json.decode("utf-8"))
        assert isinstance(result, dict)
        return result

    @property
    def is_fresh(self) -> bool:
        return self._fresh

    @property
    def diagnostic_state(self) -> dict[str, object]:
        state = self._state
        return {
            "schema_version": 1,
            "algorithm_version": ACTOR_FLOW_ALGORITHM_VERSION,
            "status": state.status,
            "reason": state.reason,
            "last_sequence": state.last_sequence,
            "last_source_sequence": (
                self._source_start + state.last_sequence
                if state.last_sequence is not None
                else None
            ),
            "last_timestamp_ms": state.last_timestamp_ms,
            "seed_count": self._seed_count,
            "active_points": len(state.point_ids),
            "retained_fraction": len(state.point_ids) / self._seed_count
            if self._seed_count
            else 0.0,
            "translation": list(state.translation) if state.translation is not None else None,
            "last_quality": strict_json(state.quality_json.decode("utf-8")),
            "first_failure": (
                strict_json(state.first_failure_json.decode("utf-8"))
                if state.first_failure_json is not None
                else None
            ),
        }

    def _invalidate(
        self, frame: ImageFrame | None, reason: str, quality: dict[str, object] | None = None
    ) -> tuple[Detection, ...]:
        if self._state.first_failure_json is not None:
            return ()
        failure = {
            "sequence": frame.sequence if frame is not None else None,
            "source_sequence": self._source_start + frame.sequence if frame is not None else None,
            "timestamp_ms": frame.timestamp_ms if frame is not None else None,
            "reason": reason,
        }
        object.__setattr__(
            self,
            "_state",
            _FlowState(
                status="invalidated",
                reason=reason,
                last_sequence=frame.sequence if frame is not None else self._state.last_sequence,
                last_timestamp_ms=(
                    frame.timestamp_ms if frame is not None else self._state.last_timestamp_ms
                ),
                quality_json=_bytes(quality or {}),
                first_failure_json=_bytes(failure),
            ),
        )
        return ()

    def _spread(self, points: NDArray[np.float32]) -> bool:
        if len(points) < self._config.min_points:
            return False
        extent = np.ptp(points.astype(np.float64), axis=0)
        x1, y1, x2, y2 = self._actor_bbox
        return bool(
            extent[0] >= (x2 - x1) * self._config.min_spread_fraction
            and extent[1] >= (y2 - y1) * self._config.min_spread_fraction
        )

    def _flow(
        self, previous: NDArray[np.uint8], current: NDArray[np.uint8], points: NDArray[np.float32]
    ) -> tuple[NDArray[np.float32], NDArray[np.int64]]:
        """Return finite in-frame candidates whose defined L1 error passes."""
        cfg = self._config
        result, status, error = self._cv2.calcOpticalFlowPyrLK(
            previous,
            current,
            points.reshape(-1, 1, 2),
            None,
            winSize=(cfg.window_size, cfg.window_size),
            maxLevel=cfg.pyramid_levels,
            criteria=(
                self._cv2.TERM_CRITERIA_EPS | self._cv2.TERM_CRITERIA_COUNT,
                cfg.max_iterations,
                cfg.epsilon,
            ),
            flags=0,
            minEigThreshold=cfg.min_eigenvalue,
        )
        if result is None or status is None or error is None:
            return np.empty((0, 2), dtype=np.float32), np.empty(0, dtype=np.int64)
        next_points = np.asarray(result, dtype=np.float32).reshape(-1, 2)
        statuses = np.asarray(status).reshape(-1)
        errors = np.asarray(error).reshape(-1)
        if (
            len(next_points) != len(points)
            or len(statuses) != len(points)
            or len(errors) != len(points)
        ):
            raise ValueError("invalid OpenCV actor flow result dimensions")
        # status=0 has undefined error/coordinates: do not interpret those entries.
        indices = np.flatnonzero(statuses == 1).astype(np.int64)
        selected, defined_errors = next_points[indices], errors[indices]
        valid = (
            np.isfinite(selected).all(axis=1)
            & np.isfinite(defined_errors)
            & (defined_errors >= 0)
            & (defined_errors <= cfg.max_patch_error)
            & (selected[:, 0] >= 0)
            & (selected[:, 0] < self._width)
            & (selected[:, 1] >= 0)
            & (selected[:, 1] < self._height)
        )
        return selected[valid], indices[valid]

    def detect(self, frame: ImageFrame) -> tuple[Detection, ...]:
        object.__setattr__(self, "_fresh", False)
        if type(frame) is not ImageFrame:
            self._invalidate(None, "invalid_frame_type")
            raise ValueError("actor flow detector needs an ImageFrame")
        if (frame.width, frame.height) != (self._width, self._height):
            self._invalidate(frame, "frame_dimensions_changed")
            raise ValueError("actor flow frame dimensions differ from source")
        if self._state.status == "invalidated":
            return ()
        if _bytes(_runtime(self._cv2)) != self._runtime_json:
            self._invalidate(frame, "runtime_changed")
            raise ValueError("OpenCV runtime changed during actor flow session")
        if self._state.status == "waiting":
            if frame.sequence < self._anchor_sequence:
                object.__setattr__(
                    self,
                    "_state",
                    replace(
                        self._state,
                        last_sequence=frame.sequence,
                        last_timestamp_ms=frame.timestamp_ms,
                    ),
                )
                return ()
            if frame.sequence > self._anchor_sequence:
                return self._invalidate(frame, "anchor_not_observed")
            if (
                frame.timestamp_ms != self._anchor_timestamp_ms
                or _sha(frame.pixels) != self._anchor_rgb_sha256
            ):
                self._invalidate(frame, "anchor_identity_changed")
                raise ValueError("actor flow anchor pixels or timestamp differ from source")
            if self._seed_count < self._config.min_points:
                return self._invalidate(frame, "insufficient_anchor_features")
            if not self._spread(_points(self._seed_bytes)):
                return self._invalidate(frame, "insufficient_anchor_spread")
            object.__setattr__(
                self,
                "_state",
                _FlowState(
                    status="tracking",
                    reason="anchor_initialized",
                    last_sequence=frame.sequence,
                    last_timestamp_ms=frame.timestamp_ms,
                    previous_gray=self._anchor_gray,
                    point_ids=tuple(range(self._seed_count)),
                    point_bytes=self._seed_bytes,
                    translation=(0.0, 0.0),
                    quality_json=_bytes(
                        {
                            "forward_backward_points": self._seed_count,
                            "consensus_points": self._seed_count,
                        }
                    ),
                ),
            )
            x1, y1, x2, y2 = self._actor_bbox
            return (Detection("player", (float(x1), float(y1), float(x2), float(y2)), 1.0),)
        state = self._state
        assert state.last_sequence is not None and state.last_timestamp_ms is not None
        if frame.sequence != state.last_sequence + 1:
            return self._invalidate(frame, "nonconsecutive_frame")
        gap = frame.timestamp_ms - state.last_timestamp_ms
        if gap <= 0:
            return self._invalidate(frame, "nonincreasing_timestamp")
        if gap > self._config.max_frame_gap_ms:
            return self._invalidate(frame, "frame_gap_exceeded")
        assert state.previous_gray is not None and state.translation is not None
        try:
            current_bytes = _gray(frame, self._cv2)
            previous = np.frombuffer(state.previous_gray, dtype=np.uint8).reshape(
                self._height, self._width
            )
            current = np.frombuffer(current_bytes, dtype=np.uint8).reshape(
                self._height, self._width
            )
            previous_points = _points(state.point_bytes)
            forward, forward_indices = self._flow(previous, current, previous_points)
            if not len(forward):
                return self._invalidate(
                    frame, "insufficient_forward_features", {"forward_points": 0}
                )
            backward, back_indices = self._flow(current, previous, forward)
        except (self._cv2.error, ValueError) as exc:
            self._invalidate(frame, "optical_flow_error")
            raise ValueError("OpenCV actor flow failed") from exc
        distances = np.linalg.norm(
            backward.astype(np.float64) - previous_points[forward_indices[back_indices]], axis=1
        )
        kept = back_indices[distances <= self._config.max_forward_backward_error]
        current_points = forward[kept]
        ids = np.asarray(state.point_ids, dtype=np.int64)[forward_indices[kept]]
        quality: dict[str, object] = {
            "previous_points": len(previous_points),
            "forward_points": len(forward),
            "backward_points": len(backward),
            "forward_backward_points": len(current_points),
        }
        if len(current_points) < self._config.min_points:
            return self._invalidate(frame, "insufficient_forward_backward_features", quality)
        displacement = current_points.astype(np.float64) - _points(self._seed_bytes)[ids].astype(
            np.float64
        )
        translation = np.median(displacement, axis=0)
        residuals = np.linalg.norm(displacement - translation, axis=1)
        consistent = residuals <= self._config.max_translation_residual
        current_points, ids = current_points[consistent], ids[consistent]
        retained = len(current_points) / self._seed_count
        quality.update({"consensus_points": len(current_points), "retained_fraction": retained})
        if len(current_points) < self._config.min_points:
            return self._invalidate(frame, "insufficient_consensus_features", quality)
        if retained < self._config.min_retained_fraction:
            return self._invalidate(frame, "insufficient_retained_fraction", quality)
        if not self._spread(current_points):
            return self._invalidate(frame, "insufficient_feature_spread", quality)
        step = float(np.linalg.norm(translation - np.asarray(state.translation)))
        quality["step_pixels"] = step
        if step > self._config.max_step_pixels:
            return self._invalidate(frame, "excessive_translation_step", quality)
        dx, dy = float(translation[0]), float(translation[1])
        x1, y1, x2, y2 = self._actor_bbox
        bbox = (x1 + dx, y1 + dy, x2 + dx, y2 + dy)
        if not 0 <= bbox[0] < bbox[2] <= self._width or not 0 <= bbox[1] < bbox[3] <= self._height:
            return self._invalidate(frame, "projected_actor_out_of_bounds", quality)
        object.__setattr__(
            self,
            "_state",
            _FlowState(
                status="tracking",
                reason="tracked_original_features",
                last_sequence=frame.sequence,
                last_timestamp_ms=frame.timestamp_ms,
                previous_gray=current_bytes,
                point_ids=tuple(int(i) for i in ids),
                point_bytes=_point_bytes(current_points),
                translation=(dx, dy),
                quality_json=_bytes(quality),
            ),
        )
        return (Detection("player", bbox, retained),)
