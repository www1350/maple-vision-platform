"""A cooperative stop gate and strictly bound evidence for ordinary offline runs.

Only the executing worker touches its runtime.  The HTTP thread can close this
gate and save one immutable command; it never cancels an executing Python call.
The same complete-action boundary is used by explicit perception verification.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .catalog import strict_json
from .local_files import read_regular
from .sim_types import SimAction

MAX_STOP_BYTES = 4096
STOP_REQUEST_FILE = "stop-request.json"
STOP_CONTROL_FILE = "stop-control.json"
_ID = re.compile(r"[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{64}")


class StopUnavailable(ValueError):
    """The worker has already selected a terminal outcome."""


class StopPersistenceError(OSError):
    """The gate is closed, but the command must not be claimed as accepted."""


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _object(value: object, fields: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError(f"invalid offline stop {label} fields")
    return value


def _integer(value: object, high: int, label: str) -> int:
    if type(value) is not int or not 0 <= value <= high:
        raise ValueError(f"invalid offline stop {label}")
    return value


def _document(raw: bytes, label: str) -> dict[str, Any]:
    if len(raw) > MAX_STOP_BYTES:
        raise ValueError(f"offline stop {label} exceeds its byte limit")
    try:
        value = strict_json(raw.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"invalid offline stop {label} JSON") from exc
    if not isinstance(value, dict):
        raise ValueError(f"offline stop {label} must be an object")
    return value


def parse_stop_request(raw: bytes, job_id: str | None = None) -> dict[str, Any]:
    request = _object(
        _document(raw, "request"),
        {
            "schema_version",
            "kind",
            "job_id",
            "attempt_id",
            "reason",
            "boundary_sequence",
            "timestamp_ms",
            "requested_at",
        },
        "request",
    )
    if (
        type(request["schema_version"]) is not int
        or request["schema_version"] != 1
        or request["kind"] != "offline-run-stop-request"
        or request["reason"] != "operator_stop"
        or not isinstance(request["job_id"], str)
        or _ID.fullmatch(request["job_id"]) is None
        or request["attempt_id"] != request["job_id"]
        or (job_id is not None and request["job_id"] != job_id)
    ):
        raise ValueError("invalid offline stop request identity")
    sequence = _integer(request["boundary_sequence"], 100_000, "boundary sequence")
    timestamp = _integer(request["timestamp_ms"], 5_000_000, "timestamp")
    if timestamp != sequence * 50:
        raise ValueError("offline stop request time disagrees with its action boundary")
    created = request["requested_at"]
    if not isinstance(created, str) or len(created) > 40:
        raise ValueError("invalid offline stop request time")
    try:
        observed = datetime.fromisoformat(created)
    except ValueError as exc:
        raise ValueError("invalid offline stop request time") from exc
    if observed.tzinfo != UTC or observed.isoformat() != created:
        raise ValueError("offline stop request time must be explicit canonical UTC")
    return request


def read_stop_request(path: Path, job_id: str) -> tuple[bytes, dict[str, Any]]:
    if path.parent.is_symlink() or path.parent.resolve() != path.parent.absolute():
        raise ValueError("offline stop request directory is not the original local directory")
    raw = read_regular(path, MAX_STOP_BYTES, "offline stop request")
    return raw, parse_stop_request(raw, job_id)


def _action_shape(value: object) -> None:
    action = _object(value, set(asdict(SimAction())), "trace action")
    # Static dataclass validation does not dispatch or simulate this action.
    SimAction(**action)


def _runtime_decision_shape(value: object) -> None:
    decision = _object(
        value,
        {"schema_version", "action", "intent", "task", "state", "reason", "evidence"},
        "trace runtime decision",
    )
    if (
        type(decision["schema_version"]) is not int
        or decision["schema_version"] != 1
        or not all(isinstance(decision[key], str) for key in ("task", "state", "reason"))
        or not isinstance(decision["evidence"], dict)
        or (decision["intent"] is not None and not isinstance(decision["intent"], dict))
    ):
        raise ValueError("offline stop trace runtime decision is incomplete")
    _action_shape(decision["action"])


def _complete_stop_row(value: object, *, input_profile: bool) -> dict[str, Any]:
    """Require the producer's complete row, without recomputing derived values."""
    row = _object(
        value,
        {
            "schema_version",
            "sequence",
            "frame_sha256",
            "observation",
            "guard",
            "decision",
            "execution",
            "visual_effect",
            "after_state_sha256",
            "runtime",
        },
        "trace row",
    )
    if (
        type(row["schema_version"]) is not int
        or row["schema_version"] != 2
        or not isinstance(row["observation"], dict)
        or not isinstance(row["visual_effect"], str)
        or any(
            not isinstance(row[key], str) or _SHA.fullmatch(row[key]) is None
            for key in ("frame_sha256", "after_state_sha256")
        )
    ):
        raise ValueError("offline stop trace row is incomplete")
    guard = _object(row["guard"], {"state", "reason"}, "trace guard")
    if not all(isinstance(guard[key], str) for key in guard):
        raise ValueError("offline stop trace guard is incomplete")
    decision = _object(row["decision"], {"action", "task", "state", "reason"}, "trace decision")
    if not all(isinstance(decision[key], str) for key in ("task", "state", "reason")):
        raise ValueError("offline stop trace decision is incomplete")
    _action_shape(decision["action"])
    execution = _object(
        row["execution"],
        {"applied_action", "accepted", "reason", "events"}
        | ({"input_dispatch"} if input_profile else set()),
        "trace execution",
    )
    _action_shape(execution["applied_action"])
    if (
        type(execution["accepted"]) is not bool
        or not isinstance(execution["reason"], str)
        or not isinstance(execution["events"], list)
        or not all(isinstance(event, str) for event in execution["events"])
        or (
            input_profile
            and execution["input_dispatch"] is not None
            and not isinstance(execution["input_dispatch"], dict)
        )
    ):
        raise ValueError("offline stop trace execution is incomplete")
    runtime = _object(
        row["runtime"],
        {
            "schema_version",
            "belief",
            "decision",
            "policy_evaluated",
            "dispatch",
            "receipt",
            "state",
        },
        "trace runtime",
    )
    if (
        type(runtime["schema_version"]) is not int
        or runtime["schema_version"] != 1
        or type(runtime["policy_evaluated"]) is not bool
        or not isinstance(runtime["belief"], dict)
        or not isinstance(runtime["state"], dict)
        or any(
            runtime[key] is not None and not isinstance(runtime[key], dict)
            for key in ("dispatch", "receipt")
        )
    ):
        raise ValueError("offline stop trace runtime is incomplete")
    _runtime_decision_shape(runtime["decision"])
    return row


def _write_request(path: Path, raw: bytes) -> None:
    """Exclusive direct creation retains partial bytes on every failure."""
    if len(raw) > MAX_STOP_BYTES or path.parent.resolve() != path.parent.absolute():
        raise ValueError("invalid offline stop request destination")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        if stream.write(raw) != len(raw):
            raise OSError("short offline stop request write")
        stream.flush()
        os.fsync(stream.fileno())
    if os.name != "nt":
        directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


@dataclass(frozen=True)
class StopEvidence:
    request_raw: bytes
    control_json: bytes

    @property
    def request(self) -> dict[str, Any]:
        return parse_stop_request(self.request_raw)

    @property
    def control(self) -> dict[str, Any]:
        value: dict[str, Any] = json.loads(self.control_json)
        return value


class OfflineStopController:
    """One active job, one immutable request, one serialized dispatch gate."""

    def __init__(self, job_id: str, request_path: Path | None) -> None:
        if _ID.fullmatch(job_id) is None:
            raise ValueError("invalid offline stop job identity")
        self.job_id = job_id
        self.request_path = request_path
        self.lock = threading.Lock()
        self._sequence = 0
        self._timestamp_ms = 0
        self._closed = False
        self._terminal = False
        self._consumed = False
        self._accepted_raw: bytes | None = None
        self._replay_raw: bytes | None = None
        self._fault: str | None = None

    @classmethod
    def replay(cls, evidence: StopEvidence) -> OfflineStopController:
        controller = cls(evidence.request["job_id"], None)
        controller._replay_raw = evidence.request_raw
        return controller

    def request(self) -> bool:
        with self.lock:
            if self._fault is not None:
                raise StopPersistenceError(self._fault)
            if self._accepted_raw is not None:
                self._check_original()
                return False
            if self._terminal or self._closed or self.request_path is None:
                raise StopUnavailable("the run has already selected its terminal outcome")
            # Failure to save must never reopen dispatch, including a failure
            # after a complete-looking JSON file was written but fsync failed.
            self._closed = True
            request = {
                "schema_version": 1,
                "kind": "offline-run-stop-request",
                "job_id": self.job_id,
                "attempt_id": self.job_id,
                "reason": "operator_stop",
                "boundary_sequence": self._sequence,
                "timestamp_ms": self._timestamp_ms,
                "requested_at": datetime.now(UTC).isoformat(),
            }
            raw = _canonical(request) + b"\n"
            try:
                _write_request(self.request_path, raw)
                if read_stop_request(self.request_path, self.job_id)[0] != raw:
                    raise ValueError("offline stop command changed during persistence")
            except BaseException as exc:
                self._fault = f"stop request persistence failed: {type(exc).__name__}: {exc}"[:1000]
                if not isinstance(exc, Exception):
                    raise
                raise StopPersistenceError(self._fault) from exc
            self._accepted_raw = raw
            return True

    def _check_original(self) -> None:
        if self.request_path is None:
            return
        try:
            if read_stop_request(self.request_path, self.job_id)[0] != self._accepted_raw:
                raise ValueError("accepted offline stop command changed")
        except (OSError, ValueError) as exc:
            self._closed = True
            self._fault = f"accepted stop request unavailable: {type(exc).__name__}: {exc}"[:1000]
            raise StopPersistenceError(self._fault) from exc

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "can_request_stop": not self._closed and not self._terminal,
                "accepted_raw": self._accepted_raw,
                "fault": self._fault,
            }

    @contextmanager
    def action_boundary(self) -> Iterator[None]:
        with self.lock:
            try:
                if self._fault is not None:
                    raise StopPersistenceError(self._fault)
                if self._closed and self._accepted_raw is None:
                    raise StopPersistenceError(
                        "offline dispatch gate is closed without an accepted stop"
                    )
                yield
            except BaseException:
                self._closed = True
                self._terminal = True
                raise

    def consume_at_boundary(self, sequence: int, timestamp_ms: int) -> bool:
        """Called only by the worker while holding action_boundary()."""
        if (sequence, timestamp_ms) != (self._sequence, self._timestamp_ms):
            raise ValueError("offline stop gate disagrees with the actual action boundary")
        if self._replay_raw is not None:
            scheduled = parse_stop_request(self._replay_raw)
            if sequence > scheduled["boundary_sequence"]:
                raise ValueError("perception replay skipped the recorded stop boundary")
            if sequence == scheduled["boundary_sequence"]:
                self._accepted_raw = self._replay_raw
                self._closed = True
        if self._accepted_raw is None:
            return False
        if self._consumed:
            raise ValueError("offline stop boundary was consumed more than once")
        request = parse_stop_request(self._accepted_raw)
        if (request["boundary_sequence"], request["timestamp_ms"]) != (sequence, timestamp_ms):
            raise ValueError("offline stop was not applied at its accepted boundary")
        self._check_original()
        self._consumed = True
        self._terminal = True
        return True

    def advanced(self, sequence: int, timestamp_ms: int) -> None:
        """Record the completed simulator action while the same gate is held."""
        if self._closed or (sequence, timestamp_ms) != (
            self._sequence + 1,
            self._timestamp_ms + 50,
        ):
            raise ValueError("offline action advanced after a closed stop gate")
        self._sequence, self._timestamp_ms = sequence, timestamp_ms

    def terminal_selected(self) -> None:
        """Serialize natural termination with requests before any sealing I/O."""
        self._terminal = True
        self._closed = True
        if self._replay_raw is not None and not self._consumed:
            raise ValueError("perception replay terminated before the recorded stop boundary")

    def worker_finished(self) -> None:
        with self.lock:
            self._terminal = True
            self._closed = True

    def evidence(self, final_state_sha256: str) -> StopEvidence | None:
        with self.lock:
            if self._fault is not None:
                raise StopPersistenceError(self._fault)
            if not self._consumed:
                if self._accepted_raw is not None or self._replay_raw is not None:
                    raise ValueError("offline stop request was not consumed")
                return None
            assert self._accepted_raw is not None
            self._check_original()
            control = {
                "schema_version": 1,
                "kind": "offline-run-stop-control",
                "job_id": self.job_id,
                "attempt_id": self.job_id,
                "request_sha256": _sha(self._accepted_raw),
                "boundary_sequence": self._sequence,
                "timestamp_ms": self._timestamp_ms,
                "final_state_sha256": final_state_sha256,
            }
            return StopEvidence(self._accepted_raw, _canonical(control))


def load_stop_evidence(
    root: Path,
    manifest: dict[str, Any],
    summary: dict[str, Any],
    *,
    attempt_id: str | None = None,
    captured: Mapping[str, bytes] | None = None,
) -> StopEvidence | None:
    """Passive strict checks; action/perception replay remains a separate claim."""
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ValueError("offline run file inventory is missing")
    perception = summary.get("perception_evidence")
    terminal = perception.get("terminal", {}) if isinstance(perception, dict) else {}
    paths = (STOP_REQUEST_FILE, STOP_CONTROL_FILE)
    present = (
        "stop_control" in manifest
        or "stop_control" in summary
        or (isinstance(terminal, dict) and terminal.get("cause") == "operator_stop")
        or any(
            name in files or (root / name).exists() or (root / name).is_symlink() for name in paths
        )
    )
    if not present:
        return None
    if (
        type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != 2
        or type(summary.get("schema_version")) is not int
        or summary["schema_version"] != 2
        or any(name not in files for name in paths)
    ):
        raise ValueError("offline stop evidence requires a complete schema-2 run extension")

    def read(name: str, limit: int) -> bytes:
        raw = (
            read_regular(root / name, limit, f"offline stop {name}")
            if captured is None
            else captured[name]
        )
        if len(raw) > limit or _sha(raw) != files.get(name):
            raise ValueError(f"offline stop file hash or size mismatch: {name}")
        return raw

    request_raw = read(STOP_REQUEST_FILE, MAX_STOP_BYTES)
    request = parse_stop_request(request_raw, attempt_id)
    control = _object(
        _document(read(STOP_CONTROL_FILE, MAX_STOP_BYTES), "control"),
        {
            "schema_version",
            "kind",
            "job_id",
            "attempt_id",
            "request_sha256",
            "boundary_sequence",
            "timestamp_ms",
            "final_state_sha256",
        },
        "control",
    )
    if (
        type(control["schema_version"]) is not int
        or control["schema_version"] != 1
        or control["kind"] != "offline-run-stop-control"
        or _canonical(control) != _canonical(manifest.get("stop_control"))
        or _canonical(control) != _canonical(summary.get("stop_control"))
        or control["request_sha256"] != _sha(request_raw)
        or any(
            control[key] != request[key]
            for key in ("job_id", "attempt_id", "boundary_sequence", "timestamp_ms")
        )
    ):
        raise ValueError("offline stop control is not bound to its original request")
    sequence = _integer(control["boundary_sequence"], 100_000, "control boundary")
    timestamp = _integer(control["timestamp_ms"], 5_000_000, "control timestamp")
    config = summary.get("config")
    if not isinstance(config, dict):
        raise ValueError("offline stop run configuration is missing")
    max_steps = _integer(config.get("max_steps"), 100_000, "run step budget")
    if (
        max_steps < 1
        or sequence > max_steps
        or type(summary.get("steps")) is not int
        or summary["steps"] != sequence
        or timestamp != sequence * 50
        or type(summary.get("simulated_seconds")) not in {int, float}
        or summary["simulated_seconds"] != timestamp / 1000
        or summary.get("status") != "stopped"
        or summary.get("reason") != "operator_stop"
    ):
        raise ValueError("offline stop boundary disagrees with the run outcome")
    if (
        not isinstance(terminal, dict)
        or set(terminal) != {"cause", "guard", "decision", "observation"}
        or terminal["cause"] != "operator_stop"
        or terminal["guard"] is not None
        or terminal["decision"] is not None
    ):
        raise ValueError("offline stop falsely claims terminal policy evaluation")
    runtime = _object(
        summary.get("runtime_evidence"), {"schema_version", "settings", "terminal"}, "runtime"
    )
    runtime_terminal = _object(
        runtime["terminal"],
        {"schema_version", "belief", "decision", "policy_evaluated", "interruption", "state"},
        "runtime terminal",
    )
    interruption = _object(
        runtime_terminal["interruption"],
        {"schema_version", "action", "intent", "task", "state", "reason", "evidence"},
        "runtime interruption",
    )
    if (
        any(
            type(value["schema_version"]) is not int or value["schema_version"] != 1
            for value in (runtime, runtime_terminal, interruption)
        )
        or runtime_terminal["policy_evaluated"] is not False
        or runtime_terminal["decision"] is not None
        or not isinstance(runtime_terminal["belief"], dict)
        or not isinstance(runtime_terminal["state"], dict)
        or runtime_terminal["state"].get("state") != "stopped"
        or interruption["state"] != "stopped"
        or interruption["reason"] != "operator_stop"
        or interruption["intent"] is not None
        or not isinstance(interruption["action"], dict)
        or _canonical(interruption["action"]) != _canonical(asdict(SimAction()))
    ):
        raise ValueError("offline stop lacks the worker's terminal interruption")
    final = strict_json(read("final-state.json", 4 << 20).decode("utf-8"))
    final_hash = _sha(_canonical(final))
    if (
        not isinstance(final, dict)
        or type(final.get("sequence")) is not int
        or final["sequence"] != sequence
        or type(final.get("step_ms")) is not int
        or final["step_ms"] != 50
        or not isinstance(control["final_state_sha256"], str)
        or _SHA.fullmatch(control["final_state_sha256"]) is None
        or control["final_state_sha256"] != final_hash
        or summary.get("final_state_sha256") != final_hash
    ):
        raise ValueError("offline stop final state does not prove its action boundary")
    lines = read("trace.jsonl", 64 << 20).splitlines()
    if len(lines) != sequence:
        raise ValueError("offline stop boundary disagrees with its complete trace row count")
    for index, line in enumerate(lines):
        row = _complete_stop_row(
            strict_json(line.decode("utf-8")), input_profile="input_profile" in summary
        )
        if (
            not isinstance(row, dict)
            or type(row.get("sequence")) is not int
            or row["sequence"] != index
        ):
            raise ValueError("offline stop trace has a missing or invalid action row")
        if index == sequence - 1 and row.get("after_state_sha256") != final_hash:
            raise ValueError("offline stop final trace row disagrees with the sealed state")
    if sequence == 0:
        initial = strict_json(read("initial-state.json", 4 << 20).decode("utf-8"))
        if _canonical(initial) != _canonical(final):
            raise ValueError("zero-step offline stop changed simulator state")
    return StopEvidence(request_raw, _canonical(control))
