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
    import tkinter as tk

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

    def create(label):
        native = driver.NativeManager(modules, output.parent / label, output.parent, ROOT)
        callback_root = weakref.ref(native.root)

        def report_callback(kind, value, traceback):
            callback_errors.append({"error": str(value), "thread": threading.get_ident()})
            tk.Tk.report_callback_exception(callback_root(), kind, value, traceback)

        native.root.report_callback_exception = report_callback
        references = {
            name: weakref.ref(value)
            for name, value in vars(native.window).items()
            if isinstance(value, (tk.Misc, tk.Variable))
        }
        references["window"] = weakref.ref(native.window)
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

    def exercise(native, *, negative_cases):
        view = native.window
        if negative_cases:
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
    second, second_refs = create("second")
    first = None
    first_worker_collection = collect_in_new_worker(second)
    assert all(reference() is None for reference in first_refs.values())
    second_result = exercise(second, negative_cases=False)
    gc.collect()
    second = None
    assert all(reference() is None for reference in second_refs.values())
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
    assert (
        report["gc_policy_unchanged"] and not report["unraisable"] and not report["callback_errors"]
    )


if __name__ == "__main__":
    assert len(sys.argv) == 3 and sys.argv[1] == "--exercise-tk"
    _exercise_tk(Path(sys.argv[2]))
