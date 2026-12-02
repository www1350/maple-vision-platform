"""Actual child-process diagnostics before an unfinished native scenario returns."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import tracemalloc
from pathlib import Path

import pytest

from scripts import observe_native_driver as observer

HELPER = Path(observer.__file__).absolute()
SCOPE = "authored_total_deadline_only"
DRIVER = textwrap.dedent(
    """
    import importlib.util
    import json
    import os
    import sys
    import threading
    import time
    from pathlib import Path

    spec = importlib.util.spec_from_file_location('total_deadline_helper', sys.argv[1])
    observer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(observer)
    lifecycle = observer.Lifecycle.from_environment(Path(__file__))
    report, mode = Path(sys.argv[2]), sys.argv[3]
    if mode == 'unfinished':
        entered, never_released = threading.Event(), threading.Event()

        def authored_busy_worker_before_post_verify():
            private_local = 'never-serialize-this-local'
            entered.set()
            never_released.wait()
            assert private_local

        worker = threading.Thread(
            target=authored_busy_worker_before_post_verify, name='authored-pending-worker'
        )
        worker.start()
        assert entered.wait(1) and not worker.daemon

        def authored_synchronous_main_before_post_verify():
            never_released.wait()

        authored_synchronous_main_before_post_verify()
    elif mode == 'finish_after_diagnostic':
        # Inspect the writer's open handle while the diagnostic is live.
        deadline = time.monotonic() + 5
        while not os.fstat(lifecycle.trace_fd).st_size and time.monotonic() < deadline:
            time.sleep(0.005)
        assert os.fstat(lifecycle.trace_fd).st_size
    elif mode == 'late_post_verify':
        # Arrive shortly before the initial total-budget diagnostic. A fresh
        # post-verify timer must not push that diagnostic past the outer bound.
        while time.monotonic() < lifecycle.configuration['total_trace_monotonic'] - 0.1:
            time.sleep(0.005)
        observer.mark(lifecycle, 'post_verify', facts={'authored_mode': mode})

        def authored_late_post_verify_block():
            threading.Event().wait()

        authored_late_post_verify_block()
    else:
        raise AssertionError('unknown authored mode')
    report.parent.mkdir()
    report.write_text(json.dumps({
        'schema_version': 1, 'scope': 'authored_total_deadline_only',
        'passed': True, 'ready_for_user_acceptance': False,
    }), encoding='utf-8')
    observer.mark(lifecycle, 'post_verify', facts={'authored_mode': mode})
    observer.mark(lifecycle, 'main_returning', report=report, exit_code=0)
    """
)


def execute(tmp_path, mode, monkeypatch):
    artifact_root = os.environ.get("MAPLE_DRIVER_TOTAL_DEADLINE_ARTIFACT_DIR")
    if artifact_root:
        destination = Path(artifact_root).absolute()
        destination.mkdir(parents=True, exist_ok=True)
        # Preserve the original authored source, observer records and streams,
        # including failures and incomplete stages, without replacing an earlier run.
        tmp_path = Path(tempfile.mkdtemp(prefix=f"{mode}-", dir=destination))
    script = tmp_path / "authored-total-deadline.py"
    script.write_text(DRIVER, encoding="utf-8")
    report, output = tmp_path / "scenario/report.json", tmp_path / "observer"
    original, cleanup_observations = subprocess.Popen, []

    class HeldProcess(original):
        def terminate(self):
            failure = json.loads((output / "failure-before-cleanup.json").read_bytes())
            cleanup_observations.append((failure["passed"], failure["driver_pid"], self.pid))
            return super().terminate()

    monkeypatch.setattr(observer.subprocess, "Popen", HeldProcess)
    result = observer.observe(
        [sys.executable, "-I", "-B", "-X", "utf8", str(script), str(HELPER), str(report), mode],
        driver=script,
        report=report,
        scope=SCOPE,
        output=output,
        timeout=2.5,
        exit_timeout=2,
        trace_delay=1,
        cleanup_timeout=2,
    )
    return result, output, report, cleanup_observations


def test_actual_total_timeout_retains_main_and_worker_stacks_before_cleanup(tmp_path, monkeypatch):
    result, output, report, cleanup = execute(tmp_path, "unfinished", monkeypatch)
    assert result["passed"] is False and result["normal_exit_observed"] is False
    assert result["failure"]["reason"] == "driver_total_timeout"
    assert result["lifecycle_stages"] == ["main_started"]
    assert result["operation_timeouts"] == [] and not report.exists()
    assert cleanup == [(False, result["driver_pid"], result["driver_pid"])]
    assert result["cleanup"]["terminate_requested"] is True
    trace = (output / "shutdown-tracebacks.txt").read_text()
    assert "authored_synchronous_main_before_post_verify" in trace
    assert "authored_busy_worker_before_post_verify" in trace
    assert "never-serialize-this-local" not in trace
    assert all(stream["eof"] and not stream["reader_alive"] for stream in result["streams"])


def test_diagnostic_before_total_deadline_does_not_make_a_completed_scenario_fail(
    tmp_path, monkeypatch
):
    result, output, report, cleanup = execute(tmp_path, "finish_after_diagnostic", monkeypatch)
    assert result["passed"] is True, result["failure"]
    assert result["normal_exit_observed"] is True
    assert result["held_Popen_exit_code"] == 0 and cleanup == []
    assert json.loads(report.read_bytes())["passed"] is True
    assert (output / "shutdown-tracebacks.txt").stat().st_size > 0
    assert result["lifecycle_stages"] == [
        "main_started",
        "post_verify",
        "main_returning",
        "atexit_reached",
    ]
    assert not (output / "failure-before-cleanup.json").exists()


def test_late_post_verify_cannot_postpone_diagnostic_beyond_total_deadline(tmp_path, monkeypatch):
    result, output, _, cleanup = execute(tmp_path, "late_post_verify", monkeypatch)
    assert result["passed"] is False and result["normal_exit_observed"] is False
    assert result["failure"]["reason"] == "driver_total_timeout"
    assert result["lifecycle_stages"] == ["main_started", "post_verify"]
    assert cleanup == [(False, result["driver_pid"], result["driver_pid"])]
    assert "authored_late_post_verify_block" in (output / "shutdown-tracebacks.txt").read_text()


def test_observation_read_allocation_tracks_file_size_instead_of_its_quota(tmp_path):
    path = tmp_path / "small-stage.json"
    raw = b'{"authored_small_file":true}\n'
    path.write_bytes(raw)
    tracemalloc.start()
    try:
        assert observer.read(path, 64 * 1024**2) == raw
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024**2


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), "later"])
def test_total_trace_time_rejects_invalid_configuration_without_creating_outputs(
    tmp_path, monkeypatch, value
):
    output = tmp_path / "observer"
    output.mkdir()
    configuration = {
        "directory": str(output),
        "nonce": "0" * 64,
        "driver": observer.descriptor(HELPER, observer.MAX_SOURCE_BYTES),
        "trace_delay": 0.2,
        "total_trace_monotonic": value,
    }
    monkeypatch.setenv(observer.ENVIRONMENT, json.dumps(configuration))
    with pytest.raises(ValueError, match="total diagnostic time"):
        observer.Lifecycle.from_environment(HELPER)
    assert list(output.iterdir()) == []
