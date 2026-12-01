"""Public authored practice material; no model, simulator, video, or private inputs."""

from __future__ import annotations

import base64
import builtins
import copy
import hashlib
import io
import json
import zipfile
from dataclasses import FrozenInstanceError
from importlib.resources import files

import pytest
from PIL import Image

from maple_vision import feedback_bundle
from maple_vision import feedback_practice as practice
from maple_vision.catalog import canonical_json


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _resource():
    return files("maple_vision").joinpath("resources", "feedback-practice", "target-wait-v1.json")


def _manifest():
    return json.loads(_resource().read_bytes())


def _replace_source(monkeypatch, value):
    """Exercise structural checks behind the separately tested fixed byte pin."""
    raw = (canonical_json(value) + "\n").encode("utf-8")
    monkeypatch.setattr(practice, "_resource_bytes", lambda: raw)


def _replace_asset(manifest, identity, raw):
    asset = next(row for row in manifest["assets"] if row["asset_id"] == identity)
    asset.update(
        bytes=len(raw),
        sha256=_sha(raw),
        data_base64=base64.b64encode(raw).decode("ascii"),
    )


def _rehash_metadata(metadata):
    metadata.pop("capture_sha256", None)
    metadata["capture_sha256"] = _sha(canonical_json(metadata).encode("utf-8"))


def test_packaged_capture_binds_original_resource_and_exact_assets():
    captured = practice.capture_feedback_practice("target-wait-v1")
    raw = _resource().read_bytes()
    source = json.loads(raw)
    metadata = captured.metadata
    assert metadata["source_manifest_sha256"] == _sha(raw) == practice._RESOURCE_SHA256
    assert metadata["source_manifest_bytes"] == len(raw)
    assert metadata["source_manifest_sha256"] != _sha(canonical_json(source).encode("utf-8"))
    assert set(captured.files) == {
        "frame-000.png",
        "frame-001.png",
        "events.json",
        "diagnostic.json",
    }
    assert metadata["assets"] == [
        {key: value for key, value in asset.items() if key != "data_base64"}
        for asset in source["assets"]
    ]
    for asset in metadata["assets"]:
        contents = captured.files[asset["file"]]
        expected = next(row for row in source["assets"] if row["asset_id"] == asset["asset_id"])
        assert contents == base64.b64decode(expected["data_base64"], validate=True)
        assert len(contents) == asset["bytes"] and _sha(contents) == asset["sha256"]
    assert metadata["total_file_bytes"] == sum(map(len, captured.files.values()))
    body = {key: value for key, value in metadata.items() if key != "capture_sha256"}
    assert metadata["capture_sha256"] == _sha(canonical_json(body).encode("utf-8"))
    assert practice.validate_feedback_practice_metadata(metadata) == metadata


def test_illustrated_events_and_frames_are_explicitly_non_execution():
    captured = practice.capture_feedback_practice("target-wait-v1")
    metadata = captured.metadata
    assert metadata["scope"] == "self_authored_feedback_practice"
    assert metadata["attempt_denominator_contribution"] == 0
    for key in (
        "is_execution_attempt",
        "real_client_result",
        "claims_action_success",
        "ready_for_user_acceptance",
    ):
        assert metadata[key] is False
    assert set(metadata["operations_performed"].values()) == {0}
    assert all(type(number) is int for number in metadata["operations_performed"].values())
    assert not {"attempt_id", "release_id", "environment", "binding", "ledger_id"} & set(metadata)
    events = json.loads(captured.files["events.json"])["events"]
    assert events == metadata["events"]
    assert [
        (row["event_id"], row["frame_asset_id"], row["illustrated_time_ms"]) for row in events
    ] == [("scene-start", "start-frame", "0"), ("target-wait", "wait-frame", "1000")]
    for event in events:
        frame = next(
            row for row in metadata["assets"] if row["asset_id"] == event["frame_asset_id"]
        )
        assert event["event_id"] in frame["event_ids"]
        assert frame["frame_sequence"] == event["sequence"]
    diagnostic = json.loads(captured.files["diagnostic.json"])
    assert diagnostic["event_ids"] == [row["event_id"] for row in events]
    assert diagnostic["status"] == "practice_only"
    assert diagnostic["not_observed_on_this_computer"] is True
    assert diagnostic["ready_for_user_acceptance"] is False


def test_catalog_explains_all_public_material_without_base64_or_local_identity(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    catalog = practice.feedback_practice_catalog()
    assert catalog["ready_for_user_acceptance"] is False
    assert len(catalog["examples"]) == 1
    example = catalog["examples"][0]
    assert example["asset_count"] == len(example["assets"]) == 4
    assert example["event_count"] == len(example["events"]) == 2
    assert [row["asset_id"] for row in example["assets"]] == [
        "start-frame",
        "wait-frame",
        "events",
        "diagnostic",
    ]
    assert "PracticeFox" in example["description"] and "虚构" in example["description"]
    encoded = canonical_json(catalog)
    for excluded in ("data_base64", "release_id", "environment", "ledger_id", "attempt_id"):
        assert excluded not in encoded
    assert list(tmp_path.iterdir()) == []


def test_capture_and_validation_do_not_import_or_call_runtime_producers(monkeypatch):
    original = builtins.__import__
    forbidden = {
        "av",
        "cv2",
        "onnxruntime",
        "torch",
        "ultralytics",
        "subprocess",
        "maple_vision.simulator",
        "maple_vision.recordings",
        "maple_vision.vision",
        "maple_vision.owned_live_route",
        "maple_vision.replay",
    }

    def guarded(name, *args, **kwargs):
        if any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden):
            raise AssertionError("runtime import during passive practice capture: " + name)
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    captured = practice.capture_feedback_practice("target-wait-v1")
    assert practice.validate_feedback_practice_metadata(captured.metadata) == captured.metadata


def test_returned_metadata_catalog_and_files_are_independent_captures():
    first = practice.capture_feedback_practice("target-wait-v1")
    pristine = copy.deepcopy(first.metadata)
    checked = practice.validate_feedback_practice_metadata(first.metadata)
    checked["assets"][0]["event_ids"].clear()
    first.metadata["operations_performed"]["model_calls"] = 9
    first.metadata["events"][0]["label"] = "modified"
    first.files["frame-000.png"] = b"replaced"
    catalog = practice.feedback_practice_catalog()
    catalog["examples"][0]["assets"].clear()
    current = practice.capture_feedback_practice("target-wait-v1")
    assert current.metadata == pristine
    assert len(practice.feedback_practice_catalog()["examples"][0]["assets"]) == 4
    assert current.files["frame-000.png"] != b"replaced"
    with pytest.raises(FrozenInstanceError):
        current.files = {}


@pytest.mark.parametrize(
    "identity", ["", "../target-wait-v1", "TARGET-WAIT-V1", "new", True, 1, None]
)
def test_only_fixed_example_identity_is_accepted(identity, monkeypatch):
    monkeypatch.setattr(
        practice, "_resource_bytes", lambda: pytest.fail("must reject before reading")
    )
    with pytest.raises(ValueError, match="unknown"):
        practice.capture_feedback_practice(identity)


def test_whole_resource_byte_pin_rejects_even_valid_reencoded_json(tmp_path, monkeypatch):
    root = tmp_path / "package"
    destination = root / "resources/feedback-practice/target-wait-v1.json"
    destination.parent.mkdir(parents=True)
    destination.write_text(json.dumps(_manifest(), ensure_ascii=False, indent=2), encoding="utf-8")
    monkeypatch.setattr(practice, "files", lambda package: root)
    with pytest.raises(practice.FeedbackPracticeConflict):
        practice.capture_feedback_practice("target-wait-v1")
    with pytest.raises(practice.FeedbackPracticeConflict):
        practice.feedback_practice_catalog()


def test_resource_is_captured_once_without_reopening_assets(monkeypatch):
    original = practice._resource_bytes
    reads = 0

    def once():
        nonlocal reads
        reads += 1
        assert reads == 1
        return original()

    monkeypatch.setattr(practice, "_resource_bytes", once)
    assert len(practice.capture_feedback_practice("target-wait-v1").files) == 4
    assert reads == 1


@pytest.mark.parametrize(
    "change",
    [
        lambda value: value.update(schema_version=True),
        lambda value: value.update(scope="authorized_live_client"),
        lambda value: value.update(real_client_result=0),
        lambda value: value.update(is_execution_attempt=True),
        lambda value: value.update(attempt_denominator_contribution=False),
        lambda value: value["operations_performed"].update(model_calls=False),
        lambda value: value.update(environment={"claimed": "actual"}),
        lambda value: value["assets"].pop(),
        lambda value: value["assets"].__setitem__(1, copy.deepcopy(value["assets"][0])),
        lambda value: value["assets"][0].update(file="../frame-000.png"),
        lambda value: value["assets"][0].update(frame_sequence=False),
        lambda value: value["assets"][0].update(media_type="image/jpeg"),
        lambda value: value["assets"][0].update(width=True),
        lambda value: value["assets"][0].update(event_ids=["target-wait"]),
        lambda value: value["assets"][0].update(bytes=True),
        lambda value: value["assets"][0].update(sha256="0" * 64),
        lambda value: value["assets"][0].update(data_base64="%%invalid%%"),
        lambda value: value["assets"][2].update(width=480),
        lambda value: value["events"][0].update(sequence=False),
        lambda value: value["events"][0].update(illustrated_time_ms=0),
        lambda value: value["events"][0].update(frame_asset_id="wait-frame"),
        lambda value: value["events"].reverse(),
    ],
)
def test_resource_structure_rejects_scope_type_inventory_and_relationship_changes(
    monkeypatch, change
):
    value = _manifest()
    change(value)
    _replace_source(monkeypatch, value)
    with pytest.raises(practice.FeedbackPracticeConflict):
        practice.capture_feedback_practice("target-wait-v1")


@pytest.mark.parametrize("kind", ["missing", "invalid_png", "events_disagree", "actual_diagnostic"])
def test_rehashed_asset_still_requires_png_and_consistent_illustrated_documents(monkeypatch, kind):
    value = _manifest()
    if kind == "missing":
        value["assets"][0]["data_base64"] = ""
    elif kind == "invalid_png":
        _replace_asset(value, "start-frame", b"not PNG bytes")
    else:
        identity = "events" if kind == "events_disagree" else "diagnostic"
        asset = next(row for row in value["assets"] if row["asset_id"] == identity)
        document = json.loads(base64.b64decode(asset["data_base64"]))
        if kind == "events_disagree":
            document["events"][0]["frame_asset_id"] = "wait-frame"
        else:
            document["not_observed_on_this_computer"] = False
        _replace_asset(value, identity, canonical_json(document).encode("utf-8"))
    _replace_source(monkeypatch, value)
    with pytest.raises(practice.FeedbackPracticeConflict):
        practice.capture_feedback_practice("target-wait-v1")


@pytest.mark.parametrize("raw", [b'{"schema_version":1,"schema_version":1}', b"\xff", b"NaN"])
def test_resource_requires_strict_utf8_json(monkeypatch, raw):
    monkeypatch.setattr(practice, "_resource_bytes", lambda: raw)
    with pytest.raises(practice.FeedbackPracticeConflict):
        practice.capture_feedback_practice("target-wait-v1")


@pytest.mark.parametrize(
    "change",
    [
        lambda value: value.update(schema_version=True),
        lambda value: value.update(real_client_result=0),
        lambda value: value.update(attempt_denominator_contribution=False),
        lambda value: value["operations_performed"].update(game_inputs=False),
        lambda value: value.update(source_manifest_sha256="0" * 64),
        lambda value: value.update(source_manifest_bytes=value["source_manifest_bytes"] + 1),
        lambda value: value.update(title="actual client failure"),
        lambda value: value.update(environment={"fake": True}),
        lambda value: value["assets"][0].update(frame_sequence=False),
        lambda value: value["assets"][0].update(event_ids=["target-wait"]),
        lambda value: value["events"][0].update(frame_asset_id="wait-frame"),
        lambda value: value.update(total_image_pixels=1),
    ],
)
def test_saved_metadata_cannot_be_rebound_by_recomputing_its_own_hash(change):
    value = practice.capture_feedback_practice("target-wait-v1").metadata
    change(value)
    _rehash_metadata(value)
    with pytest.raises(practice.FeedbackPracticeConflict):
        practice.validate_feedback_practice_metadata(value)


@pytest.mark.parametrize(
    "value", [None, [], "", {"schema_version": 1}, {"nonfinite": float("nan")}]
)
def test_metadata_requires_the_complete_bounded_fixed_contract(value):
    with pytest.raises(practice.FeedbackPracticeConflict):
        practice.validate_feedback_practice_metadata(value)


@pytest.mark.parametrize(
    ("limit", "bound"),
    [
        ("MAX_SOURCES", 3),
        ("MAX_SELECTED", 3),
        ("MAX_FILE_BYTES", 16153),
        ("MAX_TEXT_BYTES", 608),
        ("MAX_TOTAL_BYTES", 33347),
        ("MAX_MANIFEST_BYTES", 46792),
        ("MAX_IMAGE_SIDE", 479),
        ("MAX_IMAGE_PIXELS", 134399),
        ("MAX_TOTAL_IMAGE_PIXELS", 268799),
        ("MAX_FIELDS", 3),
    ],
)
def test_capture_uses_actual_feedback_inventory_image_and_json_budgets(monkeypatch, limit, bound):
    monkeypatch.setattr(feedback_bundle, limit, bound)
    with pytest.raises(practice.FeedbackPracticeConflict):
        practice.capture_feedback_practice("target-wait-v1")


def test_actual_byte_and_pixel_budget_exact_boundaries_are_inclusive(monkeypatch):
    for name, value in {
        "MAX_SOURCES": 4,
        "MAX_SELECTED": 4,
        "MAX_FILE_BYTES": 16154,
        "MAX_TEXT_BYTES": 609,
        "MAX_TOTAL_BYTES": 33348,
        "MAX_MANIFEST_BYTES": 46793,
        "MAX_IMAGE_SIDE": 480,
        "MAX_IMAGE_PIXELS": 134400,
        "MAX_TOTAL_IMAGE_PIXELS": 268800,
    }.items():
        monkeypatch.setattr(feedback_bundle, name, value)
    captured = practice.capture_feedback_practice("target-wait-v1")
    assert captured.metadata["total_file_bytes"] == 33348
    assert captured.metadata["total_image_pixels"] == 268800


def test_packaged_assets_support_actual_masks_field_selection_and_zip_bytes(tmp_path):
    captured = practice.capture_feedback_practice("target-wait-v1")
    for name, raw in captured.files.items():
        (tmp_path / name).write_bytes(raw)
    store = feedback_bundle.FeedbackStore(tmp_path, tmp_path / "output", list(captured.files))
    sources = {row["source_path"]: row for row in store.inventory()["sources"]}
    assert len(sources) == 4
    for source in sources.values():
        store.source_detail(source["source_id"], source["sha256"])
    image_source = sources["frame-001.png"]
    diagnostic = sources["diagnostic.json"]
    with Image.open(io.BytesIO(captured.files["frame-001.png"])) as original:
        assert original.size == (480, 280)
        assert original.info["Description"].startswith("Public self-authored")
        assert original.getpixel((90, 140)) != (0, 0, 0)
    preview = store.preview(
        [
            {
                "source_id": image_source["source_id"],
                "expected_sha256": image_source["sha256"],
                "rectangles": [
                    {"x": 80, "y": 132, "width": 137, "height": 20},
                    {"x": 14, "y": 234, "width": 453, "height": 33},
                ],
            },
            {
                "source_id": diagnostic["source_id"],
                "expected_sha256": diagnostic["sha256"],
                "json_fields": [{"line": 1, "pointer": "/message"}],
            },
        ]
    )
    verified = {}
    for row in preview["files"]:
        raw, _ = store.read_preview_asset(preview["preview_id"], row["file_id"])
        verified[row["archive_path"]] = raw
        if row["media_type"] == "image/png":
            with Image.open(io.BytesIO(raw)) as masked:
                assert masked.getpixel((90, 140)) == (0, 0, 0)
                assert masked.getpixel((30, 246)) == (0, 0, 0)
                assert masked.getpixel((0, 0)) == (24, 62, 59)
                assert not masked.info
        else:
            assert "不是实际运行故障" in raw.decode("utf-8")
            assert "review_instruction" not in raw.decode("utf-8")
    exported = store.export(preview["preview_id"], preview["preview_sha256"], confirmed=True)
    archive, media = store.read_export(exported["export_id"])
    assert media == "application/zip"
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        for name, raw in verified.items():
            assert bundle.read(name) == raw
        assert "frame-000.png" not in bundle.namelist()
        assert "events.json" not in bundle.namelist()
