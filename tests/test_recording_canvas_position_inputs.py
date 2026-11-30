"""Source reconciliation, bounded storage, and legacy loader compatibility."""

import hashlib
import json
import shutil
from collections import Counter

import numpy as np
import pytest
from PIL import Image
from test_recording_canvas_inputs import canvas_case, files
from test_recording_collection_input import _make_collection

from maple_vision.catalog import canonical_json
from maple_vision.recording_canvas_inputs import (
    cleanup_position_input_caches,
    materialize_collection_canvas_inputs,
    materialize_collection_position_inputs,
    validate_collection_canvas_inputs,
    validate_collection_position_inputs,
)
from maple_vision.recording_source_canvas import (
    POSITION_SLOTS,
    PROJECT_CANVAS_POSITION_CONTRACT,
    position_slot,
)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture(scope="module")
def source_and_derived(tmp_path_factory):
    root = tmp_path_factory.mktemp("position-source-reconciliation")
    collection, _, _, _, originals = _make_collection(root, empty_samples=((0, 1),))
    derived = root / "position"
    result = materialize_collection_position_inputs(collection, derived)
    return collection, derived, result, originals


def test_position_slots_keep_original_loader_identity_and_full_review(source_and_derived, tmp_path):
    collection, derived, receipt, originals = source_and_derived
    assert receipt == validate_collection_canvas_inputs(collection, derived)
    assert receipt == validate_collection_position_inputs(collection, derived)
    old_root = tmp_path / "old"
    old = materialize_collection_canvas_inputs(collection, old_root)
    assert receipt["samples"] == old["samples"]
    assert receipt["frames"] == 3
    assert receipt["split_frames"] == {"train": 2, "val": 1}
    assert receipt["variant_statistics"] == {
        "base_frames": 3,
        "variant_frames": 11,
        "split_variant_frames": {"train": 10, "val": 1},
        "stored_image_frames": 14,
    }
    assert (derived / "data.yaml").read_bytes() == (old_root / "data.yaml").read_bytes()
    assert receipt["class_counts"] == old["class_counts"]
    assert receipt["references"] == old["references"]
    assert receipt["source_groups"] == old["source_groups"]
    assert receipt["omitted_frames"] == old["omitted_frames"]
    assert receipt["base_loader_order"] == {
        split: sorted(item["sample_id"] for item in old["samples"] if item["split"] == split)
        for split in ("train", "val")
    }
    assert receipt["base_loader_order_sha256"] == sha(
        canonical_json(receipt["base_loader_order"]).encode()
    )
    base_map = {item["sample_id"]: item for item in receipt["samples"]}
    reference_map = {item["reference_id"]: item for item in receipt["references"]}
    variant_map = {item["variant_id"]: item for item in receipt["variants"]}
    assert len(variant_map) == 11
    for base in receipt["base_samples"]:
        sample = base_map[base["base_sample_id"]]
        reference = reference_map[sample["reference_id"]]
        raw_annotation = (collection / reference["annotations"]).read_bytes()
        review = next(
            item
            for item in json.loads(raw_annotation)["frames"]
            if item["source_sequence"] == sample["source_sequence"]
        )
        assert base["source_annotation_sha256"] == sha(raw_annotation)
        assert base["source_review"] == review
        assert base["source_review_sha256"] == sha((canonical_json(review) + "\n").encode())
        assert base["slot_ids"] == (
            list(POSITION_SLOTS) if base["split"] == "train" else ["center"]
        )
        assert base["distinct_transforms"] == base["distinct_rgb"] == len(base["slot_ids"])
        for key in ("image", "label"):
            assert (derived / sample[key]).read_bytes() == (old_root / sample[key]).read_bytes()
        for variant_id, slot in zip(base["variant_ids"], base["slot_ids"], strict=True):
            variant = variant_map[variant_id]
            assert variant["sample_id"] == variant_id != base["base_sample_id"]
            assert variant["base_sample_id"] == base["base_sample_id"]
            assert variant["slot_id"] == slot
            assert variant["objects"] == sample["objects"]
            assert variant["class_counts"] == sample["class_counts"]
            assert [target["object_id"] for target in variant["targets"]] == [
                target["object_id"] for target in sample["targets"]
            ]
            if slot == "center":
                assert (derived / variant["image"]).read_bytes() == (
                    derived / sample["image"]
                ).read_bytes()
                assert (derived / variant["label"]).read_bytes() == (
                    derived / sample["label"]
                ).read_bytes()
            if not sample["objects"]:
                assert variant["targets"] == []
                assert (derived / variant["label"]).read_bytes() == b""
    assert all(path.read_bytes() == raw for path, raw in originals.items())


def test_position_mode_does_not_mutate_default_canvas_bytes(tmp_path):
    collection, _, _, _ = canvas_case(tmp_path)
    first, second = tmp_path / "first", tmp_path / "second"
    before = materialize_collection_canvas_inputs(collection, first)
    materialize_collection_canvas_inputs(
        collection, tmp_path / "positions", input_contract=PROJECT_CANVAS_POSITION_CONTRACT
    )
    after = materialize_collection_canvas_inputs(collection, second)
    assert before == after
    assert files(first) == files(second)


@pytest.mark.parametrize(
    "mutation",
    [
        "slot",
        "variant_id",
        "tensor_hash",
        "source_annotation",
        "source_review",
        "review_complete",
        "review_associations",
        "base_alias",
        "base_variant_ids",
        "distinct_count",
        "base_order",
        "counts",
        "position_spec",
        "boolean_version",
        "unknown_field",
        "extra_empty_directory",
        "rehashed_label",
        "rehashed_image",
    ],
)
def test_position_derivatives_reconcile_against_sources_even_if_rehashed(
    source_and_derived, tmp_path, mutation
):
    collection, original, _, _ = source_and_derived
    derived = tmp_path / "changed"
    shutil.copytree(original, derived)
    document = json.loads((derived / "manifest.json").read_bytes())
    variant = next(item for item in document["variants"] if item["targets"])
    base = next(item for item in document["base_samples"] if item["source_review"]["objects"])
    if mutation == "slot":
        variant["slot_id"] = "se"
    elif mutation == "variant_id":
        variant["variant_id"] = variant["sample_id"] = variant["base_sample_id"]
    elif mutation == "tensor_hash":
        variant["float32_tensor_sha256"] = "0" * 64
    elif mutation == "source_annotation":
        variant["source_annotation_sha256"] = "0" * 64
    elif mutation == "source_review":
        variant["source_review_sha256"] = "0" * 64
    elif mutation == "review_complete":
        base["source_review"]["complete_classes"] = ["player"]
        base["source_review_sha256"] = sha((canonical_json(base["source_review"]) + "\n").encode())
    elif mutation == "review_associations":
        base["source_review"]["associations"] = []
        base["source_review_sha256"] = sha((canonical_json(base["source_review"]) + "\n").encode())
    elif mutation == "base_alias":
        document["samples"][0]["targets"] = []
        document["samples"][0]["objects"] = 0
    elif mutation == "base_variant_ids":
        base["variant_ids"].reverse()
    elif mutation == "distinct_count":
        base["distinct_transforms"] = 1
    elif mutation == "base_order":
        document["base_loader_order"]["train"].reverse()
        document["base_loader_order_sha256"] = sha(
            canonical_json(document["base_loader_order"]).encode()
        )
    elif mutation == "counts":
        document["variant_statistics"]["base_frames"] = 11
    elif mutation == "position_spec":
        document["input_spec"]["max_offset_source_px"] = 31
    elif mutation == "boolean_version":
        document["schema_version"] = True
    elif mutation == "unknown_field":
        variant["target_driven_placement"] = False
    elif mutation == "extra_empty_directory":
        (derived / "variants/unregistered").mkdir()
    elif mutation == "rehashed_label":
        path = derived / variant["label"]
        path.write_text("", encoding="utf-8")
        variant["label_sha256"] = sha(b"")
        variant["targets"] = []
        variant["objects"] = 0
        variant["class_counts"] = {"player": 0, "actor_caption": 0}
    elif mutation == "rehashed_image":
        path = derived / variant["image"]
        with Image.open(path) as image:
            rgb = np.asarray(image).copy()
        rgb[173, 171, 0] ^= 1
        Image.fromarray(rgb).save(path)
        variant["image_sha256"] = sha(path.read_bytes())
        variant["image_rgb_sha256"] = sha(rgb.tobytes())
        tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1), dtype=np.float32) / np.float32(255)
        variant["float32_tensor_sha256"] = sha(tensor.tobytes())
    (derived / "manifest.json").write_text(canonical_json(document) + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        validate_collection_position_inputs(collection, derived)


def test_variant_storage_budget_fails_before_creating_output(tmp_path, monkeypatch):
    collection, _, _, _ = canvas_case(tmp_path)
    # Three centered bases fit; three bases plus eleven variants do not.
    monkeypatch.setattr("maple_vision.recording_canvas_inputs.MAX_CANVAS_INPUT_PIXELS", 512**2 * 3)
    output = tmp_path / "not-created/position"
    with pytest.raises(ValueError, match="pixel budget"):
        materialize_collection_position_inputs(collection, output)
    assert not output.parent.exists()


def test_cross_split_rgb_collision_is_checked_for_noncenter_variants(tmp_path):
    rng = np.random.default_rng(843)
    arrays = [
        [rng.integers(0, 256, (240, 240, 3), dtype=np.uint8) for _ in range(3)] for _ in range(2)
    ]
    region = [5, 7, 190, 108]
    left, top, right, bottom = region
    for index, offset in ((0, 40), (1, 8)):
        arrays[index][0][top:bottom, left:right] = 114
        arrays[index][0][top + offset, left + offset] = [251, 31, 191]
    collection, _, _, _, _ = _make_collection(tmp_path, regions=[region, region], arrays=arrays)
    # Centered views differ, but the first source's northwest slot matches the
    # second source's centered image. It must not silently cross source splits.
    materialize_collection_canvas_inputs(collection, tmp_path / "center")
    with pytest.raises(ValueError, match="canonical RGB leaked"):
        materialize_collection_position_inputs(collection, tmp_path / "position")


def test_pure_slot_schedule_preserves_200_epoch_exposure_budget():
    ids = [sha(f"independent-base-{index}".encode()) for index in range(22)]
    observed = {
        base_id: Counter(position_slot(base_id, epoch) for epoch in range(200)) for base_id in ids
    }
    assert all(counts == dict.fromkeys(POSITION_SLOTS, 40) for counts in observed.values())
    assert sum(sum(counts.values()) for counts in observed.values()) == 4400
    # Slot scheduling leaves the base-sized loader and six batches per epoch.
    assert ((len(ids) + 3) // 4) * 200 == 1200


@pytest.mark.parametrize("base_id", ["", "0" * 63, "G" * 64, "A" * 64, True, None, []])
def test_slot_schedule_rejects_nonidentity_inputs(base_id):
    with pytest.raises(ValueError, match="SHA-256"):
        position_slot(base_id, 0)


@pytest.mark.parametrize("epoch", [-1, True, 1.0, None, 2**63])
def test_slot_schedule_rejects_invalid_epoch(epoch):
    with pytest.raises(ValueError, match="epoch"):
        position_slot("0" * 64, epoch)


@pytest.mark.parametrize("contract", ["unknown", "project_canvas320_position_v2", True, None])
def test_unknown_contract_rejected_before_source_read(tmp_path, contract):
    with pytest.raises(ValueError, match="unknown"):
        materialize_collection_canvas_inputs(
            tmp_path / "absent", tmp_path / "out", input_contract=contract
        )
    assert not (tmp_path / "out").exists()


def test_position_cache_cleanup_preserves_all_base_and_variant_inputs(source_and_derived, tmp_path):
    collection, source, receipt, _ = source_and_derived
    derived = tmp_path / "with-cache"
    shutil.copytree(source, derived)
    original = files(derived)
    for relative in ("labels/train.cache", "labels/val.cache"):
        (derived / relative).write_bytes(b"opaque test-native cache")
    cleanup_position_input_caches(derived)
    assert files(derived) == original
    assert validate_collection_position_inputs(collection, derived) == receipt
    cleanup_position_input_caches(derived)
    assert files(derived) == original


@pytest.mark.parametrize(
    "mutation",
    [
        "unexpected_cache",
        "image_cache",
        "empty_directory",
        "changed_label",
        "rehashed_target",
        "cache_symlink",
    ],
)
def test_position_cleanup_rejects_corruption_before_deleting_any_cache(
    source_and_derived, tmp_path, mutation
):
    _, source, receipt, _ = source_and_derived
    derived = tmp_path / "blocked-cache"
    shutil.copytree(source, derived)
    caches = [derived / "labels/train.cache", derived / "labels/val.cache"]
    for path in caches:
        path.write_bytes(b"keep this cache on rejection")
    if mutation == "unexpected_cache":
        (derived / "variants/labels/train.cache").write_bytes(b"unrecognized")
    elif mutation == "image_cache":
        (derived / "images/train/unknown.npy").write_bytes(b"unrecognized")
    elif mutation == "empty_directory":
        (derived / "variants/empty").mkdir()
    elif mutation == "changed_label":
        (derived / receipt["variants"][0]["label"]).write_bytes(b"corrupted")
    elif mutation == "rehashed_target":
        manifest = json.loads((derived / "manifest.json").read_bytes())
        variant = next(item for item in manifest["variants"] if item["targets"])
        variant["targets"][0]["normalized_xywh"][0] += 0.01
        (derived / "manifest.json").write_text(canonical_json(manifest) + "\n", encoding="utf-8")
    elif mutation == "cache_symlink":
        target = tmp_path / "must-not-delete.txt"
        target.write_bytes(b"external preserved")
        caches[1].unlink()
        try:
            caches[1].symlink_to(target)
        except (OSError, NotImplementedError):
            pytest.skip("filesystem cannot create test symlinks")
    with pytest.raises(ValueError):
        cleanup_position_input_caches(derived)
    assert caches[0].read_bytes() == b"keep this cache on rejection"
    assert caches[1].exists()
