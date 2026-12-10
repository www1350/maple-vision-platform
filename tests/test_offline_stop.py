"""Complete-action stops, their original request bytes, and genuine replay."""

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from maple_vision import lab
from maple_vision import offline_stop as stopping
from maple_vision.failure_bundle import export_failure_bundle, verify_failure_bundle
from maple_vision.input_bindings import InputBindingProfile, confirm_input_profile
from maple_vision.lab import RunConfig, run_episode, verify_perception, verify_run
from maple_vision.offline_stop import (
    OfflineStopController,
    StopPersistenceError,
    StopUnavailable,
)
from maple_vision.runtime_pipeline import RuntimeConfig
from maple_vision.saved_run_evidence import capture_saved_run
from maple_vision.simulation import Simulator
from maple_vision.task_runtime import TaskRuntime
from maple_vision.vision import PixelPerception
from maple_vision.workbench import Conflict, Workbench
from maple_vision.workbench_api import create_app

IDENTITY = "a" * 32
ORIGIN = "http://127.0.0.1"


def _files(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _stopped(root, boundary, *, budget=5):
    root.mkdir()
    controller = OfflineStopController(IDENTITY, root / "stop-request.json")
    if boundary == 0:
        assert controller.request()

    def after_row(row):
        if row["sequence"] + 1 == boundary:
            assert controller.request()

    result = lab._execute_episode(
        root / "run",
        RunConfig(max_steps=budget, record_stride=8),
        runtime=RuntimeConfig(),
        stop_controller=controller,
        trace_consumer=after_row,
    )
    return controller, result


def _wait_job(manager, identity):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        row = manager.job(identity)
        if row["state"] not in {"queued", "running"}:
            return row
        time.sleep(0.01)
    raise AssertionError("offline worker did not reach its terminal state")


def _rehash(run, *, summary=None, control=None, request=None):
    if summary is not None:
        (run / "summary.json").write_bytes(lab.canonical(summary) + b"\n")
    if control is not None:
        (run / "stop-control.json").write_bytes(lab.canonical(control) + b"\n")
    if request is not None:
        (run / "stop-request.json").write_bytes(lab.canonical(request) + b"\n")
    manifest = json.loads((run / "manifest.json").read_bytes())
    if control is not None:
        manifest["stop_control"] = control
    for name in manifest["files"]:
        path = run / name
        if path.is_file():
            manifest["files"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
    (run / "manifest.json").write_bytes(lab.canonical(manifest) + b"\n")


@pytest.mark.parametrize("boundary", [0, 1, 5])
def test_stop_boundaries_reexecute_all_steps_and_terminal(tmp_path, boundary):
    controller, result = _stopped(tmp_path / "job", boundary)
    run = tmp_path / "job/run"
    before = _files(run)
    request = json.loads((run / "stop-request.json").read_bytes())
    assert (result["status"], result["reason"], result["steps"]) == (
        "stopped",
        "operator_stop",
        boundary,
    )
    assert request["boundary_sequence"] == boundary
    assert request["timestamp_ms"] == boundary * 50
    assert (run / "stop-request.json").read_bytes() == (
        run.parent / "stop-request.json"
    ).read_bytes()
    assert not controller.request()
    assert not controller.snapshot()["can_request_stop"]
    assert verify_run(run)["steps_replayed"] == boundary
    replay = verify_perception(run)
    assert replay["trace_steps_compared"] == boundary
    assert replay["belief_frames_recomputed"] == boundary + 1
    assert replay["terminal_runtime_compared"]
    registered = capture_saved_run(run, IDENTITY, None)
    assert registered.receipt["attempt_id"] == IDENTITY
    assert registered.receipt["trace"]["rows"] == boundary
    assert _files(run) == before


@pytest.mark.parametrize("boundary", [0, 2])
def test_stop_is_exported_and_verified_without_source_rewrite(tmp_path, boundary):
    _, result = _stopped(tmp_path / "job", boundary)
    run = tmp_path / "job/run"
    before = _files(run)
    exported = export_failure_bundle(run, tmp_path / "bundle", reinfer=True)
    assert exported["verified"]
    assert verify_failure_bundle(tmp_path / "bundle", reinfer=True)["verified"]
    assert _files(run) == before
    assert result["independent_goal_check"] is False


def test_no_request_leaves_legacy_and_structured_files_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(lab.time, "perf_counter", lambda: 0.0)
    for runtime in (None, RuntimeConfig()):
        suffix = "legacy" if runtime is None else "structured"
        first = tmp_path / suffix
        run_episode(first, RunConfig(max_steps=2), runtime=runtime)
        assert not any(name.startswith("stop-") for name in _files(first))
        assert "stop_control" not in json.loads((first / "summary.json").read_bytes())
        if runtime is not None:
            controller = OfflineStopController(IDENTITY, tmp_path / "stop-request.json")
            second = tmp_path / "with-open-gate"
            run_episode(second, RunConfig(max_steps=2), runtime=runtime, stop_controller=controller)
            assert _files(first) == _files(second)
            with pytest.raises(StopUnavailable):
                controller.request()
            assert not (tmp_path / "stop-request.json").exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("boundary_sequence", True),
        ("boundary_sequence", 2.0),
        ("boundary_sequence", -1),
        ("boundary_sequence", 6),
        ("timestamp_ms", True),
        ("timestamp_ms", 101),
        ("schema_version", True),
        ("extra", 1),
    ],
)
def test_resealed_invalid_stop_request_is_rejected(tmp_path, field, value):
    _stopped(tmp_path / "job", 2)
    run = tmp_path / "job/run"
    request = json.loads((run / "stop-request.json").read_bytes())
    request[field] = value
    control = json.loads((run / "stop-control.json").read_bytes())
    control["request_sha256"] = hashlib.sha256(lab.canonical(request) + b"\n").hexdigest()
    if field in control:
        control[field] = value
    summary = json.loads((run / "summary.json").read_bytes())
    summary["stop_control"] = control
    _rehash(run, summary=summary, control=control, request=request)
    for operation in (
        verify_run,
        verify_perception,
        lambda p: capture_saved_run(p, IDENTITY, None),
    ):
        with pytest.raises(ValueError):
            operation(run)


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_request",
        "missing_control",
        "extra_control",
        "unmanifested_request",
        "summary_control_missing",
        "manifest_control_missing",
        "schema1",
        "terminal_cause",
        "terminal_policy",
        "wrong_trace_count",
        "wrong_final_sequence",
        "wrong_attempt",
        "extra_request_bytes",
        "false_runtime_interruption",
    ],
)
def test_passive_consumers_reject_incomplete_or_mismatched_stop_sets(tmp_path, mutation):
    _stopped(tmp_path / "job", 2)
    run = tmp_path / "job/run"
    manifest = json.loads((run / "manifest.json").read_bytes())
    summary = json.loads((run / "summary.json").read_bytes())
    control = json.loads((run / "stop-control.json").read_bytes())
    if mutation.startswith("missing_"):
        (run / f"stop-{mutation.removeprefix('missing_')}.json").unlink()
    elif mutation == "extra_control":
        control["unexpected"] = True
        summary["stop_control"] = control
        _rehash(run, summary=summary, control=control)
    elif mutation in {"unmanifested_request", "manifest_control_missing"}:
        if mutation == "unmanifested_request":
            manifest["files"].pop("stop-request.json")
        else:
            manifest.pop("stop_control")
        (run / "manifest.json").write_bytes(lab.canonical(manifest))
    elif mutation in {
        "summary_control_missing",
        "schema1",
        "terminal_cause",
        "terminal_policy",
        "false_runtime_interruption",
    }:
        if mutation == "summary_control_missing":
            summary.pop("stop_control")
        elif mutation == "schema1":
            summary["schema_version"] = 1
        elif mutation == "terminal_cause":
            summary["perception_evidence"]["terminal"]["cause"] = "supervisor"
        elif mutation == "terminal_policy":
            summary["perception_evidence"]["terminal"]["decision"] = {}
        else:
            summary["runtime_evidence"]["terminal"]["interruption"]["state"] = "running"
        _rehash(run, summary=summary)
    elif mutation == "wrong_trace_count":
        lines = (run / "trace.jsonl").read_bytes().splitlines(keepends=True)
        (run / "trace.jsonl").write_bytes(lines[0])
        _rehash(run)
    elif mutation == "wrong_final_sequence":
        final = json.loads((run / "final-state.json").read_bytes())
        final["sequence"] = True
        (run / "final-state.json").write_bytes(lab.canonical(final))
        _rehash(run)
    elif mutation == "extra_request_bytes":
        with (run / "stop-request.json").open("ab") as stream:
            stream.write(b" " * stopping.MAX_STOP_BYTES)
        _rehash(run)
    attempt_id = "b" * 32 if mutation == "wrong_attempt" else IDENTITY
    with pytest.raises((ValueError, OSError, KeyError)):
        capture_saved_run(run, attempt_id, None)
    if mutation != "wrong_attempt":
        with pytest.raises((ValueError, OSError, KeyError)):
            verify_run(run)
        with pytest.raises((ValueError, OSError, KeyError)):
            export_failure_bundle(run, tmp_path / "bad-bundle")


@pytest.mark.parametrize("failure", ["partial_write", "fsync_after_complete_json"])
def test_request_failure_is_fail_closed_and_never_rewritten(tmp_path, monkeypatch, failure):
    controller = OfflineStopController(IDENTITY, tmp_path / "stop-request.json")
    if failure == "partial_write":

        def broken_write(path, raw):
            path.write_bytes(raw[:31])
            raise OSError("authored disk write failure")

        monkeypatch.setattr(stopping, "_write_request", broken_write)
    else:

        def broken_fsync(_):
            raise OSError("authored fsync failure after JSON write")

        monkeypatch.setattr(stopping.os, "fsync", broken_fsync)
    with pytest.raises(StopPersistenceError):
        controller.request()
    raw = (tmp_path / "stop-request.json").read_bytes()
    assert controller.snapshot()["accepted_raw"] is None
    assert not controller.snapshot()["can_request_stop"]
    with pytest.raises(StopPersistenceError):
        controller.request()
    assert (tmp_path / "stop-request.json").read_bytes() == raw
    with pytest.raises(StopPersistenceError):
        run_episode(
            tmp_path / "run",
            RunConfig(max_steps=3),
            runtime=RuntimeConfig(),
            stop_controller=controller,
        )
    assert not (tmp_path / "run/trace.jsonl").exists()
    assert not (tmp_path / "run/manifest.json").exists()


def test_duplicate_stop_is_one_exclusive_durable_request(tmp_path):
    controller = OfflineStopController(IDENTITY, tmp_path / "stop-request.json")
    with ThreadPoolExecutor(max_workers=2) as callers:
        accepted = list(callers.map(lambda _: controller.request(), range(2)))
    assert sorted(accepted) == [False, True]
    assert list(tmp_path.iterdir()) == [tmp_path / "stop-request.json"]


def test_model_loading_stop_keeps_original_start_and_one_attempt(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = Workbench.detector

    def held(self, name):
        entered.set()
        assert release.wait(15)
        return original(self, name)

    monkeypatch.setattr(Workbench, "detector", held)
    app = create_app(tmp_path)
    with TestClient(app, base_url=ORIGIN) as http:
        manager = app.state.manager
        try:
            config = {"kind": "run", "job": "assassin", "max_steps": 5}
            preview = http.post(
                "/api/task-preview", json={"config": config, "role_label": None}
            ).json()
            assert preview["preview"]["cancellation"] == {"queued": True, "running": True}
            start = http.post(
                "/api/task-starts",
                json={
                    "request_id": "c" * 32,
                    "expected_preview_sha256": preview["preview_sha256"],
                    "config": config,
                    "role_label": None,
                    "confirmed": True,
                },
            )
            assert start.status_code in {200, 201, 202}
            identity = start.json()["result"]["job_id"]
            assert entered.wait(10)
            original_starts = _files(tmp_path / "task-starts")
            assert len(original_starts) == 3
            available = http.get(f"/api/jobs/{identity}/stop").json()
            assert available["can_request_stop"] and available["request_state"] == "absent"
            first = http.post(f"/api/jobs/{identity}/stop", json={})
            assert first.status_code == 202, first.text
            projection = first.json()
            assert projection["stop_state"] == "requested"
            assert projection["job"]["state"] == "running"
            assert projection["request"]["boundary_sequence"] == 0
            second = http.post(f"/api/jobs/{identity}/stop", json={})
            assert second.status_code == 200
            assert second.json()["request_sha256"] == projection["request_sha256"]
            assert _files(tmp_path / "task-starts") == original_starts
        finally:
            release.set()
        assert _wait_job(manager, identity)["outcome"] == "stopped"
        completed = http.get(f"/api/jobs/{identity}/stop").json()
        assert completed["stop_state"] == "stopped"
        assert not completed["can_request_stop"]
        assert completed["request_sha256"] == projection["request_sha256"]
        assert http.post(f"/api/jobs/{identity}/stop", json={}).status_code == 200
        assert http.post(f"/api/jobs/{identity}/cancel", json={}).status_code == 409
        assert (
            http.get(f"/api/task-starts/{'c' * 32}").json()["projection"]["job"]["outcome"]
            == "stopped"
        )
        assert _files(tmp_path / "task-starts") == original_starts
        assert manager.saved_run_catalog()["attempt_denominator"] == 1
        original_stop = (tmp_path / identity / "stop-request.json").read_bytes()
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as http:
        recovered = http.get(f"/api/jobs/{identity}/stop").json()
        assert recovered["stop_state"] == "stopped"
        assert http.post(f"/api/jobs/{identity}/stop", json={}).status_code == 200
        assert (tmp_path / identity / "stop-request.json").read_bytes() == original_stop
        assert len(http.get("/api/jobs").json()) == 1


@pytest.mark.parametrize("following_error", [False, True])
def test_stop_waits_for_policy_and_dispatch_but_not_following_inference(
    tmp_path, monkeypatch, following_error
):
    policy_entered, release_policy = threading.Event(), threading.Event()
    step_entered, release_step = threading.Event(), threading.Event()
    following_entered, release_following = threading.Event(), threading.Event()
    request_started = threading.Event()
    decided = TaskRuntime.decide
    stepped = Simulator.step
    observed = PixelPerception.observe
    interrupted = TaskRuntime.interrupt
    steps, interrupt_threads = [], []

    def hold_policy(self, belief, now):
        policy_entered.set()
        assert release_policy.wait(15)
        return decided(self, belief, now)

    def hold_step(self, action):
        step_entered.set()
        assert release_step.wait(15)
        steps.append(self.snapshot().sequence)
        return stepped(self, action)

    def hold_following(self, frame):
        if frame.sequence == 1:
            following_entered.set()
            assert release_following.wait(15)
            if following_error:
                raise RuntimeError("authored following-frame inference failure")
        return observed(self, frame)

    def count_interrupt(self, *args, **kwargs):
        interrupt_threads.append(threading.current_thread().name)
        return interrupted(self, *args, **kwargs)

    monkeypatch.setattr(TaskRuntime, "decide", hold_policy)
    monkeypatch.setattr(Simulator, "step", hold_step)
    monkeypatch.setattr(PixelPerception, "observe", hold_following)
    monkeypatch.setattr(TaskRuntime, "interrupt", count_interrupt)
    app = create_app(tmp_path)
    with TestClient(app, base_url=ORIGIN) as http, ThreadPoolExecutor(max_workers=1) as requests:
        try:
            identity = http.post(
                "/api/jobs", json={"kind": "run", "job": "assassin", "max_steps": 5}
            ).json()["id"]
            assert policy_entered.wait(10)

            def stop():
                request_started.set()
                return http.post(f"/api/jobs/{identity}/stop", json={})

            pending = requests.submit(stop)
            assert request_started.wait(5)
            assert not pending.done()
            release_policy.set()
            assert step_entered.wait(10)
            assert not pending.done()
            release_step.set()
            assert following_entered.wait(10)
            accepted = pending.result(10)
            assert accepted.status_code == 202, accepted.text
            assert accepted.json()["request"]["boundary_sequence"] == 1
            assert accepted.json()["stop_state"] == "requested"
            assert steps == [0] and interrupt_threads == []
        finally:
            release_policy.set()
            release_step.set()
            release_following.set()
        final = _wait_job(app.state.manager, identity)
        assert steps == [0]
        projection = http.get(f"/api/jobs/{identity}/stop").json()
        if following_error:
            assert final["state"] == "error" and final["outcome"] is None
            assert projection["stop_state"] == "error"
            assert interrupt_threads == []
            assert not (tmp_path / identity / "run/manifest.json").exists()
            assert not (tmp_path / identity / "run/trace.jsonl").exists()
            assert (tmp_path / identity / "run/frames/000000.png").is_file()
        else:
            assert final["outcome"] == "stopped"
            assert interrupt_threads and all(
                name.startswith("maple-lab") for name in interrupt_threads
            )
            assert projection["stop_state"] == "stopped"
            assert json.loads((tmp_path / identity / "run/summary.json").read_bytes())["steps"] == 1


def test_natural_terminal_selected_first_rejects_late_stop(tmp_path, monkeypatch):
    selected, release, attempted = threading.Event(), threading.Event(), threading.Event()
    original = OfflineStopController.terminal_selected
    controller = OfflineStopController(IDENTITY, tmp_path / "stop-request.json")

    def held(self):
        original(self)
        selected.set()
        assert release.wait(10)

    monkeypatch.setattr(OfflineStopController, "terminal_selected", held)
    with ThreadPoolExecutor(max_workers=2) as workers:
        run = workers.submit(
            run_episode,
            tmp_path / "run",
            RunConfig(max_steps=1),
            runtime=RuntimeConfig(),
            stop_controller=controller,
        )
        assert selected.wait(10)

        def stop():
            attempted.set()
            return controller.request()

        request = workers.submit(stop)
        try:
            assert attempted.wait(5)
            assert not request.done()
        finally:
            release.set()
        assert run.result(10)["reason"] == "step_budget_exhausted"
        with pytest.raises(StopUnavailable):
            request.result(10)
    assert not (tmp_path / "stop-request.json").exists()


@pytest.mark.parametrize("legacy_state", ["running", "error"])
def test_reopen_retains_unconfirmed_json_without_replay(tmp_path, monkeypatch, legacy_state):
    manager = Workbench(tmp_path)
    manager.executor.shutdown(wait=True)
    with manager.db() as db:
        db.execute(
            "INSERT INTO jobs VALUES (?,?,?, ?,?,NULL,NULL)",
            (
                IDENTITY,
                "run",
                legacy_state,
                "2026-12-10T00:00:00+00:00",
                "{}",
            ),
        )
    directory = tmp_path / IDENTITY
    directory.mkdir()
    controller = OfflineStopController(IDENTITY, directory / "stop-request.json")
    controller.request()
    before = _files(directory)
    manager.close()

    def forbidden(*_, **__):
        raise AssertionError("historical stop read attempted execution")

    monkeypatch.setattr(Workbench, "execute", forbidden)
    monkeypatch.setattr(Workbench, "detector", forbidden)
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as http:
        projection = http.get(f"/api/jobs/{IDENTITY}/stop").json()
        assert not projection["can_request_stop"]
        assert projection["request_state"] == "incomplete"
        assert projection["stop_state"] == ("interrupted" if legacy_state == "running" else "error")
        assert http.post(f"/api/jobs/{IDENTITY}/stop", json={}).status_code == 503
        assert _files(directory) == before


def test_existing_queued_cancel_and_derived_scope_stay_separate(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    execute = Workbench.execute

    def held(self, identity):
        entered.set()
        assert release.wait(10)
        execute(self, identity)

    monkeypatch.setattr(Workbench, "execute", held)
    app = create_app(tmp_path)
    with TestClient(app, base_url=ORIGIN) as http:
        try:
            identity = http.post(
                "/api/jobs", json={"kind": "run", "job": "assassin", "max_steps": 1}
            ).json()["id"]
            assert entered.wait(5)
            assert http.post(f"/api/jobs/{identity}/stop", json={}).status_code == 409
            assert not http.get(f"/api/jobs/{identity}/stop").json()["can_request_stop"]
            assert http.post(f"/api/jobs/{identity}/cancel", json={}).status_code == 200
            assert http.post(f"/api/jobs/{identity}/cancel", json={}).status_code == 409
            assert not (tmp_path / identity).exists()
        finally:
            release.set()
        assert app.state.manager.saved_run_catalog()["attempt_denominator"] == 0
        source = http.post(
            "/api/jobs", json={"kind": "run", "job": "assassin", "max_steps": 1}
        ).json()["id"]
        assert _wait_job(app.state.manager, source)["state"] == "finished"
        assert http.post(f"/api/jobs/{source}/stop", json={}).status_code == 409
        exported = None
        for kind in ("replay", "reinfer", "export_bundle", "verify_bundle"):
            result = http.post(
                "/api/jobs",
                json={
                    "kind": kind,
                    "source": exported if kind == "verify_bundle" else source,
                },
            )
            assert result.status_code == 202, result.text
            derived = result.json()["id"]
            assert http.post(f"/api/jobs/{derived}/stop", json={}).status_code == 409
            assert not http.get(f"/api/jobs/{derived}/stop").json()["can_request_stop"]
            assert _wait_job(app.state.manager, derived)["state"] == "finished"
            assert (
                app.state.manager.evidence_registration(derived)["attempt_denominator_contribution"]
                == 0
            )
            if kind == "export_bundle":
                exported = derived
        assert app.state.manager.saved_run_catalog()["attempt_denominator"] == 1


@pytest.mark.parametrize("failure", ["partial", "fsync"])
def test_http_failed_stop_preserves_bytes_and_worker_error(tmp_path, monkeypatch, failure):
    entered, release = threading.Event(), threading.Event()
    original = Workbench.detector

    def hold_detector(self, name):
        entered.set()
        assert release.wait(10)
        return original(self, name)

    monkeypatch.setattr(Workbench, "detector", hold_detector)
    app = create_app(tmp_path)
    with TestClient(app, base_url=ORIGIN) as http:
        try:
            identity = http.post(
                "/api/jobs", json={"kind": "run", "job": "assassin", "max_steps": 3}
            ).json()["id"]
            assert entered.wait(10)
            with monkeypatch.context() as patch:
                if failure == "partial":

                    def partial(path, raw):
                        path.write_bytes(raw[:20])
                        raise OSError("authored partial failure")

                    patch.setattr(stopping, "_write_request", partial)
                else:

                    def bad_fsync(_):
                        raise OSError("authored fsync failure")

                    patch.setattr(stopping.os, "fsync", bad_fsync)
                first = http.post(f"/api/jobs/{identity}/stop", json={})
                assert first.status_code == 503, first.text
                assert first.json()["stop_state"] == "unconfirmed"
                assert not first.json()["can_request_stop"]
                raw = (tmp_path / identity / "stop-request.json").read_bytes()
                assert http.post(f"/api/jobs/{identity}/stop", json={}).status_code == 503
                if failure == "fsync":
                    assert json.loads(raw)["job_id"] == identity
                assert (tmp_path / identity / "stop-request.json").read_bytes() == raw
        finally:
            release.set()
        assert _wait_job(app.state.manager, identity)["state"] == "error"
        projection = http.get(f"/api/jobs/{identity}/stop").json()
        assert projection["request_state"] == "incomplete"
        assert projection["stop_state"] == "error"
        assert not (tmp_path / identity / "run/manifest.json").exists()
        assert app.state.manager.saved_run_catalog()["attempt_denominator"] == 0
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as http:
        assert http.post(f"/api/jobs/{identity}/stop", json={}).status_code == 503
        assert http.get(f"/api/jobs/{identity}/stop").json()["stop_state"] == "error"
        assert (tmp_path / identity / "stop-request.json").read_bytes() == raw


def test_unowned_running_row_and_extra_post_fields_cannot_stop(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url=ORIGIN) as http:
        with app.state.manager.db() as db:
            db.execute(
                "INSERT INTO jobs VALUES (?,?,?, ?,?,NULL,NULL)",
                (
                    IDENTITY,
                    "run",
                    "running",
                    "2026-12-10T00:00:00+00:00",
                    "{}",
                ),
            )
        snapshot = http.get(f"/api/jobs/{IDENTITY}/stop").json()
        assert snapshot["can_request_stop"] is False
        assert snapshot["request_state"] == "unavailable"
        assert http.post(f"/api/jobs/{IDENTITY}/stop", json={}).status_code == 409
        assert http.post(f"/api/jobs/{IDENTITY}/stop", json={"resume": True}).status_code == 422
        assert http.get(f"/api/jobs/{'f' * 32}/stop").status_code == 404
        assert not (tmp_path / IDENTITY).exists()


def test_accepted_request_replacement_is_not_used_as_stop_evidence(tmp_path):
    controller = OfflineStopController(IDENTITY, tmp_path / "stop-request.json")
    controller.request()
    path = tmp_path / "stop-request.json"
    changed = path.read_bytes() + b" "
    path.write_bytes(changed)
    with pytest.raises(StopPersistenceError, match="changed"):
        run_episode(
            tmp_path / "run",
            RunConfig(max_steps=2),
            runtime=RuntimeConfig(),
            stop_controller=controller,
        )
    assert path.read_bytes() == changed
    assert not (tmp_path / "run/manifest.json").exists()


def test_failed_mkdir_does_not_reopen_successful_queued_cancel(tmp_path, monkeypatch):
    manager = Workbench(tmp_path)
    manager.executor.shutdown(wait=True)
    with manager.db() as db:
        db.execute(
            "INSERT INTO jobs VALUES (?,?,?, ?,?,NULL,NULL)",
            (
                IDENTITY,
                "run",
                "queued",
                "2026-12-10T00:00:00+00:00",
                "{}",
            ),
        )
    directory = tmp_path / IDENTITY
    directory.mkdir()
    (directory / "keep.txt").write_bytes(b"existing bytes remain")
    original_db = manager.db
    cancellation = []

    @contextmanager
    def cancel_after_directory_failure():
        try:
            with original_db() as db:
                yield db
        except FileExistsError:
            # Exactly the interval after the claim transaction exits and before
            # execute records its error. The old draft rolled back to queued.
            cancellation.append(manager.job(IDENTITY)["state"])
            try:
                manager.cancel(IDENTITY)
                cancellation.append("cancelled")
            except Conflict:
                cancellation.append("refused")
            raise

    monkeypatch.setattr(manager, "db", cancel_after_directory_failure)
    try:
        manager.execute(IDENTITY)
        assert cancellation == ["running", "refused"]
        assert manager.job(IDENTITY)["state"] == "error"
        assert (directory / "keep.txt").read_bytes() == b"existing bytes remain"
    finally:
        manager.close()


def test_gate_outside_exception_wins_against_previously_loaded_http_reference(
    tmp_path, monkeypatch
):
    detector_entered, fail_detector = threading.Event(), threading.Event()
    request_loaded, continue_request = threading.Event(), threading.Event()
    error_committed, finish_worker = threading.Event(), threading.Event()
    original_request = OfflineStopController.request

    def failing_detector(*_):
        detector_entered.set()
        assert fail_detector.wait(10)
        raise RuntimeError("authored model constructor failure")

    def delayed_request(self):
        # Workbench has already read running and retained the exact controller.
        request_loaded.set()
        assert continue_request.wait(10)
        return original_request(self)

    monkeypatch.setattr(Workbench, "detector", failing_detector)
    monkeypatch.setattr(OfflineStopController, "request", delayed_request)
    app = create_app(tmp_path)
    with TestClient(app, base_url=ORIGIN) as http, ThreadPoolExecutor(max_workers=1) as requests:
        manager = app.state.manager
        original_db = manager.db

        @contextmanager
        def pause_after_error_commit():
            error_write = []
            with original_db() as db:
                db.set_trace_callback(
                    lambda sql: (
                        error_write.append(sql) if "UPDATE jobs SET state='error'" in sql else None
                    )
                )
                yield db
            if error_write:
                error_committed.set()
                assert finish_worker.wait(10)

        monkeypatch.setattr(manager, "db", pause_after_error_commit)
        try:
            identity = http.post(
                "/api/jobs",
                json={
                    "kind": "run",
                    "job": "assassin",
                    "max_steps": 2,
                },
            ).json()["id"]
            assert detector_entered.wait(10)
            pending = requests.submit(http.post, f"/api/jobs/{identity}/stop", json={})
            assert request_loaded.wait(10)
            fail_detector.set()
            assert error_committed.wait(10)
            # The worker is deliberately held before finally. Error must have
            # closed the gate before the database terminal became observable.
            continue_request.set()
            refused = pending.result(10)
            assert refused.status_code == 409, refused.text
            assert not (tmp_path / identity / "stop-request.json").exists()
            assert manager.job(identity)["state"] == "error"
        finally:
            fail_detector.set()
            continue_request.set()
            finish_worker.set()


def test_unexpected_persistence_exception_still_closes_dispatch(tmp_path, monkeypatch):
    controller = OfflineStopController(IDENTITY, tmp_path / "stop-request.json")

    def broken(*_):
        raise RuntimeError("authored unexpected persistence exception")

    monkeypatch.setattr(stopping, "_write_request", broken)
    with pytest.raises(StopPersistenceError):
        controller.request()
    with pytest.raises(StopPersistenceError):
        with controller.action_boundary():
            raise AssertionError("closed gate permitted another action")


@pytest.mark.parametrize(
    "missing",
    [
        "all_but_sequence_and_hash",
        "observation",
        "decision.action",
        "execution.applied_action",
        "runtime",
        "runtime.belief",
        "runtime.decision",
        "runtime.state",
        "runtime.receipt",
        "runtime.decision.action",
    ],
)
def test_resealed_partial_trace_cannot_claim_a_complete_stop(tmp_path, missing):
    _stopped(tmp_path / "job", 2)
    run = tmp_path / "job/run"
    rows = [json.loads(line) for line in (run / "trace.jsonl").read_bytes().splitlines()]
    if missing == "all_but_sequence_and_hash":
        rows[0] = {key: rows[0][key] for key in ("sequence", "after_state_sha256")}
    else:
        target = rows[0]
        *parents, key = missing.split(".")
        for name in parents:
            target = target[name]
        target.pop(key)
    (run / "trace.jsonl").write_bytes(b"".join(lab.canonical(row) + b"\n" for row in rows))
    _rehash(run)
    manifest = json.loads((run / "manifest.json").read_bytes())
    summary = json.loads((run / "summary.json").read_bytes())
    for operation in (
        lambda: stopping.load_stop_evidence(run, manifest, summary),
        lambda: capture_saved_run(run, IDENTITY, None),
        lambda: verify_run(run),
        lambda: verify_perception(run),
        lambda: export_failure_bundle(run, tmp_path / "bad-bundle"),
    ):
        with pytest.raises(ValueError, match="offline stop"):
            operation()


@pytest.mark.parametrize("fault", ["none", "duplicate_frames"])
def test_stop_keeps_nondefault_bindings_duplicate_frames_and_nullable_runtime(tmp_path, fault):
    controller = OfflineStopController(IDENTITY, tmp_path / "stop-request.json")
    profile = InputBindingProfile.from_key_map("authored-stop-test-role", {"J": "普通攻击"})

    def stop_after_row(row):
        if row["sequence"] == 21:
            controller.request()

    summary = lab._execute_episode(
        tmp_path / "run",
        RunConfig(max_steps=30, record_stride=8, fault=fault),
        runtime=RuntimeConfig(),
        stop_controller=controller,
        trace_consumer=stop_after_row,
        input_profile=profile,
        input_confirmation=confirm_input_profile(profile, "live_window_manual_comparison"),
    )
    assert (summary["status"], summary["steps"]) == ("stopped", 22)
    rows = [json.loads(line) for line in (tmp_path / "run/trace.jsonl").read_bytes().splitlines()]
    assert all("input_dispatch" in row["execution"] for row in rows)
    assert any(row["execution"]["input_dispatch"] is None for row in rows)
    if fault == "duplicate_frames":
        assert summary["perception_evidence"]["terminal"]["observation"]["sequence"] == 19
        assert any(
            row["runtime"]["dispatch"] is None and row["runtime"]["receipt"] is None for row in rows
        )
    assert capture_saved_run(tmp_path / "run", IDENTITY, None).receipt["trace"]["rows"] == 22
    assert verify_run(tmp_path / "run")["steps_replayed"] == 22
    assert verify_perception(tmp_path / "run")["belief_frames_recomputed"] == 23
    assert export_failure_bundle(tmp_path / "run", tmp_path / "bundle", reinfer=True)["verified"]
