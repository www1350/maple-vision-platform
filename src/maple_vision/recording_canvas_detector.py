"""Opt-in, source-bound ONNX inference with a fixed native-pixel ROI canvas.

The original decoder is reused only after removing fractional canvas padding.
It therefore clips to the actual observed ROI before NMS and candidate limits.
This module never receives review labels and does not establish actor identity.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
from numpy.typing import NDArray

from .actor_cue import _snapshot, _source, _unchanged
from .catalog import canonical_json
from .contracts import Detection
from .local_files import read_regular
from .onnx_detector import Letterbox, ModelManifest, OnnxDetector, decode
from .recording_candidates import (
    CANDIDATE_CLASSES,
    MAX_CANDIDATES,
    RecordingRegionDetector,
    _model_identity,
    _region,
)
from .recording_canvas_model import load_canvas_model
from .recording_source_canvas import (
    PROJECT_CANVAS_CONTRACT,
    PROJECT_CANVAS_POSITION_CONTRACT,
    CanvasGeometry,
    PositionCanvasGeometry,
    canvas_geometry,
    canvas_input_spec,
    canvas_tensor,
    position_canvas_geometry,
    position_canvas_input_spec,
    position_canvas_tensor,
)
from .scene import ImageFrame

CANVAS_REGION_ALGORITHM = "recording-region-canvas320-onnx-v1"
POSITION_CANVAS_REGION_ALGORITHM = "recording-region-canvas320-position-onnx-v1"


def decode_canvas(
    output: NDArray[Any],
    manifest: ModelManifest,
    geometry: CanvasGeometry,
    *,
    confidence_threshold: float = 0.25,
    iou_threshold: float = 0.45,
    max_detections: int = 300,
) -> tuple[Detection, ...]:
    """Decode raw output into ROI-local coordinates, clipping before suppression."""
    if not isinstance(manifest, ModelManifest) or type(geometry) is not CanvasGeometry:
        raise ValueError("canvas decode requires an explicit model manifest and canvas geometry")
    return _decode_geometry(
        output,
        manifest,
        geometry,
        confidence_threshold=confidence_threshold,
        iou_threshold=iou_threshold,
        max_detections=max_detections,
    )


def decode_position_canvas(
    output: NDArray[Any],
    manifest: ModelManifest,
    geometry: PositionCanvasGeometry,
    *,
    confidence_threshold: float = 0.25,
    iou_threshold: float = 0.45,
    max_detections: int = 300,
) -> tuple[Detection, ...]:
    """Decode explicit position geometry without relaxing the legacy type gate."""
    if not isinstance(manifest, ModelManifest) or type(geometry) is not PositionCanvasGeometry:
        raise ValueError(
            "position decode requires an explicit model manifest and position geometry"
        )
    return _decode_geometry(
        output,
        manifest,
        geometry,
        confidence_threshold=confidence_threshold,
        iou_threshold=iou_threshold,
        max_detections=max_detections,
    )


def _decode_geometry(
    output: NDArray[Any],
    manifest: ModelManifest,
    geometry: CanvasGeometry | PositionCanvasGeometry,
    *,
    confidence_threshold: float,
    iou_threshold: float,
    max_detections: int,
) -> tuple[Detection, ...]:
    manifest.__post_init__()
    geometry.__post_init__()
    if (
        manifest.output_format != "raw_xywh"
        or (manifest.input_width, manifest.input_height) != (512, 512)
        or manifest.class_names != CANDIDATE_CLASSES
        or manifest.scope != "authorized_recordings"
    ):
        raise ValueError("canvas decoding requires a 512 raw_xywh recording candidate model")
    if (
        not isinstance(output, np.ndarray)
        or output.ndim != 3
        or output.shape[0] != 1
        or output.shape[1] != 4 + len(CANDIDATE_CLASSES)
        or output.shape[2] > 100_000
        or output.dtype.kind not in "fiu"
    ):
        raise ValueError("canvas raw output must be bounded [1, 6, predictions] numeric data")
    # Copy before modification; native output and callers' fixtures stay unchanged.
    shifted = np.array(output, dtype=np.float64, copy=True)
    shifted[0, 0, :] -= geometry.pad_left * geometry.scale_x
    shifted[0, 1, :] -= geometry.pad_top * geometry.scale_y
    transform = Letterbox(geometry.scale_x, geometry.scale_y, 0, 0, geometry.width, geometry.height)
    return decode(
        shifted,
        manifest,
        transform,
        confidence_threshold=confidence_threshold,
        iou_threshold=iou_threshold,
        max_detections=max_detections,
    )


@dataclass(frozen=True, init=False)
class RecordingCanvasDetector(RecordingRegionDetector):
    """Bind one complete source window, explicit model contract and observed ROI."""

    _uses_positions: ClassVar[bool] = False
    _canvas_geometry: CanvasGeometry | PositionCanvasGeometry
    _geometry_json: str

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
        # Ordering is intentional: unsupported source geometry cannot load a
        # native model, even if the supplied model/envelope is otherwise valid.
        recording, model, manifest = Path(recording), Path(model), Path(manifest)
        source, raw = _snapshot(recording)
        region = _region(region, source["width"], source["height"])
        geometry: CanvasGeometry | PositionCanvasGeometry
        if self._uses_positions:
            geometry = position_canvas_geometry(
                region[2] - region[0], region[3] - region[1], "center"
            )
        else:
            geometry = canvas_geometry(region[2] - region[0], region[3] - region[1])
        envelope = load_canvas_model(model, manifest)
        contract = (
            PROJECT_CANVAS_POSITION_CONTRACT if self._uses_positions else PROJECT_CANVAS_CONTRACT
        )
        if envelope.get("contract") != contract:
            raise ValueError("canvas detector adapter differs from the explicit model contract")
        envelope_hash = hashlib.sha256(
            read_regular(manifest, 64 * 1024, "recording model contract")
        ).hexdigest()
        detector = OnnxDetector(
            model,
            manifest.parent / "onnx-manifest.json",
            confidence_threshold=confidence_threshold,
            iou_threshold=iou_threshold,
        )
        if (
            detector.manifest.output_format != "raw_xywh"
            or detector.manifest.scope != "authorized_recordings"
            or detector.manifest.class_names != CANDIDATE_CLASSES
            or detector.manifest.model_sha256 != envelope["model_sha256"]
            or (detector.manifest.input_width, detector.manifest.input_height) != (512, 512)
            or detector._session.get_inputs()[0].shape != [1, 3, 512, 512]
        ):
            raise ValueError(
                "canvas inference requires the declared static raw 512 recording model"
            )
        model_identity = _model_identity(detector)
        identity = {
            "schema_version": 2 if self._uses_positions else 1,
            "algorithm_version": POSITION_CANVAS_REGION_ALGORITHM
            if self._uses_positions
            else CANVAS_REGION_ALGORITHM,
            "source": _source(source),
            "region": list(region),
            "model": model_identity,
            "input_contract": contract,
            "input_spec": position_canvas_input_spec()
            if self._uses_positions
            else canvas_input_spec(),
            "canvas_transform": geometry.to_dict(),
            "recording_model_contract": envelope,
            "recording_model_contract_sha256": envelope_hash,
            "max_candidates": MAX_CANDIDATES,
            "output_coordinates": "original_recording_pixels",
            "outside_region_observed": False,
            "identity_verified": False,
        }
        if (
            canonical_json(load_canvas_model(model, manifest)) != canonical_json(envelope)
            or hashlib.sha256(
                read_regular(manifest, 64 * 1024, "recording model contract")
            ).hexdigest()
            != envelope_hash
        ):
            raise ValueError("canvas model bundle changed while loading its native session")
        _unchanged(recording, source, raw)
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
        object.__setattr__(self, "_canvas_geometry", geometry)
        object.__setattr__(self, "_geometry_json", canonical_json(geometry.to_dict()))

    def _check_model(self) -> None:
        super()._check_model()
        if canonical_json(self._canvas_geometry.to_dict()) != self._geometry_json:
            raise ValueError("canvas model geometry changed")

    def detect(self, frame: ImageFrame) -> tuple[Detection, ...]:
        self._check_model()
        if not isinstance(frame, ImageFrame):
            raise ValueError("canvas inference requires a bound recording frame")
        frame.__post_init__()
        if (
            (frame.width, frame.height) != self._size
            or not 0 <= frame.sequence < len(self._frames)
            or (frame.timestamp_ms, hashlib.sha256(frame.pixels).hexdigest())
            != self._frames[frame.sequence]
        ):
            raise ValueError("canvas inference frame differs from the bound recording")
        left, top, right, bottom = self._region
        crop = ImageFrame(
            frame.sequence,
            frame.timestamp_ms,
            right - left,
            bottom - top,
            frame.to_image().crop(self._region).tobytes(),
        )
        geometry: CanvasGeometry | PositionCanvasGeometry
        if self._uses_positions:
            tensor, geometry = position_canvas_tensor(crop, "center")
        else:
            tensor, geometry = canvas_tensor(crop)
        if geometry != self._canvas_geometry:
            raise ValueError("canvas frame geometry differs from its model identity")
        # Deliberately bypass detect(): it would perform the legacy crop-fit
        # preprocessing and NMS in the canvas domain. One session, one raw call.
        outputs = self._detector._session.run(None, {self._detector._input_name: tensor})
        if len(outputs) != 1:
            raise ValueError("canvas inference requires exactly one raw output")
        if isinstance(geometry, PositionCanvasGeometry):
            predictions = decode_position_canvas(
                np.asarray(outputs[0]),
                self._detector.manifest,
                geometry,
                confidence_threshold=self._detector.confidence_threshold,
                iou_threshold=self._detector.iou_threshold,
            )
        else:
            predictions = decode_canvas(
                np.asarray(outputs[0]),
                self._detector.manifest,
                geometry,
                confidence_threshold=self._detector.confidence_threshold,
                iou_threshold=self._detector.iou_threshold,
            )
        if len(predictions) > MAX_CANDIDATES:
            raise ValueError("canvas candidate count exceeds the recording observation budget")
        self._check_model()
        return tuple(
            Detection(
                item.class_id,
                (
                    item.bbox[0] + left,
                    item.bbox[1] + top,
                    item.bbox[2] + left,
                    item.bbox[3] + top,
                ),
                item.confidence,
            )
            for item in predictions
        )


class RecordingPositionCanvasDetector(RecordingCanvasDetector):
    """Explicit position-trained model adapter; deployment uses center once."""

    _uses_positions: ClassVar[bool] = True
