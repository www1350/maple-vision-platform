"""Real localhost HTTP controls around an authored, blocked executor attempt."""

import threading
from html.parser import HTMLParser
from importlib.resources import files

from fastapi.testclient import TestClient

from maple_vision.owned_desktop_workbench import OwnedDesktopWorkbench
from maple_vision.workbench_api import create_app
from tests.test_owned_desktop_workbench import ControlledLoop, saved_specimen


def test_ordinary_page_serves_its_advertised_assets_without_starting_practice(tmp_path):
    class PageAssets(HTMLParser):
        def __init__(self):
            super().__init__()
            self.items = []

        def handle_starttag(self, tag, attrs):
            attributes = dict(attrs)
            if tag == "script" and "src" in attributes:
                self.items.append((attributes["src"], "text/javascript"))
            if tag == "link" and attributes.get("rel") == "stylesheet":
                self.items.append((attributes["href"], "text/css"))

    def forbidden_loop(path):
        raise AssertionError("ordinary page reads must not construct a native loop")

    app = create_app(
        tmp_path / "workspace",
        owned_desktop_service_factory=lambda manager: OwnedDesktopWorkbench(
            manager, loop_factory=forbidden_loop
        ),
    )
    with TestClient(app, base_url="http://localhost") as http:
        page = http.get("/")
        assert page.status_code == 200
        assets = PageAssets()
        assets.feed(page.text)
        assert ("/static/owned-desktop-practice.js", "text/javascript") in assets.items
        resource_root = files("maple_vision").joinpath("resources/workbench")
        for path, media_type in assets.items:
            response = http.get(path)
            assert response.status_code == 200, path
            assert response.headers["content-type"].startswith(media_type), path
            assert response.content == resource_root.joinpath(path.rsplit("/", 1)[1]).read_bytes()
        assert http.get("/static/owned_desktop_loop.py").status_code == 404
        assert http.get("/api/owned-desktop-practice").json()["sessions"] == []


def test_http_admission_stop_and_exact_passive_frame_reads(tmp_path):
    source = saved_specimen(tmp_path)
    loops, services = [], []

    def service_factory(manager):
        def loop_factory(path):
            loop = ControlledLoop(path, source)
            loops.append(loop)
            return loop

        service = OwnedDesktopWorkbench(manager, loop_factory=loop_factory)
        services.append(service)
        return service

    app = create_app(tmp_path / "workspace", owned_desktop_service_factory=service_factory)
    with TestClient(app, base_url="http://localhost") as http:
        prefix = "/api/owned-desktop-practice"
        assert http.get(prefix).json()["sessions"] == []
        assert not loops
        assert http.get(prefix + "/start").status_code == 405
        assert (
            http.post(
                prefix + "/start", json={}, headers={"Origin": "http://elsewhere.test"}
            ).status_code
            == 403
        )
        for forbidden in ({"path": "/"}, {"window": 1}, {"max_moves": 999}):
            assert http.post(prefix + "/start", json=forbidden).status_code == 422
        assert not loops
        started = http.post(prefix + "/start", json={})
        assert started.status_code == 202
        identity = started.json()["id"]
        loop = loops[-1]
        base = prefix + "/sessions/" + identity
        try:
            assert loop.entered.wait(3)
            assert http.post(prefix + "/start", json={}).status_code == 409
            assert http.get(base + "/review").status_code == 409
            assert http.get(base + "/frames/0").status_code == 409
            stopped = http.post(base + "/stop", json={})
            assert stopped.status_code == 202 and stopped.json()["terminal"] is False
            assert stopped.json()["counts"] is None
            assert http.get(prefix).json()["active_id"] == identity
        finally:
            loop.release.set()
        services[0]._jobs[identity].future.result(timeout=8)
        final = http.get(base).json()
        assert final["terminal"] and final["review_available"]
        assert not final["real_client_result"] and not final["ready_for_user_acceptance"]
        review = http.get(base + "/review")
        assert review.status_code == 200
        assert review.json()["cast_effect_statuses"] == ["UNKNOWN"]
        frame = http.get(base + "/frames/0")
        assert frame.status_code == 200 and frame.headers["content-type"] == "image/png"
        assert frame.headers["cache-control"] == "no-store"
        assert frame.headers["x-content-type-options"] == "nosniff"
        assert frame.content == (source / "frames/000000.png").read_bytes()
        for suffix in ("/oracle.json", "/files/oracle.json", "/frames/../oracle.json"):
            assert http.get(base + suffix).status_code == 404
        assert http.get(base + "/frames/60").status_code == 422
        assert http.get(base + "/frames/4").status_code == 404
        assert loop.started == loop.stepped == loop.closed == 1
        assert http.get(base + "/review").content == review.content


def test_lifespan_shutdown_requests_stop_then_waits_for_actual_executor(tmp_path):
    source = saved_specimen(tmp_path)
    loops, services = [], []

    def factory(manager):
        def create_loop(path):
            loop = ControlledLoop(path, source)
            loops.append(loop)
            return loop

        service = OwnedDesktopWorkbench(manager, loop_factory=create_loop)
        services.append(service)
        return service

    app = create_app(tmp_path / "workspace", owned_desktop_service_factory=factory)
    client = TestClient(app, base_url="http://localhost")
    client.__enter__()
    identity = client.post("/api/owned-desktop-practice/start", json={}).json()["id"]
    assert loops[-1].entered.wait(3)
    ended = threading.Event()

    def close_client():
        client.__exit__(None, None, None)
        ended.set()

    closing = threading.Thread(target=close_client)
    closing.start()
    try:
        # Wait on the actual stop call without treating a small sleep as proof.
        for _ in range(100):
            if loops[-1].stop_reasons:
                break
            ended.wait(0.01)
        assert loops[-1].stop_reasons == ["service_closed"]
        assert not ended.is_set()
        assert services[0].busy_jobs() == [{"id": identity, "state": "stop_requested"}]
    finally:
        loops[-1].release.set()
        closing.join(8)
    assert ended.is_set()


def test_non_windows_can_read_empty_catalog_but_cannot_launch(tmp_path, monkeypatch):
    from maple_vision import owned_desktop_workbench as module

    monkeypatch.setattr(module.sys, "platform", "linux")
    with TestClient(create_app(tmp_path / "workspace"), base_url="http://localhost") as http:
        catalog = http.get("/api/owned-desktop-practice").json()
        assert catalog["available"] is False and catalog["sessions"] == []
        response = http.post("/api/owned-desktop-practice/start", json={})
        assert response.status_code == 503
        assert not list((tmp_path / "workspace/owned-desktop-practice").iterdir())
