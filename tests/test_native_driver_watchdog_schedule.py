"""Deterministic scheduling at the native diagnostic's completion boundary."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import observe_native_driver as observer

HELPER = Path(observer.__file__).absolute()


@pytest.fixture
def scheduled_lifecycle(tmp_path, monkeypatch):
    """Run real lifecycle publication with only the clock and C timer replaced."""
    clock = SimpleNamespace(now=90.0)
    calls, callbacks, lifecycles = [], [], []

    def schedule(delay, *, repeat, file, exit):
        # This is a diagnostic, never a repeating timer or process-exit action.
        assert repeat is False and exit is False
        assert os.fstat(file).st_size == 0
        calls.append({"at": clock.now, "delay": delay, "file": file})

    monkeypatch.setattr(
        observer,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock.now,
            monotonic_ns=lambda: int(clock.now * 1_000_000_000),
            time_ns=time.time_ns,
        ),
    )
    monkeypatch.setattr(observer, "faulthandler", SimpleNamespace(dump_traceback_later=schedule))
    monkeypatch.setattr(
        observer, "atexit", SimpleNamespace(register=lambda *args: callbacks.append(args))
    )
    monkeypatch.setattr(observer, "_live_diagnostics", [])

    def create(*, total_trace=100.0):
        configuration = {
            "directory": str(tmp_path),
            "nonce": "0" * 64,
            "driver": observer.descriptor(HELPER, observer.MAX_SOURCE_BYTES),
            "trace_delay": 5.0,
        }
        if total_trace is not None:
            configuration["total_trace_monotonic"] = total_trace
        monkeypatch.setenv(observer.ENVIRONMENT, json.dumps(configuration))
        lifecycle = observer.Lifecycle.from_environment(HELPER)
        lifecycles.append(lifecycle)
        return lifecycle

    yield SimpleNamespace(clock=clock, calls=calls, callbacks=callbacks, create=create)
    for lifecycle in lifecycles:
        # The real subprocess owns this descriptor until process exit. Only the
        # fake timer fixture releases it; no native diagnostic runs in this process.
        os.close(lifecycle.trace_fd)


@pytest.mark.parametrize("post_verify_at", [95.0, 99.5, 100.0, 101.0])
def test_post_verify_preserves_an_existing_earlier_or_elapsed_watchdog(
    scheduled_lifecycle, post_verify_at
):
    scenario = scheduled_lifecycle
    lifecycle = scenario.create()
    initial = scenario.calls.copy()
    assert [(row["at"], row["delay"]) for row in initial] == [(90.0, 10.0)]

    scenario.clock.now = post_verify_at
    lifecycle.mark("post_verify")

    # Replacing an already earlier watchdog can postpone its pending dump;
    # replacing an elapsed watchdog creates the shutdown-adjacent duplicate.
    assert scenario.calls == initial
    lifecycle.mark("main_returning")
    callback, stage = scenario.callbacks[0]
    callback(stage)
    assert scenario.calls == initial
    assert os.fstat(lifecycle.trace_fd).st_size == 0
    assert [
        json.loads((lifecycle.directory / f"stage-{number:04d}.json").read_bytes())["stage"]
        for number in range(1, 5)
    ] == ["main_started", "post_verify", "main_returning", "atexit_reached"]


def test_an_earlier_post_verify_watchdog_retains_the_same_open_descriptor(scheduled_lifecycle):
    scenario = scheduled_lifecycle
    lifecycle = scenario.create()
    scenario.clock.now = 94.0

    lifecycle.mark("post_verify")
    assert [(row["at"], row["delay"]) for row in scenario.calls] == [
        (90.0, 10.0),
        (94.0, 5.0),
    ]
    assert all(row["file"] == lifecycle.trace_fd for row in scenario.calls)
    lifecycle.mark("main_returning")
    callback, stage = scenario.callbacks[0]
    callback(stage)
    assert len(scenario.calls) == 2
    assert os.fstat(lifecycle.trace_fd).st_size == 0


def test_legacy_configuration_arms_once_after_post_verify(scheduled_lifecycle):
    scenario = scheduled_lifecycle
    lifecycle = scenario.create(total_trace=None)
    assert scenario.calls == []
    scenario.clock.now = 101.0

    lifecycle.mark("post_verify")
    assert [(row["at"], row["delay"]) for row in scenario.calls] == [(101.0, 5.0)]
    lifecycle.mark("main_returning")
    callback, stage = scenario.callbacks[0]
    callback(stage)
    assert len(scenario.calls) == 1
    assert os.fstat(lifecycle.trace_fd).st_size == 0


def test_late_initialization_keeps_its_original_pending_diagnostic(scheduled_lifecycle):
    scenario = scheduled_lifecycle
    scenario.clock.now = 101.0
    lifecycle = scenario.create()
    initial = scenario.calls.copy()
    assert [(row["at"], row["delay"]) for row in initial] == [(101.0, 0.001)]

    scenario.clock.now = 102.0
    lifecycle.mark("post_verify")

    assert scenario.calls == initial
