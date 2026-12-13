"""A visual-only parent for one explicitly started, owned desktop fixture.

The actuator is a newly launched child with inherited pipes. This entry cannot
select an existing process or inject system input. All decisions consume native
desktop RGB captures and static authored configuration; oracle bytes are never
opened by this module.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, BinaryIO
from uuid import uuid4

from .agent import Supervisor
from .class_package import ClassPackage, compile_class_package
from .desktop_window import (
    DesktopFrame,
    DesktopWindowBackend,
    DesktopWindowSession,
    NativeWindowsBackend,
    WindowIdentity,
    physical_desktop_pixels,
)
from .input_bindings import InputBindingProfile
from .map_pack import MapPack
from .owned_desktop_protocol import (
    MAX_CAPTURES,
    MAX_CASTS,
    MAX_FRAME_AGE_NS,
    MAX_LINE_BYTES,
    MAX_MOVES,
    MAX_RUN_NS,
    PROTOCOL,
    SCOPE,
    canonical,
    configuration_sha256,
    make_configuration,
    strict_json,
    validate_action_command,
    validate_stop_command,
)
from .runtime_pipeline import RuntimeConfig
from .scene import ImageFrame
from .state_estimation import TemporalStateEstimator
from .task_runtime import ActionIntent, verify_action_effect
from .task_runtime import TaskRuntime as VisualTaskRuntime
from .vision import PixelPerception, VisualObservation

# Give the visible window time to settle before the single first capture.
# This time is inside the run budget, never inside a frame's freshness window.
FIRST_CAPTURE_DELAY_NS = 1_500_000_000


def _child_interpreter(environment: dict[str, str]) -> str:
    """Launch the actual Python process, retaining the current Windows venv."""
    if sys.platform != "win32":
        return sys.executable
    environment.pop("__PYVENV_LAUNCHER__", None)
    if sys.prefix == sys.base_prefix:
        return sys.executable

    # A Windows venv's python.exe may be a redirector with a different PID.
    # Follow CPython multiprocessing (bpo-35797). Only use the running
    # interpreter's own paths, never a command from the workspace or PATH.
    base = getattr(sys, "_base_executable", None)
    launcher = Path(sys.executable)
    if (
        not isinstance(base, str)
        or not Path(base).is_absolute()
        or not launcher.is_absolute()
        or not launcher.is_file()
        or not Path(base).is_file()
        or not Path(base).parent.samefile(sys.base_prefix)
        or not launcher.parent.parent.samefile(sys.prefix)
        or not (Path(sys.prefix) / "pyvenv.cfg").is_file()
    ):
        raise ValueError("cannot verify the current Windows virtual environment")
    environment["__PYVENV_LAUNCHER__"] = sys.executable
    return base


def _write_json(path: Path, value: object) -> None:
    with path.open("xb") as stream:
        stream.write(canonical(value) + b"\n")


def _detached(value: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = strict_json(canonical(value))
    return result


def _source_identity() -> dict[str, Any]:
    package = Path(__file__).resolve().parent
    paths = sorted(set(package.rglob("*.py")) | set((package / "resources").rglob("*.json")))
    files = []
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError("owned execution source is not a regular file")
        raw = path.read_bytes()
        files.append(
            {
                "path": "maple_vision/" + path.relative_to(package).as_posix(),
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
    return {"schema_version": 1, "files": files}


class OwnedDesktopLoop:
    """One bounded attempt; stop is irreversible and never waits for an RPC.

    Construction performs no capture or process creation. ``start`` explicitly
    creates the sole executable fixture. ``step`` is single-threaded; ``stop``
    may be called independently while capture or an acknowledgement is pending.
    ``close`` seals only after the step, held child and pipe reader actually exit.
    """

    def __init__(self, output: Path, *, backend: DesktopWindowBackend | None = None) -> None:
        self.output = Path(output).absolute()
        self.backend = backend
        self.run_id = uuid4().hex
        self._configuration = make_configuration(self.run_id, secrets.token_hex(32))
        self._configuration_sha256 = configuration_sha256(self._configuration)
        self._package = ClassPackage.from_manifest(self._configuration["class_package"])
        maps = MapPack.from_manifest(self._configuration["map_pack"])
        self._profile = InputBindingProfile.from_manifest(
            self._configuration["input_confirmation"]["profile"]
        )
        self._runtime_config = RuntimeConfig()
        self._runtime = VisualTaskRuntime(
            self._package.class_id,
            ("drill_forest_1",),
            config=self._runtime_config.tasks,
            capabilities=compile_class_package(self._package),
        )
        self._perception = PixelPerception(map_markers=maps.markers)
        self._estimator = TemporalStateEstimator(self._runtime_config.state)
        self._supervisor = Supervisor()
        self.session: DesktopWindowSession | None = None
        self.identity: WindowIdentity | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._reader: threading.Thread | None = None
        self._messages: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=64)
        self._write_lock = threading.Lock()
        self._step_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._stop_reason: str | None = None
        self._stop_requested_ns: int | None = None
        self._stop_sent = False
        self._stop_attempted = False
        self._started = False
        self._owns_output = False
        self._ready_ns: int | None = None
        self._first_capture_not_before_ns: int | None = None
        self._commands: BinaryIO | None = None
        self._responses: BinaryIO | None = None
        self._stderr: BinaryIO | None = None
        self._sources: dict[str, Any] | None = None
        self._errors: list[str] = []
        self._frames: list[dict[str, Any]] = []
        self._steps: list[dict[str, Any]] = []
        self._effects: list[dict[str, Any]] = []
        self._capture_attempts = 0
        self._command_sequence = 0
        self._moves = 0
        self._casts = 0
        self._unconfirmed = 0
        self._forced_termination = False
        self._summary: dict[str, Any] | None = None

    @property
    def process(self) -> subprocess.Popen[bytes] | None:
        return self._process

    @property
    def active(self) -> bool:
        return self._ready_ns is not None and not self._stop_event.is_set()

    @property
    def summary(self) -> dict[str, Any] | None:
        return None if self._summary is None else _detached(self._summary)

    @property
    def owned_work_active(self) -> bool:
        """Inspect only this attempt's held work; never adopt a process by PID.

        A hosting executor must retain its workspace lease if close cannot
        prove that the actual child, pipe reader, or admitted step has ended.
        Inspecting this property does not retry a command or seal evidence.
        """
        return (
            self._step_lock.locked()
            or (self._process is not None and self._process.poll() is None)
            or (self._reader is not None and self._reader.is_alive())
        )

    def _message_identity(self, value: dict[str, Any]) -> None:
        if (
            value.get("protocol") != PROTOCOL
            or type(value.get("generation")) is not int
            or any(
                value.get(name) != self._configuration[name]
                for name in ("run_id", "nonce", "generation")
            )
        ):
            raise ValueError("owned response identity mismatch")

    def _read_responses(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        assert self._responses is not None
        try:
            count = 0
            while raw := self._process.stdout.readline(MAX_LINE_BYTES + 1):
                self._responses.write(raw)
                self._responses.flush()
                count += 1
                if len(raw) > MAX_LINE_BYTES or not raw.endswith(b"\n") or count > 45:
                    raise ValueError("owned response exceeds protocol bounds")
                value = strict_json(raw)
                if type(value) is not dict:
                    raise ValueError("owned response must be an object")
                self._message_identity(value)
                if value.get("event") == "stopped":
                    if (
                        set(value)
                        != {
                            "protocol",
                            "event",
                            "run_id",
                            "nonce",
                            "generation",
                            "reason",
                            "stopped_ns",
                        }
                        or type(value["stopped_ns"]) is not int
                        or value["stopped_ns"] < 0
                    ):
                        raise ValueError("invalid owned stop notification")
                    stop = {
                        "operation": "stop",
                        **{
                            name: self._configuration[name]
                            for name in ("run_id", "nonce", "generation")
                        },
                        "reason": value["reason"],
                    }
                    validate_stop_command(stop, self._configuration)
                    self._latch_stop(value["reason"])
                self._messages.put_nowait(value)
        except Exception as exc:
            self._errors.append("response_reader:" + type(exc).__name__)
            self._latch_stop("protocol_invalid")
        finally:
            try:
                self._messages.put_nowait(None)
            except queue.Full:
                self._latch_stop("protocol_invalid")

    def _receive(self, timeout: float) -> dict[str, Any]:
        try:
            value = self._messages.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError("owned child acknowledgement deadline") from exc
        if value is None:
            raise RuntimeError("owned child response pipe ended")
        if value.get("event") == "stopped":
            raise RuntimeError("owned child stopped before acknowledgement")
        return value

    @physical_desktop_pixels()
    def start(self) -> dict[str, Any]:
        if self._started or self._stop_event.is_set() or self._summary is not None:
            raise ValueError("an owned desktop attempt cannot start twice or resume")
        self._started = True
        self.output.mkdir(parents=True, exist_ok=False)
        self._owns_output = True
        self.output = self.output.resolve()
        (self.output / "frames").mkdir()
        (self.output / "trace.jsonl").touch(exist_ok=False)
        self._sources = _source_identity()
        _write_json(self.output / "source_identity.json", self._sources)
        _write_json(self.output / "configuration.json", self._configuration)
        self._commands = (self.output / "commands.jsonl").open("xb")
        self._responses = (self.output / "responses.jsonl").open("xb")
        self._stderr = (self.output / "stderr.log").open("xb")
        try:
            if self.backend is None:
                self.backend = NativeWindowsBackend()
            self.session = DesktopWindowSession(
                self.backend, release_key=lambda _: None, max_frame_age_ns=MAX_FRAME_AGE_NS
            )
            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
            environment["PYTHONIOENCODING"] = "utf-8"
            environment.pop("PYTHONINSPECT", None)
            interpreter = _child_interpreter(environment)
            self._process = subprocess.Popen(
                [
                    interpreter,
                    "-u",
                    "-m",
                    "maple_vision.owned_desktop_child",
                    "--config",
                    str(self.output / "configuration.json"),
                    "--oracle",
                    str(self.output / "oracle.json"),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self._stderr,
                cwd=self.output,
                env=environment,
                bufsize=0,
            )
            self._reader = threading.Thread(
                target=self._read_responses, name="owned-desktop-responses", daemon=True
            )
            self._reader.start()
            ready = self._receive(15)
            if set(ready) != {
                "protocol",
                "event",
                "run_id",
                "nonce",
                "generation",
                "pid",
                "identity",
                "width",
                "height",
                "configuration_sha256",
                "child_source_sha256",
                "ready_ns",
            }:
                raise ValueError("invalid owned readiness fields")
            self._message_identity(ready)
            if type(ready["pid"]) is not int or ready["pid"] != self._process.pid:
                raise ValueError("owned readiness PID differs from the held child PID")
            if (
                ready["event"] != "ready"
                or ready["pid"] == os.getpid()
                or type(ready["width"]) is not int
                or ready["width"] != 320
                or type(ready["height"]) is not int
                or ready["height"] != 192
                or type(ready["ready_ns"]) is not int
                or not 0 <= time.monotonic_ns() - ready["ready_ns"] < MAX_RUN_NS
                or ready["configuration_sha256"] != self._configuration_sha256
                or ready["child_source_sha256"]
                != hashlib.sha256(
                    Path(__file__).with_name("owned_desktop_child.py").read_bytes()
                ).hexdigest()
                or type(ready["identity"]) is not dict
            ):
                raise ValueError("owned readiness disagrees with the held process and source")
            identity = ready["identity"]
            if type(identity.get("handle")) is not int:
                raise ValueError("invalid owned window handle")
            actual = self.backend.describe(identity["handle"])
            if (
                actual is None
                or actual.process_id != self._process.pid
                or actual.process_started_100ns <= 0
                or canonical(actual.manifest()) != canonical(identity)
                or actual.client_bounds[2] - actual.client_bounds[0] != 320
                or actual.client_bounds[3] - actual.client_bounds[1] != 192
            ):
                raise ValueError("owned readiness does not identify the actual native child")
            _write_json(self.output / "start.json", ready)
            self.identity = self.session.select(actual.handle)
            self.session.confirm()
            self._first_capture_not_before_ns = ready["ready_ns"] + FIRST_CAPTURE_DELAY_NS
            self._ready_ns = ready["ready_ns"]
            self._require_active()
            return _detached(ready)
        except Exception as exc:
            self._errors.append("start:" + type(exc).__name__)
            self.stop("start_failed")
            raise

    def _latch_stop(self, reason: str) -> None:
        with self._state_lock:
            if not self._stop_event.is_set():
                self._stop_reason = reason
                self._stop_requested_ns = time.monotonic_ns()
                self._stop_event.set()

    def stop(self, reason: str = "manual_takeover") -> None:
        request = {
            "operation": "stop",
            **{name: self._configuration[name] for name in ("run_id", "nonce", "generation")},
            "reason": reason,
        }
        validate_stop_command(request, self._configuration)
        self._latch_stop(reason)
        # This lock covers only short writes. No receive/capture/simulator call
        # holds it, so stop is independent of a pending action acknowledgement.
        with self._write_lock:
            process = self._process
            if self._stop_attempted or process is None or process.poll() is not None:
                return
            if process.stdin is None or self._commands is None:
                return
            self._stop_attempted = True
            try:
                raw = canonical(request) + b"\n"
                self._commands.write(raw)
                self._commands.flush()
                if process.stdin.write(raw) != len(raw):
                    raise OSError("short owned stop pipe write")
                process.stdin.flush()
                self._stop_sent = True
            except (OSError, ValueError) as exc:
                self._errors.append("stop_write:" + type(exc).__name__)

    def _require_active(self) -> None:
        if not self.active:
            raise ValueError("owned desktop attempt is stopped")
        assert self._ready_ns is not None
        if time.monotonic_ns() - self._ready_ns >= MAX_RUN_NS:
            self.stop("run_deadline")
            raise ValueError("owned desktop run deadline")
        if self._process is None or self._process.poll() is not None:
            self.stop(self._stop_reason or "owned_child_exited")
            raise ValueError("the held owned child exited")

    def _capture(self) -> tuple[DesktopFrame, ImageFrame, dict[str, Any], VisualObservation]:
        self._require_active()
        if self._capture_attempts >= MAX_CAPTURES:
            self.stop("capture_budget")
            raise ValueError("owned capture budget exhausted")
        assert self.session is not None and self.identity is not None
        started = time.monotonic_ns()
        self._capture_attempts += 1
        frame = self.session.observe()
        pixels = frame.image.tobytes()
        if (
            frame.image.mode != "RGB"
            or frame.image.size != (320, 192)
            or hashlib.sha256(pixels).hexdigest() != frame.rgb_sha256
            or frame.identity.stable_token != self.identity.stable_token
        ):
            self.stop("frame_identity_changed")
            raise ValueError("native captured frame identity changed")
        image = ImageFrame(frame.sequence, started // 1_000_000, 320, 192, pixels)
        png = image.png_bytes()
        relative = f"frames/{frame.sequence:06d}.png"
        with (self.output / relative).open("xb") as stream:
            stream.write(png)
        row = {
            **frame.manifest(),
            "capture_started_ns": started,
            "path": relative,
            "png_sha256": hashlib.sha256(png).hexdigest(),
        }
        self._frames.append(row)
        if not 0 <= time.monotonic_ns() - started < MAX_FRAME_AGE_NS:
            self.stop("frame_stale")
            raise ValueError("capture began outside the action freshness budget")
        self._require_active()
        self.session.validate_observation(frame)
        observation = self._perception.observe(image)
        return frame, image, row, observation

    def _authorize(
        self, frame: DesktopFrame, image: ImageFrame, row: dict[str, Any], intent: ActionIntent
    ) -> dict[str, Any]:
        self._require_active()
        assert self.session is not None and self.identity is not None
        self.session.authorize_dispatch(frame)
        if (
            self.session.identity != self.identity
            or frame.identity != self.identity
            or frame.sequence != intent.source_sequence
            or image.timestamp_ms != intent.source_timestamp_ms
            or frame.image.tobytes() != image.pixels
            or hashlib.sha256(image.pixels).hexdigest() != frame.rgb_sha256
        ):
            self.stop("frame_identity_changed")
            raise ValueError("action no longer binds its consumed native pixels")
        now = time.monotonic_ns()
        deadline = min(
            row["capture_started_ns"] + MAX_FRAME_AGE_NS,
            intent.deadline_ms * 1_000_000,
        )
        if not row["capture_started_ns"] <= now < deadline:
            self.stop("frame_stale")
            raise ValueError("owned action source expired")
        if (intent.action.kind == "move" and self._moves >= MAX_MOVES) or (
            intent.action.kind == "cast" and self._casts >= MAX_CASTS
        ):
            self.stop("action_budget")
            raise ValueError("owned action budget exhausted")
        command = {
            "operation": "action",
            **{name: self._configuration[name] for name in ("run_id", "nonce", "generation")},
            "sequence": self._command_sequence + 1,
            "intent_id": intent.intent_id,
            "frame_sequence": frame.sequence,
            "frame_rgb_sha256": frame.rgb_sha256,
            "capture_started_ns": row["capture_started_ns"],
            "deadline_ns": deadline,
            "action": asdict(intent.action),
        }
        return validate_action_command(command, self._configuration)

    def _send_action(self, command: dict[str, Any], step: dict[str, Any]) -> None:
        with self._write_lock:
            process = self._process
            if not self.active:
                raise ValueError("owned desktop attempt is stopped")
            assert self._ready_ns is not None
            if time.monotonic_ns() - self._ready_ns >= MAX_RUN_NS:
                self._latch_stop("run_deadline")
                raise ValueError("owned desktop run deadline")
            if process is None or process.poll() is not None:
                self._latch_stop("owned_child_exited")
                raise ValueError("the held owned child exited")
            assert process is not None and process.stdin is not None and self._commands is not None
            if time.monotonic_ns() >= command["deadline_ns"]:
                self._latch_stop("frame_stale")
                raise ValueError("owned command expired before its pipe write")
            raw = canonical(command) + b"\n"
            self._commands.write(raw)
            self._commands.flush()
            step["write_attempted"] = True
            self._command_sequence = command["sequence"]
            # Even a partial/broken write may have reached the child. Once an
            # attempt begins, failure is unconfirmed and is never retried.
            if process.stdin.write(raw) != len(raw):
                raise OSError("short owned action pipe write")
            process.stdin.flush()
            step["written"] = True

    def _validate_receipt(self, receipt: dict[str, Any], command: dict[str, Any], now: int) -> None:
        self._message_identity(receipt)
        if set(receipt) != {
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
        }:
            raise ValueError("invalid owned execution receipt fields")
        validate_stop_command(
            {
                "operation": "stop",
                **{name: self._configuration[name] for name in ("run_id", "nonce", "generation")},
                "reason": receipt["reason"],
            },
            self._configuration,
        )
        if (
            receipt["event"] != "receipt"
            or type(receipt["sequence"]) is not int
            or type(receipt["frame_sequence"]) is not int
            or any(
                receipt[name] != command[name]
                for name in ("sequence", "intent_id", "frame_sequence", "frame_rgb_sha256")
            )
            or receipt["disposition"] not in {"applied", "rejected"}
            or type(receipt["execution_ns"]) is not int
            or not command["capture_started_ns"] <= receipt["execution_ns"] <= now
            or type(receipt["reason"]) is not str
            or not 1 <= len(receipt["reason"]) <= 96
            or now >= command["deadline_ns"] + 500_000_000
            or (
                receipt["disposition"] == "applied"
                and (
                    receipt["execution_ns"] >= command["deadline_ns"]
                    or receipt["reason"] != "applied"
                )
            )
        ):
            raise ValueError("unmatched, late or invalid owned execution receipt")

    @physical_desktop_pixels()
    def step(self) -> dict[str, Any] | None:
        if not self.active:
            return None
        if not self._step_lock.acquire(blocking=False):
            raise ValueError("only one owned desktop step may run at a time")
        row: dict[str, Any] | None = None
        try:
            # The child keeps pumping Tk events and watching focus, resize,
            # Esc and close. Any stop interrupts the wait before any capture.
            if self._capture_attempts == 0 and self._first_capture_not_before_ns is not None:
                while (remaining := self._first_capture_not_before_ns - time.monotonic_ns()) > 0:
                    if self._stop_event.wait(remaining / 1_000_000_000):
                        return None
            frame, image, saved, observation = self._capture()
            now_ms = time.monotonic_ns() // 1_000_000
            belief = self._estimator.update(observation, now_ms)
            guard = self._supervisor.inspect(observation, now_ms)
            row = {
                "sequence": len(self._steps),
                "intent": None,
                "command": None,
                "receipt": None,
                "disposition": "not_dispatched",
                "effect": None,
                "before_frame": frame.sequence,
                "after_frame": None,
                "decision": None,
                "dispatch": None,
                "input_dispatch": None,
                "receipt_received_ns": None,
                "write_attempted": False,
                "written": False,
                "failure_reason": None,
            }
            if guard.state != "running":
                self.stop("observation_unavailable")
                row["failure_reason"] = guard.reason
                return row
            decision = self._runtime.decide(belief, now_ms)
            row["decision"] = decision.to_dict()
            intent = decision.intent
            if intent is None or decision.state != "running":
                self.stop("no_executable_intent")
                row["failure_reason"] = decision.reason
                return row
            row["intent"] = intent.to_dict()
            applied, binding = self._profile.dispatch(
                intent.action, self._package.class_id, self._package
            )
            row["input_dispatch"] = binding
            if applied != intent.action:
                self.stop("input_binding_rejected")
                return row
            command = self._authorize(frame, image, saved, intent)
            dispatch = self._runtime.scheduler.dispatch(intent, time.monotonic_ns() // 1_000_000)
            row["dispatch"] = dispatch.to_dict()
            if not dispatch.accepted or dispatch.action != intent.action:
                self.stop("scheduler_rejected")
                return row
            # Repeat the external window and consumed-pixel checks after the
            # scheduler, immediately before the single private command write.
            command = self._authorize(frame, image, saved, intent)
            row["command"] = command
            self._send_action(command, row)
            receipt = self._receive(0.75)
            row["receipt"] = receipt
            received_ns = time.monotonic_ns()
            row["receipt_received_ns"] = received_ns
            self._validate_receipt(receipt, command, received_ns)
            row["disposition"] = receipt["disposition"]
            if receipt["disposition"] == "applied":
                self._moves += int(intent.action.kind == "move")
                self._casts += int(intent.action.kind == "cast")
            execution = self._runtime.record_execution(
                intent.intent_id,
                receipt["disposition"] == "applied",
                receipt["reason"],
                receipt["execution_ns"] // 1_000_000,
            )
            if receipt["disposition"] != "applied":
                self.stop("execution_rejected")
                return row
            _, _, after_saved, after = self._capture()
            row["after_frame"] = after_saved["sequence"]
            following_ms = time.monotonic_ns() // 1_000_000
            self._estimator.update(after, following_ms)
            effect = verify_action_effect(
                intent,
                execution,
                observation,
                after,
                following_ms,
                self._runtime_config.tasks.effect_timeout_ms,
                capability_kind="damage" if intent.action.kind == "cast" else None,
            )
            effect_row = {
                "action_kind": intent.action.kind,
                "status": "UNKNOWN" if effect is None else effect.status.value,
                "reason": "effect_not_yet_observed" if effect is None else effect.reason,
                "before_sequence": frame.sequence,
                "after_sequence": after.sequence,
                "intent_id": intent.intent_id,
                "timestamp_ms": following_ms,
            }
            row["effect"] = effect_row
            self._effects.append(effect_row)
            if intent.action.kind == "cast":
                self.stop("cast_budget_reached")
            return row
        except Exception as exc:
            if row is not None:
                row["failure_reason"] = type(exc).__name__
                if row["write_attempted"] and row["disposition"] == "not_dispatched":
                    row["disposition"] = "unconfirmed"
                    self._unconfirmed += 1
            self._errors.append("step:" + type(exc).__name__)
            session_reason = None if self.session is None else self.session.reason
            self.stop(self._stop_reason or session_reason or "execution_error")
            return row
        finally:
            try:
                if row is not None:
                    detached = _detached(row)
                    with (self.output / "trace.jsonl").open("ab") as stream:
                        stream.write(canonical(detached) + b"\n")
                        stream.flush()
                        os.fsync(stream.fileno())
                    self._steps.append(detached)
            finally:
                self._step_lock.release()

    def close(self) -> dict[str, Any]:
        if self._summary is not None:
            return _detached(self._summary)
        if not self._owns_output or not self.output.is_dir():
            raise ValueError("owned desktop attempt has not started")
        self.stop(self._stop_reason or "explicit_close")
        if not self._step_lock.acquire(timeout=2):
            raise RuntimeError("owned desktop step still active; evidence remains incomplete")
        try:
            if self._summary is not None:
                return _detached(self._summary)
            process = self._process
            forced = self._forced_termination
            exit_errors: list[str] = []
            if process is not None:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    forced = True
                    self._forced_termination = True
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2)
                if process.stdin is not None:
                    try:
                        process.stdin.close()
                    except OSError as exc:
                        exit_errors.append("stdin_close:" + type(exc).__name__)
            if self._reader is not None:
                self._reader.join(timeout=2)
            reader_alive = self._reader is not None and self._reader.is_alive()
            if reader_alive or (process is not None and process.poll() is None):
                raise RuntimeError("owned child or response reader still active; cannot seal")
            for stream in (
                self._commands,
                self._responses,
                self._stderr,
                None if process is None else process.stdout,
            ):
                if stream is not None:
                    stream.close()
            if self.session is not None:
                self.session.close()
            source_unchanged = self._sources == _source_identity()
            reason = self._stop_reason or "explicit_close"
            normal_exit = process is not None and process.returncode == 0 and not forced
            success_prefix = (
                reason == "cast_budget_reached"
                and self._casts == 1
                and self._moves > 0
                and normal_exit
                and source_unchanged
                and self._unconfirmed == 0
                and not self._errors
                and not exit_errors
                and bool(self._effects)
                and any(
                    item["action_kind"] == "move" and item["status"] == "SUCCESS"
                    for item in self._effects
                )
                and self._effects[-1]["action_kind"] == "cast"
                and self._effects[-1]["status"] == "UNKNOWN"
            )
            status = "prefix_saved" if success_prefix else "stopped"
            if (
                not normal_exit
                or not source_unchanged
                or self._unconfirmed
                or (reason == "cast_budget_reached" and (self._errors or exit_errors))
                or reason in {"execution_error", "start_failed", "protocol_invalid"}
            ):
                status = "failed"
            self._runtime.interrupt(reason, time.monotonic_ns() // 1_000_000, terminal=True)
            summary = {
                "schema_version": 1,
                "producer": SCOPE,
                "run_id": self.run_id,
                "real_client_result": False,
                "ready_for_user_acceptance": False,
                "status": status,
                "reason": reason,
                "move_count": self._moves,
                "cast_count": self._casts,
                "capture_count": len(self._frames),
                "unconfirmed_count": self._unconfirmed,
                "capture_attempt_count": self._capture_attempts,
                "configuration_sha256": self._configuration_sha256,
                "source_unchanged": source_unchanged,
                "stop_requested_ns": self._stop_requested_ns,
                "started_ns": self._ready_ns,
                "closed_ns": time.monotonic_ns(),
                "runtime_config": self._runtime_config.manifest(),
                "runtime_snapshot": self._runtime.snapshot(),
                "desktop_events": [] if self.session is None else self.session.events,
                "errors": list(self._errors),
                "child_exit": {
                    "started": process is not None,
                    "pid": None if process is None else process.pid,
                    "parent_pid": os.getpid(),
                    "returncode": None if process is None else process.returncode,
                    "normal_exit": normal_exit,
                    "forced_termination": forced,
                    "reader_alive": reader_alive,
                    "stop_sent": self._stop_sent,
                    "errors": exit_errors,
                },
                "effect_verifications": self._effects,
                "frames": self._frames,
                "steps": self._steps,
            }
            from .owned_desktop_evidence import seal_owned_desktop_loop

            self._summary = seal_owned_desktop_loop(self.output, summary)
            return _detached(self._summary)
        finally:
            self._step_lock.release()


def verify_owned_desktop_loop(output: Path) -> dict[str, Any]:
    """Read-only validation of a closed attempt, without starting a runtime."""
    from .owned_desktop_evidence import verify_owned_desktop_loop as verify

    return verify(output)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bounded project-owned native desktop fixture")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    attempt = OwnedDesktopLoop(args.output)
    try:
        attempt.start()
        while attempt.active:
            attempt.step()
    finally:
        summary = attempt.close()
    print(canonical(summary).decode("utf-8"))
    return 0 if summary["status"] == "prefix_saved" else 1


if __name__ == "__main__":
    raise SystemExit(main())
