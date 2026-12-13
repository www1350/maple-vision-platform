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
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from PIL import Image, ImageDraw
from test_player_manager_storage import storage_module as storage_module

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
        # Test both sides of the real HWND boundary. At 100% scale an unaware
        # crop can appear correct, so pixel success alone cannot check this.
        pointer = self.ctypes.c_void_p
        active_context = self.user32.GetThreadDpiAwarenessContext
        active_context.argtypes = []
        active_context.restype = pointer
        window_context = self.user32.GetWindowDpiAwarenessContext
        window_context.argtypes = [self.wintypes.HWND]
        window_context.restype = pointer
        awareness = self.user32.GetAwarenessFromDpiAwarenessContext
        awareness.argtypes = [pointer]
        awareness.restype = self.ctypes.c_int
        worker_dpi = awareness(active_context())
        child_dpi = awareness(window_context(identity.handle))
        assert worker_dpi == child_dpi == 2  # DPI_AWARENESS_PER_MONITOR_AWARE
        started = time.monotonic_ns()
        captured = super().capture(identity)
        self.frames.append(
            {
                "capture_started_ns": started,
                "native_returned_ns": time.monotonic_ns(),
                "worker_dpi_awareness": worker_dpi,
                "child_dpi_awareness": child_dpi,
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

    def request(self, method, path, *, expected=200, body=None):
        assert self.client is not None
        kwargs = {"json": {} if body is None else body} if method == "POST" else {}
        response = self.client.request(method, path, **kwargs)
        sequence = len(self.report["http"])
        assert sequence < 500
        relative = f"http/{sequence:04d}.body"
        (self.output / relative).write_bytes(response.content)
        self.report["http"].append(
            {
                "method": method,
                "path": path,
                "request_json": kwargs.get("json"),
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
        first_capture = self.backend.frames[0]["capture_started_ns"]
        assert first_capture - summary["started_ns"] >= 1_500_000_000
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

    def verify_http_feedback(self, identity, review, monkeypatch):
        from maple_vision.owned_desktop_loop import OwnedDesktopLoop
        from maple_vision.state_estimation import TemporalStateEstimator
        from maple_vision.task_runtime import TaskRuntime
        from maple_vision.vision import PixelPerception

        evidence = self.loops[0].output
        before = {
            path.relative_to(evidence).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in evidence.rglob("*")
            if path.is_file()
        }
        nonce = json.loads((evidence / "configuration.json").read_bytes())["nonce"].encode()
        base = f"/api/owned-desktop-practice/sessions/{identity}/feedback"
        with monkeypatch.context() as passive:
            passive.setattr(subprocess, "Popen", _forbidden)
            passive.setattr(NativeWindowsBackend, "__init__", _forbidden)
            passive.setattr(OwnedDesktopLoop, "start", _forbidden)
            passive.setattr(PixelPerception, "observe", _forbidden)
            passive.setattr(TemporalStateEstimator, "update", _forbidden)
            passive.setattr(TaskRuntime, "decide", _forbidden)
            inventory = self.request(
                "POST",
                base + "/prepare",
                body={"expected_run_id": review["run_id"], "confirmed": True},
            ).json()
            assert inventory["default_selections"] == []
            binding = inventory["owned_desktop"]
            assert binding["id"] == identity and binding["run_id"] == review["run_id"]
            assert binding["manifest_sha256"] == before["manifest.json"]
            assert binding["counts"] == review["counts"]
            assert binding["cast_effect_statuses"] == ["UNKNOWN"]
            assert (
                not inventory["ready_for_user_acceptance"] and not inventory["real_client_result"]
            )
            assert self.request("GET", base).json() == inventory
            frames = {
                row["frame_sequence"]: row for row in inventory["sources"] if row["kind"] == "png"
            }
            last = len(review["frames"]) - 1
            assert sorted(frames) == list(range(last + 1))
            for shown in review["frames"]:
                source = frames[shown["sequence"]]
                assert source["sha256"] == shown["png_sha256"]
                assert source["width"] == shown["width"]
                assert source["height"] == shown["height"]
                for clock in ("capture_started_ns", "captured_monotonic_ns"):
                    assert type(source[clock]) is str
                    assert source[clock] == shown[clock]
                original = self.loops[0].summary["frames"][shown["sequence"]]
                assert source["bytes"] == (evidence / original["path"]).stat().st_size
            selected = [frames[0], frames[last]]
            records = [row for row in inventory["sources"] if row["kind"] == "json"]
            assert len(records) == 1
            record = records[0]
            saved_review = (evidence.parent / "review.json").read_bytes()
            assert json.loads(saved_review) == review
            assert record["sha256"] == binding["review_sha256"]
            assert record["sha256"] == hashlib.sha256(saved_review).hexdigest()
            assert record["bytes"] == len(saved_review)
            selections = [
                {
                    "source_id": row["source_id"],
                    "expected_sha256": row["sha256"],
                    "rectangles": [{"x": 0, "y": 0, "width": 8, "height": 6}] if index == 0 else [],
                }
                for index, row in enumerate(selected)
            ]
            selections.append(
                {
                    "source_id": record["source_id"],
                    "expected_sha256": record["sha256"],
                    "json_fields": [{"line": 1, "pointer": "/cast_effect_statuses/0"}],
                }
            )
            preview = self.request(
                "POST",
                base + "/previews",
                expected=201,
                body={
                    "expected_projection_sha256": binding["projection_sha256"],
                    "selections": selections,
                },
            ).json()
            context = preview["manifest"]["context"]
            assert context["owned_desktop"]["cast_effect_statuses"] == ["UNKNOWN"]
            assert context["owned_desktop"]["omitted_frame_sequences"] == list(range(1, last))
            assert context["owned_desktop"]["selected_assets"] == [
                {
                    "source_id": row["source_id"],
                    "kind": row["kind"],
                    "frame_sequence": row.get("frame_sequence"),
                    "capture_started_ns": row.get("capture_started_ns"),
                    "captured_monotonic_ns": row.get("captured_monotonic_ns"),
                }
                for row in sorted([*selected, record], key=lambda row: row["source_id"])
            ]
            assert context["is_execution_attempt"] is False
            assert context["attempt_denominator_contribution"] == 0
            outputs = {}
            for item in preview["files"]:
                raw = self.request(
                    "GET", base + f"/previews/{preview['preview_id']}/files/{item['file_id']}"
                ).content
                outputs[item["archive_path"]] = raw
                assert hashlib.sha256(raw).hexdigest() == item["sha256"]
                if item["kind"] == "json":
                    assert [field["value"] for field in json.loads(raw)["fields"]] == ["UNKNOWN"]
                    continue
                source = next(row for row in selected if row["source_id"] == item["source_id"])
                frame = self.loops[0].summary["frames"][source["frame_sequence"]]
                with Image.open(evidence / frame["path"]) as original:
                    expected = original.convert("RGB")
                if source["frame_sequence"] == 0:
                    ImageDraw.Draw(expected).rectangle((0, 0, 7, 5), fill=(0, 0, 0))
                with Image.open(io.BytesIO(raw)) as actual:
                    assert actual.convert("RGB").tobytes() == expected.tobytes()
            exported = self.request(
                "POST",
                base + "/exports",
                expected=201,
                body={
                    "preview_id": preview["preview_id"],
                    "expected_preview_sha256": preview["preview_sha256"],
                    "confirmed": True,
                },
            ).json()
            assert exported["download_url"].startswith(base + "/exports/")
            raw_zip = self.request("GET", exported["download_url"]).content
            with zipfile.ZipFile(io.BytesIO(raw_zip)) as archive:
                assert archive.testzip() is None
                assert set(archive.namelist()) == {"manifest.json", *outputs}
                assert json.loads(archive.read("manifest.json")) == preview["manifest"]
                for name, expected in outputs.items():
                    assert archive.read(name) == expected
                assert all(nonce not in archive.read(name) for name in archive.namelist())
        after = {
            path.relative_to(evidence).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in evidence.rglob("*")
            if path.is_file()
        }
        assert before == after
        self.report["passive_feedback"] = {
            "inventory": inventory,
            "preview": preview,
            "export": exported,
            "zip_sha256": hashlib.sha256(raw_zip).hexdigest(),
            "selected_frame_sequences": [0, last],
            "masked_first_frame": True,
            "preview_zip_bytes_equal": True,
            "original_evidence_bytes_unchanged": True,
            "active_operations_forbidden": True,
        }
        self.write()
        return exported["download_url"], raw_zip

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


def test_native_owned_desktop_workbench_http_prefix_and_exact_png(
    tmp_path, monkeypatch, storage_module
):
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
        download_url, feedback_zip = case.verify_http_feedback(identity, review, monkeypatch)
        case.finish_server()
        case.lock_probe(expected_locked=False)
        case.forbid_new_loops = True
        case.start_server()
        assert case.request("GET", download_url).content == feedback_zip
        assert len(case.loops) == 1
        case.report["passive_feedback"]["same_zip_after_real_server_reopen"] = True
        case.finish_server()
        case.lock_probe(expected_locked=False)
        original_workspace = case.workspace

        def original_hashes():
            return {
                path.relative_to(original_workspace).as_posix(): hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
                for path in original_workspace.rglob("*")
                if path.is_file()
            }

        before = original_hashes()
        storage = storage_module.ManagerStorage(case.output / "verified-feedback-backup")
        copied = storage.create_workspace(original_workspace)
        snapshot = storage.snapshot_workspace(copied["workspace_id"])
        restored = storage.restore_snapshot(snapshot["snapshot_id"])
        case.workspace = storage.workspace_path(restored["workspace_id"])
        assert case.workspace != original_workspace
        assert original_hashes() == before
        case.report["feedback_snapshot_restore"] = {
            "copied": copied,
            "snapshot": snapshot,
            "restored": restored,
            "original_workspace_sha256": before,
            "original_workspace_bytes_unchanged": True,
            "application_activation_or_installation_claimed": False,
        }
        case.start_server()
        case.lock_probe(expected_locked=True)
        base = f"/api/owned-desktop-practice/sessions/{identity}"
        assert case.request("GET", base + "/review").json() == review
        assert (
            case.request("GET", base + "/feedback").json()
            == case.report["passive_feedback"]["inventory"]
        )
        assert case.request("GET", download_url).content == feedback_zip
        assert len(case.loops) == 1
        case.report["passive_feedback"]["same_zip_after_verified_snapshot_restore"] = True
        case.finish_server()
        case.lock_probe(expected_locked=False)
        assert original_hashes() == before
        storage.snapshot(snapshot["snapshot_id"])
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
        case.request(
            "POST",
            route + "/feedback/prepare",
            expected=409,
            body={"expected_run_id": loop.run_id, "confirmed": True},
        )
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
