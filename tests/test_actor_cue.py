"""Independent authored-pixel probes for the frozen appearance cue detector.

No game pixels, real-reference labels, or detector predictions supply these
fixtures. The NCC oracle deliberately enumerates image patches instead of
using the detector's FFT/integral implementation.
"""

import hashlib
import json
from dataclasses import replace

import numpy as np
import pytest
from PIL import Image

from maple_vision.actor_cue import (
    CueMatchConfig,
    FrozenCueDetector,
    build_recording_actor_cue,
    create_recording_actor_cue,
)
from maple_vision.catalog import canonical_json
from maple_vision.evaluation import _detector_metadata
from maple_vision.recording_tracking import (
    create_recording_actor_selection,
    track_recording,
    verify_recording_tracking,
)
from maple_vision.recordings import import_recording, iter_recording
from maple_vision.scene import ImageFrame


def _texture(seed=17, *, width=12, height=8):
    return np.random.default_rng(seed).integers(30, 190, (height, width, 3), dtype=np.uint8)


def _actor_box(point):
    x, y = point
    return (x + 2, y - 20, x + 10, y - 4)


def _image(*, target=(18, 42), other=None, cue=None, body=(105, 70, 190), size=(96, 72)):
    pixels = np.empty((size[1], size[0], 3), dtype=np.uint8)
    pixels[:] = (20, 25, 31)
    for point, texture, color in (
        (target, _texture() if cue is None else cue, body),
        (other, _texture(43), (205, 140, 65)),
    ):
        if point is None:
            continue
        left, top, right, bottom = _actor_box(point)
        if left >= 0 and top >= 0 and right <= size[0] and bottom <= size[1]:
            pixels[top:bottom, left:right] = color
        x, y = point
        height, width, _ = texture.shape
        pixels[y : y + height, x : x + width] = texture
    return pixels


def _recording(root, images, *, anchor=0, source_start=0, point=(18, 42), config=None):
    source = root / "input"
    source.mkdir(parents=True)
    for index, pixels in enumerate([images[0]] * source_start + images):
        Image.fromarray(pixels).save(source / f"{index:04d}.png")
    recording = root / "recording"
    import_recording(
        source,
        recording,
        source_uri="urn:authored:independent-frozen-cue-probe",
        permission="self_authored",
        license="CC0",
        fps=20,
        max_frames=len(images),
        start_frame=source_start,
    )
    spec_path = root / "cue.json"
    x, y = point
    spec = create_recording_actor_cue(
        recording,
        spec_path,
        source_sequence=source_start + anchor,
        actor_bbox=_actor_box(point),
        cue_bbox=(x, y, x + 12, y + 8),
        reviewer="independent authored-pixel reviewer",
        subject="figure with the seeded, frozen cue",
        config=config,
    )
    return recording, spec_path, spec


def _frame(pixels, sequence=1):
    height, width, _ = pixels.shape
    return ImageFrame(sequence, sequence * 50, width, height, pixels.tobytes())


def _ncc_oracle(pixels, template):
    """Slow per-channel-centered RGB NCC, independent of FFT and summed areas."""
    template = template.astype(np.float64)
    template = template - template.mean(axis=(0, 1), keepdims=True)
    energy = np.sum(template * template)
    height, width, _ = template.shape
    scores = np.full((pixels.shape[0] - height + 1, pixels.shape[1] - width + 1), -np.inf)
    for y in range(scores.shape[0]):
        for x in range(scores.shape[1]):
            patch = pixels[y : y + height, x : x + width].astype(np.float64)
            patch = patch - patch.mean(axis=(0, 1), keepdims=True)
            patch_energy = np.sum(patch * patch)
            if patch_energy > 0:
                scores[y, x] = np.sum(patch * template) / np.sqrt(patch_energy * energy)
    return scores


def test_cue_follows_appearance_when_two_bodies_exchange_positions(tmp_path):
    images = [
        _image(target=(18, 42), other=(58, 42)),
        _image(target=(58, 42), other=(18, 42), body=(205, 140, 65)),
    ]
    recording, spec_path, _ = _recording(tmp_path, images)
    detector = FrozenCueDetector(recording, spec_path)
    frames = list(iter_recording(recording))
    for frame, position in zip(frames, ((18, 42), (58, 42)), strict=True):
        detections = detector.detect(frame)
        assert len(detections) == 1
        assert detections[0].class_id == "player"
        assert detections[0].bbox == _actor_box(position)
        assert detections[0].confidence == pytest.approx(1, abs=1e-10)
    # Detector state must not learn the new body or depend on call order.
    assert detector.detect(frames[0]) == detector.detect(frames[0])
    assert detector.detect(frames[1]) == detector.detect(frames[1])


def test_fft_match_and_confidence_agree_with_brute_force_ncc(tmp_path):
    original = _image()
    recording, spec_path, _ = _recording(tmp_path, [original])
    detector = FrozenCueDetector(recording, spec_path)
    changed = _texture().astype(np.int16)
    changed += np.array([18, -10, 27])
    changed[2, 3] += (15, -8, 21)
    changed[5, 8] -= (12, 7, 3)
    probe = _image(target=(45, 38), cue=changed.astype(np.uint8), body=(12, 180, 60))
    scores = _ncc_oracle(probe, _texture())
    y, x = np.unravel_index(np.argmax(scores), scores.shape)
    assert (int(x), int(y)) == (45, 38)
    detections = detector.detect(_frame(probe))
    assert len(detections) == 1
    assert detections[0].bbox == _actor_box((45, 38))
    assert detections[0].confidence == pytest.approx(scores[y, x], abs=1e-10)


def test_duplicate_or_nearly_duplicate_separated_cue_is_ambiguous(tmp_path):
    config = CueMatchConfig(min_score=0.999)
    recording, spec_path, _ = _recording(tmp_path, [_image()], config=config)
    detector = FrozenCueDetector(recording, spec_path)
    pixels = _image()
    pixels[42:50, 62:74] = _texture()
    assert detector.detect(_frame(pixels)) == ()
    near_copy = _texture().copy()
    near_copy[::2] += 20
    competitor_score = _ncc_oracle(near_copy, _texture())[0, 0]
    assert competitor_score < config.min_score
    assert 1 - competitor_score < config.peak_margin
    pixels[42:50, 62:74] = near_copy
    # A competing peak below the acceptance threshold can still defeat the
    # required uniqueness margin; filtering it away would invent certainty.
    assert detector.detect(_frame(pixels)) == ()


def test_occlusion_has_no_stale_prediction_and_detector_reappearance_is_stateless(tmp_path):
    recording, spec_path, _ = _recording(tmp_path, [_image()])
    detector = FrozenCueDetector(recording, spec_path)
    assert detector.detect(_frame(_image(target=None), sequence=1)) == ()
    found = detector.detect(_frame(_image(target=(22, 44)), sequence=2))
    assert len(found) == 1 and found[0].bbox == _actor_box((22, 44))


def test_matching_cue_with_projected_body_outside_image_abstains(tmp_path):
    recording, spec_path, _ = _recording(tmp_path, [_image()])
    detector = FrozenCueDetector(recording, spec_path)
    assert detector.detect(_frame(_image(target=(18, 2)))) == ()


def test_absolute_source_anchor_does_not_leak_future_pixels_into_earlier_frames(tmp_path):
    recording, spec_path, _ = _recording(
        tmp_path, [_image(), _image(), _image()], anchor=2, source_start=13
    )
    detector = FrozenCueDetector(recording, spec_path)
    frames = list(iter_recording(recording))
    assert detector.detect(frames[0]) == ()
    assert detector.detect(frames[1]) == ()
    assert detector.detect(frames[2])[0].bbox == _actor_box((18, 42))
    with pytest.raises(ValueError):
        detector.detect(replace(frames[2], timestamp_ms=frames[2].timestamp_ms + 1))
    with pytest.raises(ValueError):
        detector.detect(replace(frames[2], pixels=_image(target=(19, 42)).tobytes()))


def test_size_changes_are_rejected_instead_of_scaling_anchor(tmp_path):
    recording, spec_path, _ = _recording(tmp_path, [_image()])
    detector = FrozenCueDetector(recording, spec_path)
    with pytest.raises(ValueError):
        detector.detect(_frame(_image(size=(97, 72))))


def test_source_pixels_and_spec_are_revalidated_when_loading(tmp_path):
    recording, spec_path, spec = _recording(tmp_path, [_image()])
    spec["template_rgb_sha256"] = "0" * 64
    spec_path.write_text(canonical_json(spec))
    with pytest.raises(ValueError):
        FrozenCueDetector(recording, spec_path)

    # A valid cue file still cannot be loaded over modified source pixels.
    spec["template_rgb_sha256"] = hashlib.sha256(_texture().tobytes()).hexdigest()
    spec_path.write_text(canonical_json(spec))
    source_frame = recording / "frames" / "000000.png"
    with Image.open(source_frame) as image:
        modified = image.copy()
    modified.putpixel((0, 0), (254, 2, 3))
    modified.save(source_frame)
    with pytest.raises(ValueError):
        FrozenCueDetector(recording, spec_path)


def test_source_identity_and_cue_spec_cannot_accept_extra_prediction_tables(tmp_path):
    recording, spec_path, spec = _recording(tmp_path, [_image()])
    spec["predictions"] = [{"sequence": 1, "bbox": [60, 20, 70, 36]}]
    spec_path.write_text(canonical_json(spec))
    with pytest.raises(ValueError):
        FrozenCueDetector(recording, spec_path)


def test_textureless_per_channel_template_is_rejected(tmp_path):
    cue = np.empty((8, 12, 3), dtype=np.uint8)
    cue[:] = (15, 230, 50)
    with pytest.raises(ValueError):
        _recording(tmp_path, [_image(cue=cue)])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_score": True},
        {"min_score": float("nan")},
        {"min_score": 0},
        {"peak_margin": False},
        {"peak_margin": float("inf")},
        {"peak_margin": 0},
        {"min_texture_std": 0},
        {"min_texture_std": 128},
    ],
)
def test_configuration_rejects_nonfinite_boolean_or_unbounded_values(kwargs):
    with pytest.raises(ValueError):
        CueMatchConfig(**kwargs)


def test_configuration_is_strict_and_frozen():
    config = CueMatchConfig()
    assert CueMatchConfig.from_dict(config.to_dict()) == config
    for mutation in ({"extra": 1}, {"schema_version": True}):
        with pytest.raises(ValueError):
            CueMatchConfig.from_dict({**config.to_dict(), **mutation})
    with pytest.raises((AttributeError, TypeError)):
        config.min_score = 0.1


def test_builder_rejects_bool_coordinates_and_tiny_or_excessive_cue(tmp_path):
    recording, _, _ = _recording(tmp_path, [_image()])
    arguments = {
        "source_sequence": 0,
        "actor_bbox": _actor_box((18, 42)),
        "cue_bbox": (18, 42, 30, 50),
        "reviewer": "authored",
        "subject": "target",
    }
    for change in (
        {"source_sequence": True},
        {"actor_bbox": (True, 22, 28, 38)},
        {"cue_bbox": (18, 42, 19, 50)},
        {"cue_bbox": (18, 42, 21, 45)},
        {"cue_bbox": (0, 0, 129, 8)},
    ):
        with pytest.raises(ValueError):
            build_recording_actor_cue(recording, **{**arguments, **change})


def test_frame_and_template_resource_limits_apply_before_correlation(tmp_path):
    with pytest.raises(ValueError, match="pixel limit"):
        _recording(tmp_path / "oversized-frame", [_image(size=(1600, 1300))])
    recording, _, _ = _recording(tmp_path / "wide-frame", [_image(size=(160, 72))])
    # This box is inside the frame, but one cue dimension exceeds 128 pixels.
    with pytest.raises(ValueError, match="template dimensions"):
        build_recording_actor_cue(
            recording,
            source_sequence=0,
            actor_bbox=_actor_box((18, 42)),
            cue_bbox=(0, 0, 129, 8),
            reviewer="authored",
            subject="target",
        )


def test_create_is_nonoverwriting_and_cannot_write_into_source(tmp_path):
    recording, spec_path, _ = _recording(tmp_path, [_image()])
    original = spec_path.read_bytes()
    arguments = {
        "source_sequence": 0,
        "actor_bbox": _actor_box((18, 42)),
        "cue_bbox": (18, 42, 30, 50),
        "reviewer": "authored",
        "subject": "target",
    }
    with pytest.raises((ValueError, FileExistsError)):
        create_recording_actor_cue(recording, spec_path, **arguments)
    assert spec_path.read_bytes() == original
    with pytest.raises(ValueError):
        create_recording_actor_cue(recording, recording / "cue.json", **arguments)
    assert not (recording / "cue.json").exists()


def test_identity_metadata_is_detached_and_explicitly_not_an_onnx_model(tmp_path):
    recording, spec_path, _ = _recording(tmp_path, [_image()])
    detector = FrozenCueDetector(recording, spec_path)
    original = json.loads(json.dumps(detector.identity_metadata))
    copy = detector.identity_metadata
    copy["specification"]["config"]["min_score"] = 0.01
    copy["limits"]["max_frame_pixels"] = 1
    assert detector.identity_metadata == original
    copy.clear()
    assert detector.identity_metadata == original
    metadata = _detector_metadata(detector, include_runtime=True)
    assert metadata["cue_identity_bound"] is True
    assert metadata["cue_identity"] == original
    assert metadata["score_is_calibrated_probability"] is False
    assert metadata["actor_box_is_cue_relative_projection"] is True


def test_real_tracking_reinference_preserves_terminal_selection_after_missing_cue(tmp_path):
    images = [_image(), _image(target=None), _image(target=(22, 42))]
    recording, spec_path, _ = _recording(tmp_path, images)
    selection = create_recording_actor_selection(
        recording,
        tmp_path / "selection.json",
        source_sequence=0,
        bbox=_actor_box((18, 42)),
        reviewer="authored reference",
        subject="target cue",
    )
    replay = tmp_path / "tracking"
    report = track_recording(
        recording,
        replay,
        FrozenCueDetector(recording, spec_path),
        actor_selection=selection,
        preview_max_frames=3,
    )
    assert report["model_identity_bound"] is False
    rows = [json.loads(line) for line in (replay / "tracks.jsonl").read_text().splitlines()]
    assert [row["actor_selection"]["status"] for row in rows] == [
        "selected",
        "invalidated",
        "invalidated",
    ]
    assert rows[1]["actor_selection"]["reason"] == rows[2]["actor_selection"]["reason"]
    assert verify_recording_tracking(recording, replay, FrozenCueDetector(recording, spec_path))[
        "verified"
    ]
