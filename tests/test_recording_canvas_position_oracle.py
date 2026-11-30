"""Independent original-pixel, rational-box and native-boundary position oracles."""

import importlib.util
import os
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from maple_vision.onnx_detector import ModelManifest
from maple_vision.recording_canvas_inputs import (
    materialize_collection_position_inputs,
    validate_collection_position_inputs,
)
from maple_vision.recording_source_canvas import (
    PositionCanvasGeometry,
    position_canvas_model_rgb,
    position_canvas_tensor,
    position_slot,
    position_source_canvas_rgb,
)
from maple_vision.scene import ImageFrame

_spec = importlib.util.spec_from_file_location(
    "independent_position_fixture",
    Path(__file__).parents[1] / "scripts/verify_recording_canvas_position_fixture.py",
)
assert _spec and _spec.loader
oracle = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(oracle)


@pytest.mark.parametrize("dimensions", [(185, 101), (1, 1), (1, 320), (320, 1), (320, 320)])
@pytest.mark.parametrize("slot", oracle.SLOTS)
def test_all_slots_keep_native_pixels_and_one_resize_with_independent_pil(dimensions, slot):
    width, height = dimensions
    yy, xx = np.indices((height, width))
    crop = np.stack(((xx * 5 + yy) % 256, (yy * 7) % 256, (xx + yy * 11) % 256), axis=-1)
    crop = crop.astype(np.uint8)
    frame = ImageFrame(17, 850, width, height, crop.tobytes())
    canvas, rgb, tensor = oracle.oracle_pixels(crop, slot)
    padding = oracle.oracle_padding(width, height, slot)
    actual_tensor, geometry = position_canvas_tensor(frame, slot)
    np.testing.assert_array_equal(position_source_canvas_rgb(frame, slot), canvas)
    np.testing.assert_array_equal(position_canvas_model_rgb(frame, slot), rgb)
    np.testing.assert_array_equal(actual_tensor[0], tensor)
    assert (geometry.pad_left, geometry.pad_top) == padding
    assert geometry.pad_right == 320 - width - padding[0]
    assert geometry.pad_bottom == 320 - height - padding[1]
    assert geometry.to_dict()["effective_pad_x"] == pytest.approx(padding[0] * 8 / 5, abs=1e-12)
    assert geometry.to_dict()["effective_pad_y"] == pytest.approx(padding[1] * 8 / 5, abs=1e-12)
    assert actual_tensor.dtype == np.float32 and actual_tensor.flags.c_contiguous
    assert geometry.slot_id == slot
    assert frame.pixels == crop.tobytes()


def test_two_hundred_epoch_schedule_has_one_position_per_base_and_forty_per_slot():
    bases = [oracle.sha(f"independently authored base {index}".encode()) for index in range(22)]
    counts = {base: Counter() for base in bases}
    original_order = list(bases)
    for epoch in range(200):
        positions = [position_slot(base, epoch) for base in bases]
        assert positions == [oracle.oracle_slot(base, epoch) for base in bases]
        assert bases == original_order  # Scheduling must not mutate or reorder a loader inventory.
        for base, slot in zip(bases, positions, strict=True):
            counts[base][slot] += 1
    assert all(count == Counter(dict.fromkeys(oracle.SLOTS, 40)) for count in counts.values())
    assert sum(sum(count.values()) for count in counts.values()) == 4400
    assert ((len(bases) + 3) // 4) * 200 == 1200


def test_complete_multi_actor_empty_and_body_only_sources_match_independent_variants(tmp_path):
    fixture = tmp_path / "authored"
    prepared = oracle.prepare_fixture(fixture)
    before = oracle.inventory(fixture / "collection")
    derived = tmp_path / "derived"
    receipt = materialize_collection_position_inputs(fixture / "collection", derived)
    assert receipt == validate_collection_position_inputs(fixture / "collection", derived)
    assert oracle.assert_derived_oracle(fixture, derived)["variants_checked"] == 17
    assert receipt["frames"] == 5
    assert receipt["split_frames"] == {"train": 3, "val": 2}
    assert len(receipt["base_samples"]) == 5
    assert len(receipt["variants"]) == 17
    for base in receipt["base_samples"]:
        wanted = prepared["authored"][base["base_sample_id"]]
        assert base["source_review"] == wanted["source_review"]
        assert base["split"] == wanted["split"]
        if wanted["source_review"]["association_coverage"] == "partial":
            assert len(wanted["source_review"]["objects"]) == 1
            variants = [
                v for v in receipt["variants"] if v["base_sample_id"] == base["base_sample_id"]
            ]
            assert len(variants) == 5 and all(v["objects"] == 1 for v in variants)
    assert oracle.inventory(fixture / "collection") == before


@pytest.mark.parametrize("slot", oracle.SLOTS)
def test_fractional_position_inverse_uses_corresponding_padding_and_preserves_raw(slot):
    from maple_vision.recording_canvas_detector import decode_position_canvas

    manifest = ModelManifest(
        "f" * 64, ("player", "actor_caption"), 512, 512, "raw_xywh", "authorized_recordings"
    )
    px, py = oracle.oracle_padding(185, 101, slot)
    # ROI-local desired box [1,2,184,100], with independently authored raw geometry.
    row = [((1 + 184) / 2 + px) * 1.6, ((2 + 100) / 2 + py) * 1.6, 183 * 1.6, 98 * 1.6, 0.9, 0]
    raw = np.asarray(row, dtype=np.float64).reshape(1, 6, 1)
    before = raw.tobytes()
    found = decode_position_canvas(raw, manifest, PositionCanvasGeometry(185, 101, slot))
    assert len(found) == 1 and found[0].class_id == "player"
    assert found[0].bbox == pytest.approx((1, 2, 184, 100), abs=1e-12)
    assert raw.tobytes() == before


@pytest.mark.parametrize("slot", oracle.SLOTS)
def test_roi_clip_precedes_nms_and_padding_never_spends_detection_budget(slot):
    from maple_vision.recording_canvas_detector import decode_position_canvas

    manifest = ModelManifest(
        "f" * 64, ("player", "actor_caption"), 512, 512, "raw_xywh", "authorized_recordings"
    )
    px, py = oracle.oracle_padding(120, 140, slot)
    # A=[-50,10,30,30] vs B=[5,10,30,30]: raw IoU .3125, clipped .8333.
    # C lies wholly in padding and has the greatest score.
    rows = [
        ((px - 10) * 1.6, (py + 20) * 1.6, 80 * 1.6, 20 * 1.6, 0.9, 0),
        ((px + 17.5) * 1.6, (py + 20) * 1.6, 25 * 1.6, 20 * 1.6, 0.8, 0),
        ((px - 40) * 1.6, (py - 40) * 1.6, 20 * 1.6, 20 * 1.6, 0.99, 0),
    ]
    raw = np.asarray(rows, dtype=np.float64).T[None]
    found = decode_position_canvas(
        raw, manifest, PositionCanvasGeometry(120, 140, slot), max_detections=1
    )
    assert len(found) == 1
    assert found[0].bbox == pytest.approx((0, 10, 30, 30), abs=1e-12)
    assert found[0].confidence == 0.9


@pytest.mark.skipif(
    os.environ.get("MAPLE_TRAINING_SMOKE") != "1",
    reason="one five-epoch self-authored position input engineering fixture",
)
def test_position_native_inputs_loss_metrics_and_export_match_independent_oracles(tmp_path):
    fixture = tmp_path / "native-position"
    oracle.prepare_fixture(fixture)
    result = oracle.run_native(fixture)
    assert result["network_counts"] == {
        "train": 15,
        "epoch_validation": 10,
        "final_validation": 2,
    }
    assert oracle.run_export(fixture)["actual_onnx_calls"] == {"export_zero": 1, "val_center": 2}
