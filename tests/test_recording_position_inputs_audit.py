"""Self-authored input audit checks; no native model import, fit or forward."""

import builtins
import importlib.util
import json
import shutil
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from test_recording_collection_input import _make_collection

from maple_vision.recording_canvas_inputs import (
    materialize_collection_canvas_inputs,
    materialize_collection_position_inputs,
)


def load_script(name, filename):
    path = Path(__file__).parents[1] / "scripts" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


audit = load_script("position_input_audit_under_test", "audit_recording_position_inputs.py")
fixture_author = load_script(
    "position_input_fixture_author", "verify_recording_canvas_position_fixture.py"
)


def inventory(root):
    return {
        path.relative_to(root).as_posix(): audit.sha(path.read_bytes())
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.fixture(scope="module")
def authored(tmp_path_factory):
    root = tmp_path_factory.mktemp("independent-position-input-audit")
    prepared = root / "authored"
    fixture_author.prepare_fixture(prepared)
    collection = prepared / "collection"
    position, center = root / "position", root / "center"
    receipt = materialize_collection_position_inputs(collection, position)
    materialize_collection_canvas_inputs(collection, center)
    return collection, position, center, receipt


def test_audit_all_authored_views_and_saved_center_without_native_imports(
    authored, tmp_path, monkeypatch
):
    collection, position, center, receipt = authored
    before = {root: inventory(root) for root in (collection, position, center)}
    original_import = builtins.__import__

    def no_native(name, *args, **kwargs):
        if name.split(".")[0] in {"torch", "ultralytics", "onnx", "onnxruntime"}:
            pytest.fail(f"pure input audit attempted native model import: {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_native)
    output = tmp_path / "evidence" / "audit.json"
    report = audit.run(collection, position, output, center_inputs=center)
    assert json.loads(output.read_bytes()) == report
    assert report["kind"] == "recording_position_inputs_independent_audit"
    assert report["base_frames"] == 5
    assert report["base_split_counts"] == {"train": 3, "val": 2}
    assert report["variant_frames"] == 17
    assert report["variant_split_counts"] == {"train": 15, "val": 2}
    assert report["base_objects"] == 9 and report["variant_objects"] == 29
    assert report["base_class_counts"] == {
        "train": {"player": 3, "actor_caption": 2},
        "val": {"player": 2, "actor_caption": 2},
    }
    assert report["variant_class_counts"] == {
        "train": {"player": 15, "actor_caption": 10},
        "val": {"player": 2, "actor_caption": 2},
    }
    assert report["base_negative_frames"] == 2
    assert report["variant_negative_frames"] == 6
    assert report["base_partial_association_frames"] == 1
    assert report["base_loader_order"] == receipt["base_loader_order"]
    assert report["base_loader_order_sha256"] == receipt["base_loader_order_sha256"]
    assert report["canonical_input_manifest_sha256"] == receipt["manifest_sha256"]
    assert report["input_spec_sha256"] == audit.sha(
        audit.canonical_json(receipt["input_spec"]).encode()
    )
    assert [row["base_sample_id"] for row in report["base_samples"]] == [
        row["sample_id"] for row in receipt["samples"]
    ]
    assert [row["variant_id"] for row in report["variants"]] == [
        row["variant_id"] for row in receipt["variants"]
    ]
    for row, variant in zip(report["variants"], receipt["variants"], strict=True):
        assert row["objects"] == len(row["targets"]) == variant["objects"]
        assert all(
            row[key] is True
            for key in ("png_matches", "rgb_matches", "tensor_matches", "full_targets_match")
        )
        for key in (
            "image_sha256",
            "image_rgb_sha256",
            "canvas_rgb_sha256",
            "label_sha256",
            "float32_tensor_sha256",
        ):
            assert row[key] == variant[key]
        for actual, expected in zip(row["targets"], variant["targets"], strict=True):
            assert {key: actual[key] for key in audit.TARGET_FIELDS} == expected
            assert 0 <= actual["max_abs_error_model_px"] <= 1e-12
            assert 0 <= actual["max_abs_error_normalized"] <= 2e-15
    compatibility = report["center_compatibility"]
    assert compatibility["mode"] == "saved_center_inputs"
    assert compatibility["bound_file_count"] == 12
    assert compatibility["byte_equal_file_count"] == 11
    assert compatibility["image_file_count"] == compatibility["label_file_count"] == 5
    assert compatibility["data_yaml_file_count"] == 1
    assert compatibility["bound_files_sha256"] == before[center]
    assert compatibility["manifest_sha256"] == before[center]["manifest.json"]
    assert compatibility["manifest_sha256"] != report["canonical_input_manifest_sha256"]
    assert report["source_unchanged"] is report["derived_unchanged"] is True
    assert set(report["implementation_sha256"]) == {
        "scripts/audit_recording_position_inputs.py",
        *audit.SOURCE_MODULES,
    }
    assert report["evidence_boundaries"] == {
        "model_constructions": 0,
        "model_forward_calls": 0,
        "training_calls": 0,
        "optimizer_steps": 0,
        "real_image_model_calls": 0,
        "independent_session_evaluation": False,
        "accuracy_claim": False,
    }
    assert all(inventory(root) == hashes for root, hashes in before.items())


def test_current_default_fallback_is_reported_without_historical_claim(authored, tmp_path):
    collection, position, _, _ = authored
    report = audit.run(collection, position, tmp_path / "current-default.json")
    assert report["center_compatibility"]["mode"] == "current_default_materialization"
    assert report["center_compatibility"]["bound_file_count"] == 12


def test_saved_center_implementation_bindings_stay_historical(authored, tmp_path):
    _, position, original, receipt = authored
    center = tmp_path / "historical-center"
    shutil.copytree(original, center)
    path = center / "manifest.json"
    historical = json.loads(path.read_bytes())
    historical["implementation_sha256"] = dict.fromkeys(
        historical["implementation_sha256"], "1" * 64
    )
    historical["dependencies"] = {"numpy": "historical-numpy", "Pillow": "historical-Pillow"}
    path.write_bytes(audit.encoded(historical))
    before = inventory(center)
    result = audit.compare_center(center, position, receipt, mode="saved_center_inputs")
    assert result["historical_implementation_sha256"] == historical["implementation_sha256"]
    assert result["historical_dependencies"] == historical["dependencies"]
    assert result["manifest_sha256"] == before["manifest.json"]
    assert result["byte_equal_file_count"] == 11
    assert inventory(center) == before


@pytest.mark.parametrize(
    "slot,padding",
    [
        ("center", (67, 109)),
        ("nw", (35, 77)),
        ("ne", (99, 77)),
        ("sw", (35, 141)),
        ("se", (99, 141)),
    ],
)
def test_padding_oracle_uses_literal_native_offset_and_odd_remainder(slot, padding):
    assert audit.oracle_padding(185, 101, slot) == padding
    assert audit.oracle_padding(320, 320, slot) == (0, 0)


def test_target_oracle_uses_exact_original_integer_fractions():
    target = audit.oracle_targets(
        [{"object_id": "body", "class_id": "player", "bbox": [8, 11, 10, 14]}],
        [7, 9, 192, 110],
        "nw",
    )[0]
    assert [str(value) for value in target["canonical_bbox"]] == [
        "288/5",
        "632/5",
        "304/5",
        "656/5",
    ]
    assert [str(value) for value in target["normalized_xywh"]] == [
        "37/320",
        "161/640",
        "1/160",
        "3/320",
    ]


@pytest.mark.parametrize(
    "mutation",
    [
        "pixel",
        "target",
        "remove_other_actor",
        "invent_complete_association",
        "omit_negative",
        "loader_order",
    ],
)
def test_independent_oracle_rejects_rehashed_changes_even_if_primary_validator_regresses(
    authored, tmp_path, monkeypatch, mutation
):
    collection, original, center, original_receipt = authored
    position = tmp_path / "position"
    shutil.copytree(original, position)
    receipt = deepcopy(original_receipt)
    if mutation == "invent_complete_association":
        base = next(
            row
            for row in receipt["base_samples"]
            if row["source_review"]["association_coverage"] == "partial"
        )
        base["source_review"]["association_coverage"] = "complete"
        base["source_review_sha256"] = audit.sha(audit.encoded(base["source_review"]))
        for variant in receipt["variants"]:
            if variant["base_sample_id"] == base["base_sample_id"]:
                variant["source_review_sha256"] = base["source_review_sha256"]
    elif mutation == "omit_negative":
        receipt["variants"].remove(next(row for row in receipt["variants"] if not row["objects"]))
    elif mutation == "loader_order":
        receipt["base_loader_order"]["train"].reverse()
        receipt["base_loader_order_sha256"] = audit.sha(
            audit.canonical_json(receipt["base_loader_order"]).encode()
        )
    else:
        variant = next(row for row in receipt["variants"] if row["objects"] == 4)
        if mutation == "pixel":
            path = position / variant["image"]
            with Image.open(path) as picture:
                rgb = np.array(picture, copy=True)
            rgb[0, 0, 0] ^= 1
            Image.fromarray(rgb).save(path)
            variant["image_sha256"] = audit.sha(path.read_bytes())
            variant["image_rgb_sha256"] = audit.sha(rgb.tobytes())
            tensor = np.ascontiguousarray(
                rgb.transpose(2, 0, 1)[None], dtype=np.float32
            ) / np.float32(255)
            variant["float32_tensor_sha256"] = audit.sha(tensor.tobytes())
        else:
            if mutation == "target":
                variant["targets"][0]["normalized_xywh"][0] += 0.00001
            else:
                variant["targets"] = variant["targets"][:2]
                variant["objects"] = 2
                variant["class_counts"] = {"player": 1, "actor_caption": 1}
            label = (
                "\n".join(
                    str(row["class_index"])
                    + " "
                    + " ".join(f"{v:.17g}" for v in row["normalized_xywh"])
                    for row in variant["targets"]
                )
                + "\n"
            ).encode()
            (position / variant["label"]).write_bytes(label)
            variant["label_sha256"] = audit.sha(label)
    original_keys = json.loads((position / "manifest.json").read_bytes())
    raw = audit.encoded({key: receipt[key] for key in original_keys})
    (position / "manifest.json").write_bytes(raw)
    receipt["manifest_sha256"] = audit.sha(raw)
    # Simulate a common-mode primary validation bug. The independent source,
    # pixel, rational-coordinate and complete-inventory checks must still fail.
    monkeypatch.setattr(
        audit, "validate_collection_position_inputs", lambda *args: deepcopy(receipt)
    )
    output = tmp_path / "unpublished" / "audit.json"
    with pytest.raises(ValueError, match="independent position audit"):
        audit.run(collection, position, output, center_inputs=center)
    assert not output.parent.exists()


@pytest.mark.parametrize(
    "mutation",
    [
        "extra_file",
        "extra_directory",
        "symlink",
        "changed_png",
        "manifest_unknown",
        "manifest_boolean",
    ],
)
def test_saved_center_extra_or_changed_entries_fail_before_publication(
    authored, tmp_path, mutation
):
    collection, position, original, _ = authored
    center = tmp_path / "center"
    shutil.copytree(original, center)
    if mutation == "extra_file":
        (center / "unregistered.json").write_bytes(b"{}")
    elif mutation == "extra_directory":
        (center / "unused").mkdir()
    elif mutation == "symlink":
        path = next((center / "images").rglob("*.png"))
        path.unlink()
        path.symlink_to(next((original / "images").rglob("*.png")))
    elif mutation == "changed_png":
        path = next((center / "images").rglob("*.png"))
        path.write_bytes(path.read_bytes() + b"modified")
    else:
        path = center / "manifest.json"
        manifest = json.loads(path.read_bytes())
        if mutation == "manifest_unknown":
            manifest["claimed_approved"] = True
        else:
            manifest["schema_version"] = True
        path.write_bytes(audit.encoded(manifest))
    output = tmp_path / "unpublished" / "audit.json"
    with pytest.raises(ValueError):
        audit.run(collection, position, output, center_inputs=center)
    assert not output.parent.exists()


def test_changed_input_after_oracle_checks_cannot_publish_report(authored, tmp_path, monkeypatch):
    collection, original, center, _ = authored
    position = tmp_path / "position"
    shutil.copytree(original, position)
    original_compare = audit.compare_center

    def mutate_after_comparison(*args, **kwargs):
        result = original_compare(*args, **kwargs)
        (position / "data.yaml").write_bytes(b"{}\n")
        return result

    monkeypatch.setattr(audit, "compare_center", mutate_after_comparison)
    output = tmp_path / "unpublished" / "audit.json"
    with pytest.raises(ValueError):
        audit.run(collection, position, output, center_inputs=center)
    assert not output.parent.exists()


def test_existing_report_is_never_replaced_and_fails_before_reading_source(tmp_path, monkeypatch):
    output = tmp_path / "audit.json"
    output.write_bytes(b"original immutable report\n")
    monkeypatch.setattr(
        audit,
        "validate_recording_collection",
        lambda *args: pytest.fail("existing report reached source reads"),
    )
    with pytest.raises(FileExistsError):
        audit.run(tmp_path / "missing-source", tmp_path / "missing-derived", output)
    assert output.read_bytes() == b"original immutable report\n"


def test_full_canvas_duplicates_keep_five_distinct_variant_identities(tmp_path):
    rng = np.random.default_rng(908721)
    arrays = [
        [rng.integers(0, 256, (360, 400, 3), dtype=np.uint8) for _ in range(3)] for _ in range(2)
    ]
    collection, _, _, _, _ = _make_collection(
        tmp_path,
        regions=[[0, 0, 320, 320], [11, 13, 206, 124]],
        arrays=arrays,
        selected=[[0], [0]],
    )
    position = tmp_path / "position"
    materialize_collection_position_inputs(collection, position)
    report = audit.run(collection, position, tmp_path / "audit.json")
    train = next(row for row in report["base_samples"] if row["split"] == "train")
    assert train["distinct_transforms"] == train["distinct_rgb"] == 1
    assert train["slot_ids"] == ["center", "nw", "ne", "sw", "se"]
    assert len(set(train["variant_ids"])) == 5
    variants = [row for row in report["variants"] if row["split"] == "train"]
    assert len({row["float32_tensor_sha256"] for row in variants}) == 1
    assert all(row["objects"] == 2 for row in variants)
