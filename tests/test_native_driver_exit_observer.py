"""Real authored subprocess lifetimes; these are not Windows application results."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import observe_native_driver as observer
from scripts import verify_player_version_manager_native as native

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/observe_native_driver.py"
SCOPE = "authored_driver_lifecycle_only"
AUTHORED_DRIVER = textwrap.dedent(
    """
    import importlib.util
    import json
    import os
    import sys
    import threading
    from pathlib import Path

    spec = importlib.util.spec_from_file_location('authored_observer', sys.argv[1])
    observer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(observer)
    lifecycle = observer.Lifecycle.from_environment(Path(__file__))
    report, mode = Path(sys.argv[2]), sys.argv[3]
    report.parent.mkdir()
    value = {
        'schema_version': 1, 'scope': 'authored_driver_lifecycle_only',
        'passed': mode != 'failed_report', 'ready_for_user_acceptance': False,
        'pid': os.getpid(), 'argv': sys.argv, 'isolated': sys.flags.isolated,
        'sentinel': os.environ.get('MAPLE_AUTHORED_ENV_SENTINEL'),
    }
    report.write_text(json.dumps(value), encoding='utf-8')
    if mode == 'hang':
        entered = threading.Event()
        never_released = threading.Event()
        def authored_non_daemon_worker():
            entered.set()
            never_released.wait()
        worker = threading.Thread(
            target=authored_non_daemon_worker, name='authored-business-worker'
        )
        worker.start()
        assert not worker.daemon and entered.wait(2)
    if mode == 'nonce':
        lifecycle.configuration['nonce'] = '0' * 64
    observer.mark(lifecycle, 'post_verify', facts={'authored_mode': mode})
    if mode != 'missing_return':
        observer.mark(lifecycle, 'main_returning', exit_code=0, report=report)
    if mode == 'changed_report':
        value['changed_after_main_returning'] = True
        report.write_text(json.dumps(value), encoding='utf-8')
    if mode == 'changed_source':
        source = Path(__file__)
        source.write_bytes(source.read_bytes() + b'\\n# changed after completion\\n')
    if mode in ('stdout_quota', 'stderr_quota'):
        descriptor = 1 if mode == 'stdout_quota' else 2
        for _ in range(16):
            os.write(descriptor, b'X' * 8192)
    else:
        print(json.dumps({'passed': value['passed'], 'authored': True}), flush=True)
    raise SystemExit(7 if mode == 'nonzero' else 0)
    """
)

AUTHORED_TIMEOUT_DRIVER = textwrap.dedent(
    """
    import importlib.util
    import json
    import os
    import sys
    import threading
    import time
    from pathlib import Path

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    observer = load('authored_timeout_observer', sys.argv[1])
    native = load('authored_timeout_native', Path(sys.argv[1]).with_name(
        'verify_player_version_manager_native.py'))
    lifecycle = observer.Lifecycle.from_environment(Path(__file__))
    native.set_timeout_diagnostics(lifecycle)
    report, mode = Path(sys.argv[2]), sys.argv[3]
    report.parent.mkdir()
    entered, release = threading.Event(), threading.Event()

    def authored_deadline_worker():
        private_local = os.environ.get('MAPLE_AUTHORED_TIMEOUT_SECRET')
        entered.set()
        release.wait()
        assert private_local is not None

    worker = threading.Thread(target=authored_deadline_worker, name='authored-deadline-worker')
    worker.start()
    assert entered.wait(2) and worker.is_alive() and not worker.daemon

    class Controller:
        busy_kind = 'authored-confirm'

        @property
        def busy(self):
            return worker.is_alive()

        @property
        def status(self):
            raise AssertionError('deadline attempted to access controller status')

    class PoisonService:
        @property
        def status(self):
            raise AssertionError('deadline attempted to access locked service status')

    controller = Controller()
    manager = native.NativeManager.__new__(native.NativeManager)
    manager._controller = controller
    manager.service = PoisonService()
    manager.ui_thread = threading.get_ident()
    manager.beats = 0
    manager._last_progress = time.monotonic()

    def pump():
        manager.beats += 1
        time.sleep(0.001)

    manager.pump = pump
    if mode in ('timeout_io_failure', 'timeout_io_swallowed'):
        (lifecycle.directory / 'operation-timeout-0001.pending').mkdir()
    if mode == 'late_completion':
        original_snapshot = lifecycle.capture_operation_timeout

        def snapshot_then_finish(*args, **kwargs):
            original_snapshot(*args, **kwargs)
            release.set()
            worker.join(2)
            assert not worker.is_alive()

        lifecycle.capture_operation_timeout = snapshot_then_finish
    errors = []
    try:
        for _ in range(5 if mode == 'snapshot_limit' else 1):
            try:
                if mode == 'cleanup_timeout':
                    manager.cleanup_after_failure(timeout=0.03)
                else:
                    manager.wait(timeout=0.03)
            except AssertionError as error:
                errors.append({
                    'type': type(error).__name__, 'detail': str(error),
                    'notes': getattr(error, '__notes__', []),
                })
            else:
                raise AssertionError('deadline unexpectedly returned successfully')
    finally:
        release.set()
        worker.join(2)
        assert not worker.is_alive()
    if mode == 'timeout_io_swallowed':
        # Remove only this authored empty refusal directory. No snapshot was
        # published; the in-memory deadline latch must still prevent success.
        (lifecycle.directory / 'operation-timeout-0001.pending').rmdir()
    swallowed = mode in ('swallowed_deadline', 'timeout_io_swallowed')
    value = {
        'schema_version': 1, 'scope': 'authored_driver_lifecycle_only',
        'passed': swallowed, 'ready_for_user_acceptance': False,
        'errors': errors, 'worker_joined': True,
        'late_completion_observed': mode == 'late_completion' and not controller.busy,
    }
    report.write_text(json.dumps(value), encoding='utf-8')
    observer.mark(lifecycle, 'post_verify', facts={'authored_mode': mode})
    code = 0 if swallowed else 1
    observer.mark(lifecycle, 'main_returning', exit_code=code, report=report)
    raise SystemExit(code)
    """
)


@pytest.fixture
def authored(tmp_path):
    script = tmp_path / "authored-driver.py"
    script.write_text(AUTHORED_DRIVER, encoding="utf-8")
    return SimpleNamespace(
        script=script,
        report=tmp_path / "scenario/report.json",
        output=tmp_path / "observer",
    )


def command(case, mode):
    return [
        sys.executable,
        "-I",
        "-B",
        "-X",
        "utf8",
        str(case.script),
        str(HELPER),
        str(case.report),
        mode,
    ]


def run(case, mode, **options):
    return observer.observe(
        command(case, mode),
        driver=case.script,
        report=case.report,
        scope=SCOPE,
        output=case.output,
        timeout=15,
        exit_timeout=1,
        trace_delay=0.2,
        cleanup_timeout=2,
        **options,
    )


def test_actual_exit_zero_binds_original_report_arguments_and_environment(authored, monkeypatch):
    monkeypatch.setenv("MAPLE_AUTHORED_ENV_SENTINEL", "unchanged-inherited-value")
    result = run(authored, "normal")
    report_raw = authored.report.read_bytes()
    report = json.loads(report_raw)
    assert result["passed"] is True and result["normal_exit_observed"] is True
    assert result["held_Popen_exit_code"] == 0 and result["driver_pid"] == report["pid"]
    assert result["launch"]["command"] == command(authored, "normal")
    assert report["argv"] == command(authored, "normal")[5:]
    assert report["isolated"] == 1 and report["sentinel"] == "unchanged-inherited-value"
    assert result["scenario_report"]["sha256"] == hashlib.sha256(report_raw).hexdigest()
    assert result["lifecycle_stages"] == [
        "main_started",
        "post_verify",
        "main_returning",
        "atexit_reached",
    ]
    assert all(stream["eof"] and not stream["reader_alive"] for stream in result["streams"])
    assert not (authored.output / "failure-before-cleanup.json").exists()
    assert "unchanged-inherited-value" not in (authored.output / "launch.json").read_text()


def test_legacy_relative_script_and_empty_flags_keep_actual_argv(authored, monkeypatch):
    monkeypatch.chdir(authored.script.parent)
    legacy = [sys.executable, authored.script.name, str(HELPER), str(authored.report), "normal"]
    result = observer.observe(
        legacy,
        driver=Path(authored.script.name),
        report=authored.report,
        scope=SCOPE,
        output=authored.output,
        timeout=15,
        exit_timeout=1,
        trace_delay=0.2,
        cleanup_timeout=2,
    )
    report = json.loads(authored.report.read_bytes())
    assert result["passed"] is True and result["held_Popen_exit_code"] == 0
    assert result["launch"]["command"] == legacy
    assert report["argv"] == legacy[1:] and report["argv"][0] == authored.script.name
    assert report["isolated"] == 0


def test_success_report_then_real_non_daemon_shutdown_hang_stays_failed(authored, monkeypatch):
    original = subprocess.Popen
    cleanup_observations = []

    class HeldProcess(original):
        def terminate(self):
            failure = json.loads((authored.output / "failure-before-cleanup.json").read_bytes())
            cleanup_observations.append((failure["passed"], failure["driver_pid"], self.pid))
            return super().terminate()

    monkeypatch.setattr(observer.subprocess, "Popen", HeldProcess)
    result = run(authored, "hang")
    assert json.loads(authored.report.read_bytes())["passed"] is True
    assert result["passed"] is False and result["normal_exit_observed"] is False
    assert result["failure"]["reason"] == "driver_did_not_exit_after_post_verify"
    assert cleanup_observations == [(False, result["driver_pid"], result["driver_pid"])]
    assert result["cleanup"]["terminate_requested"] is True
    assert result["cleanup"]["unknown_descendants"] is True
    trace = (authored.output / "shutdown-tracebacks.txt").read_text()
    assert "authored_non_daemon_worker" in trace and "_shutdown" in trace
    stage = json.loads((authored.output / "stage-0003.json").read_bytes())
    worker = next(t for t in stage["threads"] if t["name"] == "authored-business-worker")
    assert worker["alive"] is True and worker["daemon"] is False


@pytest.mark.parametrize(
    ("mode", "explanation"),
    [
        ("nonzero", "driver exited nonzero"),
        ("failed_report", "scenario report did not pass"),
        ("changed_report", "main-returning bytes"),
        ("changed_source", "source changed"),
        ("missing_return", "completion markers"),
    ],
)
def test_report_or_main_claim_cannot_replace_actual_qualification(authored, mode, explanation):
    result = run(authored, mode)
    assert result["passed"] is False
    assert explanation in result["failure"]["error"]["detail"]
    assert authored.report.exists()
    assert not result["cleanup"]["terminate_requested"]
    assert result["held_Popen_exit_code"] == (7 if mode == "nonzero" else 0)


def test_wrong_nonce_marker_cannot_be_used_for_a_held_process(authored):
    result = run(authored, "nonce")
    assert result["passed"] is False
    assert "does not belong" in result["failure"]["error"]["detail"]


@pytest.mark.parametrize("failed_capture", [1, 2])
def test_partial_capture_construction_releases_the_actual_child_and_both_pipes(
    authored, monkeypatch, failed_capture
):
    original_process, original_capture = subprocess.Popen, observer.PipeCapture
    held, captures = [], []
    constructions = 0

    def launch(*args, **kwargs):
        child = original_process(*args, **kwargs)
        held.append(child)
        return child

    def capture(*args, **kwargs):
        nonlocal constructions
        constructions += 1
        if constructions == failed_capture:
            raise RuntimeError("authored capture construction failed")
        result = original_capture(*args, **kwargs)
        captures.append(result)
        return result

    monkeypatch.setattr(observer.subprocess, "Popen", launch)
    monkeypatch.setattr(observer, "PipeCapture", capture)
    result = run(authored, "hang")
    assert result["passed"] is False and result["normal_exit_observed"] is False
    assert result["failure"]["error"]["detail"] == "authored capture construction failed"
    assert len(held) == 1 and held[0].poll() is not None
    assert held[0].stdout.closed and held[0].stderr.closed
    assert all(not item.thread.is_alive() for item in captures)


def test_failure_receipt_write_error_does_not_abandon_the_held_child(authored, monkeypatch):
    original_process, original_write = subprocess.Popen, observer.write_new
    held = []

    def launch(*args, **kwargs):
        child = original_process(*args, **kwargs)
        held.append(child)
        return child

    def no_capture(*_args, **_kwargs):
        raise RuntimeError("authored original capture failure")

    def no_failure_receipt(path, value):
        if path.name == "failure-before-cleanup.json":
            raise OSError("authored evidence device failure")
        original_write(path, value)

    monkeypatch.setattr(observer.subprocess, "Popen", launch)
    monkeypatch.setattr(observer, "PipeCapture", no_capture)
    monkeypatch.setattr(observer, "write_new", no_failure_receipt)
    result = run(authored, "hang")
    assert result["passed"] is False and result["normal_exit_observed"] is False
    assert result["failure"]["error"]["detail"] == "authored original capture failure"
    assert result["failure"]["recording_error"]["detail"] == "authored evidence device failure"
    assert held[0].poll() is not None and held[0].stdout.closed and held[0].stderr.closed


@pytest.mark.parametrize("mode,index", [("stdout_quota", 0), ("stderr_quota", 1)])
def test_stream_quota_preserves_exact_prefix_and_never_passes(authored, mode, index):
    result = run(authored, mode, stream_bytes=1024)
    stream = result["streams"][index]
    assert result["passed"] is False and json.loads(authored.report.read_bytes())["passed"] is True
    assert stream["observed_bytes"] > 1024 and stream["retained_bytes"] == 1024
    assert stream["exceeded"] is True
    assert Path(stream["path"]).read_bytes() == b"X" * 1024
    assert stream["sha256"] == hashlib.sha256(b"X" * 1024).hexdigest()
    assert (authored.output / "failure-before-cleanup.json").is_file()


def test_existing_success_report_is_rejected_before_launch(authored):
    authored.report.parent.mkdir()
    original = b'{"passed":true,"old":true}\n'
    authored.report.write_bytes(original)
    with pytest.raises(ValueError, match="fresh"):
        run(authored, "normal")
    assert authored.report.read_bytes() == original and not authored.output.exists()


def test_observation_directory_must_not_overlap_scenario_output(authored):
    authored.output = authored.report.parent / "observer"
    with pytest.raises(ValueError, match="overlaps"):
        run(authored, "normal")
    assert not authored.output.exists() and not authored.report.exists()


def test_observation_directory_cannot_be_a_link_to_other_data(authored, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_bytes(b"preserve external authored bytes")
    try:
        authored.output.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("host does not allow an authored directory symlink")
    with pytest.raises(ValueError, match="link or reparse"):
        run(authored, "normal")
    assert sentinel.read_bytes() == b"preserve external authored bytes"
    assert list(outside.iterdir()) == [sentinel]


def test_direct_native_import_preserves_the_isolated_search_path():
    code = (
        "import importlib.util, sys; before = sys.path[:]; "
        "s = importlib.util.spec_from_file_location('native_direct', sys.argv[1]); "
        "m = importlib.util.module_from_spec(s); s.loader.exec_module(m); "
        "assert before == sys.path; print('isolated native import preserved')"
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            code,
            str(ROOT / "scripts/verify_player_version_manager_native.py"),
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert completed.stdout.strip() == "isolated native import preserved"


def test_observer_cli_observes_its_real_child_and_exits_normally(authored):
    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-X",
            "utf8",
            str(HELPER),
            "--driver",
            str(authored.script),
            "--report",
            str(authored.report),
            "--scope",
            SCOPE,
            "--output",
            str(authored.output),
            "--timeout",
            "15",
            "--exit-timeout",
            "1",
            "--trace-delay",
            "0.2",
            "--",
            *command(authored, "normal"),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    stdout = json.loads(completed.stdout)
    saved = json.loads((authored.output / "driver-exit.json").read_bytes())
    assert stdout["passed"] is True and stdout["held_Popen_exit_code"] == 0
    assert saved["driver_pid"] == stdout["driver_pid"]


def failing_native():
    def cleanup():
        raise RuntimeError("authored actual cleanup refusal")

    return SimpleNamespace(
        cleanup_after_failure=cleanup,
        ui_thread=1,
        root=object(),
        window=object(),
        controller=SimpleNamespace(
            closed=False,
            busy=False,
            tasks=SimpleNamespace(closed=False, _pool=SimpleNamespace(_threads=[])),
        ),
        service=SimpleNamespace(_closed=False, runtime=SimpleNamespace(child=None)),
    )


def test_pending_success_cannot_survive_a_cleanup_exception(tmp_path):
    def pending_success():
        try:
            return {"passed": True}
        finally:
            native.cleanup_native_with_evidence(failing_native(), tmp_path)

    with pytest.raises(RuntimeError, match="actual cleanup refusal"):
        pending_success()
    saved = json.loads((tmp_path / "native-cleanup.json").read_bytes())
    assert saved["completed"] is False and saved["facts"]["controller_closed"] is False
    assert saved["error"]["type"] == "RuntimeError"


def test_cleanup_original_error_survives_failure_to_write_its_receipt(tmp_path, monkeypatch):
    original_open = Path.open

    def denied(path, *args, **kwargs):
        if path == tmp_path / "native-cleanup.json":
            raise OSError("authored cleanup receipt write failure")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    with pytest.raises(RuntimeError, match="actual cleanup refusal") as raised:
        native.cleanup_native_with_evidence(failing_native(), tmp_path)
    assert "authored cleanup receipt write failure" in raised.value.__notes__[0]


def test_private_main_preserves_original_trace_when_report_write_fails(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "authored_private_main", ROOT / "scripts/verify_private_player_installation.py"
    )
    private = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(private)
    for name in ("forbidden", "candidate", "prepared"):
        (tmp_path / name).mkdir()
    output = tmp_path / "evidence"

    def refused(*_args):
        raise RuntimeError("authored original private verification refusal")

    def report_refused(*_args):
        raise OSError("authored final report write failure")

    monkeypatch.setattr(private, "verify", refused)
    monkeypatch.setattr(private, "write", report_refused)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "scripts/verify_private_player_installation.py"),
            "--candidate-dir",
            str(tmp_path / "candidate"),
            "--preparation-report",
            str(tmp_path / "prepared/report.json"),
            "--component-lock",
            str(tmp_path / "component-lock.json"),
            "--forbid-checkout",
            str(tmp_path / "forbidden"),
            "--output",
            str(output),
        ],
    )
    with pytest.raises(OSError, match="final report write failure"):
        private.main()
    assert (
        "RuntimeError: authored original private verification refusal"
        in (output / "traceback.txt").read_text()
    )
    assert not (output / "private-installation-report.json").exists()


@pytest.fixture
def deadline_authored(authored, monkeypatch):
    authored.script.write_text(AUTHORED_TIMEOUT_DRIVER, encoding="utf-8")
    monkeypatch.setenv("MAPLE_AUTHORED_TIMEOUT_SECRET", "private-local-value-must-stay-absent")
    return authored


@pytest.mark.parametrize(
    ("mode", "label", "message"),
    [
        ("wait_timeout", "native_wait_deadline", "manager operation exceeded its deadline"),
        (
            "cleanup_timeout",
            "native_cleanup_deadline",
            "native cleanup still has an unfinished operation",
        ),
    ],
)
def test_actual_busy_deadline_preserves_failure_and_records_only_frame_locations(
    deadline_authored, mode, label, message
):
    result = run(deadline_authored, mode)
    report = json.loads(deadline_authored.report.read_bytes())
    assert result["passed"] is False and result["held_Popen_exit_code"] == 1
    assert not result["cleanup"]["terminate_requested"] and report["worker_joined"] is True
    assert report["errors"] == [{"type": "AssertionError", "detail": message, "notes": []}]
    path = deadline_authored.output / "operation-timeout-0001.json"
    raw = path.read_bytes()
    snapshot = json.loads(raw)
    assert snapshot["label"] == label and snapshot["busy"] is True
    assert snapshot["elapsed_seconds"] >= snapshot["timeout_seconds"] == 0.03
    assert snapshot["busy_kind"] == "authored-confirm" and snapshot["pid"] == result["driver_pid"]
    worker = next(t for t in snapshot["threads"] if t["name"] == "authored-deadline-worker")
    assert any(frame["function"] == "authored_deadline_worker" for frame in worker["frames"])
    assert worker["daemon"] is False
    assert b"private-local-value-must-stay-absent" not in raw
    assert b"MAPLE_AUTHORED_TIMEOUT_SECRET" not in raw
    assert b"private_local" not in raw
    assert all(not Path(frame["filename"]).is_absolute() for frame in worker["frames"])
    assert len(raw) <= observer.MAX_TIMEOUT_RECORD_BYTES
    assert any(
        item["sha256"] == hashlib.sha256(raw).hexdigest() for item in result["retained_artifacts"]
    )
    assert result["lifecycle_stages"] == [
        "main_started",
        "post_verify",
        "main_returning",
        "atexit_reached",
    ]


def test_real_snapshot_open_failure_keeps_original_deadline_and_its_diagnostic_note(
    deadline_authored,
):
    result = run(deadline_authored, "timeout_io_failure")
    report = json.loads(deadline_authored.report.read_bytes())
    assert result["passed"] is False and result["held_Popen_exit_code"] == 1
    (error,) = report["errors"]
    assert error["type"] == "AssertionError"
    assert error["detail"] == "manager operation exceeded its deadline"
    assert (
        len(error["notes"]) == 1 and "Deadline diagnostic could not be saved" in error["notes"][0]
    )
    assert any(
        kind in error["notes"][0]
        for kind in ("FileExistsError", "IsADirectoryError", "PermissionError")
    )
    assert (deadline_authored.output / "operation-timeout-0001.pending").is_dir()
    assert not (deadline_authored.output / "operation-timeout-0001.json").exists()
    assert report["worker_joined"] is True and not result["cleanup"]["terminate_requested"]


def test_real_worker_finishing_during_snapshot_cannot_turn_deadline_into_success(deadline_authored):
    result = run(deadline_authored, "late_completion")
    report = json.loads(deadline_authored.report.read_bytes())
    assert result["passed"] is False and result["held_Popen_exit_code"] == 1
    assert report["late_completion_observed"] is True
    assert report["errors"][0]["detail"] == "manager operation exceeded its deadline"
    assert (deadline_authored.output / "operation-timeout-0001.json").is_file()


def test_extra_deadline_snapshots_are_bounded_and_do_not_consume_four_main_stages(
    deadline_authored,
):
    result = run(deadline_authored, "snapshot_limit")
    report = json.loads(deadline_authored.report.read_bytes())
    snapshots = sorted(deadline_authored.output.glob("operation-timeout-*.json"))
    assert result["passed"] is False and result["held_Popen_exit_code"] == 1
    assert len(report["errors"]) == 5 and len(snapshots) == observer.MAX_TIMEOUT_RECORDS == 4
    assert "snapshot count exceeded" in report["errors"][-1]["notes"][0]
    assert [json.loads(path.read_bytes())["sequence"] for path in snapshots] == [1, 2, 3, 4]
    assert all(path.stat().st_size <= observer.MAX_TIMEOUT_RECORD_BYTES for path in snapshots)
    assert result["lifecycle_stages"] == [
        "main_started",
        "post_verify",
        "main_returning",
        "atexit_reached",
    ]


@pytest.mark.parametrize("mode", ["swallowed_deadline", "timeout_io_swallowed"])
def test_real_exit_zero_and_success_report_cannot_erase_a_swallowed_deadline(
    deadline_authored, mode
):
    result = run(deadline_authored, mode)
    report = json.loads(deadline_authored.report.read_bytes())
    assert report["passed"] is True and result["held_Popen_exit_code"] == 0
    assert result["passed"] is False and not result["cleanup"]["terminate_requested"]
    assert "operation deadline" in result["failure"]["error"]["detail"]
    assert result["lifecycle_stages"] == [
        "main_started",
        "post_verify",
        "main_returning",
        "atexit_reached",
    ]
    stages = [
        json.loads(path.read_bytes())
        for path in sorted(deadline_authored.output.glob("stage-*.json"))
    ]
    assert [stage["operation_deadlines_seen"] for stage in stages] == [0, 1, 1, 1]
    if mode == "timeout_io_swallowed":
        assert report["errors"][0]["notes"]
        assert not list(deadline_authored.output.glob("operation-timeout-*"))
    else:
        assert result["operation_timeouts"][0]["label"] == "native_wait_deadline"


def test_unobserved_native_entry_keeps_original_deadline_without_diagnostic_files(
    deadline_authored,
):
    completed = subprocess.run(
        command(deadline_authored, "wait_timeout"),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    report = json.loads(deadline_authored.report.read_bytes())
    assert completed.returncode == 1 and not deadline_authored.output.exists()
    assert report["errors"] == [
        {"type": "AssertionError", "detail": "manager operation exceeded its deadline", "notes": []}
    ]
