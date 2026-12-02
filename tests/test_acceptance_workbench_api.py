"""Real local HTTP boundary with explicitly authored acceptance context."""

import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from maple_vision.acceptance_workbench import AcceptanceWorkbench
from maple_vision.workbench_api import create_app

ORIGIN = "http://127.0.0.1"


def authored_binding(plan):
    binding = {
        "release_configuration": json.loads(json.dumps(plan["release_configuration"])),
        "environment": {"scope": "authored_http_test_fixture"},
        "support_combination": None,
        "window_identity": None,
        "key_profile": None,
    }
    binding["release_configuration"].update(
        release_id="authored-http-fixture",
        source_commit="b" * 40,
        package_identity={"name": "fixture", "sha256": "c" * 64, "bytes": 8},
    )
    return binding


@pytest.fixture
def configured(tmp_path):
    service = AcceptanceWorkbench(tmp_path / "acceptance", binding_provider=authored_binding)
    snapshot = service.create()["ledger"]
    (service.root / "proof.txt").write_text(
        "Authored engineering fixture only. 中文。", encoding="utf-8"
    )
    service.ledger.record_developer_result(
        snapshot["ledger_id"], "G07", "passed", expected_revision=0, evidence=["proof.txt"]
    )
    with TestClient(
        create_app(tmp_path / "app", acceptance_service=service), base_url=ORIGIN
    ) as http:
        yield http, service, snapshot["ledger_id"]


def test_current_server_drafts_are_readable_but_do_not_invite_or_record_acceptance(
    tmp_path, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail("acceptance view invoked a legacy verifier or job")

    monkeypatch.setattr("maple_vision.workbench_api.verify_trial_evidence", forbidden)
    monkeypatch.setattr("maple_vision.workbench.Workbench.submit", forbidden)
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as http:
        catalog = http.get("/api/acceptance").json()
        assert catalog["ledgers"] == []
        assert len(catalog["plan"]["user_cases"]) == 15
        assert catalog["ready_for_user_acceptance"] is False
        created = http.post("/api/acceptance/ledgers", json={})
        assert created.status_code == 201
        draft = created.json()
        identity = draft["ledger"]["ledger_id"]
        assert draft["submission"]["can_record_user"] is False
        endpoint = f"/api/acceptance/ledgers/{identity}"
        assert http.get(endpoint).json() == draft
        response = http.post(
            endpoint + "/user-results",
            json={
                "case_id": "UA01",
                "choice": "无法判断",
                "expected_revision": 0,
                "user_confirmed": True,
                "note": "Should remain blocked",
            },
        )
        assert response.status_code == 422
        assert http.get(endpoint).json()["ledger"]["history"] == []
        exported = http.post(endpoint + "/exports", json={"expected_revision": 0})
        assert exported.status_code == 201
        raw = http.get(exported.json()["download_url"])
        assert raw.status_code == 200
        assert raw.json()["ready_for_user_acceptance"] is False
        assert raw.json()["ledger"]["history"] == []


def test_environment_check_reads_current_host_without_ledger_or_task(tmp_path, monkeypatch):
    import platform

    def forbidden(*args, **kwargs):
        pytest.fail("read-only environment check accessed a ledger, saved run, or task")

    service = AcceptanceWorkbench(tmp_path / "acceptance", saved_run_provider=forbidden)
    monkeypatch.setattr(service.ledger, "get", forbidden)
    monkeypatch.setattr(service.ledger, "create", forbidden)
    monkeypatch.setattr("maple_vision.workbench.Workbench.submit", forbidden)
    with TestClient(
        create_app(tmp_path / "app", acceptance_service=service), base_url=ORIGIN
    ) as http:
        response = http.get("/api/acceptance/current-environment")
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
        card = response.json()
        assert card["observed"]["os"] == {
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
        }
        assert card["observed"]["python"]["version"] == platform.python_version()
        assert card["manifest_source_commit"] is card["installed_wheel"] is None
        assert card["supported_combination_count"] == 0
        assert card["live_compatibility_checked"] is False
        assert set(card["declared_requirements"].values()) == {None}
        refreshed = http.get("/api/acceptance/current-environment").json()
        assert refreshed.pop("resources")["observed_at_utc"]
        assert card.pop("resources")["observed_at_utc"]
        assert refreshed == card
        assert service.ledger.list_summaries()["pagination"]["total"] == 0


def test_environment_storage_probe_uses_actual_workbench_workspace(tmp_path, monkeypatch):
    from types import SimpleNamespace

    paths = []

    def disk(path):
        paths.append(path)
        return SimpleNamespace(free=2048)

    monkeypatch.setattr("maple_vision.local_environment.shutil.disk_usage", disk)
    workspace = tmp_path / "workbench-data"
    with TestClient(create_app(workspace), base_url=ORIGIN) as http:
        result = http.get("/api/acceptance/current-environment")
        assert result.status_code == 200
        assert result.json()["resources"]["workspace_free_bytes"]["value"] == "2048"
        assert paths == [workspace.resolve()]
        assert result.json()["live_compatibility_checked"] is False


def test_client_cannot_supply_release_environment_or_fill_developer_results(configured):
    http, service, identity = configured
    for body in (
        {"binding": authored_binding(service.ledger.plan_snapshot())},
        {"release_id": "pretend-release"},
        {"environment": {"supported": True}},
    ):
        assert http.post("/api/acceptance/ledgers", json=body).status_code == 422
    assert (
        http.post(f"/api/acceptance/ledgers/{identity}/developer-results", json={}).status_code
        == 404
    )
    assert service.catalog()["pagination"]["total"] == 1


def test_explicit_submit_and_stale_revision_have_distinct_outcomes(configured):
    http, service, identity = configured
    endpoint = f"/api/acceptance/ledgers/{identity}"
    detail = http.get(endpoint).json()
    token = detail["submission"]["evidence"][0]["id"]
    body = {
        "case_id": "UA01",
        "choice": "符合",
        "user_confirmed": True,
        "expected_revision": 1,
        "evidence_ids": [token],
        "note": "自制开发演练",
    }
    for confirmation in (False, 1, "true", None):
        assert (
            http.post(
                endpoint + "/user-results", json={**body, "user_confirmed": confirmation}
            ).status_code
            == 422
        )
    assert service.get(identity)["ledger"]["revision"] == 1
    response = http.post(endpoint + "/user-results", json=body)
    assert response.status_code == 200
    updated = response.json()["ledger"]
    assert updated["revision"] == 2 and updated["user_cases"][0]["choice"] == "符合"
    assert updated["ready_for_user_acceptance"] is False
    assert http.post(endpoint + "/user-results", json=body).status_code == 409
    assert http.post(endpoint + "/exports", json={"expected_revision": 1}).status_code == 409
    assert service.get(identity)["ledger"]["revision"] == 2


@pytest.mark.parametrize(
    "updates",
    [
        {"choice": "passed"},
        {"case_id": "G07"},
        {"expected_revision": True},
        {"evidence_ids": ["../acceptance.sqlite"]},
        {"evidence": ["proof.txt"]},
        {"binding": {}},
        {"note": "x" * 2049},
        {"user_confirmed": "true"},
    ],
)
def test_user_result_request_is_strict_and_bounded(configured, updates):
    http, service, identity = configured
    body = {
        "case_id": "UA01",
        "choice": "无法判断",
        "user_confirmed": True,
        "expected_revision": 1,
        "note": "authored test",
    }
    response = http.post(
        f"/api/acceptance/ledgers/{identity}/user-results", json={**body, **updates}
    )
    assert response.status_code in {413, 422}
    assert service.get(identity)["ledger"]["revision"] == 1


def test_evidence_download_and_export_bytes_are_bound_and_utf8(configured):
    http, service, identity = configured
    endpoint = f"/api/acceptance/ledgers/{identity}"
    detail = http.get(endpoint).json()
    evidence = detail["submission"]["evidence"][0]
    download = http.get(evidence["download_url"])
    assert download.status_code == 200
    assert hashlib.sha256(download.content).hexdigest() == evidence["sha256"]
    assert download.headers["content-disposition"].startswith("attachment;")
    assert download.headers["x-content-type-options"] == "nosniff"
    assert http.get(endpoint + "/evidence/" + "f" * 64).status_code == 404
    exported = http.post(endpoint + "/exports", json={"expected_revision": 1}).json()
    payload = http.get(exported["download_url"])
    assert payload.status_code == 200
    assert payload.json()["ledger"]["user_cases"][0]["choice"] == "未执行"
    assert hashlib.sha256(payload.content).hexdigest() == exported["sha256"]
    assert payload.headers["cache-control"] == "no-store"
    (service.root / "exports" / (exported["export_id"] + ".json")).write_bytes(b"tampered")
    assert http.get(exported["download_url"]).status_code == 422


def test_new_routes_preserve_same_origin_and_body_limits(configured):
    http, service, identity = configured
    assert http.get("/api/acceptance", headers={"host": "example.test"}).status_code == 403
    assert (
        http.post(
            "/api/acceptance/ledgers", json={}, headers={"origin": "https://example.test"}
        ).status_code
        == 403
    )
    assert http.post("/api/acceptance/ledgers", content="{}").status_code == 415
    assert http.post("/api/acceptance/ledgers", json={"extra": "x" * 5000}).status_code == 413
    body = {
        "case_id": "UA01",
        "choice": "无法判断",
        "user_confirmed": True,
        "expected_revision": 1,
        "note": "中" * 1800,
    }
    assert (
        http.post(f"/api/acceptance/ledgers/{identity}/user-results", json=body).status_code == 200
    )
    assert service.get(identity)["ledger"]["history"][-1]["note"] == "中" * 1800


def test_failed_acceptance_initialization_releases_workbench_owner(tmp_path, monkeypatch):
    original = AcceptanceWorkbench

    def broken(*args, **kwargs):
        raise ValueError("authored plan-loading failure")

    monkeypatch.setattr("maple_vision.workbench_api.AcceptanceWorkbench", broken)
    with pytest.raises(ValueError, match="plan-loading"):
        with TestClient(create_app(tmp_path), base_url=ORIGIN):
            pytest.fail("invalid application started")
    monkeypatch.setattr("maple_vision.workbench_api.AcceptanceWorkbench", original)
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as http:
        assert http.get("/api/acceptance").status_code == 200
