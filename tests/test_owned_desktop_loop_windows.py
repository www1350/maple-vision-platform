"""Opt-in native qualification: desktop pixels from a distinct owned process.

These cases deliberately require real Win32 capture and actual process exit.
Ordinary headless suite collection skips them; the native qualification driver
requires each named case to execute without a skip in its own test process.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from maple_vision.desktop_window import NativeWindowsBackend, WindowIdentity

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("MAPLE_OWNED_DESKTOP_LOOP_WINDOWS") != "1",
    reason="explicit native Windows owned desktop loop qualification",
)


class CountedNativeBackend(NativeWindowsBackend):
    """Keep independent capture facts while delegating every image to Win32."""

    def __init__(self) -> None:
        super().__init__()
        self.frames: list[dict[str, Any]] = []

    def capture(self, identity: WindowIdentity):
        started = time.monotonic_ns()
        image = super().capture(identity)
        self.frames.append(
            {
                "capture_started_ns": started,
                "capture_returned_ns": time.monotonic_ns(),
                "identity": identity.manifest(),
                "rgb_sha256": hashlib.sha256(image.tobytes()).hexdigest(),
                "width": image.width,
                "height": image.height,
            }
        )
        return image


def _forbidden(*args, **kwargs):
    raise AssertionError("native visual policy or passive verification accessed forbidden runtime")


class NativeCase:
    def __init__(self, tmp_path, monkeypatch, backend=None):
        from maple_vision.owned_desktop_loop import OwnedDesktopLoop
        from maple_vision.scene import SceneRenderer
        from maple_vision.simulation import Simulator

        # Only the independently launched child may construct simulator truth
        # or render a scene. A separate Python process cannot inherit these
        # monkeypatches, so actual child rendering remains available.
        monkeypatch.setattr(Simulator, "__init__", _forbidden)
        monkeypatch.setattr(SceneRenderer, "render", _forbidden)
        configured = os.environ.get("MAPLE_OWNED_DESKTOP_EVIDENCE_DIR")
        self.output = Path(configured) if configured else tmp_path / "owned-desktop-loop"
        self.backend = backend if backend is not None else CountedNativeBackend()
        self.loop = OwnedDesktopLoop(self.output, backend=self.backend)
        original_open = Path.open

        def guarded_open(path, mode="r", *args, **kwargs):
            if path.name == "oracle.json" and ("r" in mode or "+" in mode):
                process = self.loop.process
                if process is None or process.poll() is None:
                    raise AssertionError("parent read child oracle before actual held-process exit")
            return original_open(path, mode, *args, **kwargs)

        monkeypatch.setattr(Path, "open", guarded_open)
        self.summary: dict[str, Any] | None = None
        self.report: dict[str, Any] = {
            "scope": "actual_windows_project_owned_desktop_visual_loop",
            "passed": False,
            "real_client_result": False,
            "ready_for_user_acceptance": False,
            "parent_pid": os.getpid(),
            "steps": [],
            "parent_simulator_truth_forbidden": True,
            "parent_oracle_reads_forbidden_until_actual_exit": True,
        }

    def start(self):
        self.report["start"] = self.loop.start()
        identity = self.loop.identity
        process = self.loop.process
        assert identity is not None and process is not None
        assert identity.process_id == process.pid and process.pid != os.getpid()
        assert process.poll() is None
        assert identity.process_started_100ns > 0 and identity.thread_id > 0
        assert identity.client_bounds[2] - identity.client_bounds[0] == 320
        assert identity.client_bounds[3] - identity.client_bounds[1] == 192
        current = self.backend.describe(identity.handle)
        assert current is not None and current.stable_token == identity.stable_token
        assert self.backend.foreground_handle() == identity.handle
        self.report["actual_identity"] = identity.manifest()

    def step(self):
        result = self.loop.step()
        if result is not None:
            self.report["steps"].append(result)
        return result

    def close(self):
        try:
            self.summary = self.loop.close()
            self.report["summary"] = self.summary
        finally:
            self.report["actual_captures"] = self.backend.frames
            self.output.parent.mkdir(parents=True, exist_ok=True)
            self.write()

    def write(self):
        (self.output.parent / "native-case-report.json").write_text(
            json.dumps(self.report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )

    def verify(self, monkeypatch):
        from maple_vision.owned_desktop_loop import (
            OwnedDesktopLoop,
            verify_owned_desktop_loop,
        )
        from maple_vision.state_estimation import TemporalStateEstimator
        from maple_vision.task_runtime import TaskRuntime
        from maple_vision.vision import PixelPerception

        assert self.summary is not None
        summary = self.summary
        assert summary["producer"] == "project_owned_native_desktop_visual_loop"
        assert summary["real_client_result"] is False
        assert summary["ready_for_user_acceptance"] is False
        child_exit = summary["child_exit"]
        assert child_exit["pid"] == self.report["actual_identity"]["process_id"]
        assert child_exit["normal_exit"] is True
        assert child_exit["returncode"] == 0
        assert child_exit["forced_termination"] is False
        assert child_exit["reader_alive"] is False
        assert self.loop.process.poll() == 0
        assert self.loop.active is False
        before = {
            path.relative_to(self.output).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(self.output.rglob("*"))
            if path.is_file()
        }
        with monkeypatch.context() as passive:
            passive.setattr(NativeWindowsBackend, "__init__", _forbidden)
            passive.setattr(PixelPerception, "observe", _forbidden)
            passive.setattr(PixelPerception, "detect", _forbidden)
            passive.setattr(TemporalStateEstimator, "update", _forbidden)
            passive.setattr(TaskRuntime, "decide", _forbidden)
            passive.setattr(OwnedDesktopLoop, "start", _forbidden)
            verified = verify_owned_desktop_loop(self.output)
        after = {
            path.relative_to(self.output).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(self.output.rglob("*"))
            if path.is_file()
        }
        assert before == after
        assert verified["verified"] is True
        assert verified["run_id"] == summary["run_id"]
        assert verified["real_client_result"] is False
        assert verified["ready_for_user_acceptance"] is False
        for key in ("move_count", "cast_count", "capture_count", "unconfirmed_count"):
            assert verified[key] == summary[key]
        self.report["passive_verification"] = verified
        self.report["passive_reads_unchanged"] = True
        self.write()
        return summary

    def success(self):
        self.report["passed"] = True
        self.write()


def test_native_owned_desktop_loop_moves_and_casts_from_pixels(tmp_path, monkeypatch):
    case = NativeCase(tmp_path, monkeypatch)
    try:
        case.start()
        while case.loop.active:
            case.step()
            assert len(case.report["steps"]) <= 41
    finally:
        case.close()
    summary = case.verify(monkeypatch)
    assert summary["status"] == "prefix_saved" and summary["reason"] == "cast_budget_reached"
    assert 1 <= summary["move_count"] <= 40
    assert summary["cast_count"] == 1 and summary["unconfirmed_count"] == 0
    assert 2 <= summary["capture_count"] <= 60
    assert len(summary["frames"]) == summary["capture_count"]
    assert len(case.backend.frames) == summary["capture_count"]
    assert len({frame["rgb_sha256"] for frame in case.backend.frames}) > 1
    for manifest, captured in zip(summary["frames"], case.backend.frames, strict=True):
        assert manifest["rgb_sha256"] == captured["rgb_sha256"]
        assert manifest["width"] == 320 and manifest["height"] == 192
        assert manifest["capture_started_ns"] <= captured["capture_started_ns"]
        assert manifest["captured_monotonic_ns"] >= captured["capture_returned_ns"]
        assert manifest["identity"]["process_id"] == summary["child_exit"]["pid"]
    casts = [item for item in summary["effect_verifications"] if item["action_kind"] == "cast"]
    assert len(casts) == 1 and casts[0]["status"] == "UNKNOWN"
    assert casts[0]["after_sequence"] > casts[0]["before_sequence"]
    assert case.report["passive_verification"]["cast_effect_statuses"] == ["UNKNOWN"]
    case.success()


def test_native_owned_desktop_loop_zero_action_stop(tmp_path, monkeypatch):
    case = NativeCase(tmp_path, monkeypatch)
    try:
        case.start()
        case.loop.stop("manual_takeover")
        assert case.step() is None
    finally:
        case.close()
    summary = case.verify(monkeypatch)
    assert summary["status"] == "stopped" and summary["reason"] == "manual_takeover"
    assert summary["move_count"] == summary["cast_count"] == summary["unconfirmed_count"] == 0
    assert summary["capture_count"] == 0 and case.backend.frames == []
    case.success()


def test_native_owned_desktop_loop_focus_loss_stops(tmp_path, monkeypatch):
    import tkinter as tk

    case = NativeCase(tmp_path, monkeypatch)
    handoff = None
    try:
        case.start()
        handoff = tk.Tk()
        handoff.title(f"Maple Vision owned-loop handoff {os.getpid()}")
        handoff.geometry("240x100+600+300")
        handoff.update_idletasks()
        handoff.lift()
        handoff.focus_force()
        handoff.update()
        assert case.backend.foreground_handle() != case.loop.identity.handle
        case.report["actual_focus_lost"] = True
        case.step()
    finally:
        case.close()
        if handoff is not None:
            handoff.destroy()
    summary = case.verify(monkeypatch)
    assert summary["status"] == "stopped" and summary["reason"] == "focus_lost"
    assert summary["move_count"] == summary["cast_count"] == summary["unconfirmed_count"] == 0
    case.success()


def test_native_owned_desktop_loop_resize_stops(tmp_path, monkeypatch):
    case = NativeCase(tmp_path, monkeypatch)
    try:
        case.start()
        backend = case.backend
        identity = case.loop.identity
        user32 = backend.user32
        ctypes = backend.ctypes
        wintypes = backend.wintypes
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        rectangle = wintypes.RECT()
        assert user32.GetWindowRect(identity.handle, ctypes.byref(rectangle))
        assert user32.SetWindowPos(
            identity.handle,
            0,
            0,
            0,
            rectangle.right - rectangle.left + 7,
            rectangle.bottom - rectangle.top,
            0x0002 | 0x0004 | 0x0010,
        )
        changed = backend.describe(identity.handle)
        # The child's independent watcher may already have destroyed its
        # window. Its authenticated terminal reason below must still prove
        # the identity gate observed this actual native size change.
        assert changed is None or changed.client_bounds != identity.client_bounds
        case.report["actual_resize_call_succeeded"] = True
        case.report["actual_resized_identity"] = None if changed is None else changed.manifest()
        case.step()
    finally:
        case.close()
    summary = case.verify(monkeypatch)
    assert summary["status"] == "stopped" and summary["reason"] == "window_identity_changed"
    assert summary["move_count"] == summary["cast_count"] == summary["unconfirmed_count"] == 0
    case.success()


def test_native_owned_desktop_loop_slow_capture_stops(tmp_path, monkeypatch):
    class SlowNativeBackend(CountedNativeBackend):
        def capture(self, identity):
            image = super().capture(identity)
            # The real capture's pixels remain unchanged. Delayed delivery
            # must age from capture START, rather than becoming newly fresh.
            time.sleep(0.30)
            return image

    case = NativeCase(tmp_path, monkeypatch, SlowNativeBackend())
    try:
        case.start()
        case.step()
    finally:
        case.close()
    summary = case.verify(monkeypatch)
    assert summary["status"] == "stopped" and summary["reason"] == "frame_stale"
    assert summary["move_count"] == summary["cast_count"] == summary["unconfirmed_count"] == 0
    assert len(case.backend.frames) == 1
    case.success()


def test_native_owned_desktop_loop_stop_during_capture(tmp_path, monkeypatch):
    entered = threading.Event()
    stop_returned = threading.Event()
    release = threading.Event()
    stop_errors = []

    class BlockedNativeBackend(CountedNativeBackend):
        def capture(self, identity):
            image = super().capture(identity)
            entered.set()
            assert release.wait(5), "stop did not release the bounded capture barrier"
            assert stop_returned.is_set(), "capture was released before stop returned"
            return image

    case = NativeCase(tmp_path, monkeypatch, BlockedNativeBackend())

    def stop_while_capture_is_blocked():
        try:
            assert entered.wait(5), "actual native capture was never entered"
            case.loop.stop("manual_takeover")
            stop_returned.set()
        except Exception as exc:
            stop_errors.append(type(exc).__name__)
        finally:
            release.set()

    stopper = None
    try:
        case.start()
        stopper = threading.Thread(target=stop_while_capture_is_blocked, daemon=True)
        stopper.start()
        case.step()
    finally:
        release.set()
        if stopper is not None:
            stopper.join(timeout=5)
        case.close()
    assert stopper is not None and not stopper.is_alive()
    assert stop_returned.is_set() and stop_errors == []
    summary = case.verify(monkeypatch)
    assert summary["status"] == "stopped" and summary["reason"] == "manual_takeover"
    assert summary["move_count"] == summary["cast_count"] == summary["unconfirmed_count"] == 0
    assert len(case.backend.frames) == 1
    case.report["stop_returned_while_capture_blocked"] = True
    case.success()
