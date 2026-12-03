"""Independent regressions for transport claims and concurrent finalization."""

from __future__ import annotations

import io
import json
import threading
import time

import pytest

import maple_vision.owned_desktop_loop as parent
from maple_vision.owned_desktop_protocol import MAX_FRAME_AGE_NS, PROTOCOL, canonical


class ShortPipe(io.BytesIO):
    def __init__(self):
        super().__init__()
        self.calls = 0

    def write(self, data):
        self.calls += 1
        part = data[: len(data) // 2]
        super().write(part)
        return len(part)


class HeldChild:
    pid = 123456
    stdout = None

    def __init__(self, stdin):
        self.stdin = stdin
        self.returncode = None

    def poll(self):
        return self.returncode


def action(loop):
    now = time.monotonic_ns()
    return {
        "operation": "action",
        **{key: loop._configuration[key] for key in ("run_id", "nonce", "generation")},
        "sequence": 1,
        "intent_id": "review-1",
        "frame_sequence": 0,
        "frame_rgb_sha256": "a" * 64,
        "capture_started_ns": now,
        "deadline_ns": now + MAX_FRAME_AGE_NS,
        "action": {"kind": "move", "direction": 1, "skill": "basic", "target": ""},
    }


def test_partial_action_write_never_claims_complete_delivery_or_retries(tmp_path):
    loop = parent.OwnedDesktopLoop(tmp_path / "attempt")
    pipe = ShortPipe()
    loop._process = HeldChild(pipe)
    loop._ready_ns = time.monotonic_ns()
    loop._commands = io.BytesIO()
    command = action(loop)
    step = {"write_attempted": False, "written": False}
    try:
        loop._send_action(command, step)
    except (OSError, RuntimeError, ValueError):
        pass
    else:
        pytest.fail("a short raw pipe write was reported as a complete action")
    assert step["write_attempted"] is True
    assert step["written"] is False
    assert pipe.calls == 1, "a partial action must never be resent"
    assert loop._command_sequence == 1


def test_partial_stop_write_is_not_a_sent_stop_receipt(tmp_path):
    loop = parent.OwnedDesktopLoop(tmp_path / "attempt")
    pipe = ShortPipe()
    loop._process = HeldChild(pipe)
    loop._ready_ns = time.monotonic_ns()
    loop._commands = io.BytesIO()
    loop.stop("manual_takeover")
    assert loop.active is False
    assert loop._stop_reason == "manual_takeover"
    assert loop._stop_sent is False
    assert any(error.startswith("stop_write:") for error in loop._errors)
    assert pipe.calls == 1


def test_applied_receipt_cannot_claim_a_simulator_rejection(tmp_path):
    loop = parent.OwnedDesktopLoop(tmp_path / "attempt")
    command = action(loop)
    receipt = {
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
        "disposition": "applied",
        "reason": "simulator_rejected",
        "execution_ns": time.monotonic_ns(),
    }
    with pytest.raises(ValueError):
        loop._validate_receipt(receipt, command, time.monotonic_ns())


class ObservedLock:
    def __init__(self):
        self.lock = threading.Lock()
        self.second_waiting = threading.Event()
        self.calls = 0

    def acquire(self, *args, **kwargs):
        self.calls += 1
        if self.calls == 2:
            self.second_waiting.set()
        return self.lock.acquire(*args, **kwargs)

    def release(self):
        self.lock.release()


def test_concurrent_close_returns_the_one_actual_sealed_summary(tmp_path, monkeypatch):
    import maple_vision.owned_desktop_evidence as evidence

    loop = parent.OwnedDesktopLoop(tmp_path / "attempt")
    loop.output.mkdir()
    loop._started = True
    loop._owns_output = True
    gate = ObservedLock()
    loop._step_lock = gate
    child = HeldChild(io.BytesIO())
    child.returncode = 0
    loop._process = child
    entered_wait = threading.Event()
    release_wait = threading.Event()
    calls = []

    def wait(*, timeout):
        entered_wait.set()
        assert release_wait.wait(timeout), "test never released the held child wait"
        return 0

    child.wait = wait
    source = {"schema_version": 1, "files": []}
    loop._sources = source
    monkeypatch.setattr(parent, "_source_identity", lambda: source)

    def seal(output, summary):
        calls.append(summary)
        # Preserve the real sealer's create-once property without fabricating
        # native execution evidence for this concurrency-only test.
        with (output / "review-finalization.json").open("xb") as stream:
            stream.write(canonical(summary))
        return json.loads(canonical(summary))

    monkeypatch.setattr(evidence, "seal_owned_desktop_loop", seal)
    results = []
    errors = []

    def close():
        try:
            results.append(loop.close())
        except Exception as exc:
            errors.append(exc)

    first = threading.Thread(target=close)
    second = threading.Thread(target=close)
    first.start()
    try:
        assert entered_wait.wait(1)
        second.start()
        assert gate.second_waiting.wait(1), "second close never reached the actual lock"
    finally:
        release_wait.set()
        first.join(2)
        if second.ident is not None:
            second.join(2)
    assert not first.is_alive() and not second.is_alive()
    assert errors == []
    assert len(calls) == 1
    assert len(results) == 2 and results[0] == results[1]


def test_failed_start_does_not_adopt_or_finalize_an_existing_directory(tmp_path):
    output = tmp_path / "existing"
    output.mkdir()
    (output / "summary.json").write_bytes(b"original summary bytes\n")
    (output / "unknown.bin").write_bytes(b"original unowned bytes\x00")
    before = {path.name: path.read_bytes() for path in output.iterdir()}
    loop = parent.OwnedDesktopLoop(output)
    with pytest.raises(FileExistsError):
        loop.start()
    with pytest.raises(ValueError):
        loop.close()
    assert loop.process is None
    assert {path.name: path.read_bytes() for path in output.iterdir()} == before
