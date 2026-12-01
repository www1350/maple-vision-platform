"""Independent sessions exercise real D08 bytes without creating acceptance results."""

import copy
import hashlib
import io
import json
import shutil
import sqlite3
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from maple_vision import feedback_bundle as feedback
from maple_vision import feedback_practice as practice
from maple_vision import feedback_practice_workbench as service_module
from maple_vision.acceptance_ledger import AcceptanceLedger
from maple_vision.catalog import canonical_json
from maple_vision.feedback_practice_workbench import FeedbackPracticeWorkbench
from maple_vision.workbench import Workbench
from maple_vision.workbench_api import create_app

ORIGIN = "http://127.0.0.1"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    return (canonical_json(value) + "\n").encode()


def authored_environment():
    return {
        "operating_system": "Linux",
        "architecture": "x86_64",
        "python_implementation": "CPython",
        "python_version": "3.12.10",
        "package_name": "maple-vision-platform",
        "package_version": "0.13.0",
    }


@pytest.fixture
def service(tmp_path):
    return FeedbackPracticeWorkbench(
        tmp_path / "practice", environment_provider=authored_environment
    )


@pytest.mark.parametrize("fail_initialization", [False, True])
def test_initialization_closes_database_without_garbage_collection(
    tmp_path, monkeypatch, fail_initialization
):
    original_connect = sqlite3.connect
    retained = []

    class ObservedConnection(sqlite3.Connection):
        def execute(self, statement, *args):
            if fail_initialization and statement.startswith("CREATE TABLE"):
                raise RuntimeError("authored schema creation interruption")
            return super().execute(statement, *args)

    def connect(*args, **kwargs):
        connection = original_connect(*args, factory=ObservedConnection, **kwargs)
        retained.append(connection)
        return connection

    monkeypatch.setattr(service_module.sqlite3, "connect", connect)
    try:
        if fail_initialization:
            with pytest.raises(RuntimeError, match="schema creation interruption"):
                FeedbackPracticeWorkbench(tmp_path / "practice")
        else:
            FeedbackPracticeWorkbench(tmp_path / "practice")
        assert len(retained) == 1
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            retained[0].execute("SELECT 1")
    finally:
        for connection in retained:
            connection.close()


def start(service):
    return service.create("target-wait-v1", confirmed=True)


def selection_for(inventory, asset_id):
    source_id = next(
        row["source_id"] for row in inventory["example"]["assets"] if row["asset_id"] == asset_id
    )
    return copy.deepcopy(
        next(row for row in inventory["default_selections"] if row["source_id"] == source_id)
    )


def source_path(service, inventory, asset_id):
    asset = next(row for row in inventory["example"]["assets"] if row["asset_id"] == asset_id)
    return service.root / "sessions" / inventory["practice_id"] / "sources" / asset["file"]


def export_preview(service, inventory, preview):
    return service.export(
        inventory["practice_id"],
        preview_id=preview["preview_id"],
        expected_preview_sha256=preview["preview_sha256"],
        confirmed=True,
    )


def test_create_and_reopen_preserve_source_identity_and_detach_defaults(service):
    catalog = service.catalog()
    assert catalog["examples"][0]["example_id"] == "target-wait-v1"
    first = start(service)
    identity = first["practice_id"]
    assert len(identity) == 32
    assert not {"ledger_id", "revision", "binding_sha256", "attempt_id"} & set(first)
    assert first["scope"] == "self_authored_feedback_practice"
    assert first["environment_observed_at"] == "practice_session_creation"
    assert len(first["sources"]) == len(first["default_selections"]) == 4
    assert first["is_execution_attempt"] is False
    assert first["attempt_denominator_contribution"] == 0
    assert first["ready_for_user_acceptance"] is False
    assert all(value == 0 for value in first["example"]["operations_performed"].values())
    assert first["observed_environment"] == authored_environment()
    second_service = FeedbackPracticeWorkbench(service.root)
    assert second_service.get(identity) == first
    first["example"]["assets"][0]["event_ids"].clear()
    first["default_selections"][0]["expected_sha256"] = "0" * 64
    assert service.get(identity) == second_service.get(identity)
    assert service.get(identity) != first


def test_actual_mask_partial_json_preview_and_zip_are_exact_and_source_unchanged(service):
    inventory = start(service)
    identity = inventory["practice_id"]
    png = selection_for(inventory, "wait-frame")
    original_path = source_path(service, inventory, "wait-frame")
    original = original_path.read_bytes()
    png["rectangles"] = [{"x": 0, "y": 0, "width": 20, "height": 20}]
    text = selection_for(inventory, "diagnostic")
    assert len(text["json_fields"]) > 1
    text["json_fields"] = text["json_fields"][:1]
    preview = service.preview(identity, [png, text])
    context = preview["context"]
    assert context["context_scope"] == "feedback_practice_only"
    assert context["practice_id"] == identity
    assert context["practice"]["omitted_asset_ids"] == ["events", "start-frame"]
    selected = context["practice"]["selected_assets"]
    assert [row["asset_id"] for row in selected] == ["diagnostic", "wait-frame"]
    assert selected[0]["coverage"] == "selected_fields_only"
    assert selected[1]["frame_sequence"] == 1
    assert selected[1]["event_ids"] == ["target-wait"]
    assert context["practice"]["event_links_are_source_associations_only"] is True
    assert {row["source_id"] for row in selected} == {row["source_id"] for row in preview["files"]}
    contents = {}
    for entry in preview["files"]:
        data, media = service.read_preview_asset(identity, preview["preview_id"], entry["file_id"])
        assert sha(data) == entry["sha256"] and len(data) == entry["bytes"]
        assert media == entry["media_type"]
        contents[entry["archive_path"]] = data
    with Image.open(io.BytesIO(original)) as before:
        with Image.open(io.BytesIO(contents[preview["files"][0]["archive_path"]])) as after:
            assert before.getpixel((2, 2)) != (0, 0, 0)
            assert after.getpixel((2, 2)) == (0, 0, 0)
            assert after.getpixel((30, 30)) == before.convert("RGB").getpixel((30, 30))
            assert not after.info
    text_entry = preview["files"][1]
    assert text_entry["transform"]["selected_field_count"] == 1
    assert text_entry["transform"]["original_included"] is False
    assert text_entry["transform"]["original_keys_and_structure_included"] is False
    assert original_path.read_bytes() == original
    exported = export_preview(service, inventory, preview)
    saved_receipt = json.loads(
        (
            service.root
            / "sessions"
            / identity
            / "feedback"
            / "exports"
            / (exported["export_id"] + ".json")
        ).read_bytes()
    )
    assert "download_url" not in saved_receipt
    assert {key: value for key, value in exported.items() if key != "download_url"} == saved_receipt
    raw, media = service.read_export(identity, exported["export_id"])
    assert media == "application/zip"
    assert sha(raw) == exported["sha256"] and len(raw) == exported["bytes"]
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        assert bundle.namelist() == ["manifest.json", *contents]
        assert json.loads(bundle.read("manifest.json")) == preview["manifest"]
        for name, content in contents.items():
            assert bundle.read(name) == content
        manifest_bytes = bundle.read("manifest.json")
        assert str(service.root).encode() not in manifest_bytes
        assert b"source_path" not in manifest_bytes.replace(b"source_paths_included", b"")
        assert b"data_base64" not in manifest_bytes
    with pytest.raises(feedback.FeedbackConflict, match="already exists"):
        export_preview(service, inventory, preview)


@pytest.mark.parametrize("confirmed", [False, 1, "true", None])
def test_create_requires_exact_explicit_confirmation(service, confirmed):
    with pytest.raises(ValueError):
        service.create("target-wait-v1", confirmed=confirmed)
    assert not (service.root / "sessions").exists()


@pytest.mark.parametrize("example_id", ["../target-wait-v1", "actual-user-run", "", 1])
def test_only_known_packaged_example_is_readable(service, example_id):
    with pytest.raises((KeyError, ValueError)):
        service.create(example_id, confirmed=True)
    assert not (service.root / "sessions").exists()


def test_cross_session_sources_previews_exports_and_copied_zip_are_rejected(service):
    first, second = start(service), start(service)
    assert first["practice_id"] != second["practice_id"]
    assert not {row["source_id"] for row in first["sources"]} & {
        row["source_id"] for row in second["sources"]
    }
    selection = selection_for(first, "start-frame")
    with pytest.raises(KeyError):
        service.preview(second["practice_id"], [selection])
    with pytest.raises(KeyError):
        service.source_detail(
            second["practice_id"], selection["source_id"], selection["expected_sha256"]
        )
    preview = service.preview(first["practice_id"], [selection])
    exported = export_preview(service, first, preview)
    with pytest.raises(KeyError):
        service.get_preview(second["practice_id"], preview["preview_id"])
    with pytest.raises(KeyError):
        service.read_export(second["practice_id"], exported["export_id"])
    source = service.root / "sessions" / first["practice_id"] / "feedback" / "exports"
    destination = service.root / "sessions" / second["practice_id"] / "feedback" / "exports"
    shutil.copytree(source, destination)
    with pytest.raises((KeyError, ValueError)):
        service.read_export(second["practice_id"], exported["export_id"])


def test_changed_source_cannot_be_reapproved_with_new_client_hash_and_zip_survives(service):
    inventory = start(service)
    identity = inventory["practice_id"]
    selection = selection_for(inventory, "events")
    preview = service.preview(identity, [selection])
    exported = export_preview(service, inventory, preview)
    zip_before = service.read_export(identity, exported["export_id"])
    path = source_path(service, inventory, "events")
    path.write_bytes(b'{"private_nickname":"changed-after-capture"}\n')
    changed_hash = sha(path.read_bytes())
    with pytest.raises(ValueError):
        service.get(identity)
    with pytest.raises(ValueError):
        service.source_detail(identity, selection["source_id"], changed_hash)
    with pytest.raises(ValueError):
        service.preview(identity, [{**selection, "expected_sha256": changed_hash}])
    with pytest.raises(ValueError):
        service.get_preview(identity, preview["preview_id"])
    assert service.read_export(identity, exported["export_id"]) == zip_before


def test_source_swap_after_inventory_is_still_compared_to_registered_bytes(service, monkeypatch):
    inventory = start(service)
    selection = selection_for(inventory, "events")
    path = source_path(service, inventory, "events")
    original = service._inventory

    def swap_after_inventory(receipt, store):
        result = original(receipt, store)
        path.write_bytes(b'{"new_source":true}')
        return result

    monkeypatch.setattr(service, "_inventory", swap_after_inventory)
    with pytest.raises(feedback.FeedbackConflict):
        service.source_detail(
            inventory["practice_id"], selection["source_id"], selection["expected_sha256"]
        )


def test_preview_confirmation_is_exact_and_actual_output_tampering_is_rejected(service):
    inventory = start(service)
    identity = inventory["practice_id"]
    preview = service.preview(identity, [selection_for(inventory, "start-frame")])
    for confirmed in (False, 1, "true"):
        with pytest.raises(ValueError):
            service.export(
                identity,
                preview_id=preview["preview_id"],
                expected_preview_sha256=preview["preview_sha256"],
                confirmed=confirmed,
            )
    with pytest.raises(feedback.FeedbackConflict):
        service.export(
            identity,
            preview_id=preview["preview_id"],
            expected_preview_sha256="f" * 64,
            confirmed=True,
        )
    file = (
        service.root
        / "sessions"
        / identity
        / "feedback"
        / "previews"
        / preview["preview_id"]
        / "file-0001.png"
    )
    file.write_bytes(b"not a PNG")
    with pytest.raises(ValueError):
        export_preview(service, inventory, preview)
    assert not (file.parent.parent.parent / "exports").exists()


def test_self_consistent_preview_rewrite_cannot_forge_observed_environment(service):
    inventory = start(service)
    identity = inventory["practice_id"]
    preview = service.preview(identity, [selection_for(inventory, "start-frame")])
    root = service.root / "sessions" / identity / "feedback" / "previews" / preview["preview_id"]
    manifest = json.loads((root / "manifest.json").read_bytes())
    manifest["context"]["observed_environment"]["operating_system"] = "Windows"
    manifest_bytes = encoded(manifest)
    (root / "manifest.json").write_bytes(manifest_bytes)
    (root / "receipt.json").write_bytes(
        encoded(
            {
                "schema_version": 1,
                "preview_id": preview["preview_id"],
                "preview_sha256": sha(manifest_bytes),
            }
        )
    )
    with pytest.raises(practice.FeedbackPracticeConflict):
        service.get_preview(identity, preview["preview_id"])
    with pytest.raises(practice.FeedbackPracticeConflict):
        service.export(
            identity,
            preview_id=preview["preview_id"],
            expected_preview_sha256=sha(manifest_bytes),
            confirmed=True,
        )


@pytest.mark.parametrize(
    "limit,value", [("MAX_SOURCES", 3), ("MAX_TOTAL_BYTES", 1000), ("MAX_TEXT_BYTES", 10)]
)
def test_actual_downstream_inventory_budget_runs_before_publication(
    service, monkeypatch, limit, value
):
    inventory = feedback.FeedbackStore.inventory
    visited = []

    def constrained_store(store):
        visited.append(store.evidence_root)
        with monkeypatch.context() as patch:
            patch.setattr(feedback, limit, value)
            if limit == "MAX_SOURCES":
                feedback.FeedbackStore(
                    store.evidence_root, store.storage_root, list(store._sources.values())
                )
            return inventory(store)

    monkeypatch.setattr(feedback.FeedbackStore, "inventory", constrained_store)
    with pytest.raises(ValueError):
        start(service)
    assert visited and visited[0].parent == service.root / "staging"
    assert list((service.root / "staging").iterdir()) == []
    assert list((service.root / "sessions").iterdir()) == []
    with sqlite3.connect(service.database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM practice_sessions").fetchone()[0] == 0


def test_post_rename_failure_is_not_visible_and_orphan_still_consumes_capacity(
    service, monkeypatch
):
    monkeypatch.setattr(service_module, "MAX_PRACTICE_SESSIONS", 1)

    def fail_after_publish(*args):
        raise RuntimeError("authored failure after rename")

    monkeypatch.setattr(service, "_dto", fail_after_publish)
    with pytest.raises(RuntimeError, match="after rename"):
        start(service)
    orphan = list((service.root / "sessions").iterdir())
    assert len(orphan) == 1 and (orphan[0] / "session.json").is_file()
    assert list((service.root / "staging").iterdir()) == []
    with pytest.raises(KeyError):
        service.get(orphan[0].name)
    with pytest.raises(practice.FeedbackPracticeConflict, match="上限"):
        start(service)
    assert list((service.root / "sessions").iterdir()) == orphan


def test_session_capacity_is_atomic_across_service_instances(service, monkeypatch):
    monkeypatch.setattr(service_module, "MAX_PRACTICE_SESSIONS", 1)
    barrier = threading.Barrier(2)

    def environment():
        barrier.wait(timeout=5)
        return authored_environment()

    one = FeedbackPracticeWorkbench(service.root, environment_provider=environment)
    two = FeedbackPracticeWorkbench(service.root, environment_provider=environment)

    def create(instance):
        try:
            return start(instance)
        except practice.FeedbackPracticeConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, (one, two)))
    successful = [result for result in results if result is not None]
    assert len(successful) == 1
    assert service.get(successful[0]["practice_id"]) == successful[0]
    assert len(list((service.root / "sessions").iterdir())) == 1


def test_unregistered_stage_from_process_crash_also_consumes_capacity(service, monkeypatch):
    monkeypatch.setattr(service_module, "MAX_PRACTICE_SESSIONS", 1)
    orphan = service.root / "staging" / "practice-interrupted"
    orphan.mkdir(parents=True)
    with pytest.raises(practice.FeedbackPracticeConflict, match="上限"):
        start(service)
    assert orphan.is_dir()
    assert not (service.root / "sessions").exists()


def test_failed_stage_does_not_remove_another_session(service, monkeypatch):
    original = start(service)
    saved = source_path(service, original, "start-frame").read_bytes()
    publish = service_module._publish

    def fail_source(path, *args):
        if path.name == "frame-001.png":
            raise RuntimeError("authored write failure")
        return publish(path, *args)

    monkeypatch.setattr(service_module, "_publish", fail_source)
    with pytest.raises(RuntimeError, match="write failure"):
        start(service)
    assert list((service.root / "staging").iterdir()) == []
    assert service.get(original["practice_id"]) == original
    assert source_path(service, original, "start-frame").read_bytes() == saved


@pytest.mark.parametrize("target", ["root", "source", "database"])
def test_links_cannot_supply_practice_session_sources_or_registry(service, tmp_path, target):
    inventory = start(service)
    if target == "root":
        link = tmp_path / "linked-root"
        try:
            link.symlink_to(service.root, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks require platform permission")
        with pytest.raises(ValueError):
            FeedbackPracticeWorkbench(link)
        return
    path = service.database if target == "database" else source_path(service, inventory, "events")
    copy_path = tmp_path / "same-bytes"
    copy_path.write_bytes(path.read_bytes())
    path.unlink()
    try:
        path.symlink_to(copy_path)
    except OSError:
        pytest.skip("symlinks require platform permission")
    with pytest.raises(ValueError):
        service.get(inventory["practice_id"])


def test_environment_export_excludes_freely_supplied_host_and_local_version_labels(monkeypatch):
    monkeypatch.setattr(service_module.platform, "system", lambda: "PRIVATE_SYSTEM_NAME")
    monkeypatch.setattr(service_module.platform, "machine", lambda: "PRIVATE_MACHINE_NAME")
    monkeypatch.setattr(service_module.platform, "python_implementation", lambda: "PRIVATE_IMPL")
    monkeypatch.setattr(service_module.importlib.metadata, "version", lambda name: "0.13.0+private")
    snapshot = service_module.observed_practice_environment()
    assert snapshot["operating_system"] == snapshot["architecture"] == "other"
    assert snapshot["python_implementation"] == "other"
    assert snapshot["package_version"] is None
    assert "PRIVATE" not in canonical_json(snapshot)


def test_api_from_fresh_workspace_has_no_ledger_or_task_side_effects(tmp_path, monkeypatch):
    def prohibited(*args, **kwargs):
        raise AssertionError("practice must not create execution or acceptance results")

    for name in ("create", "record_user_result", "record_developer_result"):
        monkeypatch.setattr(AcceptanceLedger, name, prohibited)
    monkeypatch.setattr(Workbench, "submit", prohibited)
    app = create_app(tmp_path / "workspace")
    with TestClient(app, base_url=ORIGIN) as client:
        acceptance_before = {
            path.relative_to(app.state.acceptance.root).as_posix(): sha(path.read_bytes())
            for path in app.state.acceptance.root.rglob("*")
            if path.is_file()
        }
        counts_before = client.get("/api/saved-run-evidence").json()
        assert client.get("/api/jobs").json() == []
        catalog = client.get("/api/feedback-practice")
        assert catalog.status_code == 200
        body = {"example_id": catalog.json()["examples"][0]["example_id"], "confirmed": True}
        result = client.post("/api/feedback-practice/sessions", json=body)
        assert result.status_code == 201, result.text
        inventory = result.json()
        path = "/api/feedback-practice/sessions/" + inventory["practice_id"]
        assert client.get(path).json() == inventory
        selection = selection_for(inventory, "start-frame")
        selection["rectangles"] = [{"x": 0, "y": 0, "width": 12, "height": 12}]
        result = client.post(path + "/previews", json={"selections": [selection]})
        assert result.status_code == 201, result.text
        preview = result.json()
        entry = preview["files"][0]
        actual = client.get(
            path + "/previews/" + preview["preview_id"] + "/files/" + entry["file_id"]
        )
        assert actual.status_code == 200 and sha(actual.content) == entry["sha256"]
        result = client.post(
            path + "/exports",
            json={
                "preview_id": preview["preview_id"],
                "expected_preview_sha256": preview["preview_sha256"],
                "confirmed": True,
            },
        )
        assert result.status_code == 201, result.text
        export_receipt = result.json()
        assert export_receipt["download_url"] == path + "/exports/" + export_receipt["export_id"]
        exported = client.get(export_receipt["download_url"])
        assert exported.status_code == 200 and exported.headers["content-type"] == "application/zip"
        assert sha(exported.content) == export_receipt["sha256"]
        assert len(exported.content) == export_receipt["bytes"]
        assert "feedback-practice" in exported.headers["content-disposition"]
        assert client.get("/api/saved-run-evidence").json() == counts_before
        assert client.get("/api/jobs").json() == []
        assert acceptance_before == {
            path.relative_to(app.state.acceptance.root).as_posix(): sha(path.read_bytes())
            for path in app.state.acceptance.root.rglob("*")
            if path.is_file()
        }
        assert app.state.acceptance.ledger.list_summaries()["pagination"]["total"] == 0
    with TestClient(create_app(tmp_path / "workspace"), base_url=ORIGIN) as client:
        assert client.get(path).json() == inventory
        assert client.get(path + "/exports/" + preview["preview_id"]).content == exported.content


@pytest.mark.parametrize(
    "extra",
    [
        {"path": "/private/file"},
        {"binding": {}},
        {"confirmed": 1},
        {"confirmed": False},
        {"example_id": "../../file"},
    ],
)
def test_api_rejects_arbitrary_paths_bindings_and_nonliteral_confirmation(tmp_path, extra):
    with TestClient(create_app(tmp_path / "workspace"), base_url=ORIGIN) as client:
        response = client.post(
            "/api/feedback-practice/sessions",
            json={"example_id": "target-wait-v1", "confirmed": True, **extra},
        )
        assert response.status_code == 422
        assert not (tmp_path / "workspace" / "feedback-practice" / "sessions").exists()


def test_api_cross_session_unknown_and_corrupted_sources_return_closed_errors(tmp_path):
    with TestClient(create_app(tmp_path / "workspace"), base_url=ORIGIN) as client:
        body = {"example_id": "target-wait-v1", "confirmed": True}
        first = client.post("/api/feedback-practice/sessions", json=body).json()
        second = client.post("/api/feedback-practice/sessions", json=body).json()
        selection = selection_for(first, "events")
        base = "/api/feedback-practice/sessions/" + second["practice_id"]
        assert client.post(base + "/previews", json={"selections": [selection]}).status_code == 404
        assert client.get("/api/feedback-practice/sessions/" + "0" * 32).status_code == 404
        base = "/api/feedback-practice/sessions/" + first["practice_id"]
        assert (
            client.post(
                base + "/previews", json={"selections": [selection], "expected_revision": 0}
            ).status_code
            == 422
        )
        source = (
            tmp_path
            / "workspace"
            / "feedback-practice"
            / "sessions"
            / first["practice_id"]
            / "sources"
            / "events.json"
        )
        source.write_bytes(b"{}")
        assert client.get(base).status_code == 409
        assert client.post(base + "/previews", json={"selections": [selection]}).status_code == 409
