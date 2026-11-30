"""Authored saved-file fixtures; these tests never replay or run a model/session."""

import hashlib
import io
import json
import os
import zipfile
import zlib

import pytest
from PIL import Image, PngImagePlugin

import maple_vision.feedback_bundle as feedback
from maple_vision.feedback_bundle import FeedbackConflict, FeedbackStore


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def png_bytes(*, size=(8, 6), metadata=False, transparent=False):
    image = Image.new("RGBA" if transparent else "RGB", size, (40, 90, 160))
    if transparent:
        image.putpixel((0, 0), (221, 12, 36, 0))
    options = {}
    if metadata:
        info = PngImagePlugin.PngInfo()
        info.add_text("nickname", "AUTHORED_PRIVATE_NICKNAME")
        info.add_text("private_path", "/authored/private/user.png")
        options["pnginfo"] = info
    output = io.BytesIO()
    image.save(output, format="PNG", **options)
    image.close()
    return output.getvalue()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    (root / "saved").mkdir()
    (root / "saved/AUTHORED_PRIVATE_NICKNAME.png").write_bytes(
        png_bytes(metadata=True, transparent=True)
    )
    (root / "saved/trace.json").write_text(
        json.dumps(
            {
                "status": "failed",
                "nested": {"message": "AUTHORED_NAME stopped", "count": 2},
                "nickname": "AUTHORED_PRIVATE_NICKNAME",
                "api_key": "AUTHORED_CREDENTIAL",
                "filepath": "/authored/private/trace.json",
                "unknown_private_key_name": "review this value",
                "custom_label": "chosen custom scalar",
                "secret": {"state": "AUTHORED_HIDDEN_CHILD"},
                "null_value": None,
                "array": [4, False],
            }
        ),
        encoding="utf-8",
    )
    (root / "saved/trace.jsonl").write_text(
        '{"status":"first","cookie":"AUTHORED_COOKIE"}\n'
        '{"status":"second","count":3}\n'
        '{"status":"third","message":"AUTHORED_NAME"}\n',
        encoding="utf-8",
    )
    (root / "saved/trace.log").write_text(
        "start AUTHORED_NAME\npassword=AUTHORED_CREDENTIAL\nfinished\n"
        "Bearer AUTHORED_BEARER\nhttps://user:AUTHORED_PASSWORD@example.invalid/\n",
        encoding="utf-8",
    )
    (root / "unreferenced.txt").write_text("AUTHORED_UNREFERENCED_PRIVATE", encoding="utf-8")
    paths = [
        "saved/AUTHORED_PRIVATE_NICKNAME.png",
        "saved/trace.json",
        "saved/trace.jsonl",
        "saved/trace.log",
    ]
    store = FeedbackStore(root, root / "feedback/fixture", source_paths=paths)
    return root, paths, store


def selection(store, kind, **changes):
    source = next(row for row in store.inventory()["sources"] if row["kind"] == kind)
    result = {"source_id": source["source_id"], "expected_sha256": source["sha256"]}
    result.update(changes)
    return result


def preview_text(store):
    return store.preview([selection(store, "text", line_numbers=[3])])


def preview_dir(store, preview):
    return store.storage_root / "previews" / preview["preview_id"]


def export_bytes(store, preview):
    receipt = store.export(preview["preview_id"], preview["preview_sha256"], True)
    raw, media = store.read_export(receipt["export_id"])
    assert media == "application/zip"
    assert receipt["sha256"] == digest(raw) and receipt["bytes"] == len(raw)
    return receipt, raw


def rewrite_manifest(store, preview, change):
    """Model a malformed local saved receipt, not a trusted API request."""
    directory = preview_dir(store, preview)
    manifest = json.loads((directory / "manifest.json").read_bytes())
    change(manifest)
    raw = feedback._encoded(manifest, feedback.MAX_MANIFEST_BYTES, "authored manifest")
    (directory / "manifest.json").write_bytes(raw)
    receipt = json.loads((directory / "receipt.json").read_bytes())
    receipt["preview_sha256"] = digest(raw)
    (directory / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")


def test_inventory_only_admits_explicit_saved_sources_and_states_limits(workspace):
    root, paths, store = workspace
    inventory = store.inventory()
    assert {row["source_path"] for row in inventory["sources"]} == set(paths)
    assert {row["kind"] for row in inventory["sources"]} == {"png", "json", "jsonl", "text"}
    for row in inventory["sources"]:
        assert row["source_id"] == digest(
            b"maple-feedback-source-v1\0" + row["source_path"].encode()
        )
        assert row["sha256"] == digest((root / row["source_path"]).read_bytes())
        assert row["bytes"] == (root / row["source_path"]).stat().st_size
        assert store.source_identity(row["source_id"]) == row
    assert inventory["limits"]["file_bytes"] == 16 * 1024 * 1024
    assert inventory["limits"]["text_bytes"] == 2 * 1024 * 1024
    assert inventory["text_default"] == "no_lines_or_fields_selected"
    assert inventory["privacy_review_required"] is True
    assert inventory["automatic_secret_detection_complete"] is False
    assert inventory["external_upload"] is inventory["ready_for_user_acceptance"] is False
    assert FeedbackStore(root, root / "empty", source_paths=[]).inventory()["sources"] == []


def test_png_masks_change_exact_pixels_strip_metadata_and_preserve_original(workspace):
    root, paths, store = workspace
    original = (root / paths[0]).read_bytes()
    chosen = selection(store, "png", rectangles=[{"x": 2, "y": 1, "width": 3, "height": 2}])
    local, media = store.read_source(chosen["source_id"], chosen["expected_sha256"])
    assert media == "image/png" and local != original
    with Image.open(io.BytesIO(local)) as image:
        assert image.mode == "RGB" and image.info == {}
        assert image.getpixel((0, 0)) == (255, 255, 255)
    preview = store.preview([chosen])
    raw, media = store.read_preview_asset(preview["preview_id"], "file-0001")
    with Image.open(io.BytesIO(raw)) as image:
        assert image.size == (8, 6) and image.mode == "RGB" and image.info == {}
        for y in range(6):
            for x in range(8):
                expected = (0, 0, 0) if 2 <= x < 5 and 1 <= y < 3 else (40, 90, 160)
                if (x, y) == (0, 0):
                    expected = (255, 255, 255)
                assert image.getpixel((x, y)) == expected
    entry = preview["files"][0]
    assert entry["source_sha256"] == digest(original)
    assert entry["sha256"] == digest(raw) and entry["sha256"] != entry["source_sha256"]
    assert entry["transform"]["metadata_removed"] is True
    assert (root / paths[0]).read_bytes() == original
    _, archive = export_bytes(store, preview)
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        assert bundle.namelist() == ["manifest.json", "evidence/file-0001.png"]
        assert bundle.read("evidence/file-0001.png") == raw
        for name in bundle.namelist():
            content = bundle.read(name)
            assert b"AUTHORED_PRIVATE_NICKNAME" not in content
            assert b"/authored/private" not in content
            assert str(root).encode() not in content
        assert original not in [bundle.read(name) for name in bundle.namelist()]


def test_json_projects_only_selected_scalars_hides_private_fields_and_redacts_literals(workspace):
    _, _, store = workspace
    chosen = selection(
        store,
        "json",
        json_fields=[
            {"line": 1, "pointer": "/status"},
            {"line": 1, "pointer": "/nested/message"},
            {"line": 1, "pointer": "/custom_label"},
            {"line": 1, "pointer": "/array/1"},
        ],
        redact_literals=["AUTHORED_NAME"],
    )
    detail = store.source_detail(chosen["source_id"], chosen["expected_sha256"])
    fields = {row["pointer"]: row for row in detail["fields"]}
    for pointer in ("/nickname", "/api_key", "/filepath", "/secret/state"):
        assert fields[pointer]["selectable"] is False
        assert fields[pointer]["value"] is None
    assert fields["/nested/message"]["selectable"] is True
    preview = store.preview([chosen])
    raw, media = store.read_preview_asset(preview["preview_id"], "file-0001")
    assert media == "application/json"
    projected = json.loads(raw)
    assert projected == {
        "source_line": 1,
        "fields": [
            {"field_id": "field-0001", "label": "status", "value": "failed"},
            {"field_id": "field-0002", "label": "message", "value": "[已遮盖] stopped"},
            {"field_id": "field-0003", "label": "selected_field", "value": "chosen custom scalar"},
            {"field_id": "field-0004", "label": "selected_field", "value": False},
        ],
    }
    public = raw + json.dumps(preview, ensure_ascii=False).encode()
    for denied in (b"AUTHORED_NAME", b"AUTHORED_CREDENTIAL", b"trace.json", b"custom_label"):
        assert denied not in public
    assert preview["files"][0]["transform"]["original_keys_and_structure_included"] is False
    with pytest.raises(ValueError, match="source_detail"):
        store.read_source(chosen["source_id"], chosen["expected_sha256"])


def test_jsonl_retains_selected_physical_source_lines_and_omits_other_rows(workspace):
    _, _, store = workspace
    preview = store.preview(
        [selection(store, "jsonl", json_fields=[{"line": 3, "pointer": "/status"}])]
    )
    raw, media = store.read_preview_asset(preview["preview_id"], "file-0001")
    assert media == "application/x-ndjson"
    assert len(raw.splitlines()) == 1
    assert json.loads(raw)["source_line"] == 3
    assert json.loads(raw)["fields"][0]["value"] == "third"
    assert b"first" not in raw and b"second" not in raw and b"AUTHORED_COOKIE" not in raw


def test_plaintext_requires_lines_excludes_credentials_and_has_exact_redaction(workspace):
    _, _, store = workspace
    chosen = selection(store, "text", line_numbers=[3, 1], redact_literals=["AUTHORED_NAME"])
    detail = store.source_detail(chosen["source_id"], chosen["expected_sha256"])
    assert [row["selectable"] for row in detail["lines"]] == [True, False, True, False, False]
    assert all(row["text"] == "[受保护内容]" for row in detail["lines"] if not row["selectable"])
    preview = store.preview([chosen])
    raw, media = store.read_preview_asset(preview["preview_id"], "file-0001")
    assert media == "text/plain; charset=utf-8"
    assert raw.decode() == "[1] start [已遮盖]\n[3] finished\n"
    assert preview["files"][0]["transform"]["omitted_lines"] == 3
    assert b"AUTHORED_NAME" not in json.dumps(preview).encode()


@pytest.mark.parametrize("kind", ["text", "json", "jsonl"])
def test_text_selection_is_empty_by_default_and_cannot_export_everything(workspace, kind):
    _, _, store = workspace
    with pytest.raises(ValueError, match="select individual"):
        store.preview([selection(store, kind)])
    assert not store.storage_root.exists()


@pytest.mark.parametrize(
    "pointer", ["/api_key", "/secret/state", "/nickname", "/filepath", "/nested"]
)
def test_private_or_whole_json_objects_cannot_be_selected(workspace, pointer):
    _, _, store = workspace
    with pytest.raises(ValueError, match="private|scalar"):
        store.preview([selection(store, "json", json_fields=[{"line": 1, "pointer": pointer}])])


@pytest.mark.parametrize("line", [2, 4, 5])
def test_credential_lines_cannot_be_enabled_by_client_request(workspace, line):
    _, _, store = workspace
    with pytest.raises(ValueError, match="credential"):
        store.preview([selection(store, "text", line_numbers=[line])])


def test_preview_is_frozen_restarts_reopen_exact_bytes_and_export_is_create_only(workspace):
    root, paths, store = workspace
    preview = preview_text(store)
    reopened = FeedbackStore(root, store.storage_root, paths)
    assert reopened.get_preview(preview["preview_id"]) == preview
    before, _ = reopened.read_preview_asset(preview["preview_id"], "file-0001")
    receipt, raw = export_bytes(reopened, preview)
    assert receipt["manifest_sha256"] == preview["preview_sha256"]
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        assert bundle.read("evidence/file-0001.txt") == before
        assert digest(bundle.read("manifest.json")) == preview["preview_sha256"]
    assert reopened.get_preview(preview["preview_id"]) == preview
    with pytest.raises(FeedbackConflict, match="already exists"):
        store.export(preview["preview_id"], preview["preview_sha256"], True)
    assert store.read_export(receipt["export_id"])[0] == raw


@pytest.mark.parametrize("confirmed", [False, None, 1, "true"])
def test_export_requires_real_explicit_confirmation(workspace, confirmed):
    _, _, store = workspace
    preview = preview_text(store)
    with pytest.raises(ValueError, match="confirmation"):
        store.export(preview["preview_id"], preview["preview_sha256"], confirmed)
    assert not (store.storage_root / "exports").exists()


def test_old_preview_hash_cannot_confirm_a_different_preview(workspace):
    _, _, store = workspace
    first = preview_text(store)
    second = store.preview(
        [selection(store, "text", line_numbers=[1], redact_literals=["AUTHORED_NAME"])]
    )
    with pytest.raises(FeedbackConflict, match="confirmed version"):
        store.export(second["preview_id"], first["preview_sha256"], True)


@pytest.mark.parametrize("change", ["replace", "delete"])
def test_source_drift_invalidates_all_preview_reads_and_export(workspace, change):
    root, _, store = workspace
    chosen = selection(store, "text", line_numbers=[3])
    preview = store.preview([chosen])
    path = root / "saved/trace.log"
    if change == "replace":
        path.write_text("authored changed file\n", encoding="utf-8")
    else:
        path.unlink()
    for operation in (
        lambda: store.source_detail(chosen["source_id"], chosen["expected_sha256"]),
        lambda: store.get_preview(preview["preview_id"]),
        lambda: store.read_preview_asset(preview["preview_id"], "file-0001"),
        lambda: store.export(preview["preview_id"], preview["preview_sha256"], True),
    ):
        with pytest.raises(FeedbackConflict):
            operation()
    assert not (store.storage_root / "exports").exists()


def test_completed_export_stays_exact_after_later_source_drift(workspace):
    root, _, store = workspace
    preview = preview_text(store)
    receipt, raw = export_bytes(store, preview)
    (root / "saved/trace.log").unlink()
    assert store.read_export(receipt["export_id"])[0] == raw


def test_source_drift_during_transformation_leaves_no_preview(workspace, monkeypatch):
    root, _, store = workspace
    chosen = selection(store, "text", line_numbers=[3])
    transform = store._transform

    def changed(source, options):
        result = transform(source, options)
        (root / "saved/trace.log").write_text("authored concurrent change", encoding="utf-8")
        return result

    monkeypatch.setattr(store, "_transform", changed)
    with pytest.raises(FeedbackConflict):
        store.preview([chosen])
    assert not store.storage_root.exists()


def test_source_drift_during_zip_assembly_is_not_published(workspace, monkeypatch):
    root, _, store = workspace
    preview = preview_text(store)
    write = zipfile.ZipFile.writestr

    def changed(bundle, *args, **kwargs):
        result = write(bundle, *args, **kwargs)
        (root / "saved/trace.log").write_text("authored concurrent change", encoding="utf-8")
        return result

    monkeypatch.setattr(zipfile.ZipFile, "writestr", changed)
    with pytest.raises(FeedbackConflict):
        store.export(preview["preview_id"], preview["preview_sha256"], True)
    assert not (store.storage_root / "exports").exists()


def test_source_drift_during_publication_never_commits_export_receipt(workspace, monkeypatch):
    root, _, store = workspace
    preview = preview_text(store)
    publish = feedback.publish_new

    def changed(path, *args):
        result = publish(path, *args)
        if path.suffix == ".zip":
            (root / "saved/trace.log").write_text("authored concurrent change", encoding="utf-8")
        return result

    monkeypatch.setattr(feedback, "publish_new", changed)
    with pytest.raises(FeedbackConflict):
        store.export(preview["preview_id"], preview["preview_sha256"], True)
    assert not (store.storage_root / "exports" / (preview["preview_id"] + ".json")).exists()
    with pytest.raises(FeedbackConflict):
        store.read_export(preview["preview_id"])


@pytest.mark.parametrize(
    "path",
    [
        "../outside.txt",
        "/absolute.txt",
        "saved/../trace.txt",
        "saved//trace.txt",
        "saved\\trace.txt",
        "saved/C:trace.txt",
        "saved/CON.txt",
        "saved/trace.txt ",
    ],
)
def test_path_traversal_and_ambiguous_paths_are_rejected(workspace, path):
    root, _, store = workspace
    with pytest.raises(ValueError, match="path"):
        FeedbackStore(root, store.storage_root, [path])


def test_duplicate_unsupported_or_output_sources_are_rejected(workspace):
    root, paths, store = workspace
    for bad_paths in ([paths[0], paths[0]], ["video.mp4"], ["feedback/fixture/derived.png"]):
        with pytest.raises(ValueError):
            FeedbackStore(root, store.storage_root, bad_paths)
    with pytest.raises(ValueError):
        FeedbackStore(root, root, paths)
    with pytest.raises(ValueError):
        FeedbackStore(root, root.parent, paths)
    chosen = selection(store, "png")
    with pytest.raises(ValueError, match="duplicate"):
        store.preview([chosen, chosen])
    with pytest.raises(KeyError):
        store.source_identity("a" * 64)


def symlink(path, target):
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        pytest.skip("host does not permit creating symlink fixtures")


@pytest.mark.parametrize("location", ["source_file", "source_parent", "storage"])
def test_symlink_sources_parents_and_storage_fail_closed(workspace, tmp_path, location):
    root, paths, store = workspace
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "authored.txt").write_text("outside bytes", encoding="utf-8")
    if location == "source_file":
        (root / "link.txt").unlink(missing_ok=True)
        symlink(root / "link.txt", outside / "authored.txt")

        def operation():
            return FeedbackStore(root, store.storage_root, ["link.txt"]).inventory()
    elif location == "source_parent":
        symlink(root / "linked", outside)

        def operation():
            return FeedbackStore(root, store.storage_root, ["linked/authored.txt"]).inventory()
    else:
        symlink(root / "feedback-link", outside)

        def operation():
            return FeedbackStore(root, root / "feedback-link/fixture", paths)

    with pytest.raises(ValueError):
        operation()
    assert list(outside.iterdir()) == [outside / "authored.txt"]


def test_preview_file_replacement_with_symlink_is_never_served(workspace, tmp_path):
    _, _, store = workspace
    preview = preview_text(store)
    target = tmp_path / "replacement.txt"
    target.write_text("unrelated private bytes", encoding="utf-8")
    asset = preview_dir(store, preview) / "file-0001.txt"
    asset.unlink()
    symlink(asset, target)
    with pytest.raises(ValueError):
        store.read_preview_asset(preview["preview_id"], "file-0001")
    assert target.read_text() == "unrelated private bytes"


@pytest.mark.parametrize("part", ["asset", "manifest", "extra", "receipt"])
def test_changed_preview_assets_manifest_inventory_and_receipt_fail_closed(workspace, part):
    _, _, store = workspace
    preview = preview_text(store)
    directory = preview_dir(store, preview)
    if part == "asset":
        (directory / "file-0001.txt").write_text("changed", encoding="utf-8")
    elif part == "manifest":
        (directory / "manifest.json").write_text("{}", encoding="utf-8")
    elif part == "extra":
        (directory / "raw-original.txt").write_text("not exported", encoding="utf-8")
    else:
        (directory / "receipt.json").unlink()
    with pytest.raises(FeedbackConflict):
        store.get_preview(preview["preview_id"])
    with pytest.raises(FeedbackConflict):
        store.export(preview["preview_id"], preview["preview_sha256"], True)


@pytest.mark.parametrize(
    "change",
    [
        lambda value: value.update(schema_version=True),
        lambda value: value.update(ready_for_user_acceptance=True),
        lambda value: value["files"][0].update(source_id=[]),
        lambda value: value["files"][0].update(source_bytes=True),
        lambda value: value["files"][0]["transform"].update(private_path="/authored/private"),
        lambda value: value["files"][0]["transform"].update(original_included=True),
        lambda value: value["files"][0].update(archive_path="../../private.txt"),
    ],
)
def test_malformed_persisted_manifests_are_rejected_even_if_receipt_rehashed(workspace, change):
    _, _, store = workspace
    preview = preview_text(store)
    rewrite_manifest(store, preview, change)
    with pytest.raises(ValueError):
        store.get_preview(preview["preview_id"])


def test_export_hash_and_embedded_manifest_are_verified_from_captured_bytes(workspace):
    _, _, store = workspace
    preview = preview_text(store)
    receipt, raw = export_bytes(store, preview)
    path = store.export_path(receipt["export_id"])
    path.write_bytes(raw + b"changed")
    with pytest.raises(FeedbackConflict, match="changed"):
        store.read_export(receipt["export_id"])
    path.write_bytes(raw)
    receipt_path = path.with_suffix(".json")
    altered = json.loads(receipt_path.read_bytes())
    altered["manifest_sha256"] = "a" * 64
    receipt_path.write_text(json.dumps(altered), encoding="utf-8")
    with pytest.raises(FeedbackConflict, match="manifest"):
        store.read_export(receipt["export_id"])


def context():
    return {
        "context_scope": "acceptance_record_only",
        "ledger_id": "a" * 32,
        "ledger_revision": 4,
        "plan_sha256": "b" * 64,
        "binding_sha256": "c" * 64,
        "entry_revisions": [1, 3],
    }


def test_authoritative_context_is_detached_frozen_and_exported_without_readiness_claim(workspace):
    _, _, store = workspace
    supplied = context()
    expected = context()
    preview = store.preview([selection(store, "text", line_numbers=[3])], context=supplied)
    supplied["entry_revisions"].append(4)
    assert preview["context"] == expected
    assert preview["manifest"]["context_scope"] == "acceptance_record_only"
    _, raw = export_bytes(store, preview)
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        manifest = json.loads(bundle.read("manifest.json"))
    assert manifest["context"] == expected
    assert manifest["model_calls"] == manifest["replay_calls"] == 0
    assert manifest["ready_for_user_acceptance"] is False
    assert manifest["original_files_included"] is False
    assert manifest["source_paths_included"] is False
    assert "attempt_id" not in manifest
    generic = preview_text(store)
    assert generic["context"] is None
    assert generic["manifest"]["context_scope"] == "selected_saved_evidence_only"


@pytest.mark.parametrize(
    "change",
    [
        lambda value: value.update(private_note="AUTHORED_PRIVATE_NOTE"),
        lambda value: value.update(context_scope="complete_task_evidence"),
        lambda value: value.update(ledger_revision=True),
        lambda value: value.update(ledger_id="not an id"),
        lambda value: value.update(entry_revisions=[3, 1]),
        lambda value: value.update(entry_revisions=[1, 1]),
        lambda value: value.update(entry_revisions=[0]),
        lambda value: value.update(entry_revisions=[5]),
        lambda value: value.update(entry_revisions=[True]),
    ],
)
def test_context_does_not_accept_arbitrary_private_or_invented_fields(workspace, change):
    _, _, store = workspace
    supplied = context()
    change(supplied)
    with pytest.raises(ValueError):
        store.preview([selection(store, "text", line_numbers=[3])], context=supplied)


@pytest.mark.parametrize(
    "field,value",
    [
        ("rectangles", {}),
        ("line_numbers", False),
        ("json_fields", None),
        ("redact_literals", "name"),
    ],
)
def test_transform_options_have_strict_array_types(workspace, field, value):
    _, _, store = workspace
    chosen = selection(store, "png")
    chosen[field] = value
    with pytest.raises(ValueError):
        store.preview([chosen])


@pytest.mark.parametrize(
    "rect",
    [
        {"x": True, "y": 0, "width": 1, "height": 1},
        {"x": -1, "y": 0, "width": 1, "height": 1},
        {"x": 7, "y": 0, "width": 2, "height": 1},
        {"x": 0, "y": 0, "width": 0, "height": 1},
        {"x": 0, "y": 0, "width": 1.5, "height": 1},
        {"x": 0, "y": 0, "width": 1, "height": 1, "alpha": 0},
    ],
)
def test_masks_require_bounded_opaque_integer_rectangles(workspace, rect):
    _, _, store = workspace
    with pytest.raises(ValueError):
        store.preview([selection(store, "png", rectangles=[rect])])


@pytest.mark.parametrize(
    "raw", [b'{"a":1,"a":2}', b'{"a":NaN}', b"\xff", b'{"a":Infinity}', b'{"a":"x\x00"}']
)
def test_malformed_duplicate_nonfinite_or_non_utf8_json_is_rejected(workspace, raw):
    root, _, store = workspace
    (root / "saved/trace.json").write_bytes(raw)
    chosen = selection(store, "json", json_fields=[{"line": 1, "pointer": "/a"}])
    with pytest.raises(ValueError):
        store.preview([chosen])


def test_animated_png_is_not_an_accepted_single_saved_screenshot(workspace):
    root, _, store = workspace
    first = Image.new("RGB", (3, 3), "red")
    second = Image.new("RGB", (3, 3), "blue")
    output = io.BytesIO()
    first.save(output, format="PNG", save_all=True, append_images=[second], duration=100)
    (root / "saved/AUTHORED_PRIVATE_NICKNAME.png").write_bytes(output.getvalue())
    with pytest.raises(ValueError, match="animated"):
        store.inventory()


@pytest.mark.parametrize(
    "limit,value,kind,options",
    [
        ("MAX_FILE_BYTES", 32, "png", {}),
        ("MAX_TEXT_BYTES", 32, "text", {"line_numbers": [1]}),
        ("MAX_IMAGE_PIXELS", 16, "png", {}),
        ("MAX_TOTAL_IMAGE_PIXELS", 16, "png", {}),
        ("MAX_IMAGE_SIDE", 4, "png", {}),
        ("MAX_TEXT_LINES", 3, "text", {"line_numbers": [1]}),
        ("MAX_LINE_BYTES", 4, "text", {"line_numbers": [1]}),
        ("MAX_FIELDS", 2, "json", {"json_fields": [{"line": 1, "pointer": "/status"}]}),
        ("MAX_SELECTION_BYTES", 16, "text", {"line_numbers": [1]}),
        ("MAX_MANIFEST_BYTES", 16, "text", {"line_numbers": [1]}),
    ],
)
def test_resource_budgets_fail_without_allocating_large_fixtures(
    workspace, monkeypatch, limit, value, kind, options
):
    _, _, store = workspace
    chosen = selection(store, kind, **options)
    monkeypatch.setattr(feedback, limit, value)
    with pytest.raises(ValueError):
        store.preview([chosen])
    assert not store.storage_root.exists()


def test_existing_output_and_source_bytes_are_never_overwritten(workspace):
    root, paths, store = workspace
    originals = {path: (root / path).read_bytes() for path in paths}
    preview = preview_text(store)
    parent = store.storage_root / "exports"
    parent.mkdir()
    occupied = parent / (preview["preview_id"] + ".zip")
    occupied.write_bytes(b"authored unrelated existing output")
    with pytest.raises(FeedbackConflict, match="already exists"):
        store.export(preview["preview_id"], preview["preview_sha256"], True)
    assert occupied.read_bytes() == b"authored unrelated existing output"
    assert {path: (root / path).read_bytes() for path in paths} == originals


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO fixture needs POSIX")
def test_special_file_is_rejected_without_blocking(workspace):
    root, _, store = workspace
    os.mkfifo(root / "pipe.txt")
    with pytest.raises(ValueError, match="regular"):
        FeedbackStore(root, store.storage_root, ["pipe.txt"]).inventory()


def test_quoted_credential_assignments_are_also_excluded_from_plaintext(workspace):
    root, _, store = workspace
    (root / "saved/trace.log").write_text(
        '{"password":"AUTHORED_QUOTED_SECRET"}\nplain text\n', encoding="utf-8"
    )
    chosen = selection(store, "text", line_numbers=[1])
    detail = store.source_detail(chosen["source_id"], chosen["expected_sha256"])
    assert detail["lines"][0]["selectable"] is False
    assert "AUTHORED_QUOTED_SECRET" not in json.dumps(detail)
    with pytest.raises(ValueError, match="credential"):
        store.preview([chosen])


def test_json_pointer_escaping_and_scalar_null_are_projected_without_source_keys(workspace):
    root, _, store = workspace
    (root / "saved/trace.json").write_text('{"a/b":{"~value":null}}', encoding="utf-8")
    chosen = selection(store, "json", json_fields=[{"line": 1, "pointer": "/a~1b/~0value"}])
    detail = store.source_detail(chosen["source_id"], chosen["expected_sha256"])
    assert detail["fields"][0]["pointer"] == "/a~1b/~0value"
    preview = store.preview([chosen])
    raw, _ = store.read_preview_asset(preview["preview_id"], "file-0001")
    assert json.loads(raw)["fields"] == [
        {"field_id": "field-0001", "label": "selected_field", "value": None}
    ]
    assert b"a/b" not in raw and b"~value" not in raw


def test_total_budget_includes_manifest_not_only_selected_assets(workspace, monkeypatch):
    _, _, store = workspace
    chosen = selection(store, "text", line_numbers=[3])
    # The source and selected line fit; its manifest does not.
    monkeypatch.setattr(feedback, "MAX_TOTAL_BYTES", 256)
    with pytest.raises(ValueError, match="total output"):
        store.preview([chosen])
    assert not store.storage_root.exists()


def test_inventory_selection_context_and_retained_preview_counts_are_bounded(
    workspace, monkeypatch
):
    root, paths, store = workspace
    chosen = selection(store, "text", line_numbers=[3])
    with monkeypatch.context() as patch:
        patch.setattr(feedback, "MAX_SOURCES", 2)
        with pytest.raises(ValueError):
            FeedbackStore(root, store.storage_root, paths)
    with monkeypatch.context() as patch:
        patch.setattr(feedback, "MAX_SELECTED", 0)
        with pytest.raises(ValueError):
            store.preview([chosen])
    with monkeypatch.context() as patch:
        patch.setattr(feedback, "MAX_CONTEXT_BYTES", 64)
        with pytest.raises(ValueError, match="context"):
            store.preview([chosen], context=context())
    preview_text(store)
    monkeypatch.setattr(feedback, "MAX_PREVIEWS", 1)
    with pytest.raises(ValueError, match="full"):
        store.preview([chosen])


@pytest.mark.parametrize("value", [None, False, {}, "all"])
def test_invalid_source_or_selection_containers_fail_as_validation_errors(workspace, value):
    root, _, store = workspace
    with pytest.raises(ValueError):
        FeedbackStore(root, store.storage_root, value)
    with pytest.raises(ValueError):
        store.preview(value)


def test_preview_directory_replacement_does_not_delete_or_fill_unrelated_directory(
    workspace, tmp_path, monkeypatch
):
    _, _, store = workspace
    outside = tmp_path / "unrelated"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("authored unrelated file", encoding="utf-8")
    publish = feedback.publish_new
    replaced = False

    def changed(path, *args):
        nonlocal replaced
        result = publish(path, *args)
        if not replaced:
            replaced = True
            previous = path.parent.with_name(path.parent.name + "-old")
            path.parent.rename(previous)
            symlink(path.parent, outside)
        return result

    monkeypatch.setattr(feedback, "publish_new", changed)
    with pytest.raises(ValueError):
        preview_text(store)
    assert list(outside.iterdir()) == [sentinel]
    assert sentinel.read_text() == "authored unrelated file"


def test_read_export_returns_the_verified_snapshot_when_file_changes_after_read(
    workspace, monkeypatch
):
    _, _, store = workspace
    preview = preview_text(store)
    receipt, original = export_bytes(store, preview)
    read = feedback._read

    def changed(path, limit):
        content = read(path, limit)
        if path.suffix == ".zip":
            path.write_bytes(b"authored replacement after snapshot")
        return content

    monkeypatch.setattr(feedback, "_read", changed)
    captured, media = store.read_export(receipt["export_id"])
    assert captured == original and media == "application/zip"


@pytest.mark.parametrize("change", ["mask_pixels", "metadata"])
def test_saved_png_projection_rejects_rehashed_metadata_or_missing_mask_pixels(workspace, change):
    _, _, store = workspace
    preview = store.preview(
        [selection(store, "png", rectangles=[{"x": 0, "y": 0, "width": 2, "height": 2}])]
    )
    raw = png_bytes(metadata=change == "metadata")
    asset = preview_dir(store, preview) / "file-0001.png"
    asset.write_bytes(raw)

    def amend(manifest):
        manifest["files"][0].update(sha256=digest(raw), bytes=len(raw))

    rewrite_manifest(store, preview, amend)
    with pytest.raises(FeedbackConflict):
        store.get_preview(preview["preview_id"])


@pytest.mark.parametrize(
    "key",
    [
        "account_name",
        "displayName",
        "authorization_header",
        "log_file_path",
        "access_key_id",
        "requestCookies",
        "userEmail",
        "characterNickName",
        "profilePhoneNumber",
        "absolutePath",
        "loginName",
        "auth_header",
    ],
)
def test_common_private_field_families_are_hidden_and_cannot_be_projected(workspace, key):
    root, _, store = workspace
    (root / "saved/trace.json").write_text(
        json.dumps({key: "AUTHORED_SENSITIVE_FAMILY_VALUE", "status": "failed"}),
        encoding="utf-8",
    )
    chosen = selection(store, "json", json_fields=[{"line": 1, "pointer": "/" + key}])
    detail = store.source_detail(chosen["source_id"], chosen["expected_sha256"])
    field = next(item for item in detail["fields"] if item["pointer"] == "/" + key)
    assert field["selectable"] is False
    assert field["value"] is None
    assert "AUTHORED_SENSITIVE_FAMILY_VALUE" not in json.dumps(detail)
    with pytest.raises(ValueError, match="private"):
        store.preview([chosen])


@pytest.mark.parametrize("change", ["extra_original", "zip_comment", "asset", "appended_bytes"])
def test_even_rehashed_zip_receipts_cannot_hide_unlisted_originals_or_changed_outputs(
    workspace, change
):
    _, _, store = workspace
    preview = preview_text(store)
    receipt, original = export_bytes(store, preview)
    if change == "appended_bytes":
        altered = original + b"AUTHORED_HIDDEN_RAW_ORIGINAL"
    else:
        output = io.BytesIO()
        with (
            zipfile.ZipFile(io.BytesIO(original)) as source,
            zipfile.ZipFile(output, "w") as bundle,
        ):
            for item in source.infolist():
                raw = source.read(item.filename)
                if change == "asset" and item.filename.startswith("evidence/"):
                    raw = b"AUTHORED_CHANGED_ASSET"
                bundle.writestr(item, raw)
            if change == "extra_original":
                bundle.writestr("original-private-file.txt", b"AUTHORED_HIDDEN_RAW_ORIGINAL")
            if change == "zip_comment":
                bundle.comment = b"AUTHORED_HIDDEN_RAW_ORIGINAL"
        altered = output.getvalue()
    path = store.storage_root / "exports" / (receipt["export_id"] + ".zip")
    path.write_bytes(altered)
    receipt.update(sha256=digest(altered), bytes=len(altered))
    path.with_suffix(".json").write_text(json.dumps(receipt), encoding="utf-8")
    with pytest.raises(FeedbackConflict):
        store.read_export(receipt["export_id"])


def test_metadata_free_saved_png_allows_valid_encoder_compression_changes(workspace):
    _, _, store = workspace
    preview = store.preview(
        [selection(store, "png", rectangles=[{"x": 0, "y": 0, "width": 2, "height": 2}])]
    )
    asset = preview_dir(store, preview) / "file-0001.png"
    previous = asset.read_bytes()
    changed = io.BytesIO()
    with Image.open(io.BytesIO(previous)) as image:
        image.save(changed, format="PNG", compress_level=9)
    raw = changed.getvalue()
    assert raw != previous  # Same decoded RGB pixels, independently encoded PNG bytes.
    asset.write_bytes(raw)
    rewrite_manifest(
        store,
        preview,
        lambda manifest: manifest["files"][0].update(sha256=digest(raw), bytes=len(raw)),
    )
    reopened = store.get_preview(preview["preview_id"])
    assert store.read_preview_asset(preview["preview_id"], "file-0001")[0] == raw
    _, exported = export_bytes(store, reopened)
    with zipfile.ZipFile(io.BytesIO(exported)) as bundle:
        assert bundle.read("evidence/file-0001.png") == raw


def test_private_trailing_bytes_inside_png_idat_are_rejected(workspace):
    _, _, store = workspace
    preview = store.preview([selection(store, "png")])
    asset = preview_dir(store, preview) / "file-0001.png"
    raw = asset.read_bytes()
    index = raw.index(b"IDAT")
    size = int.from_bytes(raw[index - 4 : index], "big")
    payload = raw[index + 4 : index + 4 + size] + b"AUTHORED_HIDDEN_IDAT_BYTES"
    chunk = b"IDAT" + payload
    altered = raw[: index - 4] + len(payload).to_bytes(4, "big") + chunk
    altered += (zlib.crc32(chunk) & 0xFFFFFFFF).to_bytes(4, "big") + raw[index + size + 8 :]
    asset.write_bytes(altered)
    rewrite_manifest(
        store,
        preview,
        lambda manifest: manifest["files"][0].update(sha256=digest(altered), bytes=len(altered)),
    )
    with pytest.raises(FeedbackConflict):
        store.get_preview(preview["preview_id"])
