"""Independent source-pixel and legacy-identity oracles for the fixed canvas."""

import hashlib
from dataclasses import FrozenInstanceError, asdict
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from maple_vision.catalog import canonical_json
from maple_vision.onnx_detector import ModelManifest, preprocess
from maple_vision.recording_source_canvas import (
    canvas_geometry,
    canvas_input_spec,
    canvas_model_rgb,
    canvas_tensor,
    source_canvas_rgb,
)
from maple_vision.scene import ImageFrame


def authored_pixels(width, height):
    y, x = np.indices((height, width), dtype=np.int64)
    return np.stack(
        ((x + 7 * y) % 256, (29 * x + y + 43) % 256, (3 * x + 19 * y + 97) % 256),
        axis=-1,
    ).astype(np.uint8)


def independent_canvas(array):
    """Literal source placement and one Pillow resize, without project helpers."""
    height, width = array.shape[:2]
    left, top = (320 - width) // 2, (320 - height) // 2
    expected = np.full((320, 320, 3), 114, dtype=np.uint8)
    expected[top : top + height, left : left + width] = array
    model_rgb = np.asarray(Image.fromarray(expected).resize((512, 512), Image.Resampling.BILINEAR))
    return expected, model_rgb


@pytest.mark.parametrize(
    "width,height,padding",
    [
        (185, 235, (67, 42, 68, 43)),
        (320, 245, (0, 37, 0, 38)),
        (185, 100, (67, 110, 68, 110)),
        (205, 130, (57, 95, 58, 95)),
        (319, 319, (0, 0, 1, 1)),
        (320, 320, (0, 0, 0, 0)),
        (1, 320, (159, 0, 160, 0)),
        (320, 1, (0, 159, 0, 160)),
        (1, 1, (159, 159, 160, 160)),
    ],
)
def test_native_pixels_one_resize_tensor_and_odd_padding_match_independent_oracle(
    width, height, padding
):
    array = authored_pixels(width, height)
    frame = ImageFrame(19, 137, width, height, array.tobytes())
    original = frame.pixels
    expected_canvas, expected_model = independent_canvas(array)
    actual_canvas = source_canvas_rgb(frame)
    actual_model = canvas_model_rgb(frame)
    tensor, geometry = canvas_tensor(frame)
    assert actual_canvas.dtype == actual_model.dtype == np.uint8
    assert actual_canvas.shape == (320, 320, 3)
    assert actual_model.shape == (512, 512, 3)
    assert actual_canvas.tobytes() == expected_canvas.tobytes()
    assert actual_model.tobytes() == expected_model.tobytes()
    expected_tensor = np.ascontiguousarray(
        expected_model.transpose(2, 0, 1)[None].astype(np.float32) / np.float32(255)
    )
    assert tensor.dtype == np.float32
    assert tensor.shape == (1, 3, 512, 512)
    assert tensor.flags.c_contiguous
    assert tensor.tobytes() == expected_tensor.tobytes()
    assert frame.pixels == original
    assert (geometry.pad_left, geometry.pad_top, geometry.pad_right, geometry.pad_bottom) == padding
    assert geometry.scale_x == geometry.scale_y == 1.6
    document = geometry.to_dict()
    left, top, _, _ = padding
    assert document["content_rect"] == [left, top, left + width, top + height]
    assert document["model_content_rect"] == pytest.approx(
        [value * 8 / 5 for value in (left, top, left + width, top + height)]
    )
    assert document["effective_pad_x"] == pytest.approx(left * 8 / 5)
    assert document["effective_pad_y"] == pytest.approx(top * 8 / 5)
    assert document["outside_region_observed"] is False


def test_geometry_keeps_fractional_model_padding_and_is_immutable():
    geometry = canvas_geometry(185, 235)
    assert geometry.to_dict()["effective_pad_x"] == pytest.approx(107.2)
    assert geometry.to_dict()["effective_pad_y"] == pytest.approx(67.2)
    with pytest.raises(FrozenInstanceError):
        geometry.width = 320
    first = geometry.to_dict()
    first["content_rect"].clear()
    assert geometry.to_dict()["content_rect"] == [67, 42, 252, 277]


@pytest.mark.parametrize(
    "width,height",
    [
        (321, 1),
        (1, 321),
        (910, 512),
        (0, 1),
        (1, 0),
        (-1, 1),
        (1, -1),
        (True, 5),
        (5, False),
        (185.0, 235),
        (185, 235.0),
        ("185", 235),
        (None, 235),
    ],
)
def test_geometry_rejects_oversize_or_noninteger_dimensions(width, height):
    with pytest.raises(ValueError, match="dimensions|width|height|320"):
        canvas_geometry(width, height)


@pytest.mark.parametrize("operation", [source_canvas_rgb, canvas_model_rgb, canvas_tensor])
def test_oversize_roi_is_rejected_before_any_pillow_canvas_allocation(operation, monkeypatch):
    frame = ImageFrame(0, 0, 321, 3, bytes(321 * 3 * 3))

    def unexpected_allocation(*args, **kwargs):
        pytest.fail("oversize input reached Pillow canvas allocation")

    monkeypatch.setattr(Image, "new", unexpected_allocation)
    with pytest.raises(ValueError, match="320"):
        operation(frame)


def test_corrupted_frame_cannot_reach_canvas_allocation(monkeypatch):
    frame = ImageFrame(0, 0, 3, 2, bytes(18))
    object.__setattr__(frame, "pixels", b"short")

    def unexpected_allocation(*args, **kwargs):
        pytest.fail("invalid RGB bytes reached canvas allocation")

    monkeypatch.setattr(Image, "new", unexpected_allocation)
    with pytest.raises(ValueError, match="pixels"):
        source_canvas_rgb(frame)


def test_fixed_spec_returns_detached_values_and_declares_unknown_outside_region():
    first = canvas_input_spec()
    assert first["contract"] == "project_canvas320_v1"
    assert first["source_pixel_scale"] == [1, 1]
    assert first["padding_rgb"] == [114, 114, 114]
    assert first["outside_region_observed"] is False
    assert first["supported_output_format"] == "raw_xywh"
    assert first["end2end_outputs_supported"] is False
    assert first["effective_scale_numerator"] == 8
    assert first["effective_scale_denominator"] == 5
    first["padding_rgb"][0] = 0
    first["decode_order"].clear()
    second = canvas_input_spec()
    assert second["padding_rgb"] == [114, 114, 114]
    assert second["decode_order"].index("clip_to_reviewed_roi") < second["decode_order"].index(
        "class_aware_nms"
    )


def test_legacy_default_pixels_and_seven_field_model_identity_remain_exact():
    array = authored_pixels(185, 235)
    frame = ImageFrame(0, 0, 185, 235, array.tobytes())
    old_rgb = np.full((512, 512, 3), 114, dtype=np.uint8)
    old_rgb[:, 54:457] = np.asarray(
        Image.fromarray(array).resize((403, 512), Image.Resampling.BILINEAR)
    )
    expected = np.ascontiguousarray(
        old_rgb.transpose(2, 0, 1)[None].astype(np.float32) / np.float32(255)
    )
    actual, transform = preprocess(frame, 512, 512)
    assert actual.tobytes() == expected.tobytes()
    assert (transform.scale_x, transform.scale_y, transform.pad_x, transform.pad_y) == (
        403 / 185,
        512 / 235,
        54,
        0,
    )
    assert actual.tobytes() != canvas_tensor(frame)[0].tobytes()
    manifest = ModelManifest(
        "a" * 64, ("player", "actor_caption"), 512, 512, "raw_xywh", "authorized_recordings"
    )
    expected_identity = {
        "model_sha256": "a" * 64,
        "class_names": ["player", "actor_caption"],
        "input_width": 512,
        "input_height": 512,
        "output_format": "raw_xywh",
        "scope": "authorized_recordings",
        "schema_version": 1,
    }
    assert canonical_json(asdict(manifest)).encode() == canonical_json(expected_identity).encode()


def test_frozen_legacy_input_modules_keep_receipt_implementation_identity_bytes():
    # Old receipts bind these full file hashes. Adding a default field or moving
    # old logic would change their identity even if an image still looked right.
    expected = {
        "recording_input_contract.py": (
            "8dfcdf6d0afa12119a4db1c6628a75242007a2eb670c4fc4da257577716a0943"
        ),
        "recording_input_runtime.py": (
            "61d0c5670cb40c7cc69dd5c02567a5553dd09ac8908cd4bd8c39096a207b1f64"
        ),
        "onnx_detector.py": "266f48f071d01cc2106fe87b4e84c35e4592d5f279a1b84565f006a482cd5953",
    }
    source = Path(__file__).parents[1] / "src/maple_vision"
    assert {
        name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in expected
    } == expected
