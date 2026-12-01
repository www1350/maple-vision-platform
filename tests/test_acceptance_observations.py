"""Authored case boundaries; these are not this user's acceptance observations."""

import copy
import hashlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from maple_vision.acceptance_ledger import AcceptanceConflict
from maple_vision.acceptance_observations import AcceptanceObservations
from maple_vision.acceptance_workbench import AcceptanceWorkbench
from maple_vision.feedback_practice_workbench import FeedbackPracticeWorkbench


def authored_binding(plan):
    return {
        "release_configuration": copy.deepcopy(plan["release_configuration"]),
        "environment": {"scope": "authored_observation_test"},
        "support_combination": None,
        "window_identity": None,
        "key_profile": None,
    }


@pytest.fixture
def service(tmp_path):
    acceptance = AcceptanceWorkbench(tmp_path / "acceptance", binding_provider=authored_binding)
    practice = FeedbackPracticeWorkbench(tmp_path / "practice")
    return AcceptanceObservations(acceptance, practice)


def begin(service):
    ledger = service.acceptance.create()["ledger"]
    case = service.create_case(
        ledger["ledger_id"], case_id="UA12", expected_revision=0, request_id=uuid4().hex
    )
    return ledger["ledger_id"], case


def perform(service, ledger, case, action, payload, request_id=None):
    envelope = service.perform(
        ledger,
        case["case_session_id"],
        action=action,
        request_id=request_id or uuid4().hex,
        expected_case_revision=case["revision"],
        payload=payload,
    )
    return envelope["case_session"], envelope["result"]


def start(service, ledger, case):
    return perform(
        service, ledger, case, "start", {"example_id": "target-wait-v1", "confirmed": True}
    )


def exported_case(service):
    ledger, case = begin(service)
    case, practice = start(service, ledger, case)
    source_id = next(
        item["source_id"]
        for item in practice["example"]["assets"]
        if item["asset_id"] == "start-frame"
    )
    selected = [
        copy.deepcopy(
            next(item for item in practice["default_selections"] if item["source_id"] == source_id)
        )
    ]
    selected[0]["rectangles"] = [{"x": 0, "y": 0, "width": 10, "height": 10}]
    case, preview = perform(service, ledger, case, "preview", {"selections": selected})
    case, exported = perform(
        service,
        ledger,
        case,
        "export",
        {
            "preview_id": preview["preview_id"],
            "expected_preview_sha256": preview["preview_sha256"],
            "confirmed": True,
        },
    )
    return ledger, case, practice, preview, exported


def record(service, ledger, *, revision=0, choice="不符合", case=None, **changes):
    return service.record_user(
        ledger,
        **{
            "schema_version": 2,
            "case_id": "UA12",
            "choice": choice,
            "user_confirmed": True,
            "expected_revision": revision,
            "note": "",
            "case_session_id": case["case_session_id"] if case else None,
            "expected_case_revision": case["revision"] if case else None,
            **changes,
        },
    )


def changed_plan_service(service, monkeypatch):
    raw = service.ledger.plan_path.read_bytes() + b"\n"
    target = service.ledger.root / "plans" / (hashlib.sha256(raw).hexdigest() + ".json")
    target.write_bytes(raw)
    monkeypatch.setattr(
        "maple_vision.acceptance_workbench.materialize_packaged_plan", lambda root: target
    )
    return AcceptanceObservations(
        AcceptanceWorkbench(service.ledger.root, binding_provider=authored_binding),
        service.practice,
    )


def corrupt_source(service, practice):
    asset = practice["example"]["assets"][0]
    path = service.practice.root / "sessions" / practice["practice_id"] / "sources" / asset["file"]
    path.write_bytes(b"authored damaged source, not a PNG")


def test_historical_get_and_list_never_append_recovery_events(service, monkeypatch):
    ledger, case = begin(service)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt("authored process interruption before producer reservation")

    monkeypatch.setattr(service.practice, "execute_operation", interrupted)
    with pytest.raises(KeyboardInterrupt):
        start(service, ledger, case)
    before = service._read(ledger, case["case_session_id"])
    assert before["revision"] == 1
    historical = changed_plan_service(service, monkeypatch)
    assert historical.acceptance.get(ledger)["submission"]["can_record_observation"] is False
    shown = historical.get_case(ledger, case["case_session_id"])
    listed = historical.list_cases(ledger)["case_sessions"]
    assert shown["revision"] == listed[0]["revision"] == 1
    assert shown["operations"][0]["state"] == "requested"
    assert service._read(ledger, case["case_session_id"]) == before


def test_changed_artifact_allows_empty_note_observation_of_same_intact_case(service):
    ledger, case = begin(service)
    case, practice = start(service, ledger, case)
    corrupt_source(service, practice)
    shown = service.get_case(ledger, case["case_session_id"])
    assert shown["evidence_status"] == "unverified"
    result = record(service, ledger, case=shown)
    row = next(row for row in result["ledger"]["user_cases"] if row["id"] == "UA12")
    assert row["status"] == "reported_mismatch"
    assert row["effective_status"] == "evidence_unverified"
    assert result["ledger"]["history"][-1]["note"] == ""
    assert result["submission"]["can_record_observation"] is True
    assert result["ledger"]["ready_for_user_acceptance"] is False


def test_completed_zip_download_survives_source_drift_without_claiming_preview_valid(service):
    ledger, case, practice, preview, exported = exported_case(service)
    original = service.practice.read_export(practice["practice_id"], exported["export_id"])
    corrupt_source(service, practice)
    actual = service.download(ledger, case["case_session_id"], exported["export_id"])
    assert actual == original
    updated = service.get_case(ledger, case["case_session_id"])
    assert updated["events"][-1]["event_type"] == "download_response_prepared"
    assert updated["evidence_status"] == "unverified"
    assert service.download(ledger, case["case_session_id"], exported["export_id"]) == original
    assert service.get_case(ledger, case["case_session_id"])["revision"] == updated["revision"]
    with pytest.raises(ValueError):
        service.get_preview(ledger, case["case_session_id"], preview["preview_id"])


def test_historical_completed_zip_download_is_read_only(service, monkeypatch):
    ledger, case, practice, _, exported = exported_case(service)
    original = service.practice.read_export(practice["practice_id"], exported["export_id"])
    before = service._read(ledger, case["case_session_id"])
    historical = changed_plan_service(service, monkeypatch)
    assert historical.download(ledger, case["case_session_id"], exported["export_id"]) == original
    assert service._read(ledger, case["case_session_id"]) == before
    with pytest.raises(AcceptanceConflict):
        record(historical, ledger)


def test_missing_legacy_evidence_does_not_block_pure_report_or_change_legacy_rules(service):
    ledger, _ = begin(service)
    proof = service.ledger.root / "proof.txt"
    proof.write_text("authored engineering fact", encoding="utf-8")
    old = service.ledger.record_developer_result(
        ledger, "G07", "passed", expected_revision=0, evidence=["proof.txt"]
    )
    original_entry = copy.deepcopy(old["history"][0])
    proof.unlink()
    current = record(service, ledger, revision=1, choice="无法判断")
    assert current["ledger"]["schema_version"] == 2
    assert current["ledger"]["history"][0] == original_entry
    assert current["ledger"]["history"][1]["status"] == "reported_unknown"
    assert current["ledger"]["history"][1]["case_snapshot"] is None
    assert current["submission"]["can_record_observation"] is True
    assert current["submission"]["can_record_user"] is False
    with pytest.raises(ValueError):
        service.ledger.record_user_result(
            ledger, "UA12", "符合", user_confirmed=True, expected_revision=2
        )
    assert service.ledger.get(ledger)["revision"] == 2


def test_request_interruption_without_outbox_is_unknown_and_never_replayed(service, monkeypatch):
    ledger, case = begin(service)
    request_id = uuid4().hex
    calls = []

    def interrupted(*args, **kwargs):
        calls.append(1)
        raise KeyboardInterrupt("authored interruption")

    monkeypatch.setattr(service.practice, "execute_operation", interrupted)
    with pytest.raises(KeyboardInterrupt):
        perform(
            service,
            ledger,
            case,
            "start",
            {"example_id": "target-wait-v1", "confirmed": True},
            request_id,
        )
    recovered = service.get_case(ledger, case["case_session_id"])
    assert recovered["revision"] == 2
    assert recovered["practice_id"] is None
    assert recovered["operations"][0]["state"] == "unknown"
    assert recovered["operations"][0]["error_code"] == "operation_outbox_missing"
    assert service.get_case(ledger, case["case_session_id"]) == recovered
    with pytest.raises(AcceptanceConflict):
        perform(
            service,
            ledger,
            case,
            "start",
            {"example_id": "target-wait-v1", "confirmed": True},
            request_id,
        )
    assert len(calls) == 1
    assert service.practice.root.joinpath("sessions").exists() is False
    observed = record(service, ledger, case=recovered)
    assert observed["ledger"]["history"][0]["case_snapshot"]["association_status"] == "partial"


def test_completed_outbox_recovery_is_read_only_and_same_request_returns_original(
    service, monkeypatch
):
    ledger, case = begin(service)
    request_id = uuid4().hex
    complete = service._complete

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt("authored interruption after producer completion")

    monkeypatch.setattr(service, "_complete", interrupted)
    with pytest.raises(KeyboardInterrupt):
        perform(
            service,
            ledger,
            case,
            "start",
            {"example_id": "target-wait-v1", "confirmed": True},
            request_id,
        )
    assert service._read(ledger, case["case_session_id"])["revision"] == 1
    monkeypatch.setattr(service, "_complete", complete)
    monkeypatch.setattr(
        service.practice,
        "execute_operation",
        lambda *args, **kwargs: pytest.fail("recovery must not execute a producer operation"),
    )
    restored = service.get_case(ledger, case["case_session_id"])
    assert restored["revision"] == 2
    assert restored["operations"][0]["state"] == "completed"
    repeated, result = perform(
        service,
        ledger,
        case,
        "start",
        {"example_id": "target-wait-v1", "confirmed": True},
        request_id,
    )
    assert repeated == restored
    assert result["practice_id"] == restored["practice_id"]
    assert len(list((service.practice.root / "sessions").iterdir())) == 1


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_concurrent_case_requests_reserve_once_and_do_not_hold_acceptance_lock(
    service, monkeypatch, journal_mode
):
    with sqlite3.connect(service.ledger.database) as db:
        assert (
            db.execute("PRAGMA journal_mode=" + journal_mode).fetchone()[0].upper() == journal_mode
        )
    ledger, case = begin(service)
    entered, release = threading.Event(), threading.Event()
    execute = service.practice.execute_operation
    calls = []

    def blocked(*args, **kwargs):
        calls.append(1)
        # The requested event is durable before any producer action; an
        # independent observation may still commit while the producer waits.
        assert service._read(ledger, case["case_session_id"])["revision"] == 1
        entered.set()
        assert release.wait(5)
        return execute(*args, **kwargs)

    monkeypatch.setattr(service.practice, "execute_operation", blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(start, service, ledger, case)
        try:
            assert entered.wait(5)
            assert record(service, ledger)["ledger"]["revision"] == 1
            with pytest.raises(AcceptanceConflict):
                start(service, ledger, case)
        finally:
            release.set()
        final, _ = future.result(timeout=5)
    assert len(calls) == 1
    assert final["operations"][0]["state"] == "completed"
    assert service.ledger.get(ledger)["revision"] == 1
    assert len(final["operations"]) == 1


def test_failed_operation_can_be_reported_without_explanation_and_never_counts_as_pass(service):
    ledger, case = begin(service)
    case, practice = start(service, ledger, case)
    invalid = copy.deepcopy(practice["default_selections"][0])
    invalid["source_id"] = "0" * 64
    with pytest.raises(AcceptanceConflict):
        perform(service, ledger, case, "preview", {"selections": [invalid]})
    failed = service.get_case(ledger, case["case_session_id"])
    assert failed["operations"][-1]["state"] == "failed"
    assert failed["association_status"] == "partial"
    observed = record(service, ledger, case=failed, choice="符合")
    row = next(row for row in observed["ledger"]["user_cases"] if row["id"] == "UA12")
    assert row["status"] == row["effective_status"] == "reported_match"
    assert row["association_status"] == "partial"
    assert observed["ledger"]["ready_for_user_acceptance"] is False


def test_case_chain_tampering_is_not_downgraded_to_missing_evidence(service):
    ledger, case = begin(service)
    case, _ = start(service, ledger, case)
    record(service, ledger, case=case)
    with sqlite3.connect(service.ledger.database) as db:
        db.execute(
            "UPDATE acceptance_case_events SET event_sha256=? "
            "WHERE case_session_id=? AND revision=1",
            ("0" * 64, case["case_session_id"]),
        )
    with pytest.raises(AcceptanceConflict):
        service.acceptance.get(ledger)
    with pytest.raises(AcceptanceConflict):
        record(service, ledger, revision=1)


def test_snapshot_cas_inside_observation_transaction_rejects_new_case_event(service, monkeypatch):
    import maple_vision.acceptance_observations as module

    ledger, case = begin(service)
    case, practice = start(service, ledger, case)
    publish = module.publish_new

    def changed_case(*args, **kwargs):
        publish(*args, **kwargs)
        perform(service, ledger, case, "preview", {"selections": practice["default_selections"]})

    monkeypatch.setattr(module, "publish_new", changed_case)
    with pytest.raises(AcceptanceConflict):
        record(service, ledger, case=case)
    assert service.ledger.get(ledger)["history"] == []
    assert service.get_case(ledger, case["case_session_id"])["revision"] > case["revision"]


def test_case_public_views_and_automatic_files_never_copy_private_processing_parameters(service):
    ledger, case = begin(service)
    case, practice = start(service, ledger, case)
    source_id = next(
        asset["source_id"]
        for asset in practice["example"]["assets"]
        if asset["asset_id"] == "diagnostic"
    )
    selected = copy.deepcopy(
        next(item for item in practice["default_selections"] if item["source_id"] == source_id)
    )
    private_literal = "private-redaction-parameter-DO-NOT-COPY"
    selected["redact_literals"] = [private_literal]
    case, _ = perform(service, ledger, case, "preview", {"selections": [selected]})
    result = record(service, ledger, case=case)
    automatic = service.ledger.read_evidence(result["ledger"]["history"][0]["evidence"][0]["path"])
    for value in (
        service.get_case(ledger, case["case_session_id"]),
        service.list_cases(ledger),
        result,
    ):
        raw = json.dumps(value)
        assert private_literal not in raw
        assert "redact_literals" not in raw
        assert '"json_fields"' not in raw
        assert '"default_selections"' not in raw
    assert private_literal.encode() not in automatic
    assert b'"json_fields"' not in automatic
    with sqlite3.connect(service.ledger.database) as db:
        commands = "\n".join(
            row[0] for row in db.execute("SELECT command_json FROM acceptance_case_operations")
        )
    assert private_literal in commands


def test_reused_case_creation_request_and_operation_budget_preserve_existing_result(
    service, monkeypatch
):
    import maple_vision.acceptance_observations as module

    ledger = service.acceptance.create()["ledger"]["ledger_id"]
    request_id = uuid4().hex
    case = service.create_case(ledger, case_id="UA12", expected_revision=0, request_id=request_id)
    monkeypatch.setattr(module, "MAX_CASE_SESSIONS", 1)
    assert (
        service.create_case(ledger, case_id="UA12", expected_revision=0, request_id=request_id)
        == case
    )
    with pytest.raises(ValueError, match="full"):
        service.create_case(ledger, case_id="UA12", expected_revision=0, request_id=uuid4().hex)
    case, practice = start(service, ledger, case)
    monkeypatch.setattr(module, "MAX_CASE_OPERATIONS", 1)
    with pytest.raises(ValueError, match="full"):
        perform(service, ledger, case, "preview", {"selections": practice["default_selections"]})
    assert service.get_case(ledger, case["case_session_id"]) == case


def test_invalid_command_is_rejected_before_journal_and_never_poison_recovery(service):
    ledger, case = begin(service)
    case, _ = start(service, ledger, case)
    with pytest.raises(ValueError, match="bounded selections"):
        perform(service, ledger, case, "preview", {"selections": []})
    assert service.get_case(ledger, case["case_session_id"]) == case
    assert record(service, ledger, case=case)["ledger"]["revision"] == 1


@pytest.mark.parametrize("expected_case_revision", [False, 0.0])
def test_direct_case_observation_rejects_revision_type_alias_before_writing_files(
    service, expected_case_revision
):
    ledger, case = begin(service)
    with pytest.raises(ValueError, match="revision"):
        record(service, ledger, case=case, expected_case_revision=expected_case_revision)
    assert service.ledger.get(ledger)["history"] == []
    assert not (service.ledger.root / "case-evidence").exists()


def test_interrupted_completion_with_lost_artifact_remains_reportable_without_replay(
    service, monkeypatch
):
    ledger, case = begin(service)
    complete = service._complete

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt("authored interruption after actual producer completion")

    monkeypatch.setattr(service, "_complete", interrupted)
    with pytest.raises(KeyboardInterrupt):
        start(service, ledger, case)
    with sqlite3.connect(service.practice.database) as db:
        operation = json.loads(db.execute("SELECT receipt FROM practice_operations").fetchone()[0])
    assert operation["state"] == "completed"
    corrupt_source(service, operation["result"])
    monkeypatch.setattr(service, "_complete", complete)
    monkeypatch.setattr(
        service.practice,
        "execute_operation",
        lambda *args, **kwargs: pytest.fail("unverified recovery must not execute the producer"),
    )
    recovered = service.get_case(ledger, case["case_session_id"])
    assert recovered["operations"][0]["state"] == "unknown"
    assert recovered["operations"][0]["error_code"] == "operation_outbox_unverified"
    assert recovered["practice_id"] is None
    assert recovered["association_status"] == "partial"
    assert recovered["evidence_status"] == "unverified"
    assert service.get_case(ledger, case["case_session_id"]) == recovered
    observed = record(service, ledger, case=recovered)
    assert observed["ledger"]["history"][0]["status"] == "reported_mismatch"
    assert observed["ledger"]["history"][0]["case_snapshot"]["association_status"] == "partial"
