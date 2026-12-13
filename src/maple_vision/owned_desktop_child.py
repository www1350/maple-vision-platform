"""Private, finite simulator child for the project's native desktop visual loop.

Only this newly created process owns a simulator and renderer. Its live protocol
exposes static identity and execution acknowledgements; simulator state is saved
to a separate oracle only after the window loop ends. No other process, window,
input device or network endpoint can be selected as an execution target.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import queue
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .desktop_window import physical_desktop_pixels
from .owned_desktop_protocol import (
    MAX_CASTS,
    MAX_CONFIGURATION_BYTES,
    MAX_FRAME_AGE_NS,
    MAX_LINE_BYTES,
    MAX_MOVES,
    MAX_RUN_NS,
    PROTOCOL,
    canonical,
    configuration_sha256,
    strict_json,
    validate_action_command,
    validate_configuration,
    validate_stop_command,
)


@dataclass(frozen=True)
class ChildExecutionOutcome:
    """Truth-free acknowledgement of the actual child-side call timestamp."""

    accepted: bool
    execution_ns: int
    reason: str

    def __post_init__(self) -> None:
        if (
            type(self.accepted) is not bool
            or type(self.execution_ns) is not int
            or self.execution_ns < 0
            or self.reason != ("applied" if self.accepted else "simulator_rejected")
        ):
            raise ValueError("invalid owned child execution outcome")


class _ExecutionDenied(Exception):
    """A final child-side guard rejected execution before simulator.step."""

    def __init__(self, reason: str, execution_ns: int):
        super().__init__(reason)
        self.execution_ns = execution_ns


class ChildCommandGate:
    """Admit a unique, current action before invoking the owned simulation.

    The dedicated pipe reader can latch a stop without waiting for execution or
    a response. Admission and stop ordering are serialized by a small lock that
    is never held across simulator work. An already admitted action cannot be
    undone; after a stop is latched no subsequent action can be admitted.
    """

    def __init__(self, configuration: object, ready_ns: int) -> None:
        self.configuration = validate_configuration(configuration)
        if type(ready_ns) is not int or ready_ns < 0:
            raise ValueError("invalid owned child start clock")
        self.ready_ns = ready_ns
        self.stopped = threading.Event()
        self._stop_lock = threading.Lock()
        self._reason: str | None = None
        self._sequence = 0
        self._frame_sequence = -1
        self._intent_ids: set[str] = set()
        self._moves = 0
        self._casts = 0
        self._pending_sequence: int | None = None

    @property
    def reason(self) -> str | None:
        with self._stop_lock:
            return self._reason

    def stop(self, reason: str) -> None:
        with self._stop_lock:
            if not self.stopped.is_set():
                self._reason = reason
                self.stopped.set()

    def receive_stop(self, value: object) -> None:
        request = validate_stop_command(value, self.configuration)
        self.stop(request["reason"])

    def receive_action(self, value: object) -> dict[str, Any]:
        command = validate_action_command(value, self.configuration)
        with self._stop_lock:
            if self.stopped.is_set() or self._pending_sequence is not None:
                if not self.stopped.is_set():
                    self._reason = "protocol_invalid"
                    self.stopped.set()
                raise ValueError("owned child accepts only one outstanding command")
            self._pending_sequence = command["sequence"]
        return command

    def execution_finished(self, sequence: int) -> None:
        with self._stop_lock:
            if self._pending_sequence != sequence:
                raise ValueError("owned response does not match its outstanding command")
            self._pending_sequence = None

    def check_live(self, now_ns: int, window_reason: str | None) -> None:
        if now_ns < self.ready_ns or now_ns - self.ready_ns >= MAX_RUN_NS:
            self.stop("run_deadline")
        elif window_reason is not None:
            self.stop(window_reason)

    def _receipt(
        self, command: dict[str, Any], disposition: str, reason: str, execution_ns: int
    ) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL,
            "event": "receipt",
            **{name: self.configuration[name] for name in ("run_id", "nonce", "generation")},
            **{
                name: command[name]
                for name in ("sequence", "intent_id", "frame_sequence", "frame_rgb_sha256")
            },
            "disposition": disposition,
            "reason": reason,
            "execution_ns": execution_ns,
        }

    def execute(
        self,
        value: object,
        *,
        clock: Callable[[], int],
        window_check: Callable[[], str | None],
        apply: Callable[[dict[str, Any]], ChildExecutionOutcome],
    ) -> dict[str, Any]:
        try:
            command = validate_action_command(value, self.configuration)
        except ValueError:
            self.stop("protocol_invalid")
            raise
        try:
            window_reason = window_check()
        except Exception:
            self.stop("window_check_failed")
            raise
        now_ns = clock()
        self.check_live(now_ns, window_reason)
        reason: str | None = None
        if command["sequence"] != self._sequence + 1:
            reason = "command_sequence_reused"
        elif command["intent_id"] in self._intent_ids:
            reason = "intent_reused"
        elif command["frame_sequence"] <= self._frame_sequence:
            reason = "frame_not_new"
        elif command["capture_started_ns"] < self.ready_ns:
            reason = "frame_precedes_ready"
        elif not 0 <= now_ns - command["capture_started_ns"] < MAX_FRAME_AGE_NS:
            reason = "frame_stale"
        elif now_ns >= command["deadline_ns"]:
            reason = "action_deadline"
        elif command["action"]["kind"] == "move" and self._moves >= MAX_MOVES:
            reason = "move_budget"
        elif command["action"]["kind"] == "cast" and self._casts >= MAX_CASTS:
            reason = "cast_budget"
        if reason is not None:
            self.stop(reason)
        # The admission point is before apply. A stop arriving during apply is
        # immediately latched and prevents the next admission; it cannot undo
        # an action that had already passed this point.
        with self._stop_lock:
            if self.stopped.is_set():
                return self._receipt(command, "rejected", self._reason or "stopped", now_ns)
            self._sequence = command["sequence"]
            self._frame_sequence = command["frame_sequence"]
            self._intent_ids.add(command["intent_id"])
            self._moves += int(command["action"]["kind"] == "move")
            self._casts += int(command["action"]["kind"] == "cast")
        try:
            outcome = apply(command)
            if (
                type(outcome) is not ChildExecutionOutcome
                or outcome.execution_ns < now_ns
                or outcome.execution_ns >= command["deadline_ns"]
                or not 0 <= outcome.execution_ns - command["capture_started_ns"] < MAX_FRAME_AGE_NS
                or not 0 <= outcome.execution_ns - self.ready_ns < MAX_RUN_NS
            ):
                raise ValueError("owned execution returned no valid actual-call acknowledgement")
        except _ExecutionDenied as exc:
            self.stop(str(exc))
            return self._receipt(command, "rejected", self.reason or "stopped", exc.execution_ns)
        except Exception:
            self.stop("execution_unconfirmed")
            raise
        if not outcome.accepted:
            self.stop("simulator_rejected")
        return self._receipt(
            command,
            "applied" if outcome.accepted else "rejected",
            outcome.reason,
            outcome.execution_ns,
        )


def _read_commands(
    descriptor: int,
    gate: ChildCommandGate,
    commands: queue.Queue[dict[str, Any]],
) -> None:
    """Use raw pipe reads so a blocked reader holds no buffered-stdin lock.

    A stop bypasses the GUI queue. There is no pipe-reader wait for an action
    acknowledgement, so stop/EOF remains effective during an in-flight call.
    """
    pending = b""
    try:
        while not gate.stopped.is_set():
            chunk = os.read(descriptor, MAX_LINE_BYTES + 1)
            if not chunk:
                if pending:
                    raise ValueError("owned command ended before its newline")
                gate.stop("parent_eof")
                return
            pending += chunk
            while b"\n" in pending:
                raw, pending = pending.split(b"\n", 1)
                if len(raw) + 1 > MAX_LINE_BYTES:
                    raise ValueError("owned command exceeds its byte bound")
                request = strict_json(raw)
                if type(request) is not dict:
                    raise ValueError("owned command must be an object")
                if request.get("operation") == "stop":
                    gate.receive_stop(request)
                    return
                command = gate.receive_action(request)
                commands.put_nowait(command)
            if len(pending) >= MAX_LINE_BYTES:
                raise ValueError("owned command exceeds its byte bound")
    except Exception:
        gate.stop("protocol_invalid")
        traceback.print_exc(file=sys.stderr)


def _read_configuration(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("owned child configuration must be a regular file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_CONFIGURATION_BYTES + 1)
    if len(raw) > MAX_CONFIGURATION_BYTES:
        raise ValueError("owned child configuration exceeds its bound")
    return validate_configuration(strict_json(raw))


def _latch_window_event(
    gate: ChildCommandGate | None, root: object, event: Any, *, kind: str
) -> None:
    """Preserve a top-level blur/resize even if the window already recovered."""
    if gate is None or getattr(event, "widget", None) is not root:
        return
    if kind == "focus_out":
        gate.stop("focus_lost")
    elif kind == "configure" and (
        getattr(event, "width", None),
        getattr(event, "height", None),
    ) != (320, 192):
        gate.stop("window_identity_changed")


def _present_initial_surface(
    backend: Any,
    surface: Any,
    window_check: Callable[[], str | None],
    deadline_ns: int,
) -> int:
    """Finish startup painting on the owning Tk thread before advertising ready.

    Foreground ownership alone can precede composition of the new window.
    Do not sample desktop pixels here: the parent's first actual observation
    must still be preserved and can still terminate the run as UNKNOWN.
    """
    update = backend.user32.UpdateWindow
    update.argtypes = [backend.wintypes.HWND]
    update.restype = backend.wintypes.BOOL
    flush_gdi = backend.ctypes.WinDLL("gdi32", use_last_error=True).GdiFlush
    flush_gdi.argtypes = []
    flush_gdi.restype = backend.wintypes.BOOL
    flush_dwm = backend.ctypes.WinDLL("dwmapi", use_last_error=True).DwmFlush
    flush_dwm.argtypes = []
    flush_dwm.restype = backend.wintypes.LONG
    if not surface.winfo_viewable() or not update(surface.winfo_id()):
        raise OSError("owned canvas could not be painted")
    # A native paint can enqueue a Tk canvas redraw. Drain only idle drawing
    # work, then submit this thread's GDI batch before the compositor fence.
    surface.update_idletasks()
    if not flush_gdi():
        raise OSError("owned canvas GdiFlush failed")
    status = flush_dwm()
    if status != 0:
        raise OSError(f"owned canvas DwmFlush failed: {status:#x}")
    reason = window_check()
    if reason is not None or not surface.winfo_viewable():
        raise RuntimeError(reason or "owned canvas is no longer visible")
    ready_ns = time.monotonic_ns()
    if ready_ns >= deadline_ns:
        raise TimeoutError("owned canvas presentation exceeded startup deadline")
    return ready_ns


@physical_desktop_pixels()
def _child(configuration: dict[str, Any], oracle_path: Path) -> int:
    if sys.platform != "win32":
        raise OSError("owned native desktop execution is available only on Windows")
    # The parent imports only the protocol module. Dynamic truth and rendered
    # simulator images are instantiated and consumed solely inside this child.
    import tkinter as tk
    from ctypes import wintypes

    from PIL import ImageTk

    from .class_package import ClassPackage
    from .desktop_window import NativeWindowsBackend
    from .map_pack import MapPack
    from .scene import SceneRenderer
    from .sim_types import SimAction
    from .simulation import Simulator

    package = ClassPackage.from_manifest(configuration["class_package"])
    maps = MapPack.from_manifest(configuration["map_pack"])
    simulator = Simulator(
        seed=17,
        job=package.class_id,
        map_id="drill_forest_1",
        step_ms=50,
        map_pack=maps,
        class_package=package,
    )
    renderer = SceneRenderer(map_pack=maps)
    initial = simulator.save()
    attempts: list[dict[str, Any]] = []
    source_sha256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    config_sha256 = configuration_sha256(configuration)
    title = "Maple Vision owned desktop " + configuration["run_id"]
    root = tk.Tk()
    root.title(title)
    root.geometry("320x192+80+80")
    # Permit a real native resize so the irreversible geometry guard can
    # observe and reject it. Accepted geometry remains exactly 320x192; a
    # toolkit-level clamp must not turn the resize qualification into a no-op.
    root.resizable(True, True)
    surface = tk.Canvas(root, width=320, height=192, highlightthickness=0, borderwidth=0)
    surface.pack(fill="both", expand=True)
    scene_item = surface.create_image(0, 0, anchor="nw")
    photo: Any = None
    gate: ChildCommandGate | None = None
    identity: Any = None
    commands: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
    reader: threading.Thread | None = None
    exit_code = 0
    startup_reason = "startup_incomplete"
    ready_deadline = time.monotonic_ns() + 10_000_000_000
    backend = NativeWindowsBackend()

    def render() -> None:
        nonlocal photo
        image = renderer.render(simulator.snapshot()).to_image()
        photo = ImageTk.PhotoImage(image, master=root)
        surface.itemconfigure(scene_item, image=photo)
        root.update_idletasks()

    def emit(value: object) -> None:
        raw = canonical(value) + b"\n"
        if len(raw) > MAX_LINE_BYTES:
            raise ValueError("owned child response exceeds its bound")
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()

    def window_check() -> str | None:
        if identity is None:
            return "window_identity_unconfirmed"
        current = backend.describe(identity.handle)
        if current is None or current.stable_token != identity.stable_token:
            return "window_identity_changed"
        if backend.foreground_handle() != identity.handle:
            return "focus_lost"
        return None

    def stop(reason: str) -> None:
        nonlocal startup_reason
        if gate is not None:
            gate.stop(reason)
        else:
            startup_reason = reason
            root.destroy()

    def execute(command: dict[str, Any]) -> ChildExecutionOutcome:
        assert gate is not None
        action = SimAction(**command["action"])
        before = asdict(simulator.snapshot())
        reason = window_check()
        attempted_ns = time.monotonic_ns()
        gate.check_live(attempted_ns, reason)
        if not 0 <= attempted_ns - command["capture_started_ns"] < MAX_FRAME_AGE_NS:
            gate.stop("frame_stale")
        if attempted_ns >= command["deadline_ns"]:
            gate.stop("action_deadline")
        if gate.stopped.is_set():
            raise _ExecutionDenied(gate.reason or "stopped", attempted_ns)
        row: dict[str, Any] = {
            "command": command,
            "before": before,
            "attempted_ns": attempted_ns,
            "outcome": "unconfirmed",
        }
        attempts.append(row)
        outcome = simulator.step(action)
        row.update(
            {
                "outcome": "returned",
                "accepted": outcome.accepted,
                "reason": outcome.reason,
                "events": list(outcome.events),
                "after": asdict(outcome.snapshot),
                "returned_ns": time.monotonic_ns(),
            }
        )
        render()
        return ChildExecutionOutcome(
            outcome.accepted, attempted_ns, "applied" if outcome.accepted else "simulator_rejected"
        )

    def pump() -> None:
        nonlocal exit_code
        assert gate is not None
        gate.check_live(time.monotonic_ns(), window_check())
        if gate.stopped.is_set():
            if gate.reason in {"protocol_invalid", "execution_unconfirmed", "window_check_failed"}:
                exit_code = 1
            emit(
                {
                    "protocol": PROTOCOL,
                    "event": "stopped",
                    **{name: configuration[name] for name in ("run_id", "nonce", "generation")},
                    "reason": gate.reason,
                    "stopped_ns": time.monotonic_ns(),
                }
            )
            root.destroy()
            return
        try:
            command = commands.get_nowait()
        except queue.Empty:
            pass
        else:
            receipt = gate.execute(
                command,
                clock=time.monotonic_ns,
                window_check=window_check,
                apply=execute,
            )
            # Release admission bookkeeping after actual execution returns and
            # before exposing its response. A fast parent's next command must
            # not race a stale outstanding flag after reading this response.
            gate.execution_finished(command["sequence"])
            emit(receipt)
        root.after(5, pump)

    def ready() -> None:
        nonlocal identity, gate, reader, startup_reason, exit_code
        root.update_idletasks()
        handle = int(root.winfo_id())
        backend.user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        backend.user32.GetAncestor.restype = wintypes.HWND
        handle = int(backend.user32.GetAncestor(handle, 2) or handle)
        candidate = backend.describe(handle)
        if (
            candidate is None
            or backend.foreground_handle() != handle
            or not surface.winfo_viewable()
        ):
            if time.monotonic_ns() < ready_deadline:
                root.after(10, ready)
                return
            startup_reason = "initial_focus_unconfirmed"
            exit_code = 1
            root.destroy()
            return
        left, top, right, bottom = candidate.client_bounds
        if (
            candidate.process_id != os.getpid()
            or candidate.thread_id <= 0
            or candidate.process_started_100ns <= 0
            or candidate.title != title
            or (right - left, bottom - top) != (320, 192)
        ):
            raise ValueError("owned child native identity is invalid")
        identity = candidate
        startup_reason = "initial_presentation_failed"
        ready_ns = _present_initial_surface(backend, surface, window_check, ready_deadline)
        gate = ChildCommandGate(configuration, ready_ns)
        emit(
            {
                "protocol": PROTOCOL,
                "event": "ready",
                **{name: configuration[name] for name in ("run_id", "nonce", "generation")},
                "pid": os.getpid(),
                "identity": identity.manifest(),
                "width": 320,
                "height": 192,
                "configuration_sha256": config_sha256,
                "child_source_sha256": source_sha256,
                "ready_ns": ready_ns,
            }
        )
        reader = threading.Thread(
            target=_read_commands,
            args=(sys.stdin.fileno(), gate, commands),
            name="owned-desktop-private-commands",
            daemon=True,
        )
        reader.start()
        root.after(0, pump)

    def callback_failed(kind: Any, value: Any, trace: Any) -> None:
        nonlocal exit_code
        exit_code = 1
        traceback.print_exception(kind, value, trace, file=sys.stderr)
        if gate is not None:
            gate.stop("child_callback_failed")
        root.destroy()

    def focus_changed(_event: Any) -> None:
        _latch_window_event(gate, root, _event, kind="focus_out")

    def geometry_changed(_event: Any) -> None:
        _latch_window_event(gate, root, _event, kind="configure")

    root.report_callback_exception = callback_failed
    root.bind("<Escape>", lambda _event: stop("manual_takeover"))
    root.bind("<FocusOut>", focus_changed)
    root.bind("<Configure>", geometry_changed)
    root.protocol("WM_DELETE_WINDOW", lambda: stop("window_closed"))
    try:
        render()
        root.deiconify()
        root.lift()
        root.focus_force()
        root.after_idle(ready)
        root.mainloop()
    finally:
        # No live response contains these state or event fields. The file is
        # created only after the GUI execution loop has ended. A parent-side
        # verifier must additionally prove held-Popen exit before reading it.
        oracle = {
            "schema_version": 1,
            "scope": "project_owned_desktop_synthetic_oracle",
            "run_id": configuration["run_id"],
            "pid": os.getpid(),
            "configuration_sha256": config_sha256,
            "child_source_sha256": source_sha256,
            "ready_ns": None if gate is None else gate.ready_ns,
            "terminal_reason": startup_reason if gate is None else gate.reason,
            "initial": initial,
            "attempts": attempts,
            "final": simulator.save(),
            "real_client_result": False,
            "ready_for_user_acceptance": False,
        }
        with oracle_path.open("xb") as stream:
            stream.write(canonical(oracle) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        # Raw os.read on the daemon owns no Python buffered-stream lock. A
        # native Esc/close can therefore end this process even if its parent
        # has not yet closed stdin. Actual process exit is the terminal proof.
        if reader is not None:
            reader.join(timeout=0.1)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--oracle", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        configuration = _read_configuration(args.config)
        if args.oracle.exists() or args.oracle.is_symlink():
            raise FileExistsError("owned child oracle already exists")
        return _child(configuration, args.oracle)
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
