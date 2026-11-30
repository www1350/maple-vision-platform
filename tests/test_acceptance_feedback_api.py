"""Authored development evidence exercises the saved-record feedback boundary."""

import hashlib
import io
import json
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from test_acceptance_workbench import authored_binding, changed_plan_service, set_journal_mode

from maple_vision.acceptance_ledger import AcceptanceLedger
from maple_vision.acceptance_workbench import AcceptanceWorkbench
from maple_vision.feedback_bundle import MAX_SELECTION_BYTES, FeedbackStore
from maple_vision.workbench_api import create_app

ORIGIN = "http://127.0.0.1:8877"


@pytest.fixture
def configured(tmp_path):
    service = AcceptanceWorkbench(tmp_path / "evidence", binding_provider=authored_binding)
    identity = service.create()["ledger"]["ledger_id"]
    image = Image.new("RGB", (8, 6), "white")
    image.putpixel((2, 2), (255, 0, 0))
    image.save(service.root / "capture.png")
    (service.root / "run.log").write_text(
        "Authored engineering fixture only\napi_token=AUTHORED_SECRET\nroute failed for Mira\n",
        encoding="utf-8",
    )
    (service.root / "state.json").write_text(
        json.dumps(
            {"result": {"state": "failed", "ticks": 3}, "account_name": "Mira"},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (service.root / "notes.bin").write_bytes(b"authored unsupported-format evidence")
    (service.root / "not-registered.txt").write_text("unregistered private notes", encoding="utf-8")
    service.ledger.record_developer_result(
        identity, "G07", "passed", expected_revision=0, evidence=["capture.png", "run.log"]
    )
    service.ledger.record_developer_result(
        identity,
        "D08",
        "failed",
        expected_revision=1,
        evidence=["state.json", "notes.bin"],
        note="Authored development failure; not a user acceptance result.",
    )
    with TestClient(
        create_app(tmp_path / "workbench", acceptance_service=service), base_url=ORIGIN
    ) as http:
        yield http, service, identity


def base(identity):
    return f"/api/acceptance/ledgers/{identity}/feedback"


def sources(http, identity):
    response = http.get(base(identity))
    assert response.status_code == 200, response.text
    return {row["local_label"]: row for row in response.json()["sources"]}


def make_preview(http, identity, *, revision=2, kinds=("run.log", "state.json", "capture.png")):
    inventory = sources(http, identity)
    selection = []
    for name in kinds:
        source = inventory[name]
        row = {"source_id": source["source_id"], "expected_sha256": source["sha256"]}
        if name == "run.log":
            row.update(line_numbers=[3], redact_literals=["Mira"])
        elif name == "state.json":
            row.update(json_fields=[{"line": 1, "pointer": "/result/state"}])
        else:
            row.update(rectangles=[{"x": 2, "y": 2, "width": 1, "height": 1}])
        selection.append(row)
    response = http.post(
        base(identity) + "/previews", json={"expected_revision": revision, "selections": selection}
    )
    assert response.status_code == 201, response.text
    return response.json()


def export_body(preview):
    return {
        "preview_id": preview["preview_id"],
        "expected_preview_sha256": preview["preview_sha256"],
        "confirmed": True,
    }


def test_inventory_is_ledger_allowlist_and_views_do_not_run_jobs(configured, monkeypatch):
    http, service, identity = configured

    def forbidden(*args, **kwargs):
        pytest.fail("feedback view called a legacy verifier or submitted a job")

    monkeypatch.setattr("maple_vision.workbench_api.verify_trial_evidence", forbidden)
    monkeypatch.setattr("maple_vision.workbench.Workbench.submit", forbidden)
    inventory = http.get(base(identity)).json()
    assert inventory["ledger_revision"] == 2
    assert inventory["context_scope"] == "acceptance_record_only"
    assert inventory["excluded_unsupported_sources"] == 1
    assert inventory["ready_for_user_acceptance"] is False
    assert inventory["external_upload"] is False
    found = sources(http, identity)
    assert set(found) == {"capture.png", "run.log", "state.json"}
    log = found["run.log"]
    endpoint = base(identity) + "/sources/" + log["source_id"]
    detail = http.get(endpoint, params={"expected_sha256": log["sha256"]}).json()
    assert detail["lines"][1]["selectable"] is False
    assert "AUTHORED_SECRET" not in json.dumps(detail)
    assert (
        http.get(endpoint + "/content", params={"expected_sha256": log["sha256"]}).status_code
        == 422
    )
    png = found["capture.png"]
    content = http.get(
        base(identity) + "/sources/" + png["source_id"] + "/content",
        params={"expected_sha256": png["sha256"]},
    )
    assert content.status_code == 200 and content.headers["content-type"] == "image/png"
    with Image.open(io.BytesIO(content.content)) as image:
        assert image.size == (8, 6)
    assert service.get(identity)["ledger"]["revision"] == 2
    assert all(row["choice"] == "未执行" for row in service.get(identity)["ledger"]["user_cases"])


def test_preview_context_and_export_match_exact_viewed_projection(configured):
    http, service, identity = configured
    preview = make_preview(http, identity)
    snapshot = service.get(identity)["ledger"]
    assert preview["context"] == {
        "context_scope": "acceptance_record_only",
        "ledger_id": identity,
        "ledger_revision": 2,
        "plan_sha256": snapshot["plan_sha256"],
        "binding_sha256": snapshot["binding_sha256"],
        "entry_revisions": [1, 2],
    }
    assert http.get(base(identity) + "/previews/" + preview["preview_id"]).json() == preview
    assert "run.log" not in json.dumps(preview["manifest"])
    assert "state.json" not in json.dumps(preview["manifest"])
    viewed = {}
    for row in preview["files"]:
        response = http.get(
            base(identity) + "/previews/" + preview["preview_id"] + "/files/" + row["file_id"]
        )
        assert response.status_code == 200, response.text
        assert hashlib.sha256(response.content).hexdigest() == row["sha256"]
        assert len(response.content) == row["bytes"]
        viewed[row["archive_path"]] = response.content
    assert b"Mira" not in viewed["evidence/file-0001.txt"]
    assert "已遮盖" in viewed["evidence/file-0001.txt"].decode("utf-8")
    assert b"failed" in viewed["evidence/file-0002.json"]
    with Image.open(io.BytesIO(viewed["evidence/file-0003.png"])) as image:
        assert image.getpixel((2, 2)) == (0, 0, 0)
    endpoint = base(identity) + "/exports"
    for value in (False, "true", 1, None):
        assert (
            http.post(endpoint, json={**export_body(preview), "confirmed": value}).status_code
            == 422
        )
    wrong_digest = {**export_body(preview), "expected_preview_sha256": "f" * 64}
    assert http.post(endpoint, json=wrong_digest).status_code == 409
    exported = http.post(endpoint, json=export_body(preview))
    assert exported.status_code == 201, exported.text
    receipt = exported.json()
    downloaded = http.get(receipt["download_url"])
    assert downloaded.headers["content-type"] == "application/zip"
    assert downloaded.headers["cache-control"] == "no-store"
    assert downloaded.headers["content-disposition"].startswith("attachment;")
    assert hashlib.sha256(downloaded.content).hexdigest() == receipt["sha256"]
    with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
        assert set(archive.namelist()) == {"manifest.json", *viewed}
        assert json.loads(archive.read("manifest.json")) == preview["manifest"]
        for name, raw in viewed.items():
            assert archive.read(name) == raw
    assert http.post(endpoint, json=export_body(preview)).status_code == 409
    assert service.get(identity)["ledger"]["revision"] == 2


def test_selected_source_context_excludes_unrelated_history(configured):
    http, _, identity = configured
    preview = make_preview(http, identity, kinds=("state.json",))
    assert preview["context"]["entry_revisions"] == [2]
    assert preview["manifest"]["excluded_source_count"] == 2


def test_stale_history_requires_new_preview_and_keeps_old_version(configured):
    http, service, identity = configured
    preview = make_preview(http, identity)
    service.ledger.record_developer_result(
        identity, "G08", "blocked", expected_revision=2, note="Authored later observation"
    )
    assert http.post(base(identity) + "/exports", json=export_body(preview)).status_code == 409
    old = http.get(base(identity) + "/previews/" + preview["preview_id"])
    assert old.status_code == 200 and old.json()["context"]["ledger_revision"] == 2
    assert not (service.root / "feedback" / identity / "exports").exists()
    new = make_preview(http, identity, revision=3)
    assert new["preview_id"] != preview["preview_id"]
    assert new["context"]["ledger_revision"] == 3
    assert new["context"]["entry_revisions"] == [1, 2]
    assert http.post(base(identity) + "/exports", json=export_body(new)).status_code == 201


def test_source_drift_blocks_new_work_but_cannot_change_published_bytes(configured):
    http, service, identity = configured
    preview = make_preview(http, identity)
    receipt = http.post(base(identity) + "/exports", json=export_body(preview)).json()
    captured = http.get(receipt["download_url"]).content
    (service.root / "run.log").write_text("changed source", encoding="utf-8")
    assert http.get(base(identity)).status_code == 409
    assert http.get(base(identity) + "/previews/" + preview["preview_id"]).status_code == 409
    assert http.post(base(identity) + "/exports", json=export_body(preview)).status_code == 409
    assert http.get(receipt["download_url"]).content == captured
    path = service.root / "feedback" / identity / "exports" / (preview["preview_id"] + ".zip")
    path.write_bytes(b"modified archive")
    assert http.get(receipt["download_url"]).status_code == 409


def test_historical_plan_http_resume_and_exports_keep_the_original_context(configured, monkeypatch):
    http, service, identity = configured
    preview = make_preview(http, identity)
    receipt = http.post(base(identity) + "/exports", json=export_body(preview)).json()
    captured = http.get(receipt["download_url"]).content
    original = service.get(identity)["ledger"]
    newer = changed_plan_service(service, monkeypatch)
    http.app.state.acceptance = newer
    endpoint = f"/api/acceptance/ledgers/{identity}"
    resumed = http.get(endpoint)
    assert resumed.status_code == 200
    assert resumed.json()["ledger"] == original
    assert resumed.json()["submission"]["plan_matches_current"] is False
    assert resumed.json()["submission"]["can_record_user"] is False
    rejected = http.post(
        endpoint + "/user-results",
        json={
            "case_id": "UA01",
            "choice": "无法判断",
            "user_confirmed": True,
            "note": "Authored old-plan write must fail",
            "expected_revision": 2,
        },
    )
    assert rejected.status_code == 422
    exported = http.post(endpoint + "/exports", json={"expected_revision": 2})
    assert exported.status_code == 201
    assert http.get(exported.json()["download_url"]).json()["ledger"] == original
    assert http.get(receipt["download_url"]).content == captured
    assert http.get(base(identity)).status_code == 409
    fresh = http.post("/api/acceptance/ledgers", json={}).json()["ledger"]
    assert fresh["plan_sha256"] != original["plan_sha256"]
    assert fresh["history"] == []


def test_current_binding_change_is_visible_and_does_not_rebind_preview(configured):
    http, service, identity = configured
    preview = make_preview(http, identity)

    def changed(plan):
        binding = authored_binding(plan)
        binding["environment"]["host"] = "different authored test environment"
        return binding

    service._binding_provider = changed
    assert http.get(base(identity)).status_code == 409
    assert http.post(base(identity) + "/exports", json=export_body(preview)).status_code == 409
    detail = http.get(f"/api/acceptance/ledgers/{identity}").json()
    assert detail["ledger"]["binding"]["environment"]["host"] == "not a player machine"
    assert detail["submission"]["can_record_user"] is False


def test_foreign_sources_and_client_supplied_context_are_rejected(configured):
    http, service, identity = configured
    found = sources(http, identity)
    log = found["run.log"]
    selection = {
        "source_id": log["source_id"],
        "expected_sha256": log["sha256"],
        "line_numbers": [1],
    }
    body = {"expected_revision": 2, "selections": [selection]}
    endpoint = base(identity) + "/previews"
    for addition in (
        {"context": {"ledger_id": identity}},
        {"binding": {}},
        {"source_paths": ["run.log"]},
    ):
        assert http.post(endpoint, json={**body, **addition}).status_code == 422
    assert http.post(endpoint, json={**body, "expected_revision": True}).status_code == 422
    assert http.post(endpoint, json={**body, "expected_revision": 1}).status_code == 409
    assert (
        http.post(
            endpoint,
            json={"expected_revision": 2, "selections": [{**selection, "source_path": "run.log"}]},
        ).status_code
        == 422
    )
    foreign = hashlib.sha256(b"maple-feedback-source-v1\0not-registered.txt").hexdigest()
    forged = {**selection, "source_id": foreign}
    assert (
        http.post(endpoint, json={"expected_revision": 2, "selections": [forged]}).status_code
        == 404
    )
    other = service.create()["ledger"]["ledger_id"]
    assert (
        http.post(
            base(other) + "/previews", json={"expected_revision": 0, "selections": [selection]}
        ).status_code
        == 404
    )
    assert not (service.root / "feedback").exists()


def test_feedback_request_budget_allows_bounded_unicode_selection(configured):
    http, _, identity = configured
    source = sources(http, identity)["run.log"]
    selection = {
        "source_id": source["source_id"],
        "expected_sha256": source["sha256"],
        "line_numbers": [1],
        "redact_literals": [str(index) + "中" * 1000 for index in range(10)],
    }
    response = http.post(
        base(identity) + "/previews", json={"expected_revision": 2, "selections": [selection]}
    )
    assert response.status_code == 201, response.text
    huge = {"expected_revision": 2, "selections": [], "extra": "x" * (MAX_SELECTION_BYTES + 4096)}
    assert http.post(base(identity) + "/previews", json=huge).status_code == 413


@pytest.mark.parametrize("operation", ["content", "preview"])
@pytest.mark.parametrize("forge_changed_digest", [False, True])
def test_source_swap_cannot_use_a_client_digest_to_rebind_registered_evidence(
    configured, monkeypatch, operation, forge_changed_digest
):
    http, service, identity = configured
    source = sources(http, identity)["capture.png"]
    output = io.BytesIO()
    Image.new("RGB", (8, 6), "red").save(output, format="PNG")
    changed = output.getvalue()
    changed_digest = hashlib.sha256(changed).hexdigest()
    original = FeedbackStore.source_identity

    def swap_after_identity(store, source_id):
        captured = original(store, source_id)
        (service.root / "capture.png").write_bytes(changed)
        return captured

    monkeypatch.setattr(FeedbackStore, "source_identity", swap_after_identity)
    expected = changed_digest if forge_changed_digest else source["sha256"]
    if operation == "content":
        response = http.get(
            base(identity) + "/sources/" + source["source_id"] + "/content",
            params={"expected_sha256": expected},
        )
    else:
        response = http.post(
            base(identity) + "/previews",
            json={
                "expected_revision": 2,
                "selections": [{"source_id": source["source_id"], "expected_sha256": expected}],
            },
        )
    assert response.status_code == 409, response.text
    assert not (service.root / "feedback").exists()


@pytest.mark.parametrize("journal_mode", ["delete", "wal"])
def test_concurrent_append_cannot_cross_feedback_publication(configured, monkeypatch, journal_mode):
    http, service, identity = configured
    preview = make_preview(http, identity)
    set_journal_mode(service, journal_mode)
    independent = AcceptanceLedger(service.root, service.ledger.plan_path)
    original = FeedbackStore.export
    attempted = threading.Event()
    committed = threading.Event()
    futures = []

    def append():
        attempted.set()
        result = independent.record_developer_result(
            identity, "G08", "blocked", expected_revision=2, note="Authored concurrent observation"
        )
        committed.set()
        return result

    with ThreadPoolExecutor(max_workers=1) as pool:

        def held_export(store, *args, **kwargs):
            futures.append(pool.submit(append))
            assert attempted.wait(1)
            assert not committed.wait(0.05)
            return original(store, *args, **kwargs)

        monkeypatch.setattr(FeedbackStore, "export", held_export)
        response = http.post(base(identity) + "/exports", json=export_body(preview))
        assert response.status_code == 201, response.text
        assert futures[0].result(timeout=3)["revision"] == 3
    assert response.json()["ledger_revision"] == 2
    assert committed.is_set()


def test_unqualified_current_draft_can_export_engineering_feedback(tmp_path):
    service = AcceptanceWorkbench(tmp_path / "acceptance")
    draft = service.create()
    identity = draft["ledger"]["ledger_id"]
    assert draft["submission"]["can_record_user"] is False
    (service.root / "authored.log").write_text(
        "Authored engineering-only check\n", encoding="utf-8"
    )
    service.ledger.record_developer_result(
        identity, "G07", "passed", expected_revision=0, evidence=["authored.log"]
    )
    source = service.feedback_inventory(identity)["sources"][0]
    preview = service.feedback_preview(
        identity,
        expected_revision=1,
        selections=[
            {
                "source_id": source["source_id"],
                "expected_sha256": source["sha256"],
                "line_numbers": [1],
            }
        ],
    )
    receipt = service.feedback_export(identity, **export_body(preview))
    assert receipt["ready_for_user_acceptance"] is False
    assert service.get(identity)["submission"]["can_record_user"] is False
