"""Headless contract tests; these are not native desktop qualification."""

from __future__ import annotations

import io
import json
import threading
import time
from dataclasses import replace

import pytest

from maple_vision.class_package import ClassPackage
from maple_vision.desktop_window import DesktopWindowSession, WindowIdentity
from maple_vision.map_pack import MapPack
from maple_vision.owned_desktop_loop import OwnedDesktopLoop
from maple_vision.owned_desktop_protocol import MAX_FRAME_AGE_NS, PROTOCOL
from maple_vision.scene import SceneRenderer
from maple_vision.sim_types import SimAction
from maple_vision.simulation import Simulator

IDENTITY = WindowIdentity(41, 9001, 19, 123456, "OwnedFixture", "owned", (0, 0, 320, 192), 96)


class AuthoredImageSource:
    def __init__(self, configuration):
        maps = MapPack.from_manifest(configuration["map_pack"])
        package = ClassPackage.from_manifest(configuration["class_package"])
        self.simulator = Simulator(
            seed=17,
            job=package.class_id,
            map_id="drill_forest_1",
            map_pack=maps,
            class_package=package,
        )
        self.renderer = SceneRenderer(map_pack=maps)
        self.identity = IDENTITY
        self.foreground = IDENTITY.handle
        self.delay = 0

    def list_windows(self):
        return (self.identity,)

    def describe(self, handle):
        return self.identity if handle == self.identity.handle else None

    def foreground_handle(self):
        return self.foreground

    def capture(self, identity):
        assert identity == self.identity
        image = self.renderer.render(self.simulator.snapshot()).to_image()
        if self.delay:
            time.sleep(self.delay)
        return image


class FakeHeldChild:
    pid = IDENTITY.process_id

    def __init__(self):
        self.stdin = io.BytesIO()
        self.returncode = None

    def poll(self):
        return self.returncode


@pytest.fixture
def attempt(tmp_path, monkeypatch):
    loop = OwnedDesktopLoop(tmp_path / "attempt")
    source = AuthoredImageSource(loop._configuration)
    loop.backend = source
    loop.output.mkdir()
    (loop.output / "frames").mkdir()
    (loop.output / "trace.jsonl").touch()
    loop._commands = (loop.output / "commands.jsonl").open("xb")
    loop._started = True
    loop._ready_ns = time.monotonic_ns()
    loop._process = FakeHeldChild()
    loop.session = DesktopWindowSession(source, release_key=lambda _: None)
    loop.identity = loop.session.select(41)
    loop.session.confirm()

    def receive(_timeout):
        raw = loop.process.stdin.getvalue().splitlines()[-1]
        command = json.loads(raw)
        assert command["operation"] == "action"
        execution_ns = time.monotonic_ns()
        outcome = source.simulator.step(SimAction(**command["action"]))
        return {
            "protocol": PROTOCOL,
            "event": "receipt",
            **{
                key: command[key]
                for key in (
                    "run_id",
                    "nonce",
                    "generation",
                    "sequence",
                    "intent_id",
                    "frame_sequence",
                    "frame_rgb_sha256",
                )
            },
            "disposition": "applied" if outcome.accepted else "rejected",
            "reason": "applied" if outcome.accepted else "simulator_rejected",
            "execution_ns": execution_ns,
        }

    monkeypatch.setattr(loop, "_receive", receive)
    yield loop, source, receive
    loop._commands.close()


def commands(loop):
    return [
        item
        for line in loop.process.stdin.getvalue().splitlines()
        if (item := json.loads(line))["operation"] == "action"
    ]


def test_parent_real_task_pipeline_only_dispatches_moves_then_one_cast(attempt):
    loop, source, _ = attempt
    # The authored test source starts at the normal spawn, without prewalking.
    assert source.simulator.snapshot().sequence == 0
    results = []
    while loop.active:
        result = loop.step()
        if result is not None:
            results.append(result)
    assert loop._stop_reason == "cast_budget_reached", loop._errors
    issued = commands(loop)
    assert 1 <= sum(row["action"]["kind"] == "move" for row in issued) <= 40
    assert sum(row["action"]["kind"] == "cast" for row in issued) == 1
    assert all(row["disposition"] == "applied" for row in results)
    assert results[-1]["effect"]["status"] == "UNKNOWN"
    assert results[-1]["after_frame"] > results[-1]["before_frame"]
    assert any(row["effect"]["status"] == "SUCCESS" for row in results[:-1])
    assert loop.step() is None and len(commands(loop)) == len(issued)
    assert all(row["decision"]["intent"] == row["intent"] for row in results)


def test_slow_capture_is_stale_from_start_even_with_fresh_completion(attempt):
    loop, source, _ = attempt
    source.delay = 0.27
    assert loop.step() is None
    assert loop._stop_reason == "frame_stale"
    assert commands(loop) == []
    assert len(loop._frames) == 1
    frame = loop._frames[0]
    assert frame["captured_monotonic_ns"] - frame["capture_started_ns"] >= MAX_FRAME_AGE_NS


@pytest.mark.parametrize("change", ["mutate_pixels", "supersede", "replace_window"])
def test_dispatch_rechecks_actual_pixels_latest_frame_and_identity(attempt, monkeypatch, change):
    loop, source, _ = attempt
    dispatch = loop._runtime.scheduler.dispatch

    def race(intent, now_ms):
        result = dispatch(intent, now_ms)
        if change == "mutate_pixels":
            loop.session.latest_frame.image.putpixel((0, 0), (1, 2, 3))
        elif change == "supersede":
            loop.session.observe()
        else:
            source.identity = replace(IDENTITY, process_started_100ns=123457)
        return result

    monkeypatch.setattr(loop._runtime.scheduler, "dispatch", race)
    row = loop.step()
    assert row["disposition"] == "not_dispatched"
    assert commands(loop) == [] and not loop.active
    assert loop._stop_reason in {
        "frame_identity_changed",
        "frame_not_latest",
        "window_identity_changed",
    }


def test_lost_ack_after_actual_execution_is_unconfirmed_and_never_retried(attempt, monkeypatch):
    loop, source, receive = attempt

    def lost(timeout):
        receive(timeout)
        raise TimeoutError("fixture lost an already applied acknowledgement")

    monkeypatch.setattr(loop, "_receive", lost)
    row = loop.step()
    assert source.simulator.snapshot().sequence == 1
    assert row["disposition"] == "unconfirmed" and row["receipt"] is None
    assert loop._moves == 0 and loop._unconfirmed == 1
    assert len(commands(loop)) == 1
    loop.session.select(IDENTITY.handle)
    loop.session.confirm()
    assert loop.step() is None and len(commands(loop)) == 1
    with pytest.raises(ValueError, match="cannot start twice or resume"):
        loop.start()


def test_stop_reaches_pipe_while_action_receipt_is_blocked(attempt, monkeypatch):
    loop, _, receive = attempt
    waiting = threading.Event()
    release = threading.Event()

    def held(timeout):
        result = receive(timeout)
        waiting.set()
        assert release.wait(2)
        return result

    monkeypatch.setattr(loop, "_receive", held)
    worker = threading.Thread(target=loop.step)
    worker.start()
    assert waiting.wait(2)
    loop.stop("manual_takeover")
    assert not loop.active and worker.is_alive()
    assert json.loads(loop.process.stdin.getvalue().splitlines()[-1])["operation"] == "stop"
    release.set()
    worker.join(2)
    assert not worker.is_alive()
    assert loop._steps[0]["disposition"] == "applied"
    assert loop._steps[0]["after_frame"] is None
    assert len(commands(loop)) == 1 and loop.step() is None


def test_expired_action_at_write_boundary_does_not_deadlock_stop(attempt, monkeypatch):
    loop, _, _ = attempt
    send = loop._send_action

    def expire(command, row):
        loop._ready_ns = time.monotonic_ns() - 10_000_000_000
        send(command, row)

    monkeypatch.setattr(loop, "_send_action", expire)
    worker = threading.Thread(target=loop.step, daemon=True)
    worker.start()
    worker.join(2)
    assert not worker.is_alive()
    assert loop._stop_reason == "run_deadline"
    assert commands(loop) == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("sequence", True),
        ("generation", True),
        ("frame_rgb_sha256", "0" * 64),
        ("execution_ns", -1),
        ("disposition", "success"),
    ],
)
def test_bad_ack_stays_unconfirmed_after_single_command(attempt, monkeypatch, field, value):
    loop, _, receive = attempt

    def altered(timeout):
        result = receive(timeout)
        result[field] = value
        return result

    monkeypatch.setattr(loop, "_receive", altered)
    row = loop.step()
    assert row["disposition"] == "unconfirmed"
    assert row["receipt"][field] == value
    assert loop._unconfirmed == 1 and loop._moves == 0
    assert len(commands(loop)) == 1 and loop.step() is None


def test_mutating_returned_step_does_not_rewrite_retained_trace(attempt):
    loop, _, _ = attempt
    row = loop.step()
    original = loop._steps[0]["intent"]["action"]["direction"]
    row["intent"]["action"]["direction"] = -original
    assert loop._steps[0]["intent"]["action"]["direction"] == original
    saved = json.loads((loop.output / "trace.jsonl").read_text().splitlines()[0])
    assert saved == loop._steps[0]


def test_stop_during_first_frame_hold_does_not_sample_or_dispatch(attempt, monkeypatch):
    loop, _, _ = attempt
    loop._first_capture_not_before_ns = time.monotonic_ns() + 1_500_000_000

    def interrupt(seconds):
        assert 0 < seconds <= 1.5 and loop._capture_attempts == 0
        loop.stop("manual_takeover")
        return True

    monkeypatch.setattr(loop._stop_event, "wait", interrupt)
    assert loop.step() is None
    assert loop._stop_reason == "manual_takeover" and loop._capture_attempts == 0
    assert not loop._frames and not commands(loop)


def test_first_frame_hold_precedes_freshness_and_does_not_retry_bad_crop(attempt, monkeypatch):
    loop, source, _ = attempt
    original = source.capture
    waited = []

    def wait(seconds):
        assert 0 < seconds <= 1.5 and not loop._capture_attempts
        waited.append(seconds)
        loop._first_capture_not_before_ns = time.monotonic_ns()
        return False

    def shifted(identity):
        assert len(waited) == 1
        return original(identity).crop((-24, -32, 296, 160))

    loop._first_capture_not_before_ns = time.monotonic_ns() + 1_500_000_000
    monkeypatch.setattr(loop._stop_event, "wait", wait)
    monkeypatch.setattr(source, "capture", shifted)
    step = loop.step()
    assert step["disposition"] == "not_dispatched"
    assert step["failure_reason"] == "unknown_observation"
    assert step["before_frame"] == 0 and step["after_frame"] is None
    assert loop._stop_reason == "observation_unavailable" and loop.step() is None
    assert loop._capture_attempts == len(loop._frames) == 1 and not commands(loop)
    assert (loop.output / "frames/000000.png").is_file()


@pytest.mark.parametrize("failure", ["none", "enter", "body", "restore"])
def test_per_monitor_context_is_thread_local_and_restored_on_error(monkeypatch, failure):
    import ctypes
    from types import SimpleNamespace

    from maple_vision import desktop_window as desktop

    calls = []
    previous = 0x100000001 if ctypes.sizeof(ctypes.c_void_p) == 8 else 123

    def switch(value):
        calls.append(value)
        if (failure == "enter" and len(calls) == 1) or (failure == "restore" and len(calls) == 2):
            return None
        return previous

    def library(name, use_last_error):
        assert name == "user32" and use_last_error
        return SimpleNamespace(SetThreadDpiAwarenessContext=switch)

    monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes, "WinDLL", library, raising=False)

    def run():
        with desktop.physical_desktop_pixels():
            assert switch.restype is ctypes.c_void_p and switch.argtypes == [ctypes.c_void_p]
            assert calls == [-3] and failure != "enter"
            if failure == "body":
                raise ValueError("capture failed")

    if failure == "none":
        run()
    else:
        with pytest.raises(ValueError if failure == "body" else OSError):
            run()
    assert calls == ([-3] if failure == "enter" else [-3, previous])
