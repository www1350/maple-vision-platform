"""Independent fractional-padding, clipping and native-entry boundary checks."""

from dataclasses import replace

import numpy as np
import pytest
from test_recording_canvas_inputs import canvas_case

from maple_vision.onnx_detector import ModelManifest
from maple_vision.recording_canvas_detector import RecordingCanvasDetector, decode_canvas
from maple_vision.recording_source_canvas import CanvasGeometry


def manifest():
    return ModelManifest(
        "f" * 64, ("player", "actor_caption"), 512, 512, "raw_xywh", "authorized_recordings"
    )


def raw(*rows):
    """Rows are manually authored model-space cx/cy/w/h and two class scores."""
    return np.asarray(rows, dtype=np.float64).T[None, ...]


def test_fractional_padding_inverse_preserves_input_and_original_roi_coordinates():
    # 185x235 -> left 67, top 42 native pixels -> 107.2, 67.2 model pixels.
    # The desired ROI-local box is [5, 3, 176, 218].
    output = raw((252, 244, 273.6, 344, 0.91, 0.1))
    before = output.tobytes()
    found = decode_canvas(output, manifest(), CanvasGeometry(185, 235))
    assert output.tobytes() == before
    assert len(found) == 1 and found[0].class_id == "player"
    assert found[0].bbox == pytest.approx((5, 3, 176, 218), abs=1e-12)
    assert found[0].confidence == 0.91


def test_roi_clipping_precedes_nms_when_padding_changes_overlap():
    # Width120 has native content x=[100,220]. Both boxes have y=[100,120].
    # Raw A x=[50,130], B=[105,130]: IoU25/80=.3125 before clipping.
    # ROI-clipped A=[0,30], B=[5,30]: IoU25/30=.8333, so B must be suppressed.
    output = raw((144, 176, 128, 32, 0.9, 0), (188, 176, 40, 32, 0.8, 0))
    found = decode_canvas(output, manifest(), CanvasGeometry(120, 140), iou_threshold=0.45)
    assert len(found) == 1
    assert found[0].bbox == pytest.approx((0, 10, 30, 30))
    assert found[0].confidence == 0.9


def test_padding_only_high_confidence_box_does_not_use_final_detection_budget():
    # A high-confidence padding box has no observed pixels. A lower-confidence
    # box inside the ROI must remain even when the final output budget is one.
    output = raw((40, 40, 32, 32, 0.99, 0), (192, 176, 32, 32, 0.7, 0))
    found = decode_canvas(output, manifest(), CanvasGeometry(120, 140), max_detections=1)
    assert len(found) == 1
    assert found[0].bbox == pytest.approx((10, 10, 30, 30))
    assert found[0].confidence == 0.7


@pytest.mark.parametrize(
    "dimensions,row,box",
    [
        ((1, 320), (255.2, 256, 1.6, 512, 0.8, 0), (0, 0, 1, 320)),
        ((320, 1), (256, 255.2, 512, 1.6, 0, 0.8), (0, 0, 320, 1)),
        ((1, 1), (255.2, 255.2, 1.6, 1.6, 0.8, 0), (0, 0, 1, 1)),
    ],
)
def test_one_pixel_roi_uses_fractional_odd_padding(dimensions, row, box):
    found = decode_canvas(raw(row), manifest(), CanvasGeometry(*dimensions))
    assert len(found) == 1
    assert found[0].bbox == pytest.approx(box, abs=1e-12)


def test_all_edges_clip_to_observed_pixels_and_nms_is_class_specific():
    output = raw((256, 256, 800, 800, 0.9, 0), (256, 256, 800, 800, 0, 0.8))
    found = decode_canvas(output, manifest(), CanvasGeometry(185, 235))
    assert [item.class_id for item in found] == ["player", "actor_caption"]
    assert all(item.bbox == (0, 0, 185, 235) for item in found)


@pytest.mark.parametrize(
    "replacement",
    [
        {"output_format": "end2end_xyxy"},
        {"input_width": 320},
        {"input_height": 320},
        {"scope": "synthetic_fixture"},
        {"class_names": ("actor_caption", "player")},
    ],
)
def test_old_or_incompatible_manifest_is_rejected(replacement):
    with pytest.raises(ValueError, match="512 raw_xywh"):
        decode_canvas(
            raw((256, 256, 32, 32, 0.8, 0)),
            replace(manifest(), **replacement),
            CanvasGeometry(185, 235),
        )


@pytest.mark.parametrize(
    "output",
    [
        [[0]],
        np.zeros((1, 1, 6)),
        np.zeros((2, 6, 1)),
        np.zeros((1, 6, 100_001)),
        np.zeros((1, 6, 1), dtype=bool),
        np.zeros((1, 6, 1), dtype=complex),
        np.zeros((1, 6, 1), dtype=object),
    ],
)
def test_invalid_or_unbounded_raw_output_is_rejected(output):
    with pytest.raises(ValueError):
        decode_canvas(output, manifest(), CanvasGeometry(185, 235))


def test_nonfinite_rows_are_discarded_without_losing_a_valid_row():
    # The existing raw decoder discards malformed candidates; the explicit
    # canvas path must preserve that behavior rather than poison the whole frame.
    output = raw(
        (256, 256, 32, 32, float("nan"), 0),
        (float("inf"), 256, 32, 32, 0.9, 0),
        (252, 244, 273.6, 344, 0.8, 0),
    )
    before = output.tobytes()
    found = decode_canvas(output, manifest(), CanvasGeometry(185, 235))
    assert len(found) == 1 and found[0].confidence == 0.8
    assert found[0].bbox == pytest.approx((5, 3, 176, 218), abs=1e-12)
    assert output.tobytes() == before


@pytest.mark.parametrize("region", [(7, 9, 328, 244), (7, 9, 192, 330)])
def test_source_roi_oversize_rejected_before_envelope_read_or_native_model(
    tmp_path, monkeypatch, region
):
    canvas_case(tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail("oversize source ROI reached model loading")

    monkeypatch.setattr("maple_vision.recording_canvas_detector.load_canvas_model", forbidden)
    monkeypatch.setattr("maple_vision.recording_canvas_detector.OnnxDetector", forbidden)
    with pytest.raises(ValueError, match="320"):
        RecordingCanvasDetector(
            tmp_path / "source_0/recording",
            tmp_path / "absent/model.onnx",
            tmp_path / "absent/recording-model.json",
            region=region,
        )


def test_absent_explicit_contract_rejected_before_native_model(tmp_path, monkeypatch):
    canvas_case(tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail("missing canvas envelope reached native model loading")

    monkeypatch.setattr("maple_vision.recording_canvas_detector.OnnxDetector", forbidden)
    with pytest.raises((ValueError, FileNotFoundError)):
        RecordingCanvasDetector(
            tmp_path / "source_0/recording",
            tmp_path / "absent/model.onnx",
            tmp_path / "absent/recording-model.json",
            region=(7, 9, 192, 244),
        )
