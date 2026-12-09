"""Saved Workbench attempts are registered without replaying or changing their result."""

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from maple_vision.catalog import canonical_json
from maple_vision.feedback_bundle import FeedbackConflict
from maple_vision.lab import RunConfig, run_episode
from maple_vision.runtime_pipeline import RuntimeConfig
from maple_vision.saved_run_evidence import SavedRunEvidenceConflict
from maple_vision.workbench import Workbench
from maple_vision.workbench_api import create_app

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
ORIGIN = "http://127.0.0.1"


def _config() -> dict:
    return {
        "job": "assassin",
        "map_id": "builtin",
        "model": "pixel",
        "seed": 7,
        "fault": "none",
        "max_steps": 30,
        "mission": "standard",
        "input_profile": None,
        "input_confirmation": None,
    }


def _wait(manager: Workbench, identity: str) -> dict:
    for _ in range(400):
        detail = manager.detail(identity)
        if detail["state"] not in {"queued", "running"}:
            return detail
        time.sleep(0.01)
    pytest.fail("workbench job timed out")


def _wait_registration(manager: Workbench, identity: str) -> dict:
    for _ in range(400):
        registration = manager.evidence_registration(identity)
        if registration["state"] in {"registered", "error"}:
            return registration
        time.sleep(0.01)
    pytest.fail("saved run evidence registration timed out")


def _wait_http_registration(http: TestClient, identity: str, *, wait=time.sleep) -> dict:
    for _ in range(400):
        detail = http.get(f"/api/jobs/{identity}").json()
        assert detail["state"] != "error", detail
        registration = detail["evidence_registration"]
        if detail["state"] == "finished" and registration["state"] in {"registered", "error"}:
            assert registration["state"] == "registered", registration
            return detail
        wait(0.01)
    pytest.fail("saved run evidence HTTP registration timed out")


@pytest.mark.parametrize("registration_fails", [False, True])
def test_http_wait_keeps_actual_unregistered_gap_separate_from_terminal_registration(
    tmp_path, monkeypatch, registration_fails
):
    entered, release, settled = threading.Event(), threading.Event(), threading.Event()
    original = Workbench.register_run_evidence

    def paused_registration(manager, identity):
        # The actual worker has already committed job completion. Hold it before
        # it can create a registration row; do not manufacture an HTTP response.
        entered.set()
        assert release.wait(5), "authored registration pause was not released"
        try:
            return original(manager, identity)
        finally:
            settled.set()

    def failed_capture(*args, **kwargs):
        raise OSError("authored paused registration storage failure")

    monkeypatch.setattr(Workbench, "register_run_evidence", paused_registration)
    if registration_fails:
        monkeypatch.setattr("maple_vision.workbench.capture_saved_run", failed_capture)
    with TestClient(create_app(tmp_path, EXAMPLES), base_url=ORIGIN) as http:
        identity = http.post("/api/jobs", json={"kind": "run", **_config()}).json()["id"]
        waits = []

        def release_after_nonterminal_poll(delay):
            waits.append(delay)
            release.set()
            assert settled.wait(5), "authored registration did not settle after release"

        try:
            assert entered.wait(5), "actual worker did not reach evidence registration"
            gap = http.get(f"/api/jobs/{identity}").json()
            assert gap["state"] == "finished" and gap["error"] is None
            assert gap["evidence_registration"]["state"] == "unregistered"
            assert _wait(http.app.state.manager, identity)["state"] == "finished"
            result = tmp_path / identity / "result.json"
            completed_bytes = result.read_bytes()
            if registration_fails:
                with pytest.raises(
                    AssertionError, match="authored paused registration storage failure"
                ):
                    _wait_http_registration(http, identity, wait=release_after_nonterminal_poll)
            else:
                completed = _wait_http_registration(
                    http, identity, wait=release_after_nonterminal_poll
                )
                assert completed["evidence_registration"]["state"] == "registered"
            # No sleep or extended polling budget determines when the worker
            # proceeds. The first observed nonterminal poll releases it.
            assert waits == [0.01]
            final = http.get(f"/api/jobs/{identity}").json()
            assert final["state"] == "finished" and final["error"] is None
            assert final["evidence_registration"]["state"] == (
                "error" if registration_fails else "registered"
            )
            assert final["evidence_registration"]["attempts"] == 1
            assert result.read_bytes() == completed_bytes
        finally:
            release.set()


def test_completed_run_registers_one_attempt_and_derived_jobs_only_reference_it(tmp_path):
    manager = Workbench(tmp_path, EXAMPLES)
    try:
        identity = manager.submit("run", _config())
        finished = _wait(manager, identity)
        assert finished["state"] == "finished"
        registration = _wait_registration(manager, identity)
        assert registration["state"] == "registered"
        receipt = registration["receipt"]
        assert receipt["attempt_id"] == identity
        assert receipt["producer"] == {
            "kind": "workbench_offline_run",
            "scope": "project_owned_synthetic_fixture",
            "real_client_result": False,
        }
        assert receipt["source_manifest"]["schema_version"] == 2
        assert receipt["submission_context"]["selection"]["job"] == "assassin"
        assert receipt["historical_context_policy"] == "captured_at_submission"
        assert receipt["operations_performed"] == {
            "simulator_runs": 0,
            "replays": 0,
            "reinference_runs": 0,
            "model_calls": 0,
            "game_inputs": 0,
        }
        assert manager.register_run_evidence(identity)["receipt"] == receipt
        replay = manager.submit("replay", {"source": identity})
        assert _wait(manager, replay)["state"] == "finished"
        reference = manager.evidence_registration(replay)
        assert reference["attempt_id"] == identity
        assert reference["referenced_by_job_id"] == replay
        assert reference["attempt_denominator_contribution"] == 0
        catalog = manager.saved_run_catalog()
        assert catalog["attempt_denominator"] == 1
        assert len(catalog["runs"]) == 1
    finally:
        manager.close()


def test_registration_failure_does_not_rewrite_completed_task_and_can_retry(tmp_path, monkeypatch):
    manager = Workbench(tmp_path, EXAMPLES)
    original = __import__(
        "maple_vision.workbench", fromlist=["capture_saved_run"]
    ).capture_saved_run

    def broken(*args, **kwargs):
        raise OSError("authored registration storage failure")

    monkeypatch.setattr("maple_vision.workbench.capture_saved_run", broken)
    try:
        identity = manager.submit("run", _config())
        finished = _wait(manager, identity)
        assert finished["state"] == "finished" and finished["error"] is None
        failed = _wait_registration(manager, identity)
        assert failed["state"] == "error"
        assert "registration storage failure" in failed["error"]
        monkeypatch.setattr("maple_vision.workbench.capture_saved_run", original)
        retried = manager.register_run_evidence(identity)
        assert retried["state"] == "registered" and retried["attempts"] == 2
        assert manager.job(identity)["state"] == "finished"
    finally:
        manager.close()


def test_concurrent_registration_failure_cannot_overwrite_a_success(tmp_path, monkeypatch):
    manager = Workbench(tmp_path, EXAMPLES)
    original = __import__(
        "maple_vision.workbench", fromlist=["capture_saved_run"]
    ).capture_saved_run
    try:
        identity = manager.submit("run", _config())
        assert _wait(manager, identity)["state"] == "finished"
        assert _wait_registration(manager, identity)["state"] == "registered"
        with manager.db() as db:
            db.execute("DELETE FROM run_evidence_registrations WHERE job_id=?", (identity,))

        entered = threading.Event()
        release = threading.Event()
        call_lock = threading.Lock()
        calls = 0

        def controlled(*args, **kwargs):
            nonlocal calls
            with call_lock:
                call = calls
                calls += 1
            if call == 0:
                entered.set()
                assert release.wait(5)
                return original(*args, **kwargs)
            raise OSError("authored concurrent transient failure")

        monkeypatch.setattr("maple_vision.workbench.capture_saved_run", controlled)
        with ThreadPoolExecutor(max_workers=2) as executor:
            success = executor.submit(manager.register_run_evidence, identity)
            assert entered.wait(5)
            failure = executor.submit(manager.register_run_evidence, identity)
            release.set()
            assert success.result(timeout=5)["state"] == "registered"
            with pytest.raises(OSError, match="concurrent transient failure"):
                failure.result(timeout=5)
        assert manager.evidence_registration(identity)["state"] == "registered"
    finally:
        manager.close()


def test_catalog_keeps_full_attempt_denominator_when_list_is_bounded(tmp_path):
    manager = Workbench(tmp_path, EXAMPLES)
    try:
        with manager.db() as db:
            for index in range(205):
                identity = f"{index:032x}"
                db.execute(
                    "INSERT INTO jobs VALUES (?, 'run', 'finished', ?, ?, 'complete', NULL)",
                    (identity, f"2026-01-01T00:00:{index:02d}+00:00", json.dumps(_config())),
                )
            for index in range(3):
                db.execute(
                    "INSERT INTO run_evidence_registrations VALUES "
                    "(?, 'registered', 1, ?, '{}', NULL, ?)",
                    (f"{index:032x}", "0" * 64, "2026-01-01T00:00:00+00:00"),
                )
        catalog = manager.saved_run_catalog()
        assert len(catalog["runs"]) == 200
        assert catalog["attempt_denominator"] == 205
        assert catalog["registered_attempts"] == 3
    finally:
        manager.close()


def test_projection_is_bounded_and_missing_stride_frame_is_explicitly_unavailable(tmp_path):
    manager = Workbench(tmp_path, EXAMPLES)
    try:
        identity = manager.submit("run", _config())
        assert _wait(manager, identity)["state"] == "finished"
        assert _wait_registration(manager, identity)["state"] == "registered"
        projected = manager.saved_run_projection(
            identity, trace_offset=1, trace_limit=3, frame_sequences=[0, 1, 8]
        )
        assert projected["scope"] == "read_only_saved_bytes_no_replay_or_reinference"
        assert projected["trace"]["requested"] == {"offset": 1, "limit": 3}
        assert len(projected["trace"]["rows"]) <= 3
        frames = {row["sequence"]: row for row in projected["screenshots"]}
        assert frames[0]["available"] is True
        assert frames[1] == {"sequence": 1, "available": False, "reason": "not_saved"}
        assert frames[8]["available"] is True
        summary = tmp_path / identity / "run" / "summary.json"
        summary.write_bytes(summary.read_bytes() + b" ")
        with pytest.raises(SavedRunEvidenceConflict):
            manager.saved_run_projection(identity)
        assert manager.job(identity)["state"] == "finished"
    finally:
        manager.close()


def test_historical_run_keeps_missing_submission_environment_unknown(tmp_path):
    manager = Workbench(tmp_path, EXAMPLES)
    try:
        identity = "a" * 32
        location = tmp_path / identity
        location.mkdir()
        result = run_episode(
            location / "run", RunConfig(max_steps=3, record_stride=8), runtime=RuntimeConfig()
        )
        (location / "result.json").write_text(canonical_json(result), encoding="utf-8")
        with manager.db() as db:
            db.execute(
                "INSERT INTO jobs VALUES (?,?, 'finished',?,?,?,NULL)",
                (
                    identity,
                    "run",
                    "2026-01-01T00:00:00+00:00",
                    json.dumps(_config()),
                    result["status"],
                ),
            )
        registration = manager.register_run_evidence(identity)["receipt"]
        assert registration["submission_context"] is None
        assert registration["historical_context_policy"] == "unknown_not_backfilled"
    finally:
        manager.close()


def test_http_and_acceptance_views_auto_link_registered_runs_without_user_results(tmp_path):
    with TestClient(create_app(tmp_path, EXAMPLES), base_url=ORIGIN) as http:
        page = http.get("/").text
        script = http.get("/static/app.js").text
        assert "feedback-saved-run-select" in page
        assert '"/saved-run-projections"' in script
        created = http.post("/api/acceptance/ledgers", json={}).json()
        ledger_id = created["ledger"]["ledger_id"]
        identity = http.post("/api/jobs", json={"kind": "run", **_config()}).json()["id"]
        detail = _wait_http_registration(http, identity)
        assert detail["evidence_registration"]["state"] == "registered"
        catalog = http.get("/api/saved-run-evidence").json()
        assert catalog["attempt_denominator"] == 1
        acceptance = http.get(f"/api/acceptance/ledgers/{ledger_id}").json()
        assert acceptance["saved_run_evidence"]["runs"][0]["attempt_id"] == identity
        assert acceptance["ledger"]["history"] == []
        assert all(row["choice"] == "未执行" for row in acceptance["ledger"]["user_cases"])
        linked = http.post(
            f"/api/acceptance/ledgers/{ledger_id}/feedback/saved-run-projections",
            json={
                "attempt_id": identity,
                "expected_revision": 0,
                "trace_offset": 1,
                "trace_limit": 2,
                "frame_sequences": [0, 1],
            },
        )
        assert linked.status_code == 201, linked.text
        receipt = linked.json()
        assert receipt["attempt_id"] == identity
        assert receipt["ledger_revision"] == 0
        assert receipt["ready_for_user_acceptance"] is False
        inventory = http.get(f"/api/acceptance/ledgers/{ledger_id}/feedback").json()
        assert inventory["saved_run_projection_ids"] == [receipt["projection_id"]]
        labels = {row["local_label"] for row in inventory["sources"]}
        prefix = f"saved-run-projections/{ledger_id}/{receipt['projection_id']}/"
        assert labels == {
            prefix + "frame-000000.png",
            prefix + "projection.json",
            prefix + "source-manifest.json",
            prefix + "summary.json",
            prefix + "trace.jsonl",
        }
        source_summary = next(
            row for row in inventory["sources"] if row["local_label"].endswith("/summary.json")
        )
        summary_raw = (tmp_path / identity / "run" / "summary.json").read_bytes()
        assert source_summary["sha256"] == hashlib.sha256(summary_raw).hexdigest()
        assert source_summary["bytes"] == len(summary_raw)
        projection_source = next(
            row for row in inventory["sources"] if row["local_label"].endswith("projection.json")
        )
        preview = http.post(
            f"/api/acceptance/ledgers/{ledger_id}/feedback/previews",
            json={
                "expected_revision": 0,
                "selections": [
                    {
                        "source_id": projection_source["source_id"],
                        "expected_sha256": projection_source["sha256"],
                        "json_fields": [{"line": 1, "pointer": "/result/status"}],
                    }
                ],
            },
        )
        assert preview.status_code == 201, preview.text
        context = preview.json()["context"]
        assert context["context_scope"] == "acceptance_record_and_saved_run_projection"
        assert context["saved_run_projection_ids"] == [receipt["projection_id"]]
        assert (
            http.post(
                f"/api/acceptance/ledgers/{ledger_id}/feedback/saved-run-projections",
                json={
                    "attempt_id": identity,
                    "expected_revision": 0,
                    "trace_offset": 1,
                    "trace_limit": 2,
                    "frame_sequences": [0, 1],
                },
            ).json()
            == receipt
        )
        projection = http.get(
            f"/api/saved-run-evidence/{identity}/projection",
            params=[("trace_limit", "2"), ("frame_sequence", "1")],
        ).json()
        assert len(projection["trace"]["rows"]) <= 2
        assert projection["screenshots"] == [
            {"sequence": 1, "available": False, "reason": "not_saved"}
        ]
        summary = tmp_path / identity / "run" / "summary.json"
        summary.write_bytes(summary.read_bytes() + b" ")
        retained = http.get(f"/api/acceptance/ledgers/{ledger_id}/feedback")
        assert retained.status_code == 200
        assert retained.json()["saved_run_projection_ids"] == [receipt["projection_id"]]
        changed = http.post(
            f"/api/acceptance/ledgers/{ledger_id}/feedback/saved-run-projections",
            json={
                "attempt_id": identity,
                "expected_revision": 0,
                "trace_offset": 2,
                "trace_limit": 2,
                "frame_sequences": [],
            },
        )
        assert changed.status_code == 422


def test_d08_projection_receipt_rejects_a_windows_escape_basename(tmp_path):
    with TestClient(create_app(tmp_path, EXAMPLES), base_url=ORIGIN) as http:
        created = http.post("/api/acceptance/ledgers", json={}).json()
        ledger_id = created["ledger"]["ledger_id"]
        identity = http.post("/api/jobs", json={"kind": "run", **_config()}).json()["id"]
        _wait_http_registration(http, identity)
        receipt = http.post(
            f"/api/acceptance/ledgers/{ledger_id}/feedback/saved-run-projections",
            json={
                "attempt_id": identity,
                "expected_revision": 0,
                "trace_offset": 0,
                "trace_limit": 1,
                "frame_sequences": [],
            },
        ).json()
        tampered = json.loads(json.dumps(receipt))
        tampered["files"][0]["path"] = "..\\outside.json"
        identity_keys = {
            "ledger_id",
            "ledger_revision",
            "plan_sha256",
            "binding_sha256",
            "attempt_id",
            "registration_sha256",
            "trace",
            "screenshots",
            "files",
        }
        projection_id = hashlib.sha256(
            canonical_json({key: tampered[key] for key in identity_keys}).encode("utf-8")
        ).hexdigest()
        tampered["projection_id"] = projection_id
        directory = tmp_path / "acceptance" / "saved-run-projections" / ledger_id / projection_id
        directory.mkdir()
        (directory / "receipt.json").write_text(canonical_json(tampered) + "\n", encoding="utf-8")
        with pytest.raises(FeedbackConflict, match="投影清单无效"):
            http.app.state.acceptance.feedback_inventory(ledger_id)
