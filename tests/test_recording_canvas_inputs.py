"""Independent original-RGB and rational-coordinate tests for canvas collections."""

import hashlib
import json
from fractions import Fraction

import numpy as np
import pytest
from PIL import Image
from test_recording_collection_input import _make_collection

from maple_vision.catalog import canonical_json
from maple_vision.recording_canvas_inputs import (
    materialize_collection_canvas_inputs,
    validate_collection_canvas_inputs,
)
from maple_vision.recording_input_contract import materialize_collection_project_inputs

REGIONS = [[7, 9, 192, 244], [11, 13, 206, 124]]


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def canvas_case(tmp_path, *, regions=None, arrays=None):
    """Only source generation is shared; every canvas expectation is authored here."""
    regions = REGIONS if regions is None else regions
    if arrays is None:
        rng = np.random.default_rng(472982)
        arrays = [
            [rng.integers(0, 256, (360, 400, 3), dtype=np.uint8) for _ in range(3)] for _ in regions
        ]
    collection, config, _, objects, originals = _make_collection(
        tmp_path, regions=regions, arrays=arrays
    )
    expected = {}
    source = json.loads((collection / "manifest.json").read_bytes())
    for sample in source["samples"]:
        index = int(sample["reference_id"].split("_")[1])
        original = arrays[index][sample["source_sequence"]]
        left, top, right, bottom = sample["region"]
        width, height = right - left, bottom - top
        px, py = (320 - width) // 2, (320 - height) // 2
        canvas = np.full((320, 320, 3), 114, dtype=np.uint8)
        if width <= 320 and height <= 320:
            canvas[py : py + height, px : px + width] = original[top:bottom, left:right]
            rgb = np.asarray(Image.fromarray(canvas).resize((512, 512), Image.Resampling.BILINEAR))
        else:
            rgb = None
        targets = []
        for item in objects[sample["sample_id"]]:
            x1, y1, x2, y2 = item["bbox"]
            model = [
                Fraction(value, 5) * 8
                for value in (x1 - left + px, y1 - top + py, x2 - left + px, y2 - top + py)
            ]
            normalized = [
                (model[0] + model[2]) / 1024,
                (model[1] + model[3]) / 1024,
                (model[2] - model[0]) / 512,
                (model[3] - model[1]) / 512,
            ]
            targets.append(
                {
                    "class_index": ["player", "actor_caption"].index(item["class_id"]),
                    "source_bbox": item["bbox"],
                    "canonical_bbox": [float(value) for value in model],
                    "normalized_xywh": [float(value) for value in normalized],
                }
            )
        expected[sample["sample_id"]] = {
            "rgb": rgb,
            "canvas": canvas,
            "targets": targets,
            "original": original,
            "region": sample["region"],
            "source_sequence": sample["source_sequence"],
            "split": sample["split"],
        }
    return collection, config, expected, originals


def test_collection_derivation_matches_independent_canvas_and_original_integer_targets(tmp_path):
    collection, _, expected, originals = canvas_case(tmp_path)
    before = files(collection)
    source = json.loads(before["manifest.json"])
    derived = tmp_path / "canvas"
    receipt = materialize_collection_canvas_inputs(collection, derived)
    assert receipt == validate_collection_canvas_inputs(collection, derived)
    assert receipt["kind"] == "recording_collection_canvas_inputs"
    assert receipt["contract"] == "project_canvas320_v1"
    assert receipt["frames"] == 3 and receipt["split_frames"] == {"train": 2, "val": 1}
    assert receipt["assignment_sha256"] == source["assignment_sha256"]
    assert receipt["source_collection_manifest_sha256"] == sha(before["manifest.json"])
    assert receipt["source_groups"] == source["source_groups"]
    assert receipt["references"] == source["references"]
    assert receipt["omitted_canonical_views_materialized"] is False
    assert receipt["independent_session_evaluation"] is False
    assert receipt["input_spec"]["outside_region_observed"] is False
    assert {s["sample_id"] for s in receipt["samples"]} == set(expected)
    for sample in receipt["samples"]:
        oracle = expected[sample["sample_id"]]
        with Image.open(derived / sample["image"]) as image:
            assert image.mode == "RGB" and image.size == (512, 512)
            assert image.tobytes() == oracle["rgb"].tobytes()
        assert sample["canvas_rgb_sha256"] == sha(oracle["canvas"].tobytes())
        assert sample["image_rgb_sha256"] == sha(oracle["rgb"].tobytes())
        assert sample["original_split"] == "excluded"
        assert sample["split"] == oracle["split"]
        assert sample["source_sequence"] == oracle["source_sequence"]
        assert sample["region"] == oracle["region"]
        assert sample["width"] == sample["height"] == 512
        lines = (derived / sample["label"]).read_text().splitlines()
        for target, wanted, line in zip(sample["targets"], oracle["targets"], lines, strict=True):
            assert target["source_bbox"] == wanted["source_bbox"]
            assert target["class_index"] == wanted["class_index"]
            assert target["canonical_bbox"] == pytest.approx(wanted["canonical_bbox"], abs=1e-12)
            assert target["normalized_xywh"] == pytest.approx(wanted["normalized_xywh"], abs=1e-15)
            parsed = line.split()
            assert int(parsed[0]) == wanted["class_index"]
            assert [float(value) for value in parsed[1:]] == target["normalized_xywh"]
    assert files(collection) == before
    assert all(path.read_bytes() == raw for path, raw in originals.items())


@pytest.mark.parametrize("region", [[11, 13, 332, 248], [11, 13, 196, 334]])
def test_any_selected_oversize_roi_fails_before_output_or_canvas_allocation(
    tmp_path, monkeypatch, region
):
    collection, _, _, _ = canvas_case(tmp_path, regions=[REGIONS[0], region])
    output = tmp_path / "not-created-parent/canvas"

    def unexpected_canvas(*args, **kwargs):
        pytest.fail("an oversize selected ROI reached canvas rendering")

    monkeypatch.setattr("maple_vision.recording_canvas_inputs.source_canvas_rgb", unexpected_canvas)
    monkeypatch.setattr("maple_vision.recording_canvas_inputs.canvas_model_rgb", unexpected_canvas)
    with pytest.raises(ValueError, match="320"):
        materialize_collection_canvas_inputs(collection, output)
    assert not output.parent.exists()


@pytest.mark.parametrize("size", [64, 320, 511, 513, 1024, True, 512.0, None])
def test_model_image_size_is_fixed_and_fails_before_reading_source(tmp_path, size):
    output = tmp_path / "canvas"
    with pytest.raises(ValueError, match="512"):
        materialize_collection_canvas_inputs(tmp_path / "absent-source", output, size)
    assert not output.exists()


def test_canvas_mode_does_not_change_old_default_derived_bytes(tmp_path):
    collection, _, _, _ = canvas_case(tmp_path)
    old_first, old_after = tmp_path / "old-first", tmp_path / "old-after"
    first_receipt = materialize_collection_project_inputs(collection, old_first, 512)
    materialize_collection_canvas_inputs(collection, tmp_path / "canvas")
    second_receipt = materialize_collection_project_inputs(collection, old_after, 512)
    assert first_receipt == second_receipt
    assert files(old_first) == files(old_after)


@pytest.mark.parametrize(
    "mutation",
    [
        "target",
        "label",
        "pixel",
        "geometry",
        "spec",
        "identity",
        "assignment",
        "extra",
        "boolean",
        "unknown-field",
        "history",
    ],
)
def test_rehashed_derivatives_cannot_replace_source_pixels_labels_or_scope(tmp_path, mutation):
    collection, _, _, _ = canvas_case(tmp_path)
    derived = tmp_path / "canvas"
    materialize_collection_canvas_inputs(collection, derived)
    manifest = json.loads((derived / "manifest.json").read_bytes())
    sample = manifest["samples"][0]
    if mutation == "target":
        sample["targets"][0]["normalized_xywh"][0] += 0.01
    elif mutation == "label":
        path = derived / sample["label"]
        lines = path.read_text().splitlines()
        fields = lines[0].split()
        fields[1] = str(float(fields[1]) + 0.01)
        sample["targets"][0]["normalized_xywh"][0] = float(fields[1])
        lines[0] = " ".join(fields)
        path.write_text("\n".join(lines) + "\n")
        sample["label_sha256"] = sha(path.read_bytes())
    elif mutation == "pixel":
        path = derived / sample["image"]
        with Image.open(path) as image:
            array = np.asarray(image).copy()
        array[200, 200, 0] ^= 1
        Image.fromarray(array).save(path)
        sample["image_sha256"] = sha(path.read_bytes())
        sample["image_rgb_sha256"] = sha(array.tobytes())
    elif mutation == "geometry":
        sample["transform"]["effective_pad_x"] = round(sample["transform"]["effective_pad_x"])
    elif mutation == "spec":
        manifest["input_spec"]["outside_region_observed"] = True
    elif mutation == "identity":
        sample["reference_id"] = manifest["samples"][-1]["reference_id"]
    elif mutation == "assignment":
        manifest["assignment_sha256"] = "0" * 64
    elif mutation == "boolean":
        manifest["schema_version"] = True
    elif mutation == "unknown-field":
        sample["transform"]["unrequested_expansion"] = False
    elif mutation == "history":
        sample["original_split"] = "train"
    else:
        (derived / "extra.json").write_text("{}")
    (derived / "manifest.json").write_text(canonical_json(manifest) + "\n")
    with pytest.raises(ValueError):
        validate_collection_canvas_inputs(collection, derived)


def test_gray_native_rois_of_different_sizes_cannot_leak_same_canvas_across_splits(tmp_path):
    rng = np.random.default_rng(784)
    arrays = [
        [rng.integers(0, 256, (360, 400, 3), dtype=np.uint8) for _ in range(3)] for _ in REGIONS
    ]
    for region, frames in zip(REGIONS, arrays, strict=True):
        left, top, right, bottom = region
        for array in frames:
            array[top:bottom, left:right] = 114
    collection, _, _, _ = canvas_case(tmp_path, arrays=arrays)
    with pytest.raises(ValueError, match="canonical RGB leaked"):
        materialize_collection_canvas_inputs(collection, tmp_path / "canvas")


def test_pixel_budget_rejects_before_output_and_source_remains_unchanged(tmp_path, monkeypatch):
    collection, _, _, _ = canvas_case(tmp_path)
    before = files(collection)
    monkeypatch.setattr(
        "maple_vision.recording_canvas_inputs.MAX_CANVAS_INPUT_PIXELS", 3 * 512**2 - 1
    )
    output = tmp_path / "canvas"
    with pytest.raises(ValueError, match="pixel budget"):
        materialize_collection_canvas_inputs(collection, output)
    assert not output.exists()
    assert files(collection) == before


def test_output_is_create_only_and_may_not_overlap_collection(tmp_path):
    collection, _, _, _ = canvas_case(tmp_path)
    before = files(collection)
    with pytest.raises(ValueError):
        materialize_collection_canvas_inputs(collection, collection / "nested")
    output = tmp_path / "canvas"
    output.mkdir()
    (output / "sentinel").write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        materialize_collection_canvas_inputs(collection, output)
    assert (output / "sentinel").read_bytes() == b"keep"
    assert files(collection) == before


def test_source_and_derived_links_are_rejected_without_following_them(tmp_path):
    collection, _, _, _ = canvas_case(tmp_path)
    linked = tmp_path / "linked-collection"
    try:
        linked.symlink_to(collection, target_is_directory=True)
    except OSError:
        pytest.skip("this platform does not permit test symlinks")
    with pytest.raises(ValueError, match="link"):
        materialize_collection_canvas_inputs(linked, tmp_path / "bad")
    derived = tmp_path / "canvas"
    receipt = materialize_collection_canvas_inputs(collection, derived)
    path = derived / receipt["samples"][0]["image"]
    copied = tmp_path / "outside.png"
    copied.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(copied)
    with pytest.raises(ValueError, match="link"):
        validate_collection_canvas_inputs(collection, derived)
