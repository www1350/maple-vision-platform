"""Frozen source-frame appearance cues for read-only actor localization.

The detector matches a reviewed RGB crop and translates its reviewed actor box.
It does not recognize names, infer ownership, adapt its template, or recover an
invalidated ActorSelector. Correlation is a similarity score, not a calibrated
identity probability. Independent review labels never enter this module.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from .catalog import canonical_json, strict_json
from .contracts import Detection
from .local_files import publish_new, read_regular
from .recordings import _integer, _load_frame, _validated_manifest
from .scene import ImageFrame

ACTOR_CUE_ALGORITHM_VERSION = "frozen-rgb-cue-ncc-v1"
MAX_FRAME_PIXELS = 2_000_000
MAX_CUE_SIDE = 128
MIN_CUE_PIXELS = 16
MAX_FFT_PIXELS = 8_388_608
MAX_SPECIFICATION_BYTES = 64 * 1024
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_SPEC_FIELDS = {
    "schema_version",
    "kind",
    "algorithm_version",
    "source",
    "anchor",
    "config",
    "template_rgb_sha256",
}
_ANCHOR_FIELDS = {
    "sequence",
    "source_sequence",
    "timestamp_ms",
    "pts",
    "rgb_sha256",
    "actor_bbox",
    "cue_bbox",
    "reviewer",
    "subject",
}


def _bytes(value: object) -> bytes:
    return canonical_json(value).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _number(value: object, label: str, low: float, high: float, *, positive: bool = False) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not isfinite(value)
        or not low <= value <= high
        or (positive and value == 0)
    ):
        raise ValueError(f"invalid cue {label}")
    return float(value)


def _text(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 128
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError(f"invalid cue {label}")
    return value


def _box(value: object, width: int, height: int, label: str) -> tuple[int, int, int, int]:
    if (
        not isinstance(value, (tuple, list))
        or len(value) != 4
        or any(type(coordinate) is not int for coordinate in value)
    ):
        raise ValueError(f"cue {label} must contain four integer coordinates")
    x1, y1, x2, y2 = value
    if not 0 <= x1 < x2 <= width or not 0 <= y1 < y2 <= height:
        raise ValueError(f"cue {label} exceeds source dimensions or has no area")
    return x1, y1, x2, y2


def _dimensions(width: object, height: object) -> tuple[int, int]:
    w = _integer(width, "cue frame width", 1, 8192)
    h = _integer(height, "cue frame height", 1, 8192)
    if w * h > MAX_FRAME_PIXELS:
        raise ValueError("cue frame exceeds the pixel limit")
    return w, h


@dataclass(frozen=True)
class CueMatchConfig:
    min_score: float = 0.90
    peak_margin: float = 0.05
    min_texture_std: float = 3.0

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "min_score", _number(self.min_score, "min_score", 0, 1, positive=True)
        )
        object.__setattr__(
            self, "peak_margin", _number(self.peak_margin, "peak_margin", 0, 1, positive=True)
        )
        object.__setattr__(
            self,
            "min_texture_std",
            _number(self.min_texture_std, "min_texture_std", 1, 127.5),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "min_score": self.min_score,
            "peak_margin": self.peak_margin,
            "min_texture_std": self.min_texture_std,
        }

    @classmethod
    def from_dict(cls, value: object) -> CueMatchConfig:
        if (
            not isinstance(value, dict)
            or set(value) != {"schema_version", "min_score", "peak_margin", "min_texture_std"}
            or type(value["schema_version"]) is not int
            or value["schema_version"] != 1
        ):
            raise ValueError("invalid cue configuration schema or fields")
        return cls(value["min_score"], value["peak_margin"], value["min_texture_std"])


def _snapshot(recording: Path) -> tuple[dict[str, Any], bytes]:
    path = recording / "manifest.json"
    raw = read_regular(path, MAX_MANIFEST_BYTES, "cue recording manifest")
    document = strict_json(raw.decode("utf-8"))
    if not isinstance(document, dict):
        raise ValueError("cue recording manifest must be an object")
    _dimensions(document.get("width"), document.get("height"))
    manifest = _validated_manifest(recording)
    if read_regular(path, MAX_MANIFEST_BYTES, "cue recording manifest") != raw or _bytes(
        document
    ) != _bytes(manifest):
        raise ValueError("cue recording manifest changed during validation")
    return manifest, raw


def _source(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        "session_id": manifest["session_id"],
        "source_sha256": manifest["source_sha256"],
        "manifest_sha256": _sha(_bytes(manifest)),
        "width": manifest["width"],
        "height": manifest["height"],
        "frame_count": manifest["frame_count"],
        "source_start_frame": manifest.get("source_start_frame", 0),
        "timebase": manifest["timebase"],
        "video_clock": manifest.get("video_clock"),
    }


def _unchanged(recording: Path, manifest: dict[str, Any], raw: bytes) -> None:
    if read_regular(
        recording / "manifest.json", MAX_MANIFEST_BYTES, "cue recording manifest"
    ) != raw or _bytes(_validated_manifest(recording)) != _bytes(manifest):
        raise ValueError("cue recording pixels or manifest changed during construction")


def _template(frame: ImageFrame, cue: tuple[int, int, int, int], config: CueMatchConfig) -> bytes:
    x1, y1, x2, y2 = cue
    width, height = x2 - x1, y2 - y1
    if (
        not 2 <= width <= MAX_CUE_SIDE
        or not 2 <= height <= MAX_CUE_SIDE
        or width * height < MIN_CUE_PIXELS
    ):
        raise ValueError("cue template dimensions or area exceed supported bounds")
    pixels = np.frombuffer(frame.pixels, dtype=np.uint8).reshape(frame.height, frame.width, 3)
    crop = pixels[y1:y2, x1:x2].copy()
    values = crop.astype(np.float64)
    centered = values - values.mean(axis=(0, 1), keepdims=True)
    texture = float(np.sqrt(np.mean(centered * centered)))
    if texture < config.min_texture_std:
        raise ValueError("cue template has insufficient per-channel texture")
    return crop.tobytes()


def _specification(
    recording: Path, manifest: dict[str, Any], value: object
) -> tuple[dict[str, Any], bytes, CueMatchConfig]:
    if (
        not isinstance(value, dict)
        or set(value) != _SPEC_FIELDS
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["kind"] != "recording_actor_cue"
        or value["algorithm_version"] != ACTOR_CUE_ALGORITHM_VERSION
        or _bytes(value["source"]) != _bytes(_source(manifest))
    ):
        raise ValueError("cue specification source, schema or algorithm differs")
    anchor = value["anchor"]
    if not isinstance(anchor, dict) or set(anchor) != _ANCHOR_FIELDS:
        raise ValueError("invalid cue anchor fields")
    local = _integer(anchor["sequence"], "cue local sequence", 0, manifest["frame_count"] - 1)
    source_sequence = _integer(anchor["source_sequence"], "cue source sequence", 0, 2**53)
    timestamp = _integer(anchor["timestamp_ms"], "cue anchor timestamp", 0, 2**63 - 1)
    pts = anchor["pts"]
    if pts is not None:
        _integer(pts, "cue anchor PTS", -(2**63), 2**63 - 1)
    item = manifest["frames"][local]
    if (
        source_sequence != manifest.get("source_start_frame", 0) + local
        or timestamp != item["timestamp_ms"]
        or pts != item.get("pts")
        or anchor["rgb_sha256"] != item["rgb_sha256"]
    ):
        raise ValueError("cue anchor frame identity differs from recording")
    width, height = _dimensions(manifest["width"], manifest["height"])
    actor = _box(anchor["actor_bbox"], width, height, "actor_bbox")
    cue = _box(anchor["cue_bbox"], width, height, "cue_bbox")
    reviewer, subject = _text(anchor["reviewer"], "reviewer"), _text(anchor["subject"], "subject")
    config = CueMatchConfig.from_dict(value["config"])
    template = _template(_load_frame(recording, item), cue, config)
    if value["template_rgb_sha256"] != _sha(template):
        raise ValueError("cue template RGB hash differs from source crop")
    normalized = {
        "schema_version": 1,
        "kind": "recording_actor_cue",
        "algorithm_version": ACTOR_CUE_ALGORITHM_VERSION,
        "source": _source(manifest),
        "anchor": {
            "sequence": local,
            "source_sequence": source_sequence,
            "timestamp_ms": timestamp,
            "pts": pts,
            "rgb_sha256": item["rgb_sha256"],
            "actor_bbox": list(actor),
            "cue_bbox": list(cue),
            "reviewer": reviewer,
            "subject": subject,
        },
        "config": config.to_dict(),
        "template_rgb_sha256": _sha(template),
    }
    return normalized, template, config


def build_recording_actor_cue(
    recording: Path,
    *,
    source_sequence: int,
    actor_bbox: tuple[int, int, int, int],
    cue_bbox: tuple[int, int, int, int],
    reviewer: str,
    subject: str,
    config: CueMatchConfig | None = None,
) -> dict[str, Any]:
    """Build an independently reviewed, one-frame cue without writing input pixels."""
    recording = Path(recording)
    manifest, raw = _snapshot(recording)
    _integer(source_sequence, "cue source sequence", 0, 2**53)
    local = source_sequence - manifest.get("source_start_frame", 0)
    if not 0 <= local < manifest["frame_count"]:
        raise ValueError("cue anchor is outside the recording window")
    if config is not None and type(config) is not CueMatchConfig:
        raise ValueError("cue config must be CueMatchConfig")
    selected_config = config or CueMatchConfig()
    item = manifest["frames"][local]
    width, height = _dimensions(manifest["width"], manifest["height"])
    actor = _box(actor_bbox, width, height, "actor_bbox")
    cue = _box(cue_bbox, width, height, "cue_bbox")
    template = _template(_load_frame(recording, item), cue, selected_config)
    result, _, _ = _specification(
        recording,
        manifest,
        {
            "schema_version": 1,
            "kind": "recording_actor_cue",
            "algorithm_version": ACTOR_CUE_ALGORITHM_VERSION,
            "source": _source(manifest),
            "anchor": {
                "sequence": local,
                "source_sequence": source_sequence,
                "timestamp_ms": item["timestamp_ms"],
                "pts": item.get("pts"),
                "rgb_sha256": item["rgb_sha256"],
                "actor_bbox": list(actor),
                "cue_bbox": list(cue),
                "reviewer": reviewer,
                "subject": subject,
            },
            "config": selected_config.to_dict(),
            "template_rgb_sha256": _sha(template),
        },
    )
    _unchanged(recording, manifest, raw)
    return result


def create_recording_actor_cue(
    recording: Path,
    output: Path,
    *,
    source_sequence: int,
    actor_bbox: tuple[int, int, int, int],
    cue_bbox: tuple[int, int, int, int],
    reviewer: str,
    subject: str,
    config: CueMatchConfig | None = None,
) -> dict[str, Any]:
    recording, output = Path(recording), Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"actor cue already exists: {output}")
    if output.resolve().is_relative_to(recording.resolve()):
        raise ValueError("write actor cue outside the recording")
    document = build_recording_actor_cue(
        recording,
        source_sequence=source_sequence,
        actor_bbox=actor_bbox,
        cue_bbox=cue_bbox,
        reviewer=reviewer,
        subject=subject,
        config=config,
    )
    publish_new(output, _bytes(document) + b"\n", MAX_SPECIFICATION_BYTES, "actor cue")
    return document


def _patch_sums(values: NDArray[np.float64], height: int, width: int) -> NDArray[np.float64]:
    integral = np.zeros((values.shape[0] + 1, values.shape[1] + 1), dtype=np.float64)
    integral[1:, 1:] = np.cumsum(np.cumsum(values, axis=0), axis=1)
    sums = integral[height:, width:] - integral[:-height, width:]
    sums -= integral[height:, :-width]
    sums += integral[:-height, :-width]
    return sums


def _scores(
    frame: ImageFrame, template_rgb: bytes, cue_width: int, cue_height: int, min_texture_std: float
) -> NDArray[np.float64]:
    template = np.frombuffer(template_rgb, dtype=np.uint8).reshape(cue_height, cue_width, 3)
    centered = template.astype(np.float64) - template.mean(axis=(0, 1), keepdims=True)
    template_energy = float(np.sum(centered * centered))
    shape = (
        1 << (frame.height + cue_height - 2).bit_length(),
        1 << (frame.width + cue_width - 2).bit_length(),
    )
    if shape[0] * shape[1] > MAX_FFT_PIXELS:
        raise ValueError("cue correlation exceeds the bounded FFT size")
    pixels = np.frombuffer(frame.pixels, dtype=np.uint8).reshape(frame.height, frame.width, 3)
    valid_shape = (frame.height - cue_height + 1, frame.width - cue_width + 1)
    numerator = np.zeros(valid_shape, dtype=np.float64)
    energy = np.zeros(valid_shape, dtype=np.float64)
    area = cue_width * cue_height
    for channel in range(3):
        values = pixels[:, :, channel].astype(np.float64)
        sums = _patch_sums(values, cue_height, cue_width)
        energy += _patch_sums(values * values, cue_height, cue_width) - sums * sums / area
        spectrum = np.fft.rfft2(values, s=shape)
        spectrum *= np.fft.rfft2(centered[::-1, ::-1, channel], s=shape)
        correlation = np.fft.irfft2(spectrum, s=shape)
        numerator += correlation[cue_height - 1 : frame.height, cue_width - 1 : frame.width]
    valid = energy >= min_texture_std * min_texture_std * area * 3
    denominator = np.sqrt(np.maximum(energy, 0) * template_energy)
    scores = np.full(valid_shape, -1.0, dtype=np.float64)
    np.divide(numerator, denominator, out=scores, where=valid)
    np.clip(scores, -1.0, 1.0, out=scores)
    return scores


def _separate_peak(scores: NDArray[np.float64], x: int, y: int, width: int, height: int) -> float:
    # One target produces nearby translation peaks. Group only cue boxes with
    # IoU >= 0.5; a spatially separate competing peak must still pass the margin.
    competitors = scores.copy()
    left, right = max(0, x - width + 1), min(scores.shape[1], x + width)
    top, bottom = max(0, y - height + 1), min(scores.shape[0], y + height)
    overlap_x = width - np.abs(np.arange(left, right) - x)
    overlap_y = height - np.abs(np.arange(top, bottom) - y)
    overlap = overlap_y[:, None] * overlap_x[None, :]
    grouped = competitors[top:bottom, left:right]
    grouped[3 * overlap >= 2 * width * height] = -1.0
    return float(np.max(competitors))


@dataclass(frozen=True, init=False, repr=False)
class FrozenCueDetector:
    """A deterministic, immutable one-crop matcher; every call starts from pixels."""

    _template_rgb: bytes
    _metadata_json: bytes
    _width: int
    _height: int
    _anchor_sequence: int
    _anchor_timestamp_ms: int
    _anchor_rgb_sha256: str
    _cue_width: int
    _cue_height: int
    _offset: tuple[int, int, int, int]
    _config: CueMatchConfig

    def __init__(self, recording: Path, specification: Path) -> None:
        recording, specification = Path(recording), Path(specification)
        raw = read_regular(specification, MAX_SPECIFICATION_BYTES, "actor cue specification")
        value = strict_json(raw.decode("utf-8"))
        manifest, manifest_raw = _snapshot(recording)
        document, template, config = _specification(recording, manifest, value)
        _unchanged(recording, manifest, manifest_raw)
        if read_regular(specification, MAX_SPECIFICATION_BYTES, "actor cue specification") != raw:
            raise ValueError("actor cue specification changed during construction")
        anchor = document["anchor"]
        cue, actor = anchor["cue_bbox"], anchor["actor_bbox"]
        metadata = {
            "scope": "source_bound_recording_cue",
            "method": "frozen_rgb_per_channel_centered_normalized_cross_correlation",
            "algorithm_version": ACTOR_CUE_ALGORITHM_VERSION,
            "specification": document,
            "specification_sha256": _sha(_bytes(document)),
            "template_rgb_sha256": _sha(template),
            "score_semantics": "similarity_not_calibrated_identity_probability",
            "actor_box_method": "fixed_offset_from_reviewed_cue_not_body_segmentation",
            "peak_grouping": {"cue_box_iou_threshold": 0.5, "tie_order": "row_major"},
            "runtime": {"numpy": np.__version__, "float_dtype": "float64"},
            "limits": {
                "max_frame_pixels": MAX_FRAME_PIXELS,
                "max_cue_side": MAX_CUE_SIDE,
                "min_cue_pixels": MIN_CUE_PIXELS,
                "max_fft_pixels": MAX_FFT_PIXELS,
            },
        }
        fields = {
            "_template_rgb": template,
            "_metadata_json": _bytes(metadata),
            "_width": manifest["width"],
            "_height": manifest["height"],
            "_anchor_sequence": anchor["sequence"],
            "_anchor_timestamp_ms": anchor["timestamp_ms"],
            "_anchor_rgb_sha256": anchor["rgb_sha256"],
            "_cue_width": cue[2] - cue[0],
            "_cue_height": cue[3] - cue[1],
            "_offset": (actor[0] - cue[0], actor[1] - cue[1], actor[2] - cue[0], actor[3] - cue[1]),
            "_config": config,
        }
        for key, field in fields.items():
            object.__setattr__(self, key, field)

    @property
    def identity_metadata(self) -> dict[str, object]:
        """Return a detached JSON tree; caller edits cannot mutate detector identity."""
        result = strict_json(self._metadata_json.decode("utf-8"))
        assert isinstance(result, dict)
        return result

    def detect(self, frame: ImageFrame) -> tuple[Detection, ...]:
        if type(frame) is not ImageFrame:
            raise ValueError("cue detector needs an ImageFrame")
        if (frame.width, frame.height) != (self._width, self._height):
            raise ValueError("cue frame dimensions differ from source")
        if frame.sequence < self._anchor_sequence:
            return ()
        if frame.sequence == self._anchor_sequence:
            if (
                frame.timestamp_ms != self._anchor_timestamp_ms
                or _sha(frame.pixels) != self._anchor_rgb_sha256
            ):
                raise ValueError("cue anchor pixels or timestamp differ from source")
        elif frame.timestamp_ms <= self._anchor_timestamp_ms:
            raise ValueError("post-anchor cue frame does not advance source time")
        scores = _scores(
            frame,
            self._template_rgb,
            self._cue_width,
            self._cue_height,
            self._config.min_texture_std,
        )
        flat = int(np.argmax(scores))
        y, x = divmod(flat, scores.shape[1])
        best = float(scores[y, x])
        if best < self._config.min_score:
            return ()
        second = _separate_peak(scores, x, y, self._cue_width, self._cue_height)
        if best - second < self._config.peak_margin:
            return ()
        x1, y1, x2, y2 = (
            x + self._offset[0],
            y + self._offset[1],
            x + self._offset[2],
            y + self._offset[3],
        )
        if not 0 <= x1 < x2 <= frame.width or not 0 <= y1 < y2 <= frame.height:
            return ()
        return (Detection("player", (float(x1), float(y1), float(x2), float(y2)), best),)
