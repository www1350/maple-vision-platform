"""Real worker lifecycle, immutable source binding, and passive saved HTTP bytes."""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from dataclasses import replace

import pytest
from PIL import Image

from maple_vision.desktop_observation_series import (
    RAW_WINDOW_MODE,
    ObservationSeriesConfig,
    verify_observation_series,
)
from maple_vision.desktop_observation_workbench import (
    MAX_JOBS,
    DesktopObservationConflict,
    DesktopObservationUnavailable,
    DesktopObservationWorkbench,
)
from maple_vision.desktop_window import WindowIdentity

IDENTITY = WindowIdentity(71, 72, 73, 74, "Authored", "Visible test window", (0, 0, 64, 48), 96)


class Clock:
    def __init__(self):
        self.ns = 1_000_000_000
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            return self.ns

    def wait(self, seconds):
        with self.lock:
            self.ns += round(seconds * 1_000_000_000)
        time.sleep(0)


class VisibleDesktop:
    def __init__(self, clock):
        self.clock = clock
        self.identity = IDENTITY
        self.foreground = IDENTITY.handle
        self.captures = 0
        self.enumerations = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.block_capture = False
        self.lose_focus_at = None

    def list_windows(self):
        self.enumerations += 1
        return (self.identity,)

    def describe(self, handle):
        return self.identity if handle == self.identity.handle else None

    def foreground_handle(self):
        return self.foreground

    def capture(self, identity):
        assert identity == self.identity
        self.captures += 1
        if self.block_capture:
            self.entered.set()
            assert self.release.wait(5), "test did not release its bounded native-call stand-in"
        self.clock.wait(0.001)
        if self.captures == self.lose_focus_at:
            self.foreground = 991
        return Image.new("RGB", (64, 48), (self.captures, 15, 23))


@pytest.fixture
def make_service(tmp_path):
    services = []
    backends = []

    def make(*, root=None, backend=None, clock=None, wait=None, frames=3):
        clock = clock or Clock()
        backend = backend or VisibleDesktop(clock)
        service = DesktopObservationWorkbench(
            root or tmp_path,
            backend_factory=lambda: backend,
            clock=clock,
            wait=wait or clock.wait,
            config=ObservationSeriesConfig(
                max_frames=frames, max_duration_ms=1000, interval_ms=10, max_bytes=5 * 1024 * 1024
            ),
        )
        services.append(service)
        backends.append(backend)
        return service, backend, clock

    yield make
    for backend in backends:
        backend.release.set()
    for service in services:
        service.close()
        if service._worker is not None:
            service._worker.join(5)
            assert not service._worker.is_alive()
        if service._reaper is not None:
            service._reaper.join(5)


def choose(service):
    return service.list_windows()["windows"][0]["selection_token"]


def finish(service, response):
    service._worker.join(5)
    assert not service._worker.is_alive()
    return service.detail(response["id"])


def read(path):
    return json.loads(path.read_bytes())


def test_catalog_is_passive_and_raw_capture_never_calls_fixture_or_model(make_service, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("raw-window mode invoked recognition/model code")

    monkeypatch.setattr("maple_vision.vision.PixelPerception.detect", forbidden)
    monkeypatch.setattr("maple_vision.onnx_detector.OnnxDetector.__init__", forbidden)
    service, backend, clock = make_service()
    assert service.catalog()["sessions"] == []
    assert backend.enumerations == backend.captures == 0
    token = choose(service)
    assert backend.enumerations == 1 and backend.captures == 0
    response = service.start(token)
    assert response["state"] == "preparing" and response["ready_in_ms"] == 3000
    detail = finish(service, response)
    assert detail["state"] == "finished" and detail["verified"]
    assert detail["terminal_reason"] == "frame_limit"
    assert detail["completed_frames"] == backend.captures == 3
    assert detail["model_calls"] == 0 and detail["input_enabled"] is False
    assert detail["owner_identity"] == "unconfirmed"
    output = service.root / detail["id"] / "evidence"
    header = read(output / "session.json")
    assert header["perception_mode"] == RAW_WINDOW_MODE
    assert header["receipt"]["confirmed_monotonic_ns"] >= 4_000_000_000
    for index in range(3):
        row = read(output / f"frames/{index:06d}/observation.json")
        assert row["belief"]["tracks"] == []
        assert row["belief"]["observation"]["detections"] == []
        assert row["belief"]["actionable"] is False
        assert row["belief"]["last_accepted_sequence"] is None
    assert verify_observation_series(output)["verified"]
    page, media = service.saved_member(detail["id"], "index.html")
    assert media == "text/html" and "没有运行模型" in page.decode()
    with pytest.raises(DesktopObservationConflict):
        service.start(token)


def test_expired_reused_and_replaced_selection_never_capture(make_service):
    service, backend, clock = make_service()
    first = choose(service)
    second = choose(service)
    with pytest.raises(DesktopObservationConflict, match="过期或已使用"):
        service.start(first)
    clock.wait(30)
    with pytest.raises(DesktopObservationConflict, match="过期或已使用"):
        service.start(second)
    token = choose(service)
    backend.identity = replace(IDENTITY, process_started_100ns=999)
    with pytest.raises(DesktopObservationConflict, match="窗口身份"):
        service.start(token)
    backend.identity = IDENTITY
    with pytest.raises(DesktopObservationConflict, match="过期或已使用"):
        service.start(token)
    assert backend.captures == 0 and service.catalog()["sessions"] == []


def test_selection_rejects_clock_rollback_before_its_creation(make_service):
    service, backend, clock = make_service()
    token = choose(service)
    with clock.lock:
        clock.ns -= 1
    with pytest.raises(DesktopObservationConflict, match="过期或已使用"):
        service.start(token)
    assert backend.captures == 0


def test_window_must_still_match_after_foreground_countdown(make_service):
    clock = Clock()
    backend = VisibleDesktop(clock)

    def wait(seconds):
        clock.wait(seconds)
        backend.identity = replace(IDENTITY, dpi=144)

    service, _, _ = make_service(clock=clock, backend=backend, wait=wait)
    detail = finish(service, service.start(choose(service)))
    assert detail["state"] == "failed"
    assert detail["terminal_reason"] == "window_identity_changed"
    assert not detail["verified"] and backend.captures == 0


def test_missing_foreground_does_not_auto_focus_or_capture(make_service):
    service, backend, _ = make_service()
    backend.foreground = 990
    detail = finish(service, service.start(choose(service)))
    assert detail["terminal_reason"] == "focus_lost"
    assert detail["state"] == "failed" and detail["completed_frames"] == 0
    assert backend.foreground == 990 and backend.captures == 0


def test_manual_stop_during_prepare_keeps_a_terminal_no_capture_record(make_service):
    clock = Clock()
    entered = threading.Event()
    release = threading.Event()

    def wait(seconds):
        entered.set()
        assert release.wait(5)
        clock.wait(seconds)

    service, backend, _ = make_service(clock=clock, wait=wait)
    response = service.start(choose(service))
    assert entered.wait(2)
    stopped = service.stop(response["id"])
    assert stopped["state"] == "stop_requested" and not stopped["terminal"]
    release.set()
    detail = finish(service, response)
    assert detail["state"] == "finished" and detail["terminal_reason"] == "manual_stop"
    assert detail["completed_frames"] == backend.captures == 0
    assert detail["viewer_member"] is None


def test_blocked_native_stop_and_close_keep_lease_until_real_worker_exit(make_service, tmp_path):
    service, backend, clock = make_service()
    backend.block_capture = True
    response = service.start(choose(service))
    assert backend.entered.wait(2)
    assert service.busy_jobs() == [{"id": response["id"], "state": "running"}]
    assert service.stop(response["id"])["terminal"] is False
    closing = service.close()
    assert closing == {"closed": False, "worker_alive": True, "stop_requested": True}
    assert service.busy_jobs() == [{"id": response["id"], "state": "stop_requested"}]
    with pytest.raises(DesktopObservationConflict, match="已有只读观察服务占用"):
        DesktopObservationWorkbench(tmp_path, backend_factory=lambda: backend, clock=clock)
    backend.release.set()
    detail = finish(service, response)
    service._reaper.join(5)
    assert service.close()["closed"] is True
    assert service.busy_jobs() == []
    reopened, _, _ = make_service(backend=backend, clock=clock)
    saved = reopened.detail(response["id"])
    assert saved["terminal"] and saved["terminal_reason"] == "manual_stop"
    assert saved["completed_frames"] == 0 and detail["verified"]
    assert backend.captures == 1


def test_focus_loss_preserves_complete_prefix_and_passive_reopen(make_service, monkeypatch):
    service, backend, clock = make_service()
    backend.lose_focus_at = 3
    detail = finish(service, service.start(choose(service)))
    assert detail["terminal_reason"] == "focus_lost"
    assert detail["completed_frames"] == 2 and detail["verified"]
    identity = detail["id"]
    original, media = service.saved_member(identity, "frames/000001/capture.png")
    assert media == "image/png"
    assert service.close()["closed"]

    def forbidden(*args, **kwargs):
        pytest.fail("opening saved history invoked a live operation")

    monkeypatch.setattr(backend, "capture", forbidden)
    monkeypatch.setattr(backend, "list_windows", forbidden)
    monkeypatch.setattr(backend, "describe", forbidden)
    monkeypatch.setattr("maple_vision.state_estimation.TemporalStateEstimator.update", forbidden)
    reopened, _, _ = make_service(backend=backend, clock=clock)
    assert reopened.catalog()["sessions"][0]["id"] == identity
    assert reopened.detail(identity)["verified"]
    assert reopened.saved_member(identity, "frames/000001/capture.png")[0] == original
    assert reopened.saved_member(identity, "index.html")[1] == "text/html"


def test_failed_sealing_is_preserved_as_interrupted_without_restart(make_service, monkeypatch):
    service, backend, clock = make_service()
    original = service._create

    def fail_result(path, value):
        if path.name == "result.json":
            path.write_bytes(b'{"partial":')
            raise OSError("authored no-space failure")
        return original(path, value)

    monkeypatch.setattr(service, "_create", fail_result)
    response = service.start(choose(service))
    current = finish(service, response)
    assert current["state"] == "failed"
    assert current["terminal_reason"] == "seal_failed" and current["completed_frames"] == 3
    identity = response["id"]
    output = service.root / identity
    assert (output / "evidence/frames/000002/capture.png").is_file()
    assert (output / "result.json").read_bytes() == b'{"partial":'
    service.close()
    reopened, _, _ = make_service(backend=backend, clock=clock)
    detail = reopened.detail(identity)
    assert detail["state"] == "interrupted" and detail["viewer_member"] is None
    assert backend.captures == 3
    with pytest.raises(DesktopObservationConflict):
        reopened.saved_member(identity, "index.html")


def test_sealed_result_is_not_terminal_until_owned_worker_has_returned(make_service, monkeypatch):
    service, _, _ = make_service()
    original = service._run
    sealed = threading.Event()
    return_allowed = threading.Event()

    def delayed_return(*args):
        original(*args)
        sealed.set()
        assert return_allowed.wait(5)

    monkeypatch.setattr(service, "_run", delayed_return)
    response = service.start(choose(service))
    assert sealed.wait(2)
    current = service.detail(response["id"])
    assert current["state"] == "finalizing" and current["terminal"] is False
    assert service.busy_jobs() == [{"id": response["id"], "state": "finalizing"}]
    assert service.close()["worker_alive"] is True
    return_allowed.set()
    assert finish(service, response)["terminal"] is True
    assert service.busy_jobs() == []


def test_busy_job_projection_performs_no_filesystem_or_desktop_access(make_service, monkeypatch):
    service, backend, _ = make_service()

    def forbidden(*args, **kwargs):
        pytest.fail("busy job projection performed file or desktop access")

    for name in ("_root_check", "_read", "_inventory"):
        monkeypatch.setattr(service, name, forbidden)
    for name in ("list_windows", "describe", "capture", "foreground_handle"):
        monkeypatch.setattr(backend, name, forbidden)
    assert service.busy_jobs() == []


@pytest.mark.parametrize("bad_record", ["request", "result"])
def test_malformed_history_fields_cannot_hide_healthy_history(make_service, bad_record):
    service, _, _ = make_service()
    healthy = finish(service, service.start(choose(service)))
    if bad_record == "request":
        identity = "a" * 32
        directory = service.root / identity
        directory.mkdir()
        (directory / "request.json").write_text(
            json.dumps({"id": identity, "created_at": [], "window": {"title": {"bad": True}}})
        )
    else:
        damaged = finish(service, service.start(choose(service)))
        identity = damaged["id"]
        directory = service.root / identity
        result = read(directory / "result.json")
        result["detail"]["created_at"] = []
        (directory / "result.json").write_text(json.dumps(result))
    rows = service.catalog()["sessions"]
    assert len(rows) == 2
    assert next(row for row in rows if row["id"] == healthy["id"])["verified"]
    broken = next(row for row in rows if row["id"] == identity)
    assert broken["state"] == "interrupted"
    assert isinstance(broken["created_at"], str) and isinstance(broken["window_title"], str)


@pytest.mark.parametrize(
    "field,value",
    [
        (None, None),
        ("id", "b" * 32),
        ("state", "running"),
        ("terminal", False),
        ("mode", "synthetic-fixture"),
        ("input_enabled", True),
        ("owner_identity", "confirmed"),
        ("model_calls", False),
        ("recognition_enabled", None),
        ("completed_frames", True),
        ("completed_frames", -1),
        ("completed_frames", 301),
        ("stop_requested", 0),
        ("verified", 1),
        ("ready_in_ms", []),
        ("ready_in_ms", False),
        ("ready_in_ms", 0.0),
        ("ready_in_ms", 1),
        ("terminal_reason", []),
        ("terminal_reason", False),
        ("window_title", []),
        ("created_at", []),
        ("viewer_member", "another.html"),
        ("error", {}),
        ("revision", True),
        ("revision", -1),
        ("revision", 2**53),
        ("missing-ready-field", None),
    ],
)
def test_every_saved_detail_field_is_isolated_from_healthy_history(make_service, field, value):
    service, backend, _ = make_service(frames=1)
    healthy = finish(service, service.start(choose(service)))
    original = service.root / healthy["id"]
    identity = "a" * 32
    damaged = service.root / identity
    damaged.mkdir()
    request = read(original / "request.json")
    request["id"] = identity
    request_raw = json.dumps(request).encode()
    (damaged / "request.json").write_bytes(request_raw)
    result = read(original / "result.json")
    result.update(id=identity, request_sha256=hashlib.sha256(request_raw).hexdigest())
    result["detail"].update(
        id=identity,
        completed_frames=0,
        verified=False,
        viewer_member=None,
        terminal_reason="manual_stop",
    )
    if field == "missing-ready-field":
        del result["detail"]["ready_in_ms"]
    elif field is not None:
        result["detail"][field] = value
    raw = json.dumps(result).encode()
    (damaged / "result.json").write_bytes(raw)
    rows = service.catalog()["sessions"]
    assert len(rows) == 2 and next(row for row in rows if row["id"] == healthy["id"])["verified"]
    row = next(row for row in rows if row["id"] == identity)
    assert row["state"] == ("finished" if field is None else "interrupted")
    assert row["ready_in_ms"] == 0 and type(row["ready_in_ms"]) is int
    assert row["terminal_reason"] is None or isinstance(row["terminal_reason"], str)
    assert (damaged / "result.json").read_bytes() == raw
    assert backend.captures == 1


def test_json_parser_depth_failure_is_a_bad_row_not_a_broken_catalog(make_service):
    service, backend, _ = make_service(frames=1)
    healthy = finish(service, service.start(choose(service)))
    damaged = service.root / ("c" * 32)
    damaged.mkdir()
    raw = b'{"nested":' + b"[" * 1500 + b"0" + b"]" * 1500 + b"}"
    (damaged / "request.json").write_bytes(raw)
    previous_limit = sys.getrecursionlimit()
    try:
        # A controlled parser limit tests error normalization; the independent
        # original 1500-depth probe did not fail on its own runtime.
        sys.setrecursionlimit(1000)
        rows = service.catalog()["sessions"]
    finally:
        sys.setrecursionlimit(previous_limit)
    assert len(rows) == 2 and next(row for row in rows if row["id"] == healthy["id"])["verified"]
    assert next(row for row in rows if row["id"] == damaged.name)["state"] == "interrupted"
    assert (damaged / "request.json").read_bytes() == raw
    assert backend.captures == 1


def test_replacing_viewer_and_series_together_cannot_replace_original_seal(make_service):
    service, _, _ = make_service()
    detail = finish(service, service.start(choose(service)))
    output = service.root / detail["id"] / "evidence"
    bad_html = b"<script>fetch('/api/commands',{method:'POST'})</script>"
    (output / "index.html").write_bytes(bad_html)
    report = read(output / "series.json")
    report["files"]["index.html"] = {
        "sha256": hashlib.sha256(bad_html).hexdigest(),
        "size": len(bad_html),
    }
    (output / "series.json").write_text(json.dumps(report))
    with pytest.raises(DesktopObservationConflict, match="原封存摘要"):
        service.saved_member(detail["id"], "index.html")
    assert service.detail(detail["id"])["verified"] is False
    assert (output / "index.html").read_bytes() == bad_html


@pytest.mark.parametrize(
    "member", ["../owner.sqlite", "owner.sqlite", "/session.json", "frames/../../request.json"]
)
def test_saved_member_is_a_fixed_allowlist(make_service, member):
    service, _, _ = make_service()
    detail = finish(service, service.start(choose(service)))
    with pytest.raises(KeyError):
        service.saved_member(detail["id"], member)


def test_saved_member_rejects_link_and_preserves_foreign_target(make_service, tmp_path):
    service, _, _ = make_service()
    detail = finish(service, service.start(choose(service)))
    path = service.root / detail["id"] / "evidence/index.html"
    foreign = tmp_path / "foreign.html"
    foreign.write_bytes(path.read_bytes())
    path.unlink()
    try:
        path.symlink_to(foreign)
    except OSError as exc:
        pytest.skip(f"platform does not permit test-owned symlink: {exc}")
    with pytest.raises(DesktopObservationConflict):
        service.saved_member(detail["id"], "index.html")
    assert foreign.is_file() and path.is_symlink()


def test_abandoned_jobs_use_all_slots_and_are_never_cleaned(make_service):
    service, backend, _ = make_service()
    for index in range(MAX_JOBS):
        directory = service.root / f"{index:032x}"
        directory.mkdir()
        (directory / "partial.bin").write_bytes(b"keep this failed original")
    before = {path: path.read_bytes() for path in service.root.glob("*/partial.bin")}
    assert len(service.catalog()["sessions"]) == MAX_JOBS
    with pytest.raises(DesktopObservationConflict, match="容量已满"):
        service.start(choose(service))
    assert {path: path.read_bytes() for path in before} == before
    assert backend.captures == 0


def test_total_budget_reserves_the_next_complete_job(make_service, monkeypatch):
    service, backend, _ = make_service()
    monkeypatch.setattr(
        "maple_vision.desktop_observation_workbench.MAX_TOTAL_BYTES", service.config.max_bytes
    )
    with pytest.raises(DesktopObservationConflict, match="容量已满"):
        service.start(choose(service))
    assert backend.captures == 0 and service.catalog()["sessions"] == []


@pytest.mark.skipif(sys.platform == "win32", reason="non-Windows availability contract")
def test_native_unavailable_catalog_does_not_initialize_or_capture(tmp_path):
    service = DesktopObservationWorkbench(tmp_path)
    try:
        assert service.catalog()["available"] is False
        assert service.catalog()["sessions"] == []
        with pytest.raises(DesktopObservationUnavailable):
            service.list_windows()
    finally:
        assert service.close()["closed"] is True
