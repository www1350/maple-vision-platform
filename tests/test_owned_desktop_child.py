"""Independently exercise admission, cancellation and truth-free pipe receipts."""

import os
import queue
import threading
from copy import deepcopy
from types import SimpleNamespace

import pytest

from maple_vision.owned_desktop_child import (
    ChildCommandGate,
    ChildExecutionOutcome,
    _ExecutionDenied,
    _latch_window_event,
    _read_commands,
)
from maple_vision.owned_desktop_protocol import (
    MAX_FRAME_AGE_NS,
    MAX_LINE_BYTES,
    MAX_MOVES,
    MAX_RUN_NS,
    canonical,
    make_configuration,
)

READY = 1_000_000_000


@pytest.fixture
def configuration():
    return make_configuration("a" * 32, "b" * 64)


def command(configuration, *, sequence=1, frame=0, kind="move", now=READY + 1):
    return {
        "operation": "action",
        **{name: configuration[name] for name in ("run_id", "nonce", "generation")},
        "sequence": sequence,
        "intent_id": f"intent-{sequence}",
        "frame_sequence": frame,
        "frame_rgb_sha256": "c" * 64,
        "capture_started_ns": now,
        "deadline_ns": now + MAX_FRAME_AGE_NS,
        "action": {
            "kind": kind,
            "direction": 1,
            "skill": "lucky_seven" if kind == "cast" else "basic",
            "target": "",
        },
    }


def stop_command(configuration):
    return {
        "operation": "stop",
        **{name: configuration[name] for name in ("run_id", "nonce", "generation")},
        "reason": "manual_stop",
    }


def execute(gate, value, applied, *, now=READY + 10, window_reason=None):
    def apply(row):
        applied.append(row)
        return ChildExecutionOutcome(True, now, "applied")

    return gate.execute(
        value,
        clock=lambda: now,
        window_check=lambda: window_reason,
        apply=apply,
    )


def test_child_admits_fresh_distinct_frames_and_emits_no_truth(configuration):
    gate = ChildCommandGate(configuration, READY)
    applied = []
    move = execute(gate, command(configuration), applied)
    cast = execute(gate, command(configuration, sequence=2, frame=2, kind="cast"), applied)
    assert [row["action"]["kind"] for row in applied] == ["move", "cast"]
    assert move["disposition"] == cast["disposition"] == "applied"
    assert set(cast) == {
        "protocol",
        "event",
        "run_id",
        "nonce",
        "generation",
        "sequence",
        "intent_id",
        "frame_sequence",
        "frame_rgb_sha256",
        "disposition",
        "reason",
        "execution_ns",
    }
    assert "snapshot" not in canonical(cast).decode()
    assert gate.stopped.is_set() is False


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"sequence": 2}, "command_sequence_reused"),
        ({"capture_started_ns": READY - 1}, "frame_precedes_ready"),
        ({"capture_started_ns": READY + 20}, "frame_stale"),
        ({"deadline_ns": READY + 5}, "action_deadline"),
    ],
)
def test_child_rejects_wrong_action_order_or_clock(configuration, change, reason):
    gate = ChildCommandGate(configuration, READY)
    value = command(configuration)
    value.update(change)
    if change.get("capture_started_ns") == READY - 1:
        value["deadline_ns"] = READY - 1 + MAX_FRAME_AGE_NS
    applied = []
    reply = execute(gate, value, applied)
    assert applied == []
    assert reply["disposition"] == "rejected"
    assert reply["reason"] == reason
    assert gate.reason == reason


@pytest.mark.parametrize("overrun", [0, 1])
def test_blocked_capture_cannot_refresh_its_age_on_return(configuration, overrun):
    gate = ChildCommandGate(configuration, READY)
    value = command(configuration)
    applied = []
    reply = execute(
        gate, value, applied, now=value["capture_started_ns"] + MAX_FRAME_AGE_NS + overrun
    )
    assert reply["reason"] == "frame_stale"
    assert applied == []


@pytest.mark.parametrize("elapsed", [-1, MAX_RUN_NS, MAX_RUN_NS + 1])
def test_child_run_clock_is_bounded(configuration, elapsed):
    gate = ChildCommandGate(configuration, READY)
    applied = []
    reply = execute(gate, command(configuration), applied, now=READY + elapsed)
    assert reply["reason"] == "run_deadline"
    assert applied == []


@pytest.mark.parametrize("reason", ["focus_lost", "window_identity_changed"])
def test_actual_window_failure_latches_and_focus_return_cannot_resume(configuration, reason):
    gate = ChildCommandGate(configuration, READY)
    applied = []
    value = command(configuration)
    assert execute(gate, value, applied, window_reason=reason)["reason"] == reason
    assert execute(gate, value, applied)["reason"] == reason
    assert applied == []


def test_stop_during_window_recheck_prevents_admission(configuration):
    gate = ChildCommandGate(configuration, READY)
    applied = []

    def check():
        gate.stop("manual_stop")
        return None

    result = gate.execute(
        command(configuration),
        clock=lambda: READY + 10,
        window_check=check,
        apply=lambda row: applied.append(row) is None,
    )
    assert result["reason"] == "manual_stop"
    assert applied == []


@pytest.mark.parametrize("mutation", ["same_command", "same_intent", "same_frame", "old_frame"])
def test_executed_command_with_lost_ack_never_executes_twice(configuration, mutation):
    gate = ChildCommandGate(configuration, READY)
    applied = []
    first = command(configuration, frame=4, kind="cast")
    execute(gate, first, applied)  # Deliberately discard the acknowledgement.
    second = command(configuration, sequence=2, frame=5, kind="cast")
    expected = "cast_budget"
    if mutation == "same_command":
        second = first
        expected = "command_sequence_reused"
    elif mutation == "same_intent":
        second["intent_id"] = first["intent_id"]
        expected = "intent_reused"
    elif mutation == "same_frame":
        second["frame_sequence"] = 4
        expected = "frame_not_new"
    else:
        second["frame_sequence"] = 3
        expected = "frame_not_new"
    result = execute(gate, second, applied)
    assert result["reason"] == expected
    assert len(applied) == 1


def test_cast_budget_applies_even_with_fresh_intent_and_frame(configuration):
    gate = ChildCommandGate(configuration, READY)
    applied = []
    execute(gate, command(configuration, kind="cast"), applied)
    denied = execute(gate, command(configuration, sequence=2, frame=2, kind="cast"), applied)
    assert denied["reason"] == "cast_budget"
    assert len(applied) == 1


def test_move_budget_cannot_be_extended_by_new_frames(configuration):
    gate = ChildCommandGate(configuration, READY)
    applied = []
    for index in range(MAX_MOVES):
        assert (
            execute(gate, command(configuration, sequence=index + 1, frame=index), applied)[
                "disposition"
            ]
            == "applied"
        )
    denied = execute(gate, command(configuration, sequence=MAX_MOVES + 1, frame=MAX_MOVES), applied)
    assert denied["reason"] == "move_budget"
    assert len(applied) == MAX_MOVES


@pytest.mark.parametrize(
    "change",
    [
        {"run_id": "d" * 32},
        {"nonce": "d" * 64},
        {"generation": True},
        {"sequence": True},
        {"frame_sequence": -1},
        {"frame_sequence": 60},
        {"intent_id": "bad\nintent"},
        {"unexpected": "state"},
        {"frame_rgb_sha256": "not-a-digest"},
        {"action": {"kind": "jump", "direction": 1, "skill": "basic", "target": ""}},
    ],
)
def test_malformed_or_wrong_capability_fails_closed(configuration, change):
    gate = ChildCommandGate(configuration, READY)
    value = command(configuration)
    value.update(change)
    applied = []
    with pytest.raises(ValueError):
        execute(gate, value, applied)
    assert gate.reason == "protocol_invalid"
    assert applied == []


def test_execution_exception_retains_uncertainty_and_blocks_next_action(configuration):
    gate = ChildCommandGate(configuration, READY)
    applied = []

    def fail_after_step(row):
        applied.append(row)
        raise RuntimeError("actual step returned but response path failed")

    with pytest.raises(RuntimeError, match="actual step"):
        gate.execute(
            command(configuration),
            clock=lambda: READY + 10,
            window_check=lambda: None,
            apply=fail_after_step,
        )
    assert gate.reason == "execution_unconfirmed"
    result = execute(gate, command(configuration, sequence=2, frame=2), applied)
    assert result["reason"] == "execution_unconfirmed"
    assert len(applied) == 1


def test_simulator_rejection_is_generic_and_does_not_retry(configuration):
    gate = ChildCommandGate(configuration, READY)
    reply = gate.execute(
        command(configuration),
        clock=lambda: READY + 10,
        window_check=lambda: None,
        apply=lambda _row: ChildExecutionOutcome(False, READY + 11, "simulator_rejected"),
    )
    assert reply["disposition"] == "rejected"
    assert reply["reason"] == gate.reason == "simulator_rejected"
    assert "events" not in reply and "accepted" not in reply


def test_receipt_binds_actual_call_clock_not_earlier_admission(configuration):
    gate = ChildCommandGate(configuration, READY)
    reply = gate.execute(
        command(configuration),
        clock=lambda: READY + 10,
        window_check=lambda: None,
        apply=lambda _row: ChildExecutionOutcome(True, READY + 33, "applied"),
    )
    assert reply["execution_ns"] == READY + 33


def test_last_guard_rejection_records_rejection_clock_without_execution(configuration):
    gate = ChildCommandGate(configuration, READY)

    def apply(_row):
        raise _ExecutionDenied("focus_lost", READY + 33)

    reply = gate.execute(
        command(configuration), clock=lambda: READY + 10, window_check=lambda: None, apply=apply
    )
    assert reply["execution_ns"] == READY + 33
    assert reply["disposition"] == "rejected"
    assert gate.reason == "focus_lost"


@pytest.mark.parametrize("timestamp", [READY + 9, READY + MAX_FRAME_AGE_NS + 1])
def test_invalid_execution_clock_is_unconfirmed_not_a_success(configuration, timestamp):
    gate = ChildCommandGate(configuration, READY)
    with pytest.raises(ValueError, match="actual-call"):
        gate.execute(
            command(configuration),
            clock=lambda: READY + 10,
            window_check=lambda: None,
            apply=lambda _row: ChildExecutionOutcome(True, timestamp, "applied"),
        )
    assert gate.reason == "execution_unconfirmed"


def _run_pipe(configuration, raw):
    gate = ChildCommandGate(configuration, READY)
    commands = queue.Queue(maxsize=1)
    read_fd, write_fd = os.pipe()
    reader = threading.Thread(target=_read_commands, args=(read_fd, gate, commands))
    reader.start()
    try:
        os.write(write_fd, raw)
    finally:
        os.close(write_fd)
    reader.join(2)
    os.close(read_fd)
    assert not reader.is_alive()
    return gate, commands


def test_stop_reader_bypasses_queued_action(configuration):
    raw = canonical(command(configuration)) + b"\n" + canonical(stop_command(configuration)) + b"\n"
    gate, commands = _run_pipe(configuration, raw)
    assert gate.reason == "manual_stop"
    assert commands.qsize() == 1
    applied = []
    assert execute(gate, commands.get_nowait(), applied)["disposition"] == "rejected"
    assert applied == []


def test_child_rejects_pipelining_while_execution_is_outstanding(configuration):
    gate = ChildCommandGate(configuration, READY)
    first = gate.receive_action(command(configuration))
    applied = []
    execute(gate, first, applied)
    with pytest.raises(ValueError, match="outstanding"):
        gate.receive_action(command(configuration, sequence=2, frame=2))
    assert gate.reason == "protocol_invalid"
    gate.execution_finished(1)
    with pytest.raises(ValueError, match="outstanding"):
        gate.receive_action(command(configuration, sequence=2, frame=2))
    assert len(applied) == 1


def test_finished_execution_releases_the_next_request_without_a_reply_race(configuration):
    gate = ChildCommandGate(configuration, READY)
    first = gate.receive_action(command(configuration))
    applied = []
    execute(gate, first, applied)
    gate.execution_finished(1)
    assert gate.receive_action(command(configuration, sequence=2, frame=2))["sequence"] == 2


def test_pipe_pipelining_latches_protocol_failure(configuration):
    raw = (
        canonical(command(configuration))
        + b"\n"
        + canonical(command(configuration, sequence=2, frame=2))
        + b"\n"
    )
    gate, commands = _run_pipe(configuration, raw)
    assert gate.reason == "protocol_invalid"
    assert commands.qsize() == 1


def test_parent_eof_is_terminal(configuration):
    gate, commands = _run_pipe(configuration, b"")
    assert gate.reason == "parent_eof"
    assert commands.empty()


@pytest.mark.parametrize(
    "raw",
    [
        b'{"operation":"stop","operation":"action"}\n',
        b'{"unfinished":',
        b"NaN\n",
        b"[]\n",
        b"x" * (MAX_LINE_BYTES + 1),
    ],
)
def test_pipe_rejects_duplicate_fields_truncation_nonfinite_and_overlong(configuration, raw):
    gate, commands = _run_pipe(configuration, raw)
    assert gate.reason == "protocol_invalid"
    assert commands.empty()


def test_stop_channel_is_live_while_action_is_in_flight(configuration):
    gate = ChildCommandGate(configuration, READY)
    commands = queue.Queue(maxsize=1)
    read_fd, write_fd = os.pipe()
    reader = threading.Thread(target=_read_commands, args=(read_fd, gate, commands))
    entered = threading.Event()
    release = threading.Event()
    replies = []
    applied = []

    def apply(row):
        applied.append(deepcopy(row))
        entered.set()
        assert release.wait(2), "test failed to release the actual in-flight callback"
        return ChildExecutionOutcome(True, READY + 11, "applied")

    def work():
        replies.append(
            gate.execute(
                command(configuration),
                clock=lambda: READY + 10,
                window_check=lambda: None,
                apply=apply,
            )
        )

    worker = threading.Thread(target=work)
    reader.start()
    worker.start()
    try:
        assert entered.wait(1)
        os.write(write_fd, canonical(stop_command(configuration)) + b"\n")
        assert gate.stopped.wait(1), "stop incorrectly waited for the action response"
        assert worker.is_alive()
        assert gate.reason == "manual_stop"
    finally:
        release.set()
        os.close(write_fd)
        worker.join(2)
        reader.join(2)
        os.close(read_fd)
    assert not worker.is_alive() and not reader.is_alive()
    # Its admission preceded stop, so report the actual prefix truthfully.
    assert replies[0]["disposition"] == "applied"
    assert (
        execute(gate, command(configuration, sequence=2, frame=2), applied)["reason"]
        == "manual_stop"
    )
    assert len(applied) == 1


def test_queued_top_level_blur_latches_even_when_native_focus_has_returned(configuration):
    gate = ChildCommandGate(configuration, READY)
    root = object()
    event = SimpleNamespace(widget=root)
    _latch_window_event(gate, root, event, kind="focus_out")
    applied = []
    # The current native focus check is healthy again. The actual earlier
    # top-level blur remains terminal rather than silently resuming execution.
    reply = execute(gate, command(configuration), applied, window_reason=None)
    assert reply["reason"] == "focus_lost"
    assert applied == []


@pytest.mark.parametrize("size", [(327, 192), (320, 193)])
def test_queued_top_level_resize_latches_after_size_returns(configuration, size):
    gate = ChildCommandGate(configuration, READY)
    root = object()
    changed = SimpleNamespace(widget=root, width=size[0], height=size[1])
    restored = SimpleNamespace(widget=root, width=320, height=192)
    _latch_window_event(gate, root, changed, kind="configure")
    _latch_window_event(gate, root, restored, kind="configure")
    assert gate.reason == "window_identity_changed"
    applied = []
    assert execute(gate, command(configuration), applied)["disposition"] == "rejected"
    assert applied == []


def test_initial_layout_and_internal_widget_events_do_not_latch(configuration):
    gate = ChildCommandGate(configuration, READY)
    root = object()
    own = SimpleNamespace(widget=root, width=320, height=192)
    nested = SimpleNamespace(widget=object(), width=1, height=1)
    _latch_window_event(None, root, own, kind="focus_out")
    _latch_window_event(gate, root, own, kind="configure")
    _latch_window_event(gate, root, nested, kind="focus_out")
    _latch_window_event(gate, root, nested, kind="configure")
    assert not gate.stopped.is_set()


def test_window_event_preserves_an_earlier_manual_stop(configuration):
    gate = ChildCommandGate(configuration, READY)
    gate.stop("manual_stop")
    root = object()
    _latch_window_event(gate, root, SimpleNamespace(widget=root), kind="focus_out")
    assert gate.reason == "manual_stop"
