"""Authored operation receipts are engineering evidence, never user acceptance."""

import copy
import hashlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from maple_vision import feedback_practice_workbench as service_module
from maple_vision.catalog import canonical_json
from maple_vision.feedback_practice import FeedbackPracticeConflict
from maple_vision.feedback_practice_workbench import FeedbackPracticeWorkbench


def sha(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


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


def command(action, practice_id=None, **payload):
    return {"action": action, "practice_id": practice_id, "payload": payload}


def start_command():
    return command("start", example_id="target-wait-v1", confirmed=True)


def begin(service):
    receipt = service.execute_operation(uuid4().hex, start_command())
    assert receipt["state"] == "completed"
    return receipt["result"]


def selection(session, asset_id="start-frame"):
    source_id = next(
        asset["source_id"]
        for asset in session["example"]["assets"]
        if asset["asset_id"] == asset_id
    )
    return copy.deepcopy(
        next(row for row in session["default_selections"] if row["source_id"] == source_id)
    )


def test_start_receipt_binds_real_source_and_idempotence_without_new_session(service, monkeypatch):
    identity, request = uuid4().hex, start_command()
    calls = []
    original = service.create

    def counted(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "create", counted)
    receipt = service.execute_operation(identity, request)
    assert len(calls) == 1
    assert receipt["operation_id"] == identity
    assert receipt["command_sha256"] == sha(request)
    assert receipt["receipt_sha256"] == sha(
        {key: value for key, value in receipt.items() if key != "receipt_sha256"}
    )
    assert receipt["practice_id"] == receipt["result"]["practice_id"]
    assert receipt["result"] == service.get(receipt["practice_id"])
    assert receipt["evidence"]["capture_sha256"] == receipt["result"]["example"]["capture_sha256"]
    assert len(receipt["evidence"]["sources"]) == 4
    assert receipt["evidence"]["preview"] is None
    assert receipt["evidence"]["export"] is None
    assert receipt["evidence"]["ready_for_user_acceptance"] is False
    assert service.execute_operation(identity, request) == receipt
    assert service.operation_receipt(identity, request) == receipt
    assert len(calls) == len(list((service.root / "sessions").iterdir())) == 1


def test_same_operation_with_other_command_or_session_never_reexecutes(service):
    session = begin(service)
    identity = uuid4().hex
    request = command("preview", session["practice_id"], selections=[selection(session)])
    service.execute_operation(identity, request)
    changed = copy.deepcopy(request)
    changed["payload"]["selections"][0]["rectangles"] = [{"x": 0, "y": 0, "width": 4, "height": 4}]
    with pytest.raises(FeedbackPracticeConflict):
        service.execute_operation(identity, changed)
    changed = copy.deepcopy(request)
    changed["practice_id"] = begin(service)["practice_id"]
    with pytest.raises(FeedbackPracticeConflict):
        service.operation_receipt(identity, changed)


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_two_workers_execute_one_business_call_and_pending_stays_unknown(
    service, monkeypatch, journal_mode
):
    with sqlite3.connect(service.database) as connection:
        assert (
            connection.execute("PRAGMA journal_mode=" + journal_mode).fetchone()[0].upper()
            == journal_mode
        )
    entered, finish = threading.Event(), threading.Event()
    identity, request = uuid4().hex, start_command()
    original = service.create
    calls = []

    def blocked(*args, **kwargs):
        calls.append(1)
        entered.set()
        assert finish.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "create", blocked)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(service.execute_operation, identity, request)
        try:
            assert entered.wait(5)
            other = FeedbackPracticeWorkbench(service.root)
            pending = other.execute_operation(identity, request)
            assert pending["state"] == "unknown"
            assert pending["error_code"] == "operation_incomplete"
            assert pending["result"] is pending["evidence"] is None
            assert len(calls) == 1
        finally:
            finish.set()
        completed = future.result(timeout=5)
    assert completed["state"] == "completed"
    assert service.operation_receipt(identity, request) == completed


def test_business_success_without_outbox_completion_never_guesses_or_replays(service, monkeypatch):
    identity, request = uuid4().hex, start_command()

    def lose_completion(*args, **kwargs):
        raise OSError("authored completion fault")

    monkeypatch.setattr(service, "_complete_operation", lose_completion)
    with pytest.raises(OSError):
        service.execute_operation(identity, request)
    assert len(list((service.root / "sessions").iterdir())) == 1
    restarted = FeedbackPracticeWorkbench(service.root)
    pending = restarted.operation_receipt(identity, request)
    assert pending["state"] == "unknown"
    assert pending["practice_id"] is None
    assert restarted.execute_operation(identity, request) == pending
    assert len(list((service.root / "sessions").iterdir())) == 1


def test_business_failure_is_finite_private_free_and_not_retried(service, monkeypatch):
    identity, request = uuid4().hex, start_command()
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise OSError("/private/authored-fixture/secret-path")

    monkeypatch.setattr(service, "create", fail)
    receipt = service.execute_operation(identity, request)
    assert receipt["state"] == "failed"
    assert receipt["error_code"] == "operation_io_error"
    assert receipt["result"] is receipt["evidence"] is None
    assert "secret-path" not in canonical_json(receipt)
    assert service.execute_operation(identity, request) == receipt
    assert len(calls) == 1


def test_read_operation_does_not_execute_create_or_publish_and_missing_is_none(
    service, monkeypatch
):
    identity, request = uuid4().hex, start_command()
    assert service.operation_receipt(identity, request) is None
    receipt = service.execute_operation(identity, request)

    def forbidden(*args, **kwargs):
        raise AssertionError("read-only receipt must not execute a business command")

    for name in ("create", "preview", "export"):
        monkeypatch.setattr(service, name, forbidden)
    assert service.operation_receipt(identity, request) == receipt


def test_rehashed_database_receipt_cannot_switch_the_created_session(service):
    identity, request = uuid4().hex, start_command()
    first = service.execute_operation(identity, request)
    replacement = service.execute_operation(uuid4().hex, request)
    changed = copy.deepcopy(first)
    for key in ("practice_id", "result", "evidence"):
        changed[key] = replacement[key]
    changed["receipt_sha256"] = sha(
        {key: value for key, value in changed.items() if key != "receipt_sha256"}
    )
    raw = canonical_json(changed)
    with sqlite3.connect(service.database) as connection:
        connection.execute(
            "UPDATE practice_operations SET receipt=?, receipt_sha256=? WHERE operation_id=?",
            (raw, hashlib.sha256(raw.encode()).hexdigest(), identity),
        )
    with pytest.raises(FeedbackPracticeConflict):
        service.operation_receipt(identity, request)


def reseal(service, identity, receipt, *, replace_fixed_file=False):
    receipt = copy.deepcopy(receipt)
    receipt["receipt_sha256"] = sha(
        {key: value for key, value in receipt.items() if key != "receipt_sha256"}
    )
    raw = canonical_json(receipt).encode("utf-8")
    with sqlite3.connect(service.database) as connection:
        connection.execute(
            "UPDATE practice_operations SET receipt=?, receipt_sha256=? WHERE operation_id=?",
            (raw.decode(), hashlib.sha256(raw).hexdigest(), identity),
        )
    if replace_fixed_file:
        (service.root / "operations" / (identity + ".json")).write_bytes(raw)


def prepare_outputs(service):
    session = begin(service)
    picture = selection(session)
    picture["rectangles"] = [{"x": 80, "y": 132, "width": 137, "height": 20}]
    text = selection(session, "diagnostic")
    text["json_fields"] = text["json_fields"][:1]
    text["redact_literals"] = ["AUTHORED_PRIVATE_USER_SELECTION_NOT_IN_OUTPUT"]
    preview_command = command("preview", session["practice_id"], selections=[picture, text])
    preview_id = uuid4().hex
    preview = service.execute_operation(preview_id, preview_command)
    export_command = command(
        "export",
        session["practice_id"],
        preview_id=preview["result"]["preview_id"],
        expected_preview_sha256=preview["result"]["preview_sha256"],
        confirmed=True,
    )
    export_id = uuid4().hex
    exported = service.execute_operation(export_id, export_command)
    return session, preview_id, preview_command, preview, export_id, export_command, exported


def test_completed_four_operation_flow_has_exact_artifacts_and_no_selection_echo(service):
    session, preview_id, request, preview, export_id, export_request, exported = prepare_outputs(
        service
    )
    assert preview["state"] == exported["state"] == "completed"
    assert preview["result"] == service.get_preview(
        session["practice_id"], preview["result"]["preview_id"]
    )
    assert {source["asset_id"] for source in preview["evidence"]["sources"]} == {
        "start-frame",
        "diagnostic",
    }
    assert preview["evidence"]["export"] is None
    assert "AUTHORED_PRIVATE_USER_SELECTION" not in canonical_json(preview)
    assert request["payload"]["selections"][1]["json_fields"][0]["pointer"] not in canonical_json(
        preview["evidence"]
    )
    assert exported["result"]["download_url"].startswith(
        "/api/feedback-practice/sessions/" + session["practice_id"] + "/exports/"
    )
    download_request = command(
        "download", session["practice_id"], export_id=exported["result"]["export_id"]
    )
    download_id = uuid4().hex
    downloaded = service.execute_operation(download_id, download_request)
    data, media_type = service.read_export(session["practice_id"], exported["result"]["export_id"])
    assert downloaded["result"] == {
        "export_id": exported["result"]["export_id"],
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "media_type": media_type,
    }
    assert downloaded["evidence"]["export"] == exported["evidence"]["export"]
    assert downloaded["evidence"]["preview"] == exported["evidence"]["preview"]
    for identity, payload, receipt in (
        (preview_id, request, preview),
        (export_id, export_request, exported),
        (download_id, download_request, downloaded),
    ):
        assert service.execute_operation(identity, payload) == receipt
        assert service.operation_receipt(identity, payload) == receipt
        assert not {"ledger_id", "case_id", "attempt_id", "user_read", "browser_saved"} & set(
            receipt["evidence"]
        )
    with sqlite3.connect(service.database) as connection:
        assert connection.execute("SELECT count(*) FROM practice_sessions").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM practice_operations").fetchone()[0] == 4


def test_completed_receipt_read_is_byte_readonly_even_for_preview_parameters(service, monkeypatch):
    _, identity, request, preview, _, _, _ = prepare_outputs(service)
    before = {
        path.relative_to(service.root): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in service.root.rglob("*")
        if path.is_file()
    }

    def forbidden(*args, **kwargs):
        raise AssertionError("passive verification attempted publication")

    for name in ("create", "preview", "export", "execute_operation"):
        monkeypatch.setattr(service, name, forbidden)
    monkeypatch.setattr(service_module, "_publish", forbidden)
    assert service.operation_receipt(identity, request) == preview
    after = {
        path.relative_to(service.root): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in service.root.rglob("*")
        if path.is_file()
    }
    assert after == before


@pytest.mark.parametrize("same_bytes", [False, True])
def test_resigned_same_session_preview_cannot_replace_original_parameters(service, same_bytes):
    session = begin(service)
    selected = selection(session, "diagnostic" if same_bytes else "start-frame")
    if same_bytes:
        selected["json_fields"] = selected["json_fields"][:1]
        selected["redact_literals"] = ["UNUSED_PRIVATE_LITERAL_A"]
    first_request = command("preview", session["practice_id"], selections=[selected])
    first_id = uuid4().hex
    first = service.execute_operation(first_id, first_request)
    other_request = copy.deepcopy(first_request)
    if same_bytes:
        other_request["payload"]["selections"][0]["redact_literals"] = ["UNUSED_PRIVATE_LITERAL_B"]
    else:
        other_request["payload"]["selections"][0]["rectangles"] = [
            {"x": 0, "y": 0, "width": 8, "height": 8}
        ]
    other = service.execute_operation(uuid4().hex, other_request)
    if same_bytes:
        assert first["result"]["files"][0]["sha256"] == other["result"]["files"][0]["sha256"]
    forged = copy.deepcopy(first)
    forged["result"], forged["evidence"] = other["result"], other["evidence"]
    if same_bytes:
        forged["command_sha256"] = other["command_sha256"]
    reseal(service, first_id, forged, replace_fixed_file=True)
    with pytest.raises(FeedbackPracticeConflict):
        service.operation_receipt(first_id, first_request)
    with pytest.raises(FeedbackPracticeConflict):
        service.execute_operation(first_id, other_request)


@pytest.mark.parametrize("field,value", [("schema_version", True), ("state", "completed ")])
def test_receipt_rehash_does_not_relax_typed_schema(service, field, value):
    identity, request = uuid4().hex, start_command()
    receipt = service.execute_operation(identity, request)
    receipt[field] = value
    reseal(service, identity, receipt, replace_fixed_file=True)
    with pytest.raises(FeedbackPracticeConflict):
        service.operation_receipt(identity, request)


def test_source_drift_blocks_start_and_preview_receipts_but_frozen_zip_remains_bound(service):
    session, preview_id, request, _, export_id, export_request, exported = prepare_outputs(service)
    asset = next(
        asset for asset in session["example"]["assets"] if asset["asset_id"] == "start-frame"
    )
    path = service.root / "sessions" / session["practice_id"] / "sources" / asset["file"]
    original = path.read_bytes()
    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    with pytest.raises(FeedbackPracticeConflict):
        service.operation_receipt(preview_id, request)
    assert service.operation_receipt(export_id, export_request) == exported
    download = service.execute_operation(
        uuid4().hex,
        command("download", session["practice_id"], export_id=exported["result"]["export_id"]),
    )
    assert download["state"] == "completed"
    assert download["result"]["sha256"] == exported["result"]["sha256"]


@pytest.mark.parametrize("kind", ["preview", "export"])
def test_receipt_validates_the_actual_artifact_bytes(service, kind):
    session, preview_id, request, preview, export_id, export_request, exported = prepare_outputs(
        service
    )
    folder = service.root / "sessions" / session["practice_id"] / "feedback"
    if kind == "preview":
        path = folder / "previews" / preview["result"]["preview_id"] / "file-0001.png"
        identity, payload = preview_id, request
    else:
        path = folder / "exports" / (exported["result"]["export_id"] + ".zip")
        identity, payload = export_id, export_request
    raw = path.read_bytes()
    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    with pytest.raises(FeedbackPracticeConflict):
        service.operation_receipt(identity, payload)


def test_lost_commit_after_fixed_receipt_publication_stays_unknown(service, monkeypatch):
    identity, request = uuid4().hex, start_command()
    publish = service_module._publish

    def publish_then_fail(path, *args, **kwargs):
        result = publish(path, *args, **kwargs)
        if path.parent.name == "operations":
            raise OSError("authored failure after immutable publication")
        return result

    monkeypatch.setattr(service_module, "_publish", publish_then_fail)
    with pytest.raises(OSError):
        service.execute_operation(identity, request)
    fixed = service.root / "operations" / (identity + ".json")
    assert json.loads(fixed.read_bytes())["state"] == "completed"
    restarted = FeedbackPracticeWorkbench(service.root)
    pending = restarted.operation_receipt(identity, request)
    assert pending["state"] == "unknown"
    assert restarted.execute_operation(identity, request) == pending
    assert len(list((service.root / "sessions").iterdir())) == 1


def test_orphan_operation_identity_cannot_execute_again_even_below_capacity(service, monkeypatch):
    identity, request = uuid4().hex, start_command()
    service.execute_operation(identity, request)
    with sqlite3.connect(service.database) as connection:
        connection.execute("DELETE FROM practice_operations WHERE operation_id=?", (identity,))
    calls = []
    original = service.create

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "create", counted)
    with pytest.raises(FeedbackPracticeConflict):
        service.execute_operation(identity, request)
    assert calls == []
    assert len(list((service.root / "sessions").iterdir())) == 1


@pytest.mark.parametrize("orphan", [False, True])
def test_operation_quota_counts_pending_and_unregistered_receipts(service, monkeypatch, orphan):
    monkeypatch.setattr(service_module, "MAX_PRACTICE_OPERATIONS", 1)
    identity, request = uuid4().hex, start_command()
    if orphan:
        service.execute_operation(identity, request)
        with sqlite3.connect(service.database) as connection:
            connection.execute("DELETE FROM practice_operations")
    else:
        with monkeypatch.context() as scoped:
            scoped.setattr(
                service, "_complete_operation", lambda *args: (_ for _ in ()).throw(OSError("lost"))
            )
            with pytest.raises(OSError):
                service.execute_operation(identity, request)
    with pytest.raises(FeedbackPracticeConflict, match="数量"):
        service.execute_operation(uuid4().hex, request)
    assert len(list((service.root / "sessions").iterdir())) == 1
    assert (
        service.create("target-wait-v1", confirmed=True)["scope"]
        == "self_authored_feedback_practice"
    )


@pytest.mark.parametrize(
    "bad",
    [
        {
            "action": "start",
            "practice_id": None,
            "payload": {"example_id": "target-wait-v1", "confirmed": 1},
        },
        {
            "action": "start",
            "practice_id": "a" * 32,
            "payload": {"example_id": "target-wait-v1", "confirmed": True},
        },
        {
            "action": "start",
            "practice_id": None,
            "payload": {"example_id": "target-wait-v1", "confirmed": True, "ledger_id": "a" * 32},
        },
        {"action": "preview", "practice_id": "a" * 32, "payload": {"selections": []}},
        {"action": "download", "practice_id": "a" * 32, "payload": {"export_id": "../private"}},
        {"action": "replay", "practice_id": None, "payload": {}},
    ],
)
def test_strict_command_rejects_before_reserving_or_running(service, bad):
    with pytest.raises(ValueError):
        service.execute_operation(uuid4().hex, bad)
    with sqlite3.connect(service.database) as connection:
        assert connection.execute("SELECT count(*) FROM practice_operations").fetchone()[0] == 0
    assert not (service.root / "sessions").exists()


def test_nested_bool_and_oversized_command_are_rejected_before_business(service):
    session = begin(service)
    selected = selection(session)
    selected["rectangles"] = [{"x": True, "y": 0, "width": 1, "height": 1}]
    with pytest.raises(ValueError):
        service.execute_operation(
            uuid4().hex, command("preview", session["practice_id"], selections=[selected])
        )
    selected = selection(session, "diagnostic")
    selected["redact_literals"] = [str(index) + "x" * 1020 for index in range(64)]
    with pytest.raises(ValueError, match="byte limit"):
        service.execute_operation(
            uuid4().hex, command("preview", session["practice_id"], selections=[selected])
        )


def test_returns_detach_and_existing_session_migration_preserves_original_bytes(service):
    session = service.create("target-wait-v1", confirmed=True)
    source = service.root / "sessions" / session["practice_id"] / "session.json"
    raw = source.read_bytes()
    with sqlite3.connect(service.database) as connection:
        connection.execute("DROP TABLE practice_operations")
    reopened = FeedbackPracticeWorkbench(service.root)
    assert reopened.get(session["practice_id"]) == session
    assert source.read_bytes() == raw
    identity = uuid4().hex
    receipt = reopened.execute_operation(identity, start_command())
    original = copy.deepcopy(receipt)
    receipt["result"]["default_selections"].clear()
    receipt["evidence"]["sources"][0]["sha256"] = "0" * 64
    assert reopened.operation_receipt(identity, start_command()) == original


@pytest.mark.parametrize(
    "error,code",
    [
        (KeyError("authored-private-path"), "operation_not_found"),
        (ValueError("authored-private-path"), "operation_invalid"),
        (FeedbackPracticeConflict("authored-private-path"), "operation_conflict"),
        (sqlite3.OperationalError("authored-private-path"), "operation_storage_error"),
        (RuntimeError("authored-private-path"), "operation_failed"),
    ],
)
def test_failure_codes_do_not_store_exception_messages(service, monkeypatch, error, code):
    def failed(*args, **kwargs):
        raise error

    monkeypatch.setattr(service, "create", failed)
    identity, request = uuid4().hex, start_command()
    receipt = service.execute_operation(identity, request)
    assert receipt["state"] == "failed"
    assert receipt["error_code"] == code
    assert "authored-private-path" not in canonical_json(receipt)
    assert service.operation_receipt(identity, request) == receipt


def test_mutating_callers_selection_after_reservation_cannot_change_the_executed_command(
    service, monkeypatch
):
    session = begin(service)
    request = command("preview", session["practice_id"], selections=[selection(session)])
    frozen = copy.deepcopy(request)
    original = service.preview

    def mutate_caller(practice_id, selections):
        request["payload"]["selections"][0]["rectangles"] = [
            {"x": 0, "y": 0, "width": 8, "height": 8}
        ]
        return original(practice_id, selections)

    monkeypatch.setattr(service, "preview", mutate_caller)
    identity = uuid4().hex
    receipt = service.execute_operation(identity, request)
    assert receipt["state"] == "completed"
    assert receipt["command_sha256"] == sha(frozen)
    assert receipt["result"]["files"][0]["transform"]["rectangles"] == []
    assert service.operation_receipt(identity, frozen) == receipt
    with pytest.raises(FeedbackPracticeConflict):
        service.operation_receipt(identity, request)
