"""Actual saved-operation boundaries with authored local bindings, not user acceptance."""

import copy
import hashlib
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from maple_vision.acceptance_ledger import AcceptanceConflict
from maple_vision.acceptance_observations import AcceptanceObservations, _load_case
from maple_vision.acceptance_workbench import AcceptanceWorkbench
from maple_vision.catalog import canonical_json
from maple_vision.environment_snapshot import EnvironmentSnapshotWorkbench
from maple_vision.feedback_practice_workbench import FeedbackPracticeWorkbench
from maple_vision.workbench_api import create_app


@pytest.fixture
def setup(tmp_path):
    context = {"generation": 1}

    def binding(plan):
        return {
            "release_configuration": copy.deepcopy(plan["release_configuration"]),
            "environment": {"scope": "authored_environment_case_test", **context},
            "support_combination": None,
            "window_identity": None,
            "key_profile": None,
        }

    acceptance = AcceptanceWorkbench(tmp_path / "acceptance", binding_provider=binding)
    practice = FeedbackPracticeWorkbench(tmp_path / "practice")
    samples = []
    callbacks = []

    def sample():
        samples.append(acceptance.current_environment())
        for callback in callbacks:
            callback()
        return copy.deepcopy(samples[-1])

    producer = EnvironmentSnapshotWorkbench(
        acceptance.root / "environment-snapshots",
        sample,
        binding_verifier=lambda value: service._verify_environment_binding(value),
    )
    service = AcceptanceObservations(acceptance, practice, environment=producer)
    return service, samples, callbacks, context


def begin(service, case_id="UA02", ledger_id=None, revision=0):
    if ledger_id is None:
        ledger_id = service.acceptance.create()["ledger"]["ledger_id"]
    case = service.create_case(
        ledger_id, case_id=case_id, expected_revision=revision, request_id=uuid4().hex
    )
    return ledger_id, case


def capture(service, ledger_id, case, request_id=None, **changes):
    return service.perform(
        ledger_id,
        case["case_session_id"],
        **{
            "action": "capture_environment",
            "request_id": request_id or uuid4().hex,
            "expected_case_revision": case["revision"],
            "payload": {"confirmed": True},
            **changes,
        },
    )


def observe(service, ledger_id, case, **changes):
    return service.record_user(
        ledger_id,
        **{
            "schema_version": 2,
            "case_id": "UA02",
            "choice": "无法判断",
            "user_confirmed": True,
            "expected_revision": 0,
            "note": "",
            "case_session_id": case["case_session_id"],
            "expected_case_revision": case["revision"],
            **changes,
        },
    )


def test_capture_follows_actual_durable_request_and_never_qualifies_support(setup):
    service, samples, callbacks, _ = setup
    ledger_id, case = begin(service)
    original = service.acceptance.get(ledger_id)["ledger"]
    assert case["snapshot_id"] is None and case["events"] == []
    assert service.get_case(ledger_id, case["case_session_id"]) == case
    assert service.list_cases(ledger_id, "UA02")["case_sessions"] == [case]
    assert not samples and not service.environment.root.exists()

    def requested_and_reserved():
        saved = service._read(ledger_id, case["case_session_id"])
        assert saved["revision"] == 1 and saved["events"][0]["state"] == "requested"
        operation = saved["operations"][0]
        pending = service.environment.operation_receipt(
            operation["operation_id"], operation["command"]
        )
        assert pending["state"] == "unknown" and pending["result"] is None

    callbacks.append(requested_and_reserved)
    result = capture(service, ledger_id, case)
    current = result["case_session"]
    assert len(samples) == 1 and current["revision"] == 2
    assert current["adapter"] == "environment_snapshot_v1" and "practice_id" not in current
    assert current["association_status"] == "partial" and current["evidence_status"] == "verified"
    assert current["attempt_denominator_contribution"] == 0
    snapshot = result["result"]["snapshot"]
    assert snapshot["observed"] == samples[0]["observed"]
    assert snapshot["resources"] == samples[0]["resources"]
    assert snapshot["unverified"] == [
        "client",
        "character",
        "map",
        "display",
        "supported_combination",
    ]
    assert snapshot["live_compatibility_checked"] is snapshot["ready_for_user_acceptance"] is False
    assert service.environment_detail(ledger_id, case["case_session_id"]) == result
    service.list_cases(ledger_id)
    assert len(samples) == 1
    saved = service.acceptance.get(ledger_id)["ledger"]
    assert saved["developer"] == original["developer"] and saved["history"] == []
    assert all(row["status"] == "not_run" for row in saved["user_cases"])
    public_events = json.dumps(current["events"])
    assert "observed_at_utc" not in public_events and "workspace_free_bytes" not in public_events
    assert str(service.environment.root) not in json.dumps(result)


def test_repeated_request_reuses_fixed_snapshot_and_another_capture_needs_a_new_case(setup):
    service, samples, _, _ = setup
    ledger_id, case = begin(service)
    request_id = uuid4().hex
    result = capture(service, ledger_id, case, request_id)
    assert capture(service, ledger_id, result["case_session"], request_id) == result
    with pytest.raises(AcceptanceConflict, match="another start or capture"):
        capture(service, ledger_id, result["case_session"])
    assert len(samples) == 1
    _, second = begin(service, ledger_id=ledger_id)
    second_result = capture(service, ledger_id, second)
    assert len(samples) == 2
    assert second_result["result"]["snapshot_id"] != result["result"]["snapshot_id"]
    assert service.environment_detail(ledger_id, case["case_session_id"]) == result


def test_completed_producer_is_not_coordinated_by_reads_or_an_observation(setup, monkeypatch):
    service, samples, _, _ = setup
    ledger_id, case = begin(service)
    request_id = uuid4().hex
    original_complete = service._complete

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt("authored interruption after the real producer completed")

    monkeypatch.setattr(service, "_complete", interrupted)
    with pytest.raises(KeyboardInterrupt):
        capture(service, ledger_id, case, request_id)
    monkeypatch.setattr(service, "_complete", original_complete)
    pending = service.get_case(ledger_id, case["case_session_id"])
    before = service._read(ledger_id, case["case_session_id"])
    assert pending["revision"] == 1 and pending["operations"][0]["state"] == "requested"
    assert service.list_cases(ledger_id)["case_sessions"] == [pending]
    with pytest.raises(AcceptanceConflict, match="尚无已完成"):
        service.environment_detail(ledger_id, case["case_session_id"])
    reported = observe(service, ledger_id, pending)
    frozen = reported["ledger"]["history"][-1]["case_snapshot"]
    assert frozen["case_revision"] == 1 and frozen["association_status"] == "partial"
    assert service._read(ledger_id, case["case_session_id"]) == before
    assert len(samples) == 1
    result = capture(service, ledger_id, pending, request_id)
    assert result["case_session"]["revision"] == 2 and len(samples) == 1
    history = service.acceptance.get(ledger_id)["ledger"]["history"]
    assert history[-1]["case_snapshot"] == frozen


@pytest.mark.parametrize("after_reservation", [False, True])
def test_interrupted_request_is_never_replayed_by_reads_or_explicit_retry(
    setup, monkeypatch, after_reservation
):
    service, samples, callbacks, _ = setup
    ledger_id, case = begin(service)
    request_id = uuid4().hex

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt("authored interruption, no completed observation")

    if after_reservation:
        callbacks.append(interrupted)
    else:
        monkeypatch.setattr(service.environment, "execute_operation", interrupted)
    with pytest.raises(KeyboardInterrupt):
        capture(service, ledger_id, case, request_id)
    pending = service.get_case(ledger_id, case["case_session_id"])
    before = service._read(ledger_id, case["case_session_id"])
    service.list_cases(ledger_id)
    assert service._read(ledger_id, case["case_session_id"]) == before
    with pytest.raises(AcceptanceConflict, match="不会自动重跑"):
        capture(service, ledger_id, pending, request_id)
    current = service.get_case(ledger_id, case["case_session_id"])
    assert current["operations"][0]["state"] == "unknown"
    with pytest.raises(AcceptanceConflict, match="another start or capture"):
        capture(service, ledger_id, current)
    assert len(samples) == int(after_reservation)


def test_binding_drift_during_the_one_sample_cannot_become_completed(setup):
    service, samples, callbacks, context = setup
    ledger_id, case = begin(service)
    callbacks.append(lambda: context.update(generation=2))
    with pytest.raises(AcceptanceConflict, match="不会自动重跑"):
        capture(service, ledger_id, case)
    current = service.get_case(ledger_id, case["case_session_id"])
    assert len(samples) == 1
    assert current["operations"][0]["state"] == "failed"
    assert current["operations"][0]["error_code"] == "operation_conflict"
    assert current["snapshot_id"] is None and current["association_status"] == "partial"


def test_missing_fixed_snapshot_preserves_reported_unknown_and_never_resamples(setup):
    service, samples, _, _ = setup
    ledger_id, case = begin(service)
    result = capture(service, ledger_id, case)
    path = service.environment.root / "snapshots" / (result["result"]["snapshot_id"] + ".json")
    path.write_bytes(b"authored damaged original snapshot")
    current = service.get_case(ledger_id, case["case_session_id"])
    assert current["evidence_status"] == "unverified"
    reported = observe(service, ledger_id, current)
    row = next(row for row in reported["ledger"]["user_cases"] if row["id"] == "UA02")
    assert row["status"] == "reported_unknown" and row["effective_status"] == "evidence_unverified"
    assert reported["ledger"]["ready_for_user_acceptance"] is False
    with pytest.raises(AcceptanceConflict, match="原件不可核验"):
        service.environment_detail(ledger_id, case["case_session_id"])
    assert len(samples) == 1


def test_cross_adapter_actions_are_rejected_before_any_event_or_business(setup):
    service, samples, _, _ = setup
    ledger_id, case = begin(service)
    _, practice = begin(service, "UA12", ledger_id)
    with pytest.raises(AcceptanceConflict, match="case adapter"):
        capture(service, ledger_id, practice)
    with pytest.raises(AcceptanceConflict, match="case adapter"):
        capture(
            service,
            ledger_id,
            case,
            action="start",
            payload={"example_id": "target-wait-v1", "confirmed": True},
        )
    with pytest.raises(AcceptanceConflict, match="environment snapshot adapter"):
        service.environment_detail(ledger_id, practice["case_session_id"])
    with pytest.raises(AcceptanceConflict, match="feedback-practice adapter"):
        service.practice_detail(ledger_id, case["case_session_id"])
    assert not samples
    assert all(not row["events"] for row in service.list_cases(ledger_id)["case_sessions"])


def test_environment_http_capture_and_fixed_read_do_not_submit_a_user_result(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as http:
        detail = http.post("/api/acceptance/ledgers", json={}).json()
        ledger = detail["ledger"]
        base = "/api/acceptance/ledgers/" + ledger["ledger_id"]
        response = http.post(
            base + "/case-sessions",
            json={"case_id": "UA02", "expected_revision": 0, "request_id": uuid4().hex},
        )
        assert response.status_code == 201, response.text
        case = response.json()
        endpoint = base + "/case-sessions/" + case["case_session_id"] + "/environment-snapshot"
        request = {"request_id": uuid4().hex, "expected_case_revision": 0, "confirmed": True}
        assert http.get(endpoint).status_code == 409
        assert http.post(endpoint, json={**request, "expected_case_revision": 1}).status_code == 409
        for extra in ({"binding": {}}, {"snapshot": {}}, {"path": "../private"}):
            assert http.post(endpoint, json={**request, **extra}).status_code == 422
        assert http.post(endpoint, json={**request, "confirmed": 1}).status_code == 422
        assert http.post(endpoint, json={**request, "confirmed": False}).status_code == 422
        assert (
            http.post(
                endpoint, json=request, headers={"Origin": "https://elsewhere.invalid"}
            ).status_code
            == 403
        )
        response = http.post(endpoint, json=request)
        assert response.status_code == 201, response.text
        result = response.json()
        actual = http.get(endpoint)
        assert actual.status_code == 200 and actual.json() == result
        assert actual.headers["Cache-Control"] == "no-store"
        assert result["case_session"]["association_status"] == "partial"
        after = http.get(base).json()["ledger"]
        assert after["history"] == [] and after["developer"] == ledger["developer"]
        assert all(row["status"] == "not_run" for row in after["user_cases"])


def private_case_bytes(service):
    with service.ledger._db() as db:
        return canonical_json(
            {
                table: [
                    list(row) for row in db.execute("SELECT * FROM " + table + " ORDER BY rowid")
                ]
                for table in (
                    "acceptance_case_sessions",
                    "acceptance_case_operations",
                    "acceptance_case_events",
                )
            }
        ).encode("utf-8")


def leave_completed_producer_pending(service, ledger_id, case, request_id, monkeypatch):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt("authored interruption before acceptance completion")

    with monkeypatch.context() as scoped:
        scoped.setattr(service, "_complete", interrupted)
        with pytest.raises(KeyboardInterrupt):
            capture(service, ledger_id, case, request_id)
    pending = service.get_case(ledger_id, case["case_session_id"])
    assert pending["revision"] == 1 and pending["operations"][0]["state"] == "requested"
    return pending


@pytest.mark.parametrize(
    "changes",
    [
        {"payload": {"confirmed": False}},
        {"payload": {"confirmed": 1}},
        {"payload": {"confirmed": True, "unexpected": "not an authorized command"}},
        {"expected_case_revision": True},
        {"expected_case_revision": 127},
        {"request_id": "0" * 32, "expected_case_revision": 0},
        {"request_id": "0" * 32, "expected_case_revision": 1},
        {"action": "start", "payload": {"example_id": "target-wait-v1", "confirmed": True}},
    ],
)
def test_rejected_environment_request_cannot_coordinate_a_pending_completed_producer(
    setup, monkeypatch, changes
):
    service, samples, _, _ = setup
    ledger_id, case = begin(service)
    request_id = uuid4().hex
    pending = leave_completed_producer_pending(service, ledger_id, case, request_id, monkeypatch)
    before = private_case_bytes(service)
    reconciliations = []
    reconcile = service._reconcile

    def counted(*args, **kwargs):
        reconciliations.append(1)
        return reconcile(*args, **kwargs)

    monkeypatch.setattr(service, "_reconcile", counted)
    parameters = {"request_id": request_id, **changes}
    with pytest.raises(ValueError):
        capture(service, ledger_id, case, **parameters)
    assert reconciliations == []
    assert private_case_bytes(service) == before
    assert service.get_case(ledger_id, case["case_session_id"]) == pending
    assert len(samples) == 1


@pytest.mark.parametrize("reviewed_revision", [0, 1])
def test_original_environment_request_can_coordinate_original_or_current_revision(
    setup, monkeypatch, reviewed_revision
):
    service, samples, _, _ = setup
    ledger_id, case = begin(service)
    request_id = uuid4().hex
    leave_completed_producer_pending(service, ledger_id, case, request_id, monkeypatch)
    result = capture(service, ledger_id, case, request_id, expected_case_revision=reviewed_revision)
    assert result["case_session"]["revision"] == 2
    assert result["case_session"]["operations"][0]["state"] == "completed"
    assert len(samples) == 1


def test_invalid_environment_http_retry_does_not_write_or_resample(setup, tmp_path, monkeypatch):
    service, samples, _, _ = setup
    ledger_id, case = begin(service)
    request_id = uuid4().hex
    pending = leave_completed_producer_pending(service, ledger_id, case, request_id, monkeypatch)
    app = create_app(
        tmp_path / "api",
        acceptance_service=service.acceptance,
        feedback_practice_service=service.practice,
    )
    with TestClient(app, base_url="http://127.0.0.1") as http:
        endpoint = (
            f"/api/acceptance/ledgers/{ledger_id}/case-sessions/"
            f"{case['case_session_id']}/environment-snapshot"
        )
        original = {"request_id": request_id, "expected_case_revision": 0, "confirmed": True}
        before = private_case_bytes(service)
        for changes, code in (
            ({"confirmed": False}, 422),
            ({"confirmed": 1}, 422),
            ({"expected_case_revision": True}, 422),
            ({"expected_case_revision": 127}, 409),
            ({"request_id": uuid4().hex}, 409),
            ({"request_id": uuid4().hex, "expected_case_revision": 1}, 409),
            ({"snapshot": {}}, 422),
        ):
            response = http.post(endpoint, json={**original, **changes})
            assert response.status_code == code, response.text
            assert private_case_bytes(service) == before
            assert service.get_case(ledger_id, case["case_session_id"]) == pending
        response = http.post(endpoint, json={**original, "expected_case_revision": 1})
        assert response.status_code == 201, response.text
        assert response.json()["case_session"]["revision"] == 2
        assert len(samples) == 1


def test_invalid_environment_store_does_not_block_reopened_ua12_zip_or_api(setup, tmp_path):
    from test_acceptance_observations import exported_case

    service, samples, _, _ = setup
    ledger_id, case, _practice, _preview, exported = exported_case(service)
    fixed = service.download(ledger_id, case["case_session_id"], exported["export_id"])
    before = private_case_bytes(service)
    bad_root = service.acceptance.root / "environment-snapshots"
    assert not bad_root.exists()
    bad_root.write_bytes(b"authored unrelated invalid environment store")
    reopened = AcceptanceObservations(service.acceptance, service.practice)
    assert (
        reopened.get_case(ledger_id, case["case_session_id"])["adapter"] == "feedback_practice_v1"
    )
    assert reopened.download(ledger_id, case["case_session_id"], exported["export_id"]) == fixed
    assert private_case_bytes(reopened) == before
    app = create_app(
        tmp_path / "api",
        acceptance_service=service.acceptance,
        feedback_practice_service=service.practice,
    )
    with TestClient(app, base_url="http://127.0.0.1") as http:
        response = http.get(exported["download_url"])
        assert response.status_code == 200 and response.content == fixed[0]
        assert private_case_bytes(reopened) == before
        base = f"/api/acceptance/ledgers/{ledger_id}/case-sessions"
        created = http.post(
            base, json={"case_id": "UA02", "expected_revision": 0, "request_id": uuid4().hex}
        )
        assert created.status_code == 201, created.text
        identity = created.json()["case_session_id"]
        endpoint = f"{base}/{identity}/environment-snapshot"
        failed = http.post(
            endpoint,
            json={"request_id": uuid4().hex, "expected_case_revision": 0, "confirmed": True},
        )
        assert failed.status_code == 409
        state = http.get(f"{base}/{identity}").json()
        assert state["evidence_status"] == "unverified" and state["snapshot_id"] is None
        assert state["operations"][0]["state"] == "unknown"
        assert state["operations"][0]["error_code"] == "operation_outbox_unverified"
        assert http.get(endpoint).status_code == 409
        assert http.get(exported["download_url"]).content == fixed[0]
    assert not samples
    assert bad_root.read_bytes() == b"authored unrelated invalid environment store"


def test_changed_plan_keeps_fixed_reads_and_old_observation_revisions_without_sampling(
    setup, monkeypatch
):
    service, samples, _, _ = setup
    ledger_id, completed_case = begin(service)
    fixed = capture(service, ledger_id, completed_case)
    _, pending_case = begin(service, ledger_id=ledger_id)
    pending = leave_completed_producer_pending(
        service, ledger_id, pending_case, uuid4().hex, monkeypatch
    )
    reported = observe(service, ledger_id, pending)
    frozen_observation = reported["ledger"]["history"][-1]["case_snapshot"]
    assert frozen_observation["case_revision"] == 1 and len(samples) == 2
    before = private_case_bytes(service)
    producer_files = {
        path.relative_to(service.environment.root): path.read_bytes()
        for path in service.environment.root.rglob("*")
        if path.is_file()
    }

    # A different packaged-plan byte identity makes the original ledger historical.
    raw = service.ledger.plan_path.read_bytes() + b"\n"
    target = service.ledger.root / "plans" / (hashlib.sha256(raw).hexdigest() + ".json")
    target.write_bytes(raw)
    monkeypatch.setattr(
        "maple_vision.acceptance_workbench.materialize_packaged_plan", lambda root: target
    )

    def forbidden(*args, **kwargs):
        pytest.fail("historical environment access sampled or verified the current binding")

    monkeypatch.setattr(AcceptanceWorkbench, "current_environment", forbidden)
    historical_acceptance = AcceptanceWorkbench(
        service.ledger.root, binding_provider=service.acceptance._binding_provider
    )
    historical = AcceptanceObservations(
        historical_acceptance,
        service.practice,
        environment=EnvironmentSnapshotWorkbench(
            service.environment.root, forbidden, binding_verifier=forbidden
        ),
    )
    assert historical.ledger.plan_sha256 != service.ledger.plan_sha256
    assert historical.environment_detail(ledger_id, completed_case["case_session_id"]) == fixed
    assert historical.get_case(ledger_id, pending_case["case_session_id"]) == pending
    listed = historical.list_cases(ledger_id, "UA02")["case_sessions"]
    assert {row["case_session_id"]: row for row in listed} == {
        completed_case["case_session_id"]: fixed["case_session"],
        pending_case["case_session_id"]: pending,
    }
    with pytest.raises(AcceptanceConflict, match="尚无已完成"):
        historical.environment_detail(ledger_id, pending_case["case_session_id"])
    shown = historical.acceptance.get(ledger_id)
    assert shown["submission"]["can_record_observation"] is False
    assert shown["submission"]["plan_matches_current"] is False
    assert shown["ledger"] == reported["ledger"]
    assert shown["ledger"]["history"][-1]["case_snapshot"] == frozen_observation
    assert private_case_bytes(historical) == before and len(samples) == 2
    assert {
        path.relative_to(historical.environment.root): path.read_bytes()
        for path in historical.environment.root.rglob("*")
        if path.is_file()
    } == producer_files


def test_internally_consistent_second_capture_request_is_rejected_when_loading_saved_case(setup):
    service, samples, _, _ = setup
    ledger_id, case = begin(service)
    capture(service, ledger_id, case)
    saved = service._read(ledger_id, case["case_session_id"])
    original = saved["operations"][0]
    request_id = uuid4().hex
    operation_id = hashlib.sha256(
        ("case-operation-v1\0" + case["case_session_id"] + "\0" + request_id).encode()
    ).hexdigest()[:32]
    revision = saved["revision"] + 1
    event = {
        "revision": revision,
        "event_type": "operation_requested",
        "operation_id": operation_id,
        "action": "capture_environment",
        "state": "requested",
        "command_sha256": original["command_sha256"],
        "snapshot_id": None,
        "receipt_sha256": None,
        "error_code": None,
        "evidence": None,
        "recorded_at_utc": saved["events"][-1]["recorded_at_utc"],
        "previous_sha256": saved["head_sha256"],
    }
    raw = canonical_json(event)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    with service.ledger._db(write=True) as db:
        # Author a complete second request directly in the saved database. All
        # hashes, bindings and event relationships remain internally consistent.
        db.execute(
            "INSERT INTO acceptance_case_operations VALUES (?,?,?,?,?,?,?,NULL)",
            (
                operation_id,
                case["case_session_id"],
                request_id,
                "capture_environment",
                original["command_json"],
                original["command_sha256"],
                revision,
            ),
        )
        db.execute(
            "INSERT INTO acceptance_case_events VALUES (?,?,?,?)",
            (case["case_session_id"], revision, raw, digest),
        )
        db.execute(
            "UPDATE acceptance_case_sessions SET revision=?,head_sha256=? WHERE id=?",
            (revision, digest, case["case_session_id"]),
        )
    before = private_case_bytes(service)
    with service.ledger._db() as db:
        rows = db.execute(
            "SELECT event_json,event_sha256 FROM acceptance_case_events "
            "WHERE case_session_id=? ORDER BY revision",
            (case["case_session_id"],),
        ).fetchall()
        previous = saved["header_sha256"]
        for number, row in enumerate(rows, 1):
            value = json.loads(row["event_json"])
            assert value["revision"] == number and value["previous_sha256"] == previous
            assert hashlib.sha256(row["event_json"].encode()).hexdigest() == row["event_sha256"]
            previous = row["event_sha256"]
        assert len(rows) == 3 and previous == digest
        with pytest.raises(AcceptanceConflict, match="only one capture request"):
            _load_case(db, ledger_id, case["case_session_id"])
    with pytest.raises(AcceptanceConflict, match="only one capture request"):
        service.get_case(ledger_id, case["case_session_id"])
    assert private_case_bytes(service) == before and len(samples) == 1
