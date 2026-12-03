"""Opt-in actual Windows HTTP practice, capture and workspace lifetime checks.

The server uses real localhost TCP and the production service. Only delivery of
one already captured native frame is held in the stop case. No desktop pixels,
execution receipts, process exits or saved reviews are authored by these tests.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from PIL import Image

from maple_vision.desktop_window import NativeWindowsBackend, WindowIdentity

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("MAPLE_OWNED_DESKTOP_WORKBENCH_WINDOWS") != "1",
    reason="explicit native Windows owned desktop workbench HTTP qualification",
)


def _forbidden(*args, **kwargs):
    raise AssertionError("passive HTTP review or visual parent invoked an active producer")


def _until(predicate, *, timeout=10, interval=0.01):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "native HTTP qualification did not reach its boundary"
        time.sleep(interval)


class ObservedNativeBackend(NativeWindowsBackend):
    def __init__(self, *, hold_delivery: bool):
        super().__init__()
        self.hold_delivery = hold_delivery
        self.entered, self.release = threading.Event(), threading.Event()
        self.frames: list[dict[str, Any]] = []

    def capture(self, identity: WindowIdentity):
        started = time.monotonic_ns()
        captured = super().capture(identity)
        self.frames.append(
            {
                "capture_started_ns": started,
                "native_returned_ns": time.monotonic_ns(),
                "identity": identity.manifest(),
                "rgb_sha256": hashlib.sha256(captured.tobytes()).hexdigest(),
                "width": captured.width,
                "height": captured.height,
            }
        )
        if self.hold_delivery:
            self.entered.set()
            assert self.release.wait(15), "qualification did not release the actual native frame"
        return captured


class NativeHTTPCase:
    def __init__(self, tmp_path, monkeypatch, *, hold_delivery=False):
        from maple_vision.owned_desktop_loop import OwnedDesktopLoop
        from maple_vision.scene import SceneRenderer
        from maple_vision.simulation import Simulator

        configured = os.environ.get("MAPLE_OWNED_DESKTOP_WORKBENCH_EVIDENCE_DIR")
        self.output = Path(configured) if configured else tmp_path / "native-owned-desktop-http"
        self.output.mkdir(parents=True)
        (self.output / "http").mkdir()
        self.workspace = self.output / "workspace"
        self.backend = ObservedNativeBackend(hold_delivery=hold_delivery)
        self.loops: list[OwnedDesktopLoop] = []
        self.forbid_new_loops = False
        self.server = self.thread = self.client = self.listener = None
        self.app = None
        self.server_errors: list[str] = []
        self.report: dict[str, Any] = {
            "scope": "actual_windows_owned_desktop_workbench_http",
            "passed": False,
            "parent_pid": os.getpid(),
            "http": [],
            "workspace_lock_probes": [],
            "server_exits": [],
            "parent_truth_forbidden": True,
            "oracle_read_before_held_exit_forbidden": True,
            "real_client_result": False,
            "ready_for_user_acceptance": False,
        }
        monkeypatch.setattr(Simulator, "__init__", _forbidden)
        monkeypatch.setattr(SceneRenderer, "render", _forbidden)
        original_open = Path.open
        original_os_open = os.open

        def require_oracle_exit(path):
            if Path(os.fsdecode(path)).name == "oracle.json":
                assert self.loops and all(
                    loop.process is not None and loop.process.poll() is not None
                    for loop in self.loops
                ), "oracle was read before actual held child exit"

        def guarded_open(path, mode="r", *args, **kwargs):
            if "r" in mode or "+" in mode:
                require_oracle_exit(path)
            return original_open(path, mode, *args, **kwargs)

        def guarded_os_open(path, flags, *args, **kwargs):
            if flags & (os.O_WRONLY | os.O_RDWR) != os.O_WRONLY:
                require_oracle_exit(path)
            return original_os_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(Path, "open", guarded_open)
        monkeypatch.setattr(os, "open", guarded_os_open)

    def write(self):
        self.report["actual_captures"] = list(self.backend.frames)
        self.report["server_errors"] = list(self.server_errors)
        (self.output / "native-http-case-report.json").write_text(
            json.dumps(self.report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )

    def start_server(self):
        import maple_vision
        from maple_vision.owned_desktop_loop import OwnedDesktopLoop
        from maple_vision.owned_desktop_workbench import OwnedDesktopWorkbench
        from maple_vision.workbench_api import create_app

        def factory(output):
            assert not self.forbid_new_loops, "passive reopen tried to start another loop"
            loop = OwnedDesktopLoop(output, backend=self.backend)
            self.loops.append(loop)
            return loop

        self.app = create_app(
            self.workspace,
            Path(maple_vision.__file__).parent / "resources/practice",
            owned_desktop_service_factory=lambda manager: OwnedDesktopWorkbench(
                manager, loop_factory=factory
            ),
        )
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt":
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(32)
        self.listener.setblocking(False)
        port = self.listener.getsockname()[1]
        self.server = uvicorn.Server(
            uvicorn.Config(
                self.app,
                host="127.0.0.1",
                port=0,
                proxy_headers=False,
                access_log=False,
                log_level="warning",
                lifespan="on",
            )
        )
        server, listener = self.server, self.listener

        def serve():
            try:
                server.run(sockets=[listener])
            except BaseException as exc:
                self.server_errors.append(type(exc).__name__ + ": " + str(exc))

        self.thread = threading.Thread(target=serve, name="native-owned-http", daemon=True)
        self.thread.start()
        _until(lambda: server.started or not self.thread.is_alive())
        assert server.started and self.thread.is_alive(), self.server_errors
        self.client = httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            timeout=5,
            trust_env=False,
            headers={"Origin": f"http://127.0.0.1:{port}"},
        )
        self.write()

    def request(self, method, path, *, expected=200):
        assert self.client is not None
        kwargs = {"json": {}} if method == "POST" else {}
        response = self.client.request(method, path, **kwargs)
        sequence = len(self.report["http"])
        assert sequence < 500
        relative = f"http/{sequence:04d}.body"
        (self.output / relative).write_bytes(response.content)
        self.report["http"].append(
            {
                "method": method,
                "path": path,
                "status": response.status_code,
                "body": relative,
                "sha256": hashlib.sha256(response.content).hexdigest(),
                "content_type": response.headers.get("content-type"),
            }
        )
        self.write()
        assert response.status_code == expected, response.text
        return response

    def lock_probe(self, *, expected_locked):
        code = (
            "import json,os,sqlite3,sys\n"
            "db=sqlite3.connect(sys.argv[1],timeout=0)\n"
            "try:\n"
            "    db.execute('BEGIN EXCLUSIVE')\n"
            "except sqlite3.OperationalError as exc:\n"
            "    if 'locked' not in str(exc): raise\n"
            "    locked=True\n"
            "else:\n"
            "    db.rollback()\n"
            "    locked=False\n"
            "finally:\n"
            "    db.close()\n"
            "print(json.dumps({'locked':locked,'pid':os.getpid()}))\n"
        )
        completed = subprocess.run(
            [sys.executable, "-I", "-c", code, str(self.workspace / "owner.sqlite")],
            capture_output=True,
            timeout=5,
        )
        index = len(self.report["workspace_lock_probes"])
        (self.output / f"owner-probe-{index}.stdout").write_bytes(completed.stdout)
        (self.output / f"owner-probe-{index}.stderr").write_bytes(completed.stderr)
        row = {
            "returncode": completed.returncode,
            "expected_locked": expected_locked,
            "actual": json.loads(completed.stdout) if completed.returncode == 0 else None,
        }
        self.report["workspace_lock_probes"].append(row)
        self.write()
        assert completed.returncode == 0
        assert row["actual"]["pid"] != os.getpid()
        assert row["actual"]["locked"] is expected_locked

    def start_practice(self):
        catalog = self.request("GET", "/api/owned-desktop-practice").json()
        assert catalog["available"] is True and catalog["sessions"] == []
        result = self.request("POST", "/api/owned-desktop-practice/start", expected=202).json()
        self.report["accepted"] = result
        assert result["terminal"] is False
        return result["id"]

    def detail_until_finished(self, identity):
        detail = None

        def terminal():
            nonlocal detail
            detail = self.request("GET", f"/api/owned-desktop-practice/sessions/{identity}").json()
            return detail["terminal"]

        _until(terminal, timeout=20, interval=0.1)
        assert detail is not None
        self.report["terminal_detail"] = detail
        assert detail["state"] == "finished" and detail["verified"] is True
        assert detail["real_client_result"] is False
        assert detail["ready_for_user_acceptance"] is False
        return detail

    def verify_closed_loop(self):
        assert len(self.loops) == 1
        loop = self.loops[0]
        assert loop.process is not None and loop.identity is not None
        assert loop.identity.process_id == loop.process.pid != os.getpid()
        assert loop.process.poll() == 0 and loop.owned_work_active is False
        summary = loop.summary
        assert summary is not None
        ended = summary["child_exit"]
        assert ended["pid"] == loop.process.pid
        assert ended["normal_exit"] is True and ended["returncode"] == 0
        assert ended["forced_termination"] is False and ended["reader_alive"] is False
        self.report["child_summary"] = summary
        self.report["actual_child_pid"] = loop.process.pid
        self.write()
        return summary

    def verify_http_review(self, identity, monkeypatch):
        from maple_vision.owned_desktop_loop import OwnedDesktopLoop
        from maple_vision.state_estimation import TemporalStateEstimator
        from maple_vision.task_runtime import TaskRuntime
        from maple_vision.vision import PixelPerception

        loop = self.loops[0]
        summary = self.verify_closed_loop()
        evidence = loop.output

        def saved_hashes():
            return {
                path.relative_to(evidence).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in evidence.rglob("*")
                if path.is_file()
            }

        before = saved_hashes()
        config = json.loads((evidence / "configuration.json").read_bytes())
        with monkeypatch.context() as passive:
            passive.setattr(NativeWindowsBackend, "__init__", _forbidden)
            passive.setattr(OwnedDesktopLoop, "start", _forbidden)
            passive.setattr(PixelPerception, "observe", _forbidden)
            passive.setattr(TemporalStateEstimator, "update", _forbidden)
            passive.setattr(TaskRuntime, "decide", _forbidden)
            route = f"/api/owned-desktop-practice/sessions/{identity}"
            response = self.request("GET", route + "/review")
            assert response.content == self.request("GET", route + "/review").content
            assert config["nonce"] not in response.text
            review = response.json()
            assert review["run_id"] == loop.run_id
            assert (
                review["real_client_result"] is False
                and review["ready_for_user_acceptance"] is False
            )
            assert len(review["frames"]) == summary["capture_count"]
            for shown, frame in zip(review["frames"], summary["frames"], strict=True):
                raw = self.request("GET", route + f"/frames/{shown['sequence']}")
                assert raw.headers["content-type"] == "image/png"
                assert raw.content == (evidence / frame["path"]).read_bytes()
                assert hashlib.sha256(raw.content).hexdigest() == shown["png_sha256"]
                with Image.open(io.BytesIO(raw.content)) as image:
                    assert image.size == (320, 192)
                    digest = hashlib.sha256(image.convert("RGB").tobytes()).hexdigest()
                assert digest == frame["rgb_sha256"]
                assert any(row["rgb_sha256"] == digest for row in self.backend.frames)
            assert self.request("GET", route).json()["terminal"] is True
        assert saved_hashes() == before
        self.report["passive_http_review"] = review
        self.report["passive_http_bytes_unchanged"] = True
        self.write()
        return review

    def finish_server(self, *, require_success=True):
        if self.server is None:
            return
        self.server.should_exit = True
        self.thread.join(15)
        lifespan = self.server.lifespan
        lifespan_failed = (
            lifespan.startup_failed or lifespan.shutdown_failed or lifespan.error_occurred
        )
        self.report["server_exits"].append(
            {
                "thread_alive": self.thread.is_alive(),
                "errors": list(self.server_errors),
                "lifespan_failed": lifespan_failed,
            }
        )
        self.write()
        successful = not self.thread.is_alive() and not self.server_errors and not lifespan_failed
        if not self.thread.is_alive():
            if self.client is not None:
                self.client.close()
            self.listener.close()
            self.server = self.thread = self.client = self.listener = None
        if require_success:
            assert successful

    def cleanup(self):
        self.backend.release.set()
        for loop in self.loops:
            if loop.owned_work_active:
                loop.stop("native_test_cleanup")
        try:
            self.finish_server(require_success=sys.exc_info()[0] is None)
        finally:
            self.write()


def test_native_owned_desktop_workbench_http_prefix_and_exact_png(tmp_path, monkeypatch):
    case = NativeHTTPCase(tmp_path, monkeypatch)
    try:
        case.start_server()
        case.lock_probe(expected_locked=True)
        identity = case.start_practice()
        detail = case.detail_until_finished(identity)
        assert detail["result_status"] == "prefix_saved"
        assert 1 <= detail["counts"]["move"] <= 40 and detail["counts"]["cast"] == 1
        review = case.verify_http_review(identity, monkeypatch)
        assert review["cast_effect_statuses"] == ["UNKNOWN"]
        assert len(review["frames"]) >= 2
        case.finish_server()
        case.lock_probe(expected_locked=False)
        case.report["passed"] = True
    finally:
        case.cleanup()


def test_native_owned_desktop_workbench_http_stop_holds_workspace_until_return(
    tmp_path, monkeypatch
):
    case = NativeHTTPCase(tmp_path, monkeypatch, hold_delivery=True)
    try:
        case.start_server()
        identity = case.start_practice()
        assert case.backend.entered.wait(5)
        loop = case.loops[0]
        assert loop.process is not None and loop.process.poll() is None
        route = f"/api/owned-desktop-practice/sessions/{identity}"
        stopped = case.request("POST", route + "/stop", expected=202).json()
        assert stopped["stop_requested"] is True and stopped["terminal"] is False
        assert stopped["counts"] is None
        case.request("GET", route + "/review", expected=409)
        case.request("POST", "/api/owned-desktop-practice/start", expected=409)
        _until(lambda: loop.process.poll() is not None, timeout=5)
        assert loop.process.poll() == 0 and loop.owned_work_active is True
        assert case.app.state.owned_desktop_practice.busy_jobs()
        assert not (loop.output.parent / "result.json").exists()

        # Enter real ASGI lifespan shutdown while capture still owns the
        # execution function. A separate process must still see the root lock.
        case.server.should_exit = True
        _until(lambda: case.app.state.owned_desktop_practice.catalog()["closing"])
        assert case.thread.is_alive()
        case.lock_probe(expected_locked=True)
        assert not (loop.output.parent / "result.json").exists()
        case.backend.release.set()
        case.finish_server()
        case.lock_probe(expected_locked=False)
        summary = case.verify_closed_loop()
        assert summary["reason"] == "manual_takeover"
        assert summary["move_count"] == summary["cast_count"] == summary["unconfirmed_count"] == 0
        assert summary["capture_attempt_count"] == len(case.backend.frames) == 1

        # Reopening the same workspace serves saved bytes without another
        # child, capture, action, resume or attempt to repair the old evidence.
        case.forbid_new_loops = True
        case.start_server()
        detail = case.detail_until_finished(identity)
        assert detail["result_status"] == "stopped"
        case.verify_http_review(identity, monkeypatch)
        assert len(case.loops) == len(case.backend.frames) == 1
        case.finish_server()
        case.lock_probe(expected_locked=False)
        case.report["passed"] = True
    finally:
        case.cleanup()
