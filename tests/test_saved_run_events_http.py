"""Real ordinary jobs expose bounded saved event GETs without producing new evidence."""

import hashlib
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from maple_vision import lab, workbench
from maple_vision.saved_run_evidence import capture_saved_run
from maple_vision.simulation import Simulator
from maple_vision.vision import PixelPerception
from maple_vision.workbench import Workbench
from maple_vision.workbench_api import create_app

ORIGIN = "http://127.0.0.1"


def _wait(http, identity, *, registered=True):
    for _ in range(400):
        response = http.get(f"/api/jobs/{identity}")
        assert response.status_code == 200, response.text
        detail = response.json()
        assert detail["state"] != "error", detail
        if detail["state"] == "finished":
            if not registered or detail["evidence_registration"]["state"] == "registered":
                return detail
            assert detail["evidence_registration"]["state"] != "error", detail
        time.sleep(0.01)
    pytest.fail("actual ordinary job did not finish its evidence registration")


def _start(http):
    response = http.post(
        "/api/jobs", json={"kind": "run", "job": "assassin", "seed": 7, "max_steps": 18}
    )
    assert response.status_code == 202, response.text
    return response.json()["id"]


def _files(root):
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


def _database(manager):
    with manager.db() as db:
        return tuple(db.iterdump())


def _forbid_production(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("event GET attempted production, registration or submission")

    for module, names in [
        (lab, ["run_episode", "_execute_episode", "verify_run", "verify_perception"]),
        (workbench, ["run_episode"]),
        (Workbench, ["submit", "register_run_evidence", "request_stop"]),
    ]:
        for name in names:
            monkeypatch.setattr(module, name, forbidden)
    monkeypatch.setattr(Simulator, "__init__", forbidden)
    monkeypatch.setattr(PixelPerception, "observe", forbidden)


def test_real_http_event_sources_pngs_and_missing_frames_keep_ledger_and_attempts(
    tmp_path, monkeypatch
):
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as http:
        ledger_response = http.post("/api/acceptance/ledgers", json={})
        assert ledger_response.status_code == 201, ledger_response.text
        ledger_id = ledger_response.json()["ledger"]["ledger_id"]
        ledger_url = f"/api/acceptance/ledgers/{ledger_id}"
        identity = _start(http)
        result = _wait(http, identity)
        receipt = result["evidence_registration"]["receipt"]
        replay_response = http.post("/api/jobs", json={"kind": "replay", "source": identity})
        assert replay_response.status_code == 202, replay_response.text
        replay_id = replay_response.json()["id"]
        _wait(http, replay_id, registered=False)

        root = tmp_path / identity / "run"
        rows = [json.loads(line) for line in (root / "trace.jsonl").read_bytes().splitlines()]
        saved = _files(tmp_path / identity)
        database = _database(http.app.state.manager)
        ledger = http.get(ledger_url).json()["ledger"]
        attempts = http.get("/api/saved-run-evidence").json()
        _forbid_production(monkeypatch)
        base = f"/api/saved-run-evidence/{identity}/events"
        binding = {"registration_sha256": receipt["registration_sha256"]}

        response = http.get(base, params={"limit": 32})
        assert response.status_code == 200, response.text
        catalog = response.json()
        assert catalog["attempt_id"] == identity
        assert catalog["registration_sha256"] == receipt["registration_sha256"]
        assert catalog["source_manifest"] == receipt["source_manifest"]
        assert catalog["trace_rows"] == len(rows) == 18
        assert catalog["event_count"] == 19
        assert catalog["page"]["matching_events"] == 19
        assert all(value == 0 for value in catalog["operations_performed"].values())

        for event, side, name in [
            ("action-000000", "before", "frames/000000.png"),
            ("action-000007", "after", "frames/000008.png"),
            ("action-000017", "after", "final.png"),
            ("terminal", "after", "final.png"),
        ]:
            detail_response = http.get(base + "/" + event, params=binding)
            assert detail_response.status_code == 200, detail_response.text
            detail = detail_response.json()
            frame = detail[side]["frame"]
            assert detail["event"]["event_id"] == event
            assert detail["attempt_id"] == identity
            assert detail["registration_sha256"] == receipt["registration_sha256"]
            assert frame["available"] and frame["path"] == name
            image = http.get(base + "/" + event + "/frames/" + side, params=binding)
            assert image.status_code == 200, image.text
            assert image.headers["content-type"] == "image/png"
            assert image.headers["cache-control"] == "no-store"
            assert image.content == (root / name).read_bytes()
            assert len(image.content) == frame["bytes"]
            assert hashlib.sha256(image.content).hexdigest() == frame["sha256"]
            if event == "action-000000":
                assert detail["before"]["observation"] == rows[0]["observation"]
                assert detail["after"]["observation"] == rows[1]["observation"]
                assert detail["decision"] == rows[0]["decision"]
                assert detail["execution"] == rows[0]["execution"]
                assert detail["after"]["frame"] == {
                    "available": False,
                    "reason": "not_saved",
                }

        assert http.get(base + "/action-000000/frames/after", params=binding).status_code == 404
        assert http.get(base + "/terminal/frames/before", params=binding).status_code == 404
        assert http.get(base + "/action-000018", params=binding).status_code == 404
        assert (
            http.get(base + "/terminal", params={"registration_sha256": "0" * 64}).status_code
            == 422
        )
        assert http.get(base + "/terminal").status_code == 422
        assert http.get(base, params={"limit": 33}).status_code == 422
        assert http.get(base, params={"category": "live"}).status_code == 422
        assert http.get(f"/api/saved-run-evidence/{replay_id}/events").status_code == 409
        assert http.get(f"/api/saved-run-evidence/{'f' * 32}/events").status_code == 404
        assert http.post(base, json={}).status_code == 405

        assert _files(tmp_path / identity) == saved
        assert _database(http.app.state.manager) == database
        assert http.get(ledger_url).json()["ledger"] == ledger
        assert ledger["history"] == [] and ledger["ready_for_user_acceptance"] is False
        assert all(case["choice"] == "未执行" for case in ledger["user_cases"])
        assert http.get("/api/saved-run-evidence").json() == attempts
        assert attempts["attempt_denominator"] == 1


def test_http_waits_for_real_registration_without_registering_as_a_get_side_effect(
    tmp_path, monkeypatch
):
    entered, release, settled = threading.Event(), threading.Event(), threading.Event()
    original = Workbench.register_run_evidence
    registrations = []

    def held(manager, identity):
        registrations.append(identity)
        entered.set()
        assert release.wait(10)
        try:
            return original(manager, identity)
        finally:
            settled.set()

    monkeypatch.setattr(Workbench, "register_run_evidence", held)
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as http:
        identity = _start(http)
        try:
            assert entered.wait(10)
            detail = http.get(f"/api/jobs/{identity}").json()
            assert detail["state"] == "finished"
            assert detail["evidence_registration"]["state"] == "unregistered"
            before = _files(tmp_path / identity)
            database = _database(http.app.state.manager)
            response = http.get(f"/api/saved-run-evidence/{identity}/events")
            assert response.status_code == 409
            assert _files(tmp_path / identity) == before
            assert _database(http.app.state.manager) == database
            assert registrations == [identity]
        finally:
            release.set()
            assert settled.wait(10)
        _wait(http, identity)
        assert http.get(f"/api/saved-run-evidence/{identity}/events").status_code == 200
        assert registrations == [identity]


def test_http_changed_original_is_refused_without_registering_a_replacement(tmp_path, monkeypatch):
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as http:
        identity = _start(http)
        detail = _wait(http, identity)
        registration = detail["evidence_registration"]
        trace = tmp_path / identity / "run/trace.jsonl"
        trace.write_bytes(trace.read_bytes() + b" ")
        saved = _files(tmp_path / identity)
        database = _database(http.app.state.manager)
        _forbid_production(monkeypatch)
        base = f"/api/saved-run-evidence/{identity}/events"
        binding = {"registration_sha256": registration["receipt"]["registration_sha256"]}
        for route, parameters in [
            (base, None),
            (base + "/action-000000", binding),
            (base + "/action-000000/frames/before", binding),
        ]:
            assert http.get(route, params=parameters).status_code == 422
        assert http.get(f"/api/saved-run-evidence/{identity}").json() == registration
        assert _files(tmp_path / identity) == saved
        assert _database(http.app.state.manager) == database


@pytest.mark.parametrize("corruption", ["foreign_self_consistent_receipt", "missing_receipt"])
def test_http_registration_row_must_bind_its_inner_receipt_to_the_requested_job(
    tmp_path, monkeypatch, corruption
):
    """An authored damaged SQL row must not authorize another attempt's event view."""
    with TestClient(create_app(tmp_path), base_url=ORIGIN, raise_server_exceptions=False) as http:
        identity = _start(http)
        detail = _wait(http, identity)
        original = detail["evidence_registration"]["receipt"]
        foreign = capture_saved_run(
            tmp_path / identity / "run", "e" * 32, original["submission_context"]
        ).receipt
        assert foreign["attempt_id"] != identity
        replacement = foreign if corruption == "foreign_self_consistent_receipt" else None
        with http.app.state.manager.db() as db:
            db.execute(
                "UPDATE run_evidence_registrations SET receipt=? WHERE job_id=?",
                (None if replacement is None else json.dumps(replacement), identity),
            )
        database = _database(http.app.state.manager)
        saved = _files(tmp_path / identity)
        _forbid_production(monkeypatch)
        base = f"/api/saved-run-evidence/{identity}/events"
        binding = {"registration_sha256": foreign["registration_sha256"]}
        for route, parameters in [
            (base, None),
            (base + "/action-000000", binding),
            (base + "/action-000000/frames/before", binding),
        ]:
            response = http.get(route, params=parameters)
            assert response.status_code == 409, (corruption, route, response.status_code)
        assert _database(http.app.state.manager) == database
        assert _files(tmp_path / identity) == saved


def test_original_operator_stop_http_event_has_no_added_action_or_request_instant_frame(
    tmp_path, monkeypatch
):
    entered, release = threading.Event(), threading.Event()
    original = Workbench.detector

    def held(manager, name):
        entered.set()
        assert release.wait(10)
        return original(manager, name)

    monkeypatch.setattr(Workbench, "detector", held)
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as http:
        identity = _start(http)
        try:
            assert entered.wait(10)
            pending = http.get(f"/api/saved-run-evidence/{identity}/events")
            assert pending.status_code == 409
            stop = http.post(f"/api/jobs/{identity}/stop", json={})
            assert stop.status_code == 202, stop.text
            assert stop.json()["request"]["boundary_sequence"] == 0
        finally:
            release.set()
        result = _wait(http, identity)
        registration = result["evidence_registration"]["receipt"]
        before = _files(tmp_path / identity)
        database = _database(http.app.state.manager)
        _forbid_production(monkeypatch)
        base = f"/api/saved-run-evidence/{identity}/events"
        binding = {"registration_sha256": registration["registration_sha256"]}
        catalog = http.get(base).json()
        assert catalog["trace_rows"] == 0 and catalog["event_count"] == 1
        response = http.get(base + "/terminal", params=binding)
        assert response.status_code == 200, response.text
        terminal = response.json()
        assert terminal["event"]["sequence"] == 0
        assert terminal["event"]["reason"] == "operator_stop"
        assert terminal["execution"] is None and terminal["previous_action_event_id"] is None
        assert terminal["before"]["frame"] == {
            "available": False,
            "reason": "no_additional_action",
        }
        assert terminal["stop_evidence"]["request"] == stop.json()["request"]
        assert terminal["stop_evidence"]["request_sha256"] == stop.json()["request_sha256"]
        assert http.get(base + "/terminal/frames/before", params=binding).status_code == 404
        image = http.get(base + "/terminal/frames/after", params=binding)
        assert image.status_code == 200
        assert image.content == (tmp_path / identity / "run/final.png").read_bytes()
        assert _files(tmp_path / identity) == before
        assert _database(http.app.state.manager) == database
