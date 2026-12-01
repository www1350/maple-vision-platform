"""Owned live routes join D07/D08 without executing their producer again."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from maple_vision.owned_route_evidence import OwnedRouteEvidenceConflict, capture_owned_route
from maple_vision.owned_session import OwnedSession
from maple_vision.workbench import Workbench
from maple_vision.workbench_api import create_app

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
ORIGIN = "http://127.0.0.1"


def _route(parent: Path, steps: int = 2) -> tuple[Path, str]:
    session = OwnedSession(EXAMPLES)
    session.confirm("J")
    root = parent / "route"
    execution = session.start_live_layered_route(root)
    for _ in range(steps):
        assert execution.step() is not None
    execution.cancel("manual_takeover")
    return root, execution.attempt_id


def test_import_is_idempotent_and_projects_exact_route_frames(tmp_path, monkeypatch):
    source, attempt_id = _route(tmp_path / "source")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("route verification must not execute the route")

    monkeypatch.setattr("maple_vision.owned_live_route.verify_live_route_execution", forbidden)
    manager = Workbench(tmp_path / "workbench", EXAMPLES)
    try:
        registered = manager.register_owned_route_evidence(source)
        assert registered["state"] == "registered"
        assert registered["attempts"] == 1
        receipt = registered["receipt"]
        assert receipt["attempt_id"] == attempt_id
        assert receipt["producer"]["kind"] == "owned_live_route_execution"
        assert receipt["producer"]["real_client_result"] is False
        assert receipt["historical_context_policy"] == "unknown_not_backfilled"
        assert receipt["execution_context"] is None
        assert receipt["screenshots"]["saved_interval"] is None
        assert receipt["screenshots"]["capture_policy"] == "exact_owned_route_inventory"
        assert receipt["operations_performed"] == {
            "simulator_runs": 0,
            "replays": 0,
            "reinference_runs": 0,
            "model_calls": 0,
            "game_inputs": 0,
        }

        again = manager.register_owned_route_evidence(source)
        assert again["receipt"] == receipt
        assert again["attempts"] == 1
        imported = tmp_path / "workbench" / "owned-route-evidence" / attempt_id
        assert not (imported / "derived").exists()
        assert (imported / "evidence-manifest.json").read_bytes() == (
            source / "evidence-manifest.json"
        ).read_bytes()

        available = receipt["screenshots"]["available_sequences"]
        assert available and any(sequence % 8 for sequence in available)
        projected = manager.saved_run_projection(
            attempt_id,
            trace_offset=0,
            trace_limit=2,
            frame_sequences=[available[0], 999999],
        )
        assert projected["kind"] == "owned_live_route_projection"
        assert projected["screenshots"][0]["available"] is True
        assert projected["screenshots"][1] == {
            "sequence": 999999,
            "available": False,
            "reason": "not_saved",
        }
        assert projected["scope"] == "read_only_saved_bytes_no_replay_or_reinference"

        source.rename(tmp_path / "source-removed")
        projected_after_source_removal = manager.saved_run_projection(attempt_id)
        assert projected_after_source_removal["attempt_id"] == attempt_id
        catalog = manager.saved_run_catalog()
        assert catalog["attempt_denominator"] == 1
        assert catalog["registered_attempts"] == 1
        assert catalog["producer_counts"]["owned_live_route_execution"] == {
            "attempts": 1,
            "registered": 1,
        }
        assert catalog["runs"][0]["attempt_id"] == attempt_id
        imported_summary = imported / "summary.json"
        imported_summary.write_bytes(imported_summary.read_bytes() + b" ")
        with pytest.raises((ValueError, OwnedRouteEvidenceConflict)):
            manager.saved_run_projection(attempt_id)
        stale = manager.owned_route_evidence_registration(attempt_id)
        assert stale["state"] == "registered"
        assert stale["evidence_availability"] == "invalid"
        assert manager.saved_run_catalog()["runs"][0]["evidence_availability"] == "invalid"
    finally:
        manager.close()


def test_changed_source_cannot_rebind_an_imported_attempt(tmp_path):
    source, attempt_id = _route(tmp_path / "source")
    manager = Workbench(tmp_path / "workbench", EXAMPLES)
    try:
        manager.register_owned_route_evidence(source)
        summary = source / "summary.json"
        summary.write_bytes(summary.read_bytes() + b" ")
        with pytest.raises((ValueError, OwnedRouteEvidenceConflict)):
            manager.register_owned_route_evidence(source)
        assert manager.owned_route_evidence_registration(attempt_id)["state"] == "registered"
        assert manager.saved_run_projection(attempt_id)["attempt_id"] == attempt_id
    finally:
        manager.close()


def test_registration_failure_is_separate_and_retryable(tmp_path, monkeypatch):
    source, attempt_id = _route(tmp_path / "source")
    manager = Workbench(tmp_path / "workbench", EXAMPLES)
    original = __import__(
        "maple_vision.workbench", fromlist=["validate_owned_route_registration"]
    ).validate_owned_route_registration
    calls = 0

    def broken(root, receipt):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("authored owned route registration storage failure")
        return original(root, receipt)

    monkeypatch.setattr("maple_vision.workbench.validate_owned_route_registration", broken)
    try:
        with pytest.raises(OSError, match="authored owned route"):
            manager.register_owned_route_evidence(source)
        failed = manager.owned_route_evidence_registration(attempt_id)
        assert failed["state"] == "error"
        assert failed["attempts"] == 1
        assert json.loads((source / "summary.json").read_text())["status"] == "taken_over"
        retried = manager.register_owned_route_evidence(source)
        assert retried["state"] == "registered"
        assert retried["attempts"] == 2
    finally:
        manager.close()


def test_concurrent_imports_publish_one_registration(tmp_path):
    source, attempt_id = _route(tmp_path / "source")
    manager = Workbench(tmp_path / "workbench", EXAMPLES)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(lambda _index: manager.register_owned_route_evidence(source), range(2))
            )
        assert [result["state"] for result in results] == ["registered", "registered"]
        assert {result["receipt"]["registration_sha256"] for result in results} == {
            results[0]["receipt"]["registration_sha256"]
        }
        registration = manager.owned_route_evidence_registration(attempt_id)
        assert registration["attempts"] == 1
        assert manager.saved_run_catalog()["attempt_denominator"] == 1
    finally:
        manager.close()


def test_registration_accepts_complete_trace_beyond_projection_window(tmp_path):
    session = OwnedSession(EXAMPLES)
    session.confirm("J")
    source = tmp_path / "route"
    execution = session.start_live_layered_route(source)
    assert execution.step() is not None
    with (source / "trace.jsonl").open("ab") as stream:
        stream.write(b'{"execution":{"events":[]}}\n' * 2501)
    execution.cancel("manual_takeover")

    captured = capture_owned_route(source)
    assert captured.receipt["trace"]["rows"] == 2502
    manager = Workbench(tmp_path / "workbench", EXAMPLES)
    try:
        registered = manager.register_owned_route_evidence(source)
        assert registered["state"] == "registered"
        projection = manager.saved_run_projection(
            execution.attempt_id, trace_offset=2501, trace_limit=64
        )
        assert len(projection["trace"]["rows"]) == 1
        assert projection["trace"]["omitted_before"] == 2501
    finally:
        manager.close()


def test_catalog_total_is_not_truncated_by_display_limit(tmp_path):
    manager = Workbench(tmp_path / "workbench", EXAMPLES)
    try:
        now = "2026-12-01T00:00:00+00:00"
        with manager.db() as db:
            for index in range(205):
                identity = f"{index:032x}"
                db.execute(
                    """INSERT INTO owned_route_evidence_registrations
                       (attempt_id,state,attempts,manifest_sha256,receipt,error,updated)
                       VALUES (?, 'error', 1, NULL, NULL, 'fixture', ?)""",
                    (identity, now),
                )
        catalog = manager.saved_run_catalog()
        assert catalog["attempt_denominator"] == 205
        assert catalog["registered_attempts"] == 0
        assert len(catalog["runs"]) == 200
    finally:
        manager.close()


def test_http_catalog_and_d08_projection_accept_owned_route(tmp_path):
    source, attempt_id = _route(tmp_path / "source")
    app = create_app(tmp_path / "workbench", EXAMPLES)
    with TestClient(app, base_url=ORIGIN) as http:
        page = http.get("/").text
        script = http.get("/static/app.js").text
        assert "owned-route-evidence-path" in page
        assert '"owned-route-evidence/import"' in script
        imported = http.post("/api/owned-route-evidence/import", json={"route_path": str(source)})
        assert imported.status_code == 201, imported.text
        assert imported.json()["attempt_id"] == attempt_id
        catalog = http.get("/api/saved-run-evidence").json()
        assert catalog["runs"][0]["producer"]["kind"] == "owned_live_route_execution"

        created = http.post("/api/acceptance/ledgers", json={})
        assert created.status_code == 201, created.text
        ledger = created.json()["ledger"]
        available = imported.json()["receipt"]["screenshots"]["available_sequences"]
        projected = http.post(
            f"/api/acceptance/ledgers/{ledger['ledger_id']}/feedback/saved-run-projections",
            json={
                "attempt_id": attempt_id,
                "expected_revision": ledger["revision"],
                "trace_offset": 0,
                "trace_limit": 2,
                "frame_sequences": [available[0]],
            },
        )
        assert projected.status_code == 201, projected.text
        inventory = http.get(f"/api/acceptance/ledgers/{ledger['ledger_id']}/feedback").json()
        assert inventory["saved_run_projection_ids"] == [projected.json()["projection_id"]]
        names = {source["source_path"] for source in inventory["sources"]}
        prefix = f"saved-run-projections/{ledger['ledger_id']}/{projected.json()['projection_id']}/"
        assert prefix + "source-manifest.json" in names
        assert prefix + f"frame-{available[0]:06d}.png" in names
