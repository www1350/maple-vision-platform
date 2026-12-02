"""HTTP boundaries around an actual observation worker and its saved bytes."""

import json
import threading
import time

from fastapi.testclient import TestClient
from PIL import Image

from maple_vision.desktop_observation_series import ObservationSeriesConfig
from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench
from maple_vision.desktop_window import WindowIdentity
from maple_vision.workbench_api import create_app


class VisibleWindow:
    """An authored screen backend; HTTP and the production worker are real."""

    def __init__(self):
        self.identity = WindowIdentity(11, 12, 13, 14, "Fixture", "只读窗口", (0, 0, 64, 48), 96)
        self.captures = 0
        self.enumerations = 0
        self.clock_ns = 1_000_000_000
        self.lock = threading.Lock()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.block = False

    def clock(self):
        with self.lock:
            return self.clock_ns

    def wait(self, seconds):
        with self.lock:
            self.clock_ns += round(seconds * 1_000_000_000)
        time.sleep(0)

    def list_windows(self):
        self.enumerations += 1
        return (self.identity,)

    def describe(self, handle):
        return self.identity if handle == self.identity.handle else None

    def foreground_handle(self):
        return self.identity.handle

    def capture(self, identity):
        assert identity == self.identity
        self.captures += 1
        if self.block:
            self.entered.set()
            assert self.release.wait(5), "test did not release its captured-call stand-in"
        self.wait(0.001)
        return Image.new("RGB", (64, 48), (self.captures, 20, 40))


def service_at(root, backend):
    return DesktopObservationWorkbench(
        root,
        backend_factory=lambda: backend,
        clock=backend.clock,
        wait=backend.wait,
        config=ObservationSeriesConfig(
            max_frames=3, max_duration_ms=1000, interval_ms=10, max_bytes=5 * 1024 * 1024
        ),
    )


def test_http_requires_explicit_control_and_serves_only_bound_saved_bytes(tmp_path):
    backend = VisibleWindow()
    service = service_at(tmp_path / "observations", backend)
    with TestClient(
        create_app(tmp_path / "workspace", desktop_observation_service=service),
        base_url="http://localhost",
    ) as http:
        page = http.get("/")
        assert page.status_code == 200
        assert "unsafe-inline" not in page.headers["content-security-policy"]
        assert http.get("/static/desktop-observation.js").status_code == 200
        assert http.get("/api/desktop-observation").json()["sessions"] == []
        assert backend.captures == backend.enumerations == 0
        assert (
            http.post(
                "/api/desktop-observation/windows", json={}, headers={"Origin": "http://other.test"}
            ).status_code
            == 403
        )
        assert http.post("/api/desktop-observation/windows", json={"path": "/"}).status_code == 422
        assert backend.enumerations == 0
        selected = http.post("/api/desktop-observation/windows", json={}).json()["windows"][0]
        token = selected["selection_token"]
        assert backend.enumerations == 1 and backend.captures == 0
        assert (
            http.post(
                "/api/desktop-observation/start", json={"selection_token": token, "handle": 11}
            ).status_code
            == 422
        )
        response = http.post("/api/desktop-observation/start", json={"selection_token": token})
        assert response.status_code == 202, response.text
        identity = response.json()["id"]
        service._worker.join(5)
        assert not service._worker.is_alive()
        base = "/api/desktop-observation/sessions/" + identity
        detail = http.get(base).json()
        assert detail["terminal"] and detail["verified"] and detail["completed_frames"] == 3
        captures = backend.captures
        viewer = http.get(base + "/files/index.html")
        assert viewer.status_code == 200
        assert "script-src 'unsafe-inline'" in viewer.headers["content-security-policy"]
        assert "default-src 'none'" in viewer.headers["content-security-policy"]
        assert viewer.headers["cache-control"] == "no-store"
        assert viewer.headers["x-content-type-options"] == "nosniff"
        report = http.get(base + "/files/series.json")
        assert report.status_code == 200 and report.json()["real_client_result"] is False
        assert http.get(base + "/files/frames/000000/capture.png").status_code == 200
        assert http.get(base + "/files/owner.sqlite").status_code == 404
        assert http.get(base + "/files/%2e%2e%2frequest.json").status_code == 404
        assert http.get(base).json() == detail
        assert http.get(base + "/files/series.json").content == report.content
        assert backend.captures == captures
        assert (
            http.post("/api/desktop-observation/start", json={"selection_token": token}).status_code
            == 409
        )
        evidence = service.root / identity / "evidence"
        saved = json.loads((evidence / "series.json").read_bytes())
        saved["terminal"]["reason"] = "tampered"
        (evidence / "series.json").write_text(json.dumps(saved), encoding="utf-8")
        rejected = http.get(base + "/files/index.html")
        assert rejected.status_code == 409
        assert "unsafe-inline" not in rejected.headers["content-security-policy"]
        assert backend.captures == captures


def test_http_stop_stays_nonterminal_while_capture_has_not_returned(tmp_path):
    backend = VisibleWindow()
    backend.block = True
    service = service_at(tmp_path / "observations", backend)
    with TestClient(
        create_app(tmp_path / "workspace", desktop_observation_service=service),
        base_url="http://localhost",
    ) as http:
        selected = http.post("/api/desktop-observation/windows", json={}).json()["windows"][0]
        response = http.post(
            "/api/desktop-observation/start", json={"selection_token": selected["selection_token"]}
        )
        identity = response.json()["id"]
        base = "/api/desktop-observation/sessions/" + identity
        try:
            assert backend.entered.wait(2)
            stopped = http.post(base + "/stop", json={})
            assert stopped.status_code == 202
            assert stopped.json()["terminal"] is False
            assert stopped.json()["stop_requested"] is True
            assert http.get("/api/desktop-observation").json()["active_id"] == identity
            assert http.get(base + "/files/index.html").status_code == 409
        finally:
            backend.release.set()
            service._worker.join(5)
        final = http.get(base).json()
        assert final["terminal"] is True and final["terminal_reason"] == "manual_stop"
        assert final["completed_frames"] == 0
        assert final["owner_identity"] == "unconfirmed" and final["input_enabled"] is False
