"""Tk lifetime regressions; authored services never qualify real A/B installs."""

from __future__ import annotations

import gc
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def fixture_types():
    # The subprocess uses the same source modules as pytest, not a saved ZIP.
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "tests"))
    from test_player_manager_ui import AuthoredService, finish

    from scripts.player_preview.manager_ui import ManagerController

    return ManagerController, AuthoredService, finish


@pytest.mark.parametrize(
    "operation", ["refresh", "start_plan", "import_plan", "switch_plan", "close_after_stop"]
)
def test_retained_worker_exception_does_not_retain_its_controller(operation):
    Controller, Service, finish = fixture_types()
    service = Service()
    controller = Controller(service)
    controller.refresh()
    finish(controller)
    original_error = RuntimeError("authored worker failure remains inspectable")

    def fail(*_args, **_kwargs):
        raise original_error

    if operation == "refresh":
        service.status_failure = original_error
        controller.refresh()
    elif operation == "start_plan":
        service.plan_start = fail
        controller.prepare_start()
    elif operation == "import_plan":
        service.plan_import = fail
        controller.prepare_import(Path("authored-only.zip"))
    elif operation == "switch_plan":
        controller.select_release(service.a["release_id"])
        service.plan_switch = fail
        controller.prepare_switch()
    else:
        controller.prepare_start()
        finish(controller)
        controller.confirm()
        finish(controller)
        controller.prepare_stop(closing=True)
        finish(controller)
        service.close = fail
        controller.confirm()
    completion = None
    deadline = time.monotonic() + 3
    while completion is None and time.monotonic() < deadline:
        completion = controller.tasks.poll()
        if completion is None:
            time.sleep(0.002)
    assert completion is not None and completion.error is original_error
    assert completion.error.__traceback__ is not None
    controller.tasks.close()
    reference = weakref.ref(controller)
    controller = None
    gc.collect()
    # Retaining the genuine exception/traceback must not retain UI callbacks
    # through execute/prepare/import/switch/commit worker closure frames.
    assert reference() is None
    assert str(completion.error) == "authored worker failure remains inspectable"


def test_close_joins_worker_after_completion_is_published():
    Controller, Service, finish = fixture_types()
    service = Service()
    controller = Controller(service)
    controller.refresh()
    finish(controller)
    published, release, worker_released = threading.Event(), threading.Event(), threading.Event()
    observed = []
    original_queue = queue.SimpleQueue()

    class PublishThenRelease:
        def put(self, completion):
            original_queue.put(completion)
            published.set()
            assert release.wait(3), "test did not release its own completed worker"
            worker_released.set()

        def get_nowait(self):
            return original_queue.get_nowait()

    controller.tasks._completed = PublishThenRelease()

    def changed():
        if controller.closed:
            observed.append(worker_released.is_set())

    controller.on_change = changed
    assert controller.request_close()
    assert published.wait(3)
    release_timer = threading.Timer(0.05, release.set)
    release_timer.start()
    try:
        assert controller.poll()
        assert observed == [True]
        assert controller.tasks.closed
        assert all(not worker.is_alive() for worker in controller.tasks._pool._threads)
    finally:
        release.set()
        release_timer.join()
        controller.tasks.close()


def _exercise_tk(output: Path) -> None:
    import ctypes
    import tkinter as tk
    from ctypes import wintypes
    from tkinter import ttk

    Controller, Service, _finish = fixture_types()
    from scripts import verify_player_version_manager_native as driver
    from scripts.player_preview import manager_ui

    del Controller
    owner = threading.get_ident()
    original_gc_threshold = gc.get_threshold()
    assert gc.isenabled()
    finalizers = []
    expected_finalizers = []
    variables_by_window = {}
    unraisable = []
    callback_errors = []
    original_unraisable = sys.unraisablehook

    def note_unraisable(value):
        unraisable.append({"error": str(value.exc_value), "thread": threading.get_ident()})
        original_unraisable(value)

    sys.unraisablehook = note_unraisable

    class LifecycleService(Service):
        fail_close = False

        def close(self):
            if self.fail_close:
                raise RuntimeError("authored service close refusal; keep the window open")
            return super().close()

    modules = {
        "manager_ui": manager_ui,
        "version_manager": SimpleNamespace(VersionManager=lambda _path: LifecycleService()),
    }

    def finalized(name):
        finalizers.append({"name": name, "thread": threading.get_ident()})

    def default_geometry(native, mapping):
        # Independent native reads only: do not call the product placement
        # helper, move the test window, or replace the monitor/DPI metrics.
        user = ctypes.WinDLL("user32", use_last_error=True)

        class MonitorInfo(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD),
                ("monitor", wintypes.RECT),
                ("work", wintypes.RECT),
                ("flags", wintypes.DWORD),
            ]

        user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user.GetAncestor.restype = wintypes.HWND
        user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user.GetWindowRect.restype = wintypes.BOOL
        user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user.GetClientRect.restype = wintypes.BOOL
        user.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user.ClientToScreen.restype = wintypes.BOOL
        user.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user.MonitorFromWindow.restype = wintypes.HANDLE
        user.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
        user.GetMonitorInfoW.restype = wintypes.BOOL
        user.GetDpiForWindow.argtypes = [wintypes.HWND]
        user.GetDpiForWindow.restype = wintypes.UINT
        root = native.root
        native.pump()
        assert root.winfo_ismapped()
        frame, client, origin, info = (
            wintypes.RECT(),
            wintypes.RECT(),
            wintypes.POINT(),
            MonitorInfo(),
        )
        info.size = ctypes.sizeof(info)
        hwnd = user.GetAncestor(root.winfo_id(), 2)
        monitor = user.MonitorFromWindow(hwnd, 2)
        assert hwnd and monitor
        assert user.GetWindowRect(hwnd, ctypes.byref(frame))
        assert user.GetClientRect(hwnd, ctypes.byref(client))
        assert user.ClientToScreen(hwnd, ctypes.byref(origin))
        assert user.GetMonitorInfoW(monitor, ctypes.byref(info))

        def rect(value):
            return [value.left, value.top, value.right, value.bottom]

        def box(widget):
            x, y = widget.winfo_rootx(), widget.winfo_rooty()
            return [x, y, x + widget.winfo_width(), y + widget.winfo_height()]

        def inside(outer, inner):
            return (
                outer[0] <= inner[0] < inner[2] <= outer[2]
                and outer[1] <= inner[1] < inner[3] <= outer[3]
            )

        frame_box, work = rect(frame), rect(info.work)
        native_client = [origin.x, origin.y, origin.x + client.right, origin.y + client.bottom]
        actual = {
            "scope": "product_default_first_map_without_test_move_or_resize",
            "mapping": mapping,
            "coordinate_space": "same_thread_native_DPI_context_screen_coordinates",
            "frame": frame_box,
            "native_client": native_client,
            "tk_client": box(root),
            "work_area": work,
            "monitor": rect(info.monitor),
            "window_dpi": user.GetDpiForWindow(hwnd),
            "fixed_controls": {
                "start": box(native.window.start_button),
                "details": box(native.window.details_button),
            },
        }
        assert native_client == box(root), actual
        assert inside(work, frame_box) and inside(frame_box, native_client), actual
        assert all(inside(work, bounds) for bounds in actual["fixed_controls"].values()), actual
        assert client.right >= 840 and client.bottom >= 600, actual
        desired = (
            max(840, min(1080, root.winfo_screenwidth() - 60)),
            max(600, min(780, root.winfo_screenheight() - 90)),
        )
        borders = (
            frame.right - frame.left - client.right,
            frame.bottom - frame.top - client.bottom,
        )
        if (
            desired[0] + borders[0] <= work[2] - work[0]
            and desired[1] + borders[1] <= work[3] - work[1]
        ):
            assert (client.right, client.bottom) == desired, actual
        assert native.window._placement_map_binding is None
        assert native.window._placement_error is None
        return actual

    def create(label, *, mapping="normal"):
        footers = []

        class CarrierScopeWindow(manager_ui.VersionManagerWindow):
            def __init__(self, root, service, **options):
                if mapping != "normal":
                    root.withdraw()
                callback_root = weakref.ref(root)

                def report_callback(kind, value, traceback):
                    callback_errors.append({"error": str(value), "thread": threading.get_ident()})
                    tk.Tk.report_callback_exception(callback_root(), kind, value, traceback)

                root.report_callback_exception = report_callback
                super().__init__(root, service, **options)
                # The actual carrier adds this footer while withdrawn, then maps.
                footer = ttk.Label(
                    root,
                    text=(
                        "本机工程预览 · 仅自有合成练习，统一用户验收尚未开放。\n"
                        "载体位置已固定；数据单独保留。安装、启动和旧数据导入均需在界面明确确认。"
                    ),
                    padding=(20, 8),
                    wraplength=800,
                )
                footer.grid(row=1, column=0, sticky="ew")
                footers.append(footer)
                if mapping == "carrier_withdraw_deiconify":
                    root.deiconify()

        local_modules = {
            **modules,
            "manager_ui": SimpleNamespace(VersionManagerWindow=CarrierScopeWindow),
        }
        native = driver.NativeManager(local_modules, output.parent / label, output.parent, ROOT)
        footer = footers.pop()
        native.service.value["active_workspace"]["data_path"] = (
            "C:/Users/runneradmin/AppData/Local/MapleVision/private-carrier-v1/"
            + "a" * 64
            + "/manager/workspaces/"
            + "1" * 32
            + "/data"
        )
        native.controller.refresh()
        native.wait()
        native.default_window_geometry = None
        if mapping != "never_mapped":
            native.default_window_geometry = default_geometry(native, mapping)
            # Preserve the existing independent small-client scrolling case,
            # only after verifying the unmodified product default placement.
            native.root.geometry("964x678+0+0")
            native.pump()
            assert (native.root.winfo_width(), native.root.winfo_height()) == (964, 678)
        references = {
            name: weakref.ref(value)
            for name, value in vars(native.window).items()
            if isinstance(value, (tk.Misc, tk.Variable))
        }
        references["window"] = weakref.ref(native.window)
        references["carrier_scope_footer"] = weakref.ref(footer)
        variables = sorted(
            name for name, value in vars(native.window).items() if isinstance(value, tk.Variable)
        )
        assert {"current_var", "runtime_var", "workspace_var", "notice_var", "error_var"} <= set(
            variables
        )
        variables_by_window[label] = variables
        assert all(getattr(native.window, name)._tk is native.root.tk for name in variables)
        for name in variables:
            identity = label + ":" + name
            expected_finalizers.append(identity)
            weakref.finalize(getattr(native.window, name), finalized, identity)
        return native, references

    def readable_geometry(native):
        view = native.window

        def box(widget):
            return (
                widget.winfo_rootx(),
                widget.winfo_rooty(),
                widget.winfo_rootx() + widget.winfo_width(),
                widget.winfo_rooty() + widget.winfo_height(),
            )

        def inside(outer, inner):
            return (
                outer[0] <= inner[0] < inner[2] <= outer[2]
                and outer[1] <= inner[1] < inner[3] <= outer[3]
            )

        # The old layout fails these content-based checks before any use of
        # the new scrolling control: it assigned only part of one table row
        # and almost no plan text height on this real Windows client size.
        sizes = {
            "table": [view.version_table.winfo_height(), view.version_table.winfo_reqheight()],
            "plan_text": [view.plan_text.winfo_height(), view.plan_text.winfo_reqheight()],
        }
        assert all(actual >= requested for actual, requested in sizes.values()), sizes
        view.body_canvas.yview_moveto(0.0)
        native.pump()
        viewport = box(view.body_canvas)
        row = view.version_table.bbox(view.version_table.get_children()[0])
        assert row and row[2] > 0 and row[3] > 0, "first actual Treeview row was not drawn"
        table_box = box(view.version_table)
        row_box = (
            table_box[0] + row[0],
            table_box[1] + row[1],
            table_box[0] + row[0] + row[2],
            table_box[1] + row[1] + row[3],
        )
        assert inside(viewport, row_box), (viewport, row_box)
        fixed = {
            "start": box(view.start_button),
            "details": box(view.details_button),
        }
        assert all(inside(box(native.root), value) for value in fixed.values()), fixed
        view.start_button.invoke()
        native.wait()
        assert native.controller.plan["action"] == "start"
        assert str(view.confirm_button["state"]) == "normal"
        assert inside(box(view.body_canvas), box(view.confirm_button)), (
            box(view.body_canvas),
            box(view.confirm_button),
        )
        review = {
            "viewport": box(view.body_canvas),
            "confirm": box(view.confirm_button),
            "scroll_position": list(view.body_canvas.yview()),
        }
        assert review["scroll_position"][0] > 0, "review did not scroll into the visible area"
        assert fixed == {"start": box(view.start_button), "details": box(view.details_button)}
        native.controller.cancel_plan()
        native.pump()
        view.body_canvas.yview_moveto(0.25)
        native.pump()
        before_refresh = view.body_canvas.canvasy(0)
        view.refresh_button.invoke()
        native.wait()
        assert abs(view.body_canvas.canvasy(0) - before_refresh) <= 1
        return {
            "scope": "actual_Windows_Tk_geometry_with_authored_service_and_carrier_footer",
            "geometry_origin": "test_forced_964x678_after_product_default_was_verified",
            "client_size": [native.root.winfo_width(), native.root.winfo_height()],
            "screen_size": [native.root.winfo_screenwidth(), native.root.winfo_screenheight()],
            "actual_dpi": native.root.winfo_fpixels("1i"),
            "tk_scaling": float(native.root.tk.call("tk", "scaling")),
            "allocated_and_requested_heights": sizes,
            "first_row_box": row_box,
            "initial_viewport": viewport,
            "fixed_controls": fixed,
            "prepared_review": review,
            "refresh_preserved_scroll_offset": before_refresh,
        }

    def exercise(native, *, negative_cases):
        view = native.window
        readability = readable_geometry(native)
        if negative_cases:
            native.service.entered.clear()
            native.service.block = threading.Event()
            assert native.controller.prepare_start()
            assert native.service.entered.wait(2)
            assert native.controller.busy
            assert view._progress_running
            view.request_close()
            assert not native.controller.closed and native.root.winfo_exists()
            assert not view._disposed
            # Failed-driver cleanup also must not destroy the busy product UI.
            with pytest.raises(AssertionError, match="unfinished operation"):
                native.cleanup_after_failure(timeout=0)
            assert not view._disposed and native.root.winfo_exists()
            wrong_thread = []

            def attempt_dispose():
                try:
                    view.dispose()
                except RuntimeError as error:
                    wrong_thread.append(str(error))

            worker = threading.Thread(target=attempt_dispose)
            worker.start()
            worker.join(2)
            assert not worker.is_alive() and len(wrong_thread) == 1
            assert "主线程" in wrong_thread[0]
            assert not view._disposed and native.root.winfo_exists()
            native.service.block.set()
            native.wait()
            native.service.block = None
        else:
            assert native.controller.prepare_start()
            native.wait()
        assert native.controller.confirm()
        native.wait()
        assert native.controller.status["runtime"]["state"] == "running"
        if negative_cases:
            native.service.fail_close = True
            view.request_close()
            native.wait()
            assert native.controller.plan["action"] == "stop"
            assert native.controller.confirm()
            native.wait(error=True)
            assert not native.controller.closed and not view._disposed
            assert native.root.winfo_exists()
            assert "authored service close refusal" in native.controller.error_detail
            native.service.fail_close = False
        view.request_close()
        if native.controller.closing_after_stop:
            native.wait()
            assert native.controller.confirm()
        assert native.controller.busy and view._progress_running
        original_tcl = native.root.tk
        before = tuple(original_tcl.splitlist(original_tcl.call("after", "info")))
        assert view._poll_after in before and native._beat_after in before
        deadline = time.monotonic() + 4
        while not native.controller.closed and time.monotonic() < deadline:
            native.pump()
        assert native.controller.closed and native.controller.tasks.closed
        assert all(not thread.is_alive() for thread in native.controller.tasks._pool._threads)
        after = tuple(original_tcl.splitlist(original_tcl.call("after", "info")))
        assert not after, "closed interpreter still owns pending callbacks"
        assert native.root is None and native.window is None
        original_tcl = None
        return {
            "timers_before": len(before),
            "timers_after": len(after),
            "negative_cases": negative_cases,
            "readability": readability,
            "default_window_geometry": native.default_window_geometry,
        }

    def collect_in_new_worker(native):
        outcomes = []
        status = native.service.status

        def collect():
            assert threading.get_ident() != owner
            outcomes.append({"thread": threading.get_ident(), "collected": gc.collect()})

        # This is the real SerialTasks worker used by the product controller.
        assert native.controller._submit("refresh", lambda: (collect(), status())[1])
        native.wait()
        assert outcomes
        return outcomes

    # A distinct existing default root makes implicit StringVar binding visible.
    unrelated = tk.Tk()
    unrelated.withdraw()
    first, first_refs = create("first")
    first_result = exercise(first, negative_cases=True)
    gc.collect()  # Still retain the closed manager; do not disable automatic GC.
    second, second_refs = create("second", mapping="carrier_withdraw_deiconify")
    first = None
    first_worker_collection = collect_in_new_worker(second)
    assert all(reference() is None for reference in first_refs.values())
    second_result = exercise(second, negative_cases=False)
    gc.collect()
    second = None
    assert all(reference() is None for reference in second_refs.values())
    # Closing before deiconify must release the never-fired Map command as
    # well as the existing timers, widgets and owner-thread StringVars.
    unmapped, unmapped_refs = create("unmapped", mapping="never_mapped")
    assert not unmapped.root.winfo_ismapped()
    map_command = unmapped.window._placement_map_binding
    assert map_command is not None and not unmapped.window._placement_attempted
    original_tcl = unmapped.root.tk
    assert original_tcl.call("info", "commands", map_command)
    unmapped.cleanup_after_failure()
    assert unmapped.root is None and unmapped.window is None
    assert not original_tcl.call("info", "commands", map_command)
    assert not original_tcl.call("after", "info")
    original_tcl = None
    gc.collect()
    unmapped = None
    assert all(reference() is None for reference in unmapped_refs.values())
    # Check a fresh ordinary background collector after the final root release.
    final_thread = threading.Thread(target=gc.collect)
    final_thread.start()
    final_thread.join(3)
    assert not final_thread.is_alive()
    unrelated.destroy()
    unrelated = None
    assert not unraisable and not callback_errors
    assert sorted(row["name"] for row in finalizers) == sorted(expected_finalizers)
    assert all(row["thread"] == owner for row in finalizers)
    assert gc.isenabled() and gc.get_threshold() == original_gc_threshold
    report = {
        "scope": "authored_service_actual_Windows_Tk_lifetime_not_A_B_qualification",
        "passed": True,
        "platform": sys.platform,
        "owner_thread": owner,
        "first": first_result,
        "second": second_result,
        "first_references_released": all(reference() is None for reference in first_refs.values()),
        "second_references_released": all(
            reference() is None for reference in second_refs.values()
        ),
        "never_mapped_callbacks_and_references_released": all(
            reference() is None for reference in unmapped_refs.values()
        ),
        "variable_finalizers": finalizers,
        "variables_by_window": variables_by_window,
        "new_product_worker_collection": first_worker_collection,
        "unraisable": unraisable,
        "callback_errors": callback_errors,
        "gc_policy_unchanged": True,
        "ready_for_user_acceptance": False,
    }
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    sys.unraisablehook = original_unraisable


@pytest.mark.skipif(os.name != "nt", reason="Requires actual Windows Tk windows and lifecycle")
def test_actual_windows_tk_close_reopen_survives_background_collection(tmp_path):
    output = tmp_path / "actual-tk-lifecycle.json"
    command = [
        sys.executable,
        "-I",
        "-B",
        str(Path(__file__).resolve()),
        "--exercise-tk",
        str(output),
    ]
    timed_out = False
    try:
        result = subprocess.run(
            command,
            cwd=tmp_path,
            capture_output=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        timed_out = True
        result = subprocess.CompletedProcess(
            command, -999, error.stdout or b"", error.stderr or b""
        )
    artifact_directory = os.environ.get("MAPLE_TK_LIFECYCLE_ARTIFACT_DIR")
    if artifact_directory:
        artifact = Path(artifact_directory)
        artifact.mkdir(parents=True, exist_ok=False)
        (artifact / "stdout.log").write_bytes(result.stdout)
        (artifact / "stderr.log").write_bytes(result.stderr)
        actual = output.read_bytes() if output.is_file() else None
        if actual is not None:
            (artifact / "actual-tk-lifecycle.json").write_bytes(actual)
        receipt = {
            "scope": "actual_Tk_subprocess_with_authored_service_not_A_B_qualification",
            "returncode": result.returncode,
            "timed_out": timed_out,
            "stdout_sha256": hashlib.sha256(result.stdout).hexdigest(),
            "stderr_sha256": hashlib.sha256(result.stderr).hexdigest(),
            "actual_report_sha256": hashlib.sha256(actual).hexdigest()
            if actual is not None
            else None,
            "source_files_sha256": {
                name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                for name in [
                    "scripts/player_preview/manager_ui.py",
                    "scripts/verify_player_version_manager_native.py",
                    "tests/test_player_manager_tk_lifecycle.py",
                ]
            },
            "ready_for_user_acceptance": False,
        }
        (artifact / "subprocess.json").write_text(
            json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
        )
    assert result.returncode == 0, (
        result.stdout.decode(errors="replace"),
        result.stderr.decode(errors="replace"),
    )
    assert not result.stderr.strip(), result.stderr.decode(errors="replace")
    report = json.loads(output.read_bytes())
    assert report["passed"] and report["platform"] == "win32"
    assert report["first_references_released"] and report["second_references_released"]
    assert report["never_mapped_callbacks_and_references_released"]
    assert (
        report["gc_policy_unchanged"] and not report["unraisable"] and not report["callback_errors"]
    )


if __name__ == "__main__":
    assert len(sys.argv) == 3 and sys.argv[1] == "--exercise-tk"
    _exercise_tk(Path(sys.argv[2]))
