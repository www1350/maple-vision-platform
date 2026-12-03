"""Real HTTP feedback and manager lifetime, with an explicitly authored loop.

The loop fixture supplies sealed synthetic bytes; native execution is qualified
separately by the opt-in Windows TCP cases.
"""

import asyncio
import hashlib
import io
import json
import sqlite3
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from test_player_manager_runtime import managed

from maple_vision.owned_desktop_workbench import OwnedDesktopWorkbench
from maple_vision.workbench_api import create_app
from tests.test_owned_desktop_workbench import ControlledLoop, saved_specimen


@pytest.fixture
def service(tmp_path):
    source = saved_specimen(tmp_path)
    loops = []

    def factory(manager):
        def create(path):
            loop = ControlledLoop(path, source)
            loops.append(loop)
            return loop

        return OwnedDesktopWorkbench(manager, loop_factory=create)

    app = create_app(tmp_path / "workspace", owned_desktop_service_factory=factory)
    with TestClient(app, base_url="http://localhost") as http:
        try:
            identity = http.post("/api/owned-desktop-practice/start", json={}).json()["id"]
            loop = loops[-1]
            assert loop.entered.wait(3)
            base = f"/api/owned-desktop-practice/sessions/{identity}/feedback"
            assert (
                http.post(
                    base + "/prepare", json={"expected_run_id": loop.run_id, "confirmed": True}
                ).status_code
                == 409
            )
            loop.release.set()
            app.state.owned_desktop_practice._jobs[identity].future.result(timeout=8)
            yield http, app, identity, base, source
        finally:
            for loop in loops:
                loop.release.set()
                loop.close_release.set()
                loop.quiescent.set()


def prepare(http, app, identity, base):
    run_id = app.state.owned_desktop_practice.review(identity)["run_id"]
    reply = http.post(base + "/prepare", json={"expected_run_id": run_id, "confirmed": True})
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_actual_http_feedback_masks_and_exports_only_selected_originals(service):
    http, app, identity, base, source = service
    assert http.get(base).status_code == 404
    inventory = prepare(http, app, identity, base)
    assert inventory["id"] == identity and inventory["default_selections"] == []
    assert inventory["owned_desktop"]["cast_effect_statuses"] == ["UNKNOWN"]
    assert http.get(base).json() == inventory
    frame = next(row for row in inventory["sources"] if row.get("frame_sequence") == 0)
    record = next(row for row in inventory["sources"] if row["kind"] == "json")
    original = http.get(
        base + f"/sources/{frame['source_id']}/content", params={"expected_sha256": frame["sha256"]}
    )
    assert original.status_code == 200
    assert original.content == (source / "frames/000000.png").read_bytes()
    reply = http.post(
        base + "/previews",
        json={
            "expected_projection_sha256": inventory["owned_desktop"]["projection_sha256"],
            "selections": [
                {
                    "source_id": frame["source_id"],
                    "expected_sha256": frame["sha256"],
                    "rectangles": [{"x": 0, "y": 0, "width": 8, "height": 6}],
                },
                {
                    "source_id": record["source_id"],
                    "expected_sha256": record["sha256"],
                    "json_fields": [{"line": 1, "pointer": "/cast_effect_statuses/0"}],
                },
            ],
        },
    )
    assert reply.status_code == 201, reply.text
    preview = reply.json()
    context = preview["manifest"]["context"]
    assert context["owned_desktop"]["omitted_frame_sequences"] == [1, 2, 3]
    assert context["owned_desktop"]["cast_effect_statuses"] == ["UNKNOWN"]
    assert context["attempt_denominator_contribution"] == 0
    assert context["is_execution_attempt"] is False
    outputs = {}
    for item in preview["files"]:
        response = http.get(base + f"/previews/{preview['preview_id']}/files/{item['file_id']}")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert hashlib.sha256(response.content).hexdigest() == item["sha256"]
        outputs[item["archive_path"]] = response.content
        if item["kind"] == "png":
            with Image.open(io.BytesIO(original.content)) as image:
                expected = image.convert("RGB")
            ImageDraw.Draw(expected).rectangle((0, 0, 7, 5), fill=(0, 0, 0))
            with Image.open(io.BytesIO(response.content)) as actual:
                assert actual.convert("RGB").tobytes() == expected.tobytes()
        else:
            assert [field["value"] for field in response.json()["fields"]] == ["UNKNOWN"]
    exported = http.post(
        base + "/exports",
        json={
            "preview_id": preview["preview_id"],
            "expected_preview_sha256": preview["preview_sha256"],
            "confirmed": True,
        },
    )
    assert exported.status_code == 201, exported.text
    raw = http.get(exported.json()["download_url"])
    assert raw.status_code == 200
    assert "attachment;" in raw.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(raw.content)) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {"manifest.json", *outputs}
        assert json.loads(archive.read("manifest.json")) == preview["manifest"]
        for name, data in outputs.items():
            assert archive.read(name) == data
    assert http.get("/api/acceptance").json()["ledgers"] == []
    assert len(http.get("/api/owned-desktop-practice").json()["sessions"]) == 1
    assert app.state.owned_desktop_feedback.busy_jobs() == []


def test_http_feedback_rejects_wrong_origin_identity_and_arbitrary_paths(service):
    http, app, identity, base, _ = service
    body = {"expected_run_id": "a" * 32, "confirmed": True}
    assert (
        http.post(
            base + "/prepare", json=body, headers={"Origin": "http://outside.test"}
        ).status_code
        == 403
    )
    assert http.get(base).status_code == 404
    for change in ({"path": "/"}, {"window": 1}, {"confirmed": 1}, {"expected_run_id": True}):
        assert http.post(base + "/prepare", json={**body, **change}).status_code == 422
    assert http.post(base + "/prepare", json={**body, "confirmed": False}).status_code == 422
    assert (
        http.post(base + "/prepare", json={**body, "expected_run_id": "f" * 32}).status_code == 409
    )
    inventory = prepare(http, app, identity, base)
    assert (
        http.get(base + "/sources/" + "0" * 64, params={"expected_sha256": "0" * 64}).status_code
        == 404
    )
    assert http.get(base + "/oracle.json").status_code == 404
    assert (
        http.post(
            base + "/previews",
            json={
                "expected_projection_sha256": "f" * 64,
                "selections": [
                    {
                        "source_id": inventory["sources"][0]["source_id"],
                        "expected_sha256": inventory["sources"][0]["sha256"],
                        "rectangles": [],
                    }
                ],
            },
        ).status_code
        == 409
    )


def test_managed_shutdown_waits_for_actual_feedback_future(service, monkeypatch):
    http, app, identity, base, _ = service
    inventory = prepare(http, app, identity, base)
    backend = app.state.owned_desktop_feedback
    entered, release = threading.Event(), threading.Event()
    original = backend._preview_create

    def held(*args, **kwargs):
        entered.set()
        assert release.wait(8), "test did not release its actual feedback worker"
        return original(*args, **kwargs)

    monkeypatch.setattr(backend, "_preview_create", held)
    frame = next(row for row in inventory["sources"] if row["kind"] == "png")
    body = {
        "expected_projection_sha256": inventory["owned_desktop"]["projection_sha256"],
        "selections": [
            {"source_id": frame["source_id"], "expected_sha256": frame["sha256"], "rectangles": []}
        ],
    }
    gate = managed.AdmissionGate(app)
    gate.active = True
    server = SimpleNamespace(should_exit=False)
    with ThreadPoolExecutor(max_workers=1) as executor:
        operation = executor.submit(http.post, base + "/previews", json=body)
        try:
            assert entered.wait(3)
            rejected = asyncio.run(gate.control("shutdown", server))
            assert rejected["state"] == "busy" and rejected["shutdown_requested"] is False
            assert rejected["busy_jobs"] == [{"id": "owned-desktop-feedback", "state": "running"}]
            assert not server.should_exit
            gate.draining = True
            ending = gate.exit_status(parent_disconnected=False)
            assert ending["graceful"] is False
            assert ending["owned_desktop_feedback_close"] == {
                "present": True,
                "closed": False,
                "job_running": True,
            }
            assert not operation.done()
            with sqlite3.connect(app.state.manager.root / "owner.sqlite", timeout=0) as db:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    db.execute("BEGIN EXCLUSIVE")
        finally:
            release.set()
        assert operation.result(timeout=8).status_code == 201
    ended = gate.exit_status(parent_disconnected=False)
    assert ended["graceful"] is True
    assert ended["owned_desktop_feedback_close"] == {
        "present": True,
        "closed": True,
        "job_running": False,
    }
