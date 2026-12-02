"""Use the practice window's normal takeover, confirmation and new-route controls."""

import json
import os
import sys
from datetime import datetime
from unittest.mock import Mock

import pytest

from maple_vision.owned_route_playback import verify_route_playback


@pytest.mark.skipif(
    sys.platform != "win32" and not os.environ.get("DISPLAY"),
    reason="requires a mapped toolkit display",
)
def test_player_can_start_a_fresh_route_after_manual_handoff_in_same_second(tmp_path, monkeypatch):
    import tkinter as tk
    from tkinter import ttk

    from maple_vision.owned_window import OwnedWindow

    # Directory selection and wall time are fixed. The widgets, event loop and executor are real.
    monkeypatch.setattr("tkinter.filedialog.askdirectory", lambda **kwargs: str(tmp_path))
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 1, 2, 3, 4, 5)
    monkeypatch.setattr("maple_vision.owned_window.datetime", clock)
    root = tk.Tk()
    try:
        app = OwnedWindow(root)
        root.update()
        root.focus_force()
        app.confirm_button.invoke()
        app.route_button.invoke()
        first = app._route_output
        assert first is not None and app._route_active
        app.takeover_button.invoke()

        trace = (first / "trace.jsonl").read_bytes()
        summary = json.loads((first / "summary.json").read_bytes())
        assert summary["status"] == "taken_over" and summary["reason"] == "manual_takeover"
        assert summary["executed_steps"] == len(trace.splitlines()) > 0
        assert app._route_timer is None and app.session.held_key is None

        # An independent, player-operated fixture can take focus and finish its own work.
        peer = tk.Toplevel(root)
        done = tk.BooleanVar(peer)
        button = ttk.Checkbutton(peer, text="已自行处理", variable=done)
        button.pack()
        root.update()
        peer.focus_force()
        button.invoke()
        assert done.get()
        peer.destroy()
        root.focus_force()
        settled = tk.BooleanVar(root)
        root.after(app.route_playback_interval_ms * 3, lambda: settled.set(True))
        root.wait_variable(settled)
        assert app.session.state == "paused"
        assert app.arm_button.instate(["disabled"]) and app.route_button.instate(["disabled"])
        assert (first / "trace.jsonl").read_bytes() == trace

        app.confirm_button.invoke()
        assert app.session.state == "confirmed" and not app._route_active
        assert app.route_button.instate(["!disabled"]) and app.arm_button.instate(["!disabled"])
        assert list(tmp_path.iterdir()) == [first]
        app.route_button.invoke()
        second = app._route_output
        assert app._route_active and second is not None and second != first
        app.takeover_button.invoke()
        assert verify_route_playback(first)["status"] == "taken_over"
        assert verify_route_playback(second)["status"] == "taken_over"
        second_attempt = json.loads((second / "attempt.json").read_bytes())
        assert second_attempt["attempt_id"] != summary["attempt_id"]
        assert (first / "trace.jsonl").read_bytes() == trace
        assert json.loads((first / "summary.json").read_bytes()) == summary
    finally:
        root.destroy()
