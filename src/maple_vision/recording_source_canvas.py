"""Fixed source-pixel canvas for the opt-in recording input contract.

The input frame is the already reviewed ROI, not a resized canonical image and
not an invitation to read adjacent source pixels. No model dependency is loaded
by this module. The historical project-PIL preprocessing remains unchanged.
"""

import re
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from .scene import ImageFrame

PROJECT_CANVAS_CONTRACT = "project_canvas320_v1"
SOURCE_CANVAS_SIZE = 320
MODEL_INPUT_SIZE = 512
PROJECT_CANVAS_POSITION_CONTRACT = "project_canvas320_position_v1"
POSITION_SLOTS = ("center", "nw", "ne", "sw", "se")
MAX_POSITION_OFFSET = 32


def canvas_input_spec() -> dict[str, Any]:
    """Return a detached, fixed specification; these are not tunable parameters."""
    return {
        "schema_version": 1,
        "kind": "recording_source_canvas_input_contract",
        "contract": PROJECT_CANVAS_CONTRACT,
        "source_canvas_width": SOURCE_CANVAS_SIZE,
        "source_canvas_height": SOURCE_CANVAS_SIZE,
        "source_pixel_scale": [1, 1],
        "placement": "center_floor_left_top_remainder_right_bottom",
        "padding_rgb": [114, 114, 114],
        "padding_source": "synthetic_constant_only",
        "outside_region_observed": False,
        "oversize_policy": "reject_before_allocation_or_model_load",
        "model_input_width": MODEL_INPUT_SIZE,
        "model_input_height": MODEL_INPUT_SIZE,
        "resize": "pillow_bilinear_once",
        "effective_scale_numerator": 8,
        "effective_scale_denominator": 5,
        "color_order": "RGB",
        "tensor_layout": "contiguous_NCHW",
        "tensor_dtype": "float32",
        "normalization": "numpy_float32_divide_float32_255",
        "supported_output_format": "raw_xywh",
        "end2end_outputs_supported": False,
        "box_coordinates": "continuous_xyxy_source_pixels",
        "decode_order": [
            "validate_raw_shape_and_prediction_bound",
            "subtract_effective_canvas_padding_in_float64",
            "inverse_scale",
            "clip_to_reviewed_roi",
            "discard_zero_area",
            "class_aware_nms",
            "add_original_region_origin",
        ],
        "label_source": "immutable_original_integer_annotations",
    }


@dataclass(frozen=True)
class CanvasGeometry:
    """The sole geometry for a native-size ROI; no independently mutable padding."""

    width: int
    height: int

    def __post_init__(self) -> None:
        if any(
            type(value) is not int or not 1 <= value <= 320 for value in (self.width, self.height)
        ):
            raise ValueError("canvas ROI width and height must be integers in [1, 320]")

    @property
    def pad_left(self) -> int:
        return (SOURCE_CANVAS_SIZE - self.width) // 2

    @property
    def pad_top(self) -> int:
        return (SOURCE_CANVAS_SIZE - self.height) // 2

    @property
    def pad_right(self) -> int:
        return SOURCE_CANVAS_SIZE - self.width - self.pad_left

    @property
    def pad_bottom(self) -> int:
        return SOURCE_CANVAS_SIZE - self.height - self.pad_top

    @property
    def scale_x(self) -> float:
        return 8 / 5

    @property
    def scale_y(self) -> float:
        return 8 / 5

    def to_dict(self) -> dict[str, Any]:
        """Describe native-pixel padding and its fractional model-pixel image."""
        self.__post_init__()
        content = [
            self.pad_left,
            self.pad_top,
            self.pad_left + self.width,
            self.pad_top + self.height,
        ]
        return {
            "original_width": self.width,
            "original_height": self.height,
            "canvas_width": SOURCE_CANVAS_SIZE,
            "canvas_height": SOURCE_CANVAS_SIZE,
            "model_width": MODEL_INPUT_SIZE,
            "model_height": MODEL_INPUT_SIZE,
            "pad_left": self.pad_left,
            "pad_top": self.pad_top,
            "pad_right": self.pad_right,
            "pad_bottom": self.pad_bottom,
            "content_rect": content,
            "model_content_rect": [value * self.scale_x for value in content],
            "effective_pad_x": self.pad_left * self.scale_x,
            "effective_pad_y": self.pad_top * self.scale_y,
            "scale_numerator": 8,
            "scale_denominator": 5,
            "scale_x": self.scale_x,
            "scale_y": self.scale_y,
            "outside_region_observed": False,
        }


def canvas_geometry(width: int, height: int) -> CanvasGeometry:
    """Reject unsupported dimensions before any canvas allocation or model load."""
    return CanvasGeometry(width, height)


def source_canvas_rgb(frame: ImageFrame) -> NDArray[np.uint8]:
    """Paste one validated RGB ROI at 1:1 source pixels onto a 320 square."""
    if type(frame) is not ImageFrame:
        raise ValueError("canvas pixels require an ImageFrame")
    geometry = canvas_geometry(frame.width, frame.height)
    frame.__post_init__()
    image = Image.new("RGB", (SOURCE_CANVAS_SIZE, SOURCE_CANVAS_SIZE), (114, 114, 114))
    image.paste(frame.to_image(), (geometry.pad_left, geometry.pad_top))
    return np.asarray(image, dtype=np.uint8)


def canvas_model_rgb(frame: ImageFrame) -> NDArray[np.uint8]:
    """Perform exactly one BILINEAR resize, from the 320 canvas to 512 RGB."""
    canvas = source_canvas_rgb(frame)
    image = Image.fromarray(canvas).resize(
        (MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), Image.Resampling.BILINEAR
    )
    return np.asarray(image, dtype=np.uint8)


def canvas_tensor(frame: ImageFrame) -> tuple[NDArray[np.float32], CanvasGeometry]:
    """Return the fixed RGB tensor and native ROI geometry without running a model."""
    rgb = canvas_model_rgb(frame)
    tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=np.float32)
    tensor /= np.float32(255)
    return tensor, canvas_geometry(frame.width, frame.height)


def position_canvas_input_spec() -> dict[str, Any]:
    """Describe a finite training placement policy without changing the old spec."""
    return {
        **canvas_input_spec(),
        "schema_version": 2,
        "contract": PROJECT_CANVAS_POSITION_CONTRACT,
        "placement": "finite_native_padding_five_slots_v1",
        "max_offset_source_px": MAX_POSITION_OFFSET,
        "position_slots": list(POSITION_SLOTS),
        "slot_order_version": "canvas-position-five-v1",
        "train_sampling": "one_variant_per_base_per_epoch_v1",
        "slot_schedule": "(epoch_zero_based+int(base_sample_id[:8],16)%5)%5",
        "validation_placement": "center",
        "inference_placement": "center",
        "base_loader_order": "unchanged_center_sample_filenames_sorted",
        "duplicate_slots": "retain_schedule_report_distinct_transforms_and_rgb",
    }


def position_slot(base_sample_id: str, epoch_zero_based: int) -> str:
    """Select one slot independently of labels, loader ordering and Python hash."""
    if not isinstance(base_sample_id, str) or re.fullmatch(r"[0-9a-f]{64}", base_sample_id) is None:
        raise ValueError("position base sample ID must be a lowercase SHA-256 hex string")
    if type(epoch_zero_based) is not int or not 0 <= epoch_zero_based <= 2**63 - 1:
        raise ValueError("position epoch must be a nonnegative bounded integer")
    return POSITION_SLOTS[(epoch_zero_based + int(base_sample_id[:8], 16) % 5) % 5]


@dataclass(frozen=True)
class PositionCanvasGeometry:
    """Explicit slot geometry; the legacy exact-type decode cannot consume it."""

    width: int
    height: int
    slot_id: str

    def __post_init__(self) -> None:
        CanvasGeometry(self.width, self.height)
        if not isinstance(self.slot_id, str) or self.slot_id not in POSITION_SLOTS:
            raise ValueError("position slot must be one of center, nw, ne, sw, se")

    @property
    def pad_left(self) -> int:
        slack = SOURCE_CANVAS_SIZE - self.width
        center = slack // 2
        if self.slot_id == "center":
            return center
        return (
            max(0, center - MAX_POSITION_OFFSET)
            if self.slot_id[1] == "w"
            else min(slack, center + MAX_POSITION_OFFSET)
        )

    @property
    def pad_top(self) -> int:
        slack = SOURCE_CANVAS_SIZE - self.height
        center = slack // 2
        if self.slot_id == "center":
            return center
        return (
            max(0, center - MAX_POSITION_OFFSET)
            if self.slot_id[0] == "n"
            else min(slack, center + MAX_POSITION_OFFSET)
        )

    @property
    def pad_right(self) -> int:
        return SOURCE_CANVAS_SIZE - self.width - self.pad_left

    @property
    def pad_bottom(self) -> int:
        return SOURCE_CANVAS_SIZE - self.height - self.pad_top

    @property
    def scale_x(self) -> float:
        return 8 / 5

    @property
    def scale_y(self) -> float:
        return 8 / 5

    def to_dict(self) -> dict[str, Any]:
        self.__post_init__()
        content = [
            self.pad_left,
            self.pad_top,
            self.pad_left + self.width,
            self.pad_top + self.height,
        ]
        return {
            "original_width": self.width,
            "original_height": self.height,
            "canvas_width": SOURCE_CANVAS_SIZE,
            "canvas_height": SOURCE_CANVAS_SIZE,
            "model_width": MODEL_INPUT_SIZE,
            "model_height": MODEL_INPUT_SIZE,
            "pad_left": self.pad_left,
            "pad_top": self.pad_top,
            "pad_right": self.pad_right,
            "pad_bottom": self.pad_bottom,
            "content_rect": content,
            "model_content_rect": [value * self.scale_x for value in content],
            "effective_pad_x": self.pad_left * self.scale_x,
            "effective_pad_y": self.pad_top * self.scale_y,
            "scale_numerator": 8,
            "scale_denominator": 5,
            "scale_x": self.scale_x,
            "scale_y": self.scale_y,
            "outside_region_observed": False,
            "slot_id": self.slot_id,
        }


def position_canvas_geometry(width: int, height: int, slot_id: str) -> PositionCanvasGeometry:
    """Reject dimensions and slots before any position canvas/model allocation."""
    return PositionCanvasGeometry(width, height, slot_id)


def position_source_canvas_rgb(frame: ImageFrame, slot_id: str) -> NDArray[np.uint8]:
    """Place the complete reviewed ROI at one bounded source-pixel position."""
    if type(frame) is not ImageFrame:
        raise ValueError("position canvas pixels require an ImageFrame")
    geometry = position_canvas_geometry(frame.width, frame.height, slot_id)
    frame.__post_init__()
    image = Image.new("RGB", (SOURCE_CANVAS_SIZE, SOURCE_CANVAS_SIZE), (114, 114, 114))
    image.paste(frame.to_image(), (geometry.pad_left, geometry.pad_top))
    return np.asarray(image, dtype=np.uint8)


def position_canvas_model_rgb(frame: ImageFrame, slot_id: str) -> NDArray[np.uint8]:
    """Resize the selected 320 canvas exactly once, using Pillow BILINEAR."""
    canvas = position_source_canvas_rgb(frame, slot_id)
    image = Image.fromarray(canvas).resize(
        (MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), Image.Resampling.BILINEAR
    )
    return np.asarray(image, dtype=np.uint8)


def position_canvas_tensor(
    frame: ImageFrame, slot_id: str
) -> tuple[NDArray[np.float32], PositionCanvasGeometry]:
    """Return the explicit slot tensor; inference callers must select center."""
    rgb = position_canvas_model_rgb(frame, slot_id)
    tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=np.float32)
    tensor /= np.float32(255)
    return tensor, position_canvas_geometry(frame.width, frame.height, slot_id)
