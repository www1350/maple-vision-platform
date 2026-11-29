"""Independent PIL, integer-coordinate and source-integrity oracles for training inputs."""

import hashlib
import json
from fractions import Fraction

import numpy as np
import pytest
from PIL import Image

from maple_vision.catalog import canonical_json
from maple_vision.onnx_detector import Letterbox, ModelManifest, decode, preprocess
from maple_vision.recording_dataset import create_recording_dataset, validate_recording_dataset
from maple_vision.recording_input_contract import (
    cleanup_project_input_caches,
    materialize_project_inputs,
    validate_project_inputs,
)
from maple_vision.recordings import import_recording
from maple_vision.scene import ImageFrame


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _write(path, value):
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def _case(tmp_path, *, region=(11, 7, 196, 242), arrays=None):
    left, top, right, bottom = region
    width, height = right + 9, bottom + 8
    if arrays is None:
        rng = np.random.default_rng(20261129)
        arrays = [rng.integers(0, 256, (height, width, 3), dtype=np.uint8) for _ in range(4)]
    source = tmp_path / "pngs"
    source.mkdir()
    for index, array in enumerate(arrays):
        Image.fromarray(array).save(source / f"{index:04}.png")
    recording = tmp_path / "recording"
    import_recording(
        source,
        recording,
        source_uri="urn:test:project-input-oracle",
        permission="explicit_permission",
        license="Self-authored synthetic source pixels",
        fps=30,
    )
    manifest = json.loads((recording / "manifest.json").read_text())
    objects = [
        {"object_id": "full", "class_id": "player", "bbox": list(region)},
        {
            "object_id": "first-pixel",
            "class_id": "actor_caption",
            "bbox": [left, top, left + 1, top + 1],
        },
        {
            "object_id": "last-pixel",
            "class_id": "actor_caption",
            "bbox": [right - 1, bottom - 1, right, bottom],
        },
        {
            "object_id": "interior",
            "class_id": "player",
            "bbox": [left + 2, top + 3, right - 7, bottom - 5],
        },
    ]
    annotations = {
        "schema_version": 1,
        "kind": "recording_detection_annotations",
        "domain": "authorized_recordings",
        "reviewer": "synthetic-input-oracle",
        "session_id": manifest["session_id"],
        "source_sha256": manifest["source_sha256"],
        "manifest_sha256": _sha(canonical_json(manifest).encode()),
        "region": list(region),
        "frames": [
            {
                "source_sequence": index,
                "frame_rgb_sha256": manifest["frames"][index]["rgb_sha256"],
                "split": split,
                "complete_classes": ["player", "actor_caption"],
                "objects": objects,
                "associations": [],
                "association_coverage": "partial",
                "note": "Geometric synthetic oracle, not a real detection reference",
            }
            for index, split in enumerate(("train", "val", "evaluation", "excluded"))
        ],
    }
    path = tmp_path / "annotations.json"
    _write(path, annotations)
    dataset = tmp_path / "dataset"
    create_recording_dataset(recording, path, dataset)
    return dataset, arrays, annotations


def _oracle(array, output_width, output_height):
    height, width = array.shape[:2]
    scale = min(output_width / width, output_height / height)
    resized_width, resized_height = max(1, round(width * scale)), max(1, round(height * scale))
    pad_x, pad_y = (output_width - resized_width) // 2, (output_height - resized_height) // 2
    resized = Image.fromarray(array).resize(
        (resized_width, resized_height), Image.Resampling.BILINEAR
    )
    expected = np.full((output_height, output_width, 3), 114, dtype=np.uint8)
    expected[pad_y : pad_y + resized_height, pad_x : pad_x + resized_width] = np.asarray(resized)
    return expected, (resized_width, resized_height, pad_x, pad_y)


@pytest.mark.parametrize(
    "width,height,out_width,out_height",
    [
        (185, 235, 512, 512),
        (235, 185, 512, 512),
        (121, 77, 64, 96),
        (77, 121, 96, 64),
        (1024, 511, 320, 320),
        (511, 1024, 320, 320),
        (63, 63, 63, 63),
        (1, 17, 64, 64),
        (17, 1, 64, 64),
    ],
)
def test_shared_helper_preserves_original_project_preprocessing_exactly(
    width, height, out_width, out_height
):
    array = np.random.default_rng(761).integers(0, 256, (height, width, 3), dtype=np.uint8)
    expected, (rw, rh, px, py) = _oracle(array, out_width, out_height)
    tensor, transform = preprocess(
        ImageFrame(0, 0, width, height, array.tobytes()), out_width, out_height
    )
    assert np.array_equal(
        tensor, expected.astype(np.float32).transpose(2, 0, 1)[None] / np.float32(255)
    )
    assert tensor.dtype == np.float32 and tensor.flags.c_contiguous
    assert transform == Letterbox(rw / width, rh / height, px, py, width, height)


def test_shared_helper_preserves_every_rgb_value_and_channel_order():
    values = np.arange(256, dtype=np.uint8).reshape(16, 16)
    array = np.stack((values, 255 - values, np.roll(values, 97)), axis=-1)
    expected = array.astype(np.float32).transpose(2, 0, 1)[None] / np.float32(255)
    tensor, _ = preprocess(ImageFrame(0, 0, 16, 16, array.tobytes()), 16, 16)
    assert tensor.tobytes() == expected.tobytes()


def test_derived_pixels_and_targets_use_integer_source_boxes_and_actual_rounded_scales(tmp_path):
    dataset, arrays, annotations = _case(tmp_path)
    before = {
        p.relative_to(dataset): _sha(p.read_bytes()) for p in dataset.rglob("*") if p.is_file()
    }
    derived = tmp_path / "project_inputs"
    receipt = materialize_project_inputs(dataset, derived, 512)
    assert receipt == validate_project_inputs(dataset, derived)
    assert receipt["contract"] == "project_pil_v1"
    assert receipt["split_unit"] == "temporal_windows_development"
    assert receipt["split_frames"] == {"train": 1, "val": 1}
    assert receipt["class_counts"] == {
        "train": {"player": 2, "actor_caption": 2},
        "val": {"player": 2, "actor_caption": 2},
    }
    assert not receipt["independent_session_evaluation"]
    assert not receipt["omitted_pixels_materialized"]
    assert receipt["omitted_frames"] == [
        {"source_sequence": 2, "split": "evaluation"},
        {"source_sequence": 3, "split": "excluded"},
    ]
    left, top, right, bottom = annotations["region"]
    expected_files = {"manifest.json", "data.yaml"}
    for sample in receipt["samples"]:
        assert sample["source_sequence"] in (0, 1)
        array = arrays[sample["source_sequence"]][top:bottom, left:right]
        expected, (rw, rh, px, py) = _oracle(array, 512, 512)
        assert (rw, rh, px, py) == (403, 512, 54, 0)
        with Image.open(derived / sample["image"]) as image:
            assert image.mode == "RGB"
            assert np.array_equal(np.asarray(image), expected)
        assert sample["image_rgb_sha256"] == _sha(expected.tobytes())
        transform = sample["transform"]
        assert transform["scale_x"] == 403 / 185
        assert transform["scale_y"] == 512 / 235
        assert transform["scale_x"] != transform["scale_y"]
        assert sample["targets"][0]["canonical_bbox"] == [54, 0, 457, 512]
        rows = [line.split() for line in (derived / sample["label"]).read_text().splitlines()]
        for target, row, original in zip(
            sample["targets"], rows, annotations["frames"][0]["objects"]
        ):
            x1, y1, x2, y2 = original["bbox"]
            # Rational arithmetic derives the oracle directly from integer
            # source corners. It does not reuse production label math/text.
            xx1, xx2 = Fraction((x1 - left) * 403, 185) + 54, Fraction((x2 - left) * 403, 185) + 54
            yy1, yy2 = Fraction((y1 - top) * 512, 235), Fraction((y2 - top) * 512, 235)
            expected_xywh = [
                float((xx1 + xx2) / 1024),
                float((yy1 + yy2) / 1024),
                float((xx2 - xx1) / 512),
                float((yy2 - yy1) / 512),
            ]
            assert [float(value) for value in row[1:]] == pytest.approx(expected_xywh, abs=1e-15)
            assert target["normalized_xywh"] == [float(value) for value in row[1:]]
            assert target["source_bbox"] == original["bbox"]
            assert int(row[0]) == target["class_index"]
        expected_files.update((sample["image"], sample["label"]))
    assert {
        p.relative_to(derived).as_posix() for p in derived.rglob("*") if p.is_file()
    } == expected_files
    assert before == {
        p.relative_to(dataset): _sha(p.read_bytes()) for p in dataset.rglob("*") if p.is_file()
    }


def test_inverse_geometry_preserves_roi_bounds_and_clips_padding_without_integer_rounding(tmp_path):
    dataset, _, _ = _case(tmp_path)
    sample = materialize_project_inputs(dataset, tmp_path / "derived", 512)["samples"][0]
    transform = sample["transform"]
    box = Letterbox(
        transform["scale_x"],
        transform["scale_y"],
        transform["pad_x"],
        transform["pad_y"],
        185,
        235,
    )
    manifest = ModelManifest(
        "0" * 64, ("player", "actor_caption"), 512, 512, "end2end_xyxy", "authorized_recordings"
    )
    rows = np.array(
        [
            [
                [54, 0, 457, 512, 0.9, 0],
                [0, -1, 512, 513, 0.8, 0],
                [0, 2, 53, 5, 0.7, 1],
                [
                    56.178378378378376,
                    2.178723404255319,
                    58.35675675675676,
                    4.357446808510638,
                    0.6,
                    1,
                ],
            ]
        ],
        dtype=np.float64,
    )
    detections = decode(rows, manifest, box)
    assert len(detections) == 3  # A box entirely inside gray padding is empty in the ROI.
    assert detections[0].bbox == (0, 0, 185, 235)
    assert detections[1].bbox == (0, 0, 185, 235)
    assert detections[2].bbox == pytest.approx((1, 1, 2, 2), abs=1e-12)


def test_resize_collision_is_rejected_even_when_source_and_crop_rgb_are_distinct(tmp_path):
    region = (0, 0, 128, 128)
    arrays = [np.full((136, 137, 3), 20 + index * 10, dtype=np.uint8) for index in range(4)]
    arrays[1][:128, :128] = arrays[0][:128, :128]
    arrays[1][0, 0, 0] += 1
    dataset, _, _ = _case(tmp_path, region=region, arrays=arrays)
    assert validate_recording_dataset(dataset)["frames"] == 2
    assert not np.array_equal(arrays[0][:128, :128], arrays[1][:128, :128])
    assert np.array_equal(
        _oracle(arrays[0][:128, :128], 64, 64)[0], _oracle(arrays[1][:128, :128], 64, 64)[0]
    )
    with pytest.raises(ValueError, match="canonical RGB leaked"):
        materialize_project_inputs(dataset, tmp_path / "derived", 64)


@pytest.mark.parametrize(
    "mutation", ["label", "pixel", "transform", "target", "source", "extra", "npy", "missing"]
)
def test_rehashed_edits_cannot_change_derived_semantics_or_inventory(tmp_path, mutation):
    dataset, _, _ = _case(tmp_path)
    derived = tmp_path / "derived"
    materialize_project_inputs(dataset, derived, 64)
    path = derived / "manifest.json"
    manifest = json.loads(path.read_text())
    sample = manifest["samples"][0]
    if mutation == "label":
        label = derived / sample["label"]
        label.write_text("0 0.5 0.5 0.1 0.1\n")
        sample["label_sha256"] = _sha(label.read_bytes())
    elif mutation == "pixel":
        image_path = derived / sample["image"]
        with Image.open(image_path) as image:
            array = np.asarray(image).copy()
        array[0, 0, 0] ^= 1
        Image.fromarray(array).save(image_path)
        sample["image_sha256"] = _sha(image_path.read_bytes())
        sample["image_rgb_sha256"] = _sha(array.tobytes())
    elif mutation == "transform":
        sample["transform"]["scale_x"] = sample["transform"]["scale_y"]
    elif mutation == "target":
        sample["targets"][0]["canonical_bbox"][0] += 1
    elif mutation == "source":
        manifest["annotations_sha256"] = "0" * 64
    elif mutation in ("extra", "npy"):
        (
            derived / ("unknown.txt" if mutation == "extra" else "images/train/00000000.npy")
        ).write_bytes(b"unregistered")
    elif mutation == "missing":
        (derived / sample["label"]).unlink()
    _write(path, manifest)
    with pytest.raises((ValueError, FileNotFoundError)):
        validate_project_inputs(dataset, derived)


def test_only_precisely_registered_native_label_caches_are_removed(tmp_path):
    dataset, _, _ = _case(tmp_path)
    derived = tmp_path / "derived"
    receipt = materialize_project_inputs(dataset, derived, 64)
    for name in ("train", "val"):
        (derived / f"labels/{name}.cache").write_bytes(b"opaque native cache")
    with pytest.raises(ValueError, match="extra or missing"):
        validate_project_inputs(dataset, derived)
    cleanup_project_input_caches(derived)
    assert validate_project_inputs(dataset, derived) == receipt
    unexpected = derived / "labels/train/extra.cache"
    expected = derived / "labels/train.cache"
    unexpected.write_bytes(b"unknown")
    expected.write_bytes(b"preserve on failure")
    with pytest.raises(ValueError, match="unexpected native cache"):
        cleanup_project_input_caches(derived)
    assert unexpected.exists() and expected.exists()


@pytest.mark.parametrize("relative", ["labels/train.cache", "images/train/hidden.npy"])
def test_even_empty_unknown_directories_cannot_masquerade_as_native_caches(tmp_path, relative):
    dataset, _, _ = _case(tmp_path)
    derived = tmp_path / "derived"
    materialize_project_inputs(dataset, derived, 64)
    unexpected = derived / relative
    unexpected.mkdir()
    with pytest.raises(ValueError, match="directories"):
        cleanup_project_input_caches(derived)
    with pytest.raises(ValueError, match="directories"):
        validate_project_inputs(dataset, derived)
    assert unexpected.is_dir()


def test_paths_are_create_only_and_outputs_cannot_nest_in_source(tmp_path):
    dataset, _, _ = _case(tmp_path)
    with pytest.raises(ValueError, match="outside"):
        materialize_project_inputs(dataset, dataset / "derived", 64)
    output = tmp_path / "derived"
    receipt = materialize_project_inputs(dataset, output, 64)
    with pytest.raises(FileExistsError):
        materialize_project_inputs(dataset, output, 64)
    assert validate_project_inputs(dataset, output) == receipt


def test_derived_pixel_budget_fails_before_creating_output(tmp_path, monkeypatch):
    dataset, _, _ = _case(tmp_path)
    monkeypatch.setattr(
        "maple_vision.recording_input_contract.MAX_PROJECT_INPUT_PIXELS", 2 * 64 * 64 - 1
    )
    output = tmp_path / "derived"
    with pytest.raises(ValueError, match="pixel budget"):
        materialize_project_inputs(dataset, output, 64)
    assert not output.exists()


def test_derived_symlinks_and_symlink_caches_are_never_followed(tmp_path):
    dataset, _, _ = _case(tmp_path)
    derived = tmp_path / "derived"
    receipt = materialize_project_inputs(dataset, derived, 64)
    target = tmp_path / "outside"
    target.write_bytes(b"must not remove")
    link = derived / "labels/train.cache"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable for this test account")
    with pytest.raises(ValueError, match="symlink"):
        cleanup_project_input_caches(derived)
    with pytest.raises(ValueError, match="symlink"):
        validate_project_inputs(dataset, derived)
    assert target.read_bytes() == b"must not remove"
    link.unlink()
    sample = receipt["samples"][0]
    image = derived / sample["image"]
    original = image.read_bytes()
    target.write_bytes(original)
    image.unlink()
    image.symlink_to(target)
    with pytest.raises(ValueError, match="symlink"):
        validate_project_inputs(dataset, derived)
