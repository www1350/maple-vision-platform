"""Observe an engineering driver's real process exit without importing its GUI.

The original scenario report remains an inner result. Only this held-Popen
observer can qualify its normal exit; timeout/cleanup never becomes success.
"""

from __future__ import annotations

import argparse
import atexit
import faulthandler
import hashlib
import json
import math
import os
import secrets
import stat
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

ENVIRONMENT = "MAPLE_DRIVER_EXIT_OBSERVATION"
MAX_RECORD_BYTES = 2 * 1024**2
MAX_REPORT_BYTES = 4 * 1024**2
MAX_SOURCE_BYTES = 512 * 1024
MAX_TRACE_BYTES = 16 * 1024**2
MAX_TIMEOUT_RECORD_BYTES = 256 * 1024
MAX_TIMEOUT_RECORDS = 4
MAX_TIMEOUT_THREADS = 64
MAX_TIMEOUT_FRAMES = 32
_live_diagnostics = []


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False).encode() + b"\n"


def plain_path(path, *, missing=False):
    path = Path(path)
    require(".." not in path.parts, "observation paths cannot contain parent traversal")
    path = path.absolute()
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if missing:
                continue
            raise
        require(
            not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
            "observation path is a link or reparse point",
        )
        if part != path:
            require(stat.S_ISDIR(info.st_mode), "observation parent is not a directory")
    return path


def read(path, limit):
    path = plain_path(path)
    before = path.stat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "expected a plain file")
    require(before.st_size <= limit, "observation file exceeds its byte budget")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        # The quota is an admission bound, not a per-file allocation request.
        # Read one byte past the checked size; all held/path checks below stay.
        raw = stream.read(before.st_size + 1)
        held_after = os.fstat(stream.fileno())
    after = plain_path(path).stat()

    def identity(item):
        return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns

    def complete(item):
        return (*identity(item), item.st_mode, item.st_nlink, item.st_ctime_ns)

    require(
        identity(before) == identity(opened)
        and complete(before) == complete(after)
        and complete(opened) == complete(held_after)
        and len(raw) == before.st_size <= limit,
        "observation bytes changed during reading",
    )
    return raw


def descriptor(path, limit):
    raw = read(path, limit)
    return {
        "path": str(Path(path).absolute()),
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def unique(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value, "duplicate observation JSON key")
        value[key] = item
    return value


def parse(raw):
    return json.loads(raw, object_pairs_hook=unique)


def write_new(path, value):
    path = plain_path(path, missing=True)
    with path.open("xb") as stream:
        stream.write(canonical(value))
        stream.flush()


class Lifecycle:
    """Keep diagnostic files alive through interpreter finalization, not just main."""

    def __init__(self, configuration, driver):
        self.configuration = configuration
        self.directory = plain_path(configuration["directory"])
        self.driver = descriptor(driver, MAX_SOURCE_BYTES)
        require(self.driver == configuration["driver"], "observed driver source changed")
        # A raw descriptor remains open through Python object/module teardown.
        # The OS closes it on actual process exit; no finalizer can recycle it
        # underneath the shutdown watchdog.
        self.trace_fd = os.open(
            self.directory / "shutdown-tracebacks.txt", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        )
        self.sequence = 0
        self.timeout_sequence = 0
        self.operation_deadlines_seen = 0
        self.total_bytes = 0
        self.armed = False
        _live_diagnostics.append(self)
        atexit.register(self.mark, "atexit_reached")
        total_trace = self.configuration.get("total_trace_monotonic")
        if total_trace is not None:
            # A synchronous operation may never reach post_verify or the UI's
            # deadline branch. Python 3.12's monotonic clock is system-wide;
            # startup delay must not move this observation past the outer bound.
            faulthandler.dump_traceback_later(
                max(0.001, total_trace - time.monotonic()),
                repeat=False,
                file=self.trace_fd,
                exit=False,
            )
        self.mark("main_started")

    @classmethod
    def from_environment(cls, driver):
        raw = os.environ.get(ENVIRONMENT)
        if raw is None:
            return None
        value = parse(raw)
        required = {"directory", "nonce", "driver", "trace_delay"}
        require(
            isinstance(value, dict)
            and required <= set(value) <= required | {"total_trace_monotonic"},
            "invalid observation configuration",
        )
        require(
            isinstance(value["nonce"], str) and len(value["nonce"]) == 64,
            "invalid observation nonce",
        )
        require(
            type(value["trace_delay"]) in (int, float) and 0 < value["trace_delay"] <= 300,
            "invalid diagnostic delay",
        )
        if "total_trace_monotonic" in value:
            require(
                type(value["total_trace_monotonic"]) in (int, float)
                and math.isfinite(value["total_trace_monotonic"])
                and value["total_trace_monotonic"] >= 0,
                "invalid total diagnostic time",
            )
        return cls(value, Path(driver).absolute())

    def mark(self, stage, *, report=None, exit_code=None, facts=None):
        self.sequence += 1
        frames = sys._current_frames()
        threads = []
        enumerated = threading.enumerate()
        for thread in enumerated[:100]:
            frame = frames.get(thread.ident)
            threads.append(
                {
                    "name": thread.name,
                    "ident": thread.ident,
                    "native_id": thread.native_id,
                    "daemon": thread.daemon,
                    "alive": thread.is_alive(),
                    "stack": [line[:1000] for line in traceback.format_stack(frame, limit=32)]
                    if frame
                    else [],
                }
            )
        value = {
            "schema_version": 1,
            "nonce": self.configuration["nonce"],
            "pid": os.getpid(),
            "sequence": self.sequence,
            "stage": stage,
            "operation_deadlines_seen": self.operation_deadlines_seen,
            "time_ns": time.time_ns(),
            "monotonic_ns": time.monotonic_ns(),
            "driver": self.driver,
            "argv": sys.argv[:],
            "python": str(Path(sys.executable).absolute()),
            "isolated": sys.flags.isolated,
            "threads": threads,
            "total_threads": len(enumerated),
            "threads_truncated": len(enumerated) > len(threads),
            "facts": facts,
            "exit_code": exit_code,
            "report": descriptor(report, MAX_REPORT_BYTES) if report is not None else None,
        }
        raw = canonical(value)
        require(
            self.total_bytes + len(raw) <= MAX_RECORD_BYTES, "lifecycle record byte budget exceeded"
        )
        require(self.sequence <= 4, "unexpected lifecycle stage count")
        pending = self.directory / f"stage-{self.sequence:04d}.pending"
        published = self.directory / f"stage-{self.sequence:04d}.json"
        with pending.open("xb") as stream:
            stream.write(raw)
        require(not published.exists(), "lifecycle marker already exists")
        pending.rename(published)
        self.total_bytes += len(raw)
        if stage == "post_verify" and not self.armed:
            delay = self.configuration["trace_delay"]
            total_trace = self.configuration.get("total_trace_monotonic")
            # Only advance a still-pending diagnostic. Replacing an earlier or
            # already elapsed watchdog does not add useful deadline coverage;
            # in particular, an expired total deadline used to create a second
            # 1 ms native dump during normal interpreter teardown. Keep the
            # original one-shot and its descriptor alive through actual exit.
            if total_trace is None or time.monotonic() + delay < total_trace:
                faulthandler.dump_traceback_later(
                    delay, repeat=False, file=self.trace_fd, exit=False
                )
            self.armed = True

    def capture_operation_timeout(self, label, *, elapsed_seconds, timeout_seconds, busy_kind):
        """Capture frame locations without product locks, locals or source reads.

        These failure diagnostics have their own count/byte budget. They are
        neither lifecycle stages nor a claim that a managed Popen exists.
        """
        require(
            label in {"native_wait_deadline", "native_cleanup_deadline"},
            "unknown operation deadline label",
        )
        # Latch before every snapshot operation that could fail. Even if a
        # caller later swallows the deadline and writes a successful report,
        # the ordinary completion stages must retain this failure fact.
        self.operation_deadlines_seen += 1
        require(
            all(
                type(value) in (int, float) and math.isfinite(value) and value >= 0
                for value in (elapsed_seconds, timeout_seconds)
            )
            and isinstance(busy_kind, str),
            "invalid operation deadline facts",
        )
        require(self.timeout_sequence < MAX_TIMEOUT_RECORDS, "operation snapshot count exceeded")
        self.timeout_sequence += 1
        value = {
            "schema_version": 1,
            "scope": "native_operation_deadline_thread_snapshot",
            "pid": os.getpid(),
            "sequence": self.timeout_sequence,
            "label": label,
            "time_ns": time.time_ns(),
            "monotonic_ns": time.monotonic_ns(),
            "driver": self.driver,
            "elapsed_seconds": elapsed_seconds,
            "timeout_seconds": timeout_seconds,
            "busy": True,
            "busy_kind": busy_kind[:96],
            "busy_kind_truncated": len(busy_kind) > 96,
            "threads": [],
            "threads_truncated": True,
            "byte_budget_truncated": False,
        }
        frames = sys._current_frames()
        try:
            threads = {thread.ident: thread for thread in threading.enumerate()}
            identities = [threading.get_ident(), *sorted(frames.keys() - {threading.get_ident()})]
            value["total_threads_with_frames"] = len(identities)
            for ident in identities[:MAX_TIMEOUT_THREADS]:
                thread = threads.get(ident)
                frame, locations = frames.get(ident), []
                while frame is not None and len(locations) < MAX_TIMEOUT_FRAMES:
                    filename = Path(frame.f_code.co_filename)
                    # Lexical relative paths only: never resolve, stat, read a
                    # source file or retain the frame/its locals in the record.
                    for prefix, name in (
                        (Path(self.driver["path"]).parent, "driver"),
                        (Path(sys.prefix), "python"),
                        (Path(sys.base_prefix), "base_python"),
                    ):
                        if filename.is_relative_to(prefix):
                            filename = Path(name) / filename.relative_to(prefix)
                            break
                    else:
                        if filename.is_absolute():
                            filename = Path("external", *filename.parts[-4:])
                    filename, function = filename.as_posix(), frame.f_code.co_name
                    locations.append(
                        {
                            "filename": filename[:192],
                            "function": function[:96],
                            "lineno": frame.f_lineno,
                            "text_truncated": len(filename) > 192 or len(function) > 96,
                        }
                    )
                    frame = frame.f_back
                row = {
                    "ident": ident,
                    "name": thread.name[:96] if thread is not None else None,
                    "name_truncated": thread is not None and len(thread.name) > 96,
                    "native_id": thread.native_id if thread is not None else None,
                    "daemon": thread.daemon if thread is not None else None,
                    "frames": locations,
                    "frames_truncated": frame is not None,
                }
                value["threads"].append(row)
                if len(canonical(value)) > MAX_TIMEOUT_RECORD_BYTES - 1024:
                    value["threads"].pop()
                    value["byte_budget_truncated"] = True
                    break
            value["threads_truncated"] = len(value["threads"]) < len(identities)
        finally:
            # Do not keep other threads' live frames alive after the snapshot.
            frames.clear()
            frame = None
        raw = canonical(value)
        require(len(raw) <= MAX_TIMEOUT_RECORD_BYTES, "operation snapshot byte budget exceeded")
        pending = self.directory / f"operation-timeout-{self.timeout_sequence:04d}.pending"
        published = pending.with_suffix(".json")
        with pending.open("xb") as stream:
            stream.write(raw)
        require(not published.exists(), "operation snapshot already exists")
        pending.rename(published)


def mark(lifecycle, stage, **values):
    if lifecycle is not None:
        lifecycle.mark(stage, **values)


class PipeCapture:
    """Bound stored bytes while continuing to drain until our child is cleaned up."""

    def __init__(self, stream, destination, maximum):
        self.stream, self.destination, self.maximum = stream, destination, maximum
        self.observed = self.retained = 0
        self.error = None
        self.sha256 = hashlib.sha256()
        self.progress = {
            "observed_bytes": 0,
            "retained_bytes": 0,
            "sha256": self.sha256.hexdigest(),
        }
        self.exceeded = threading.Event()
        self.eof = False
        # Diagnostic readers alone are daemon threads. No business worker changes.
        # Unknown inherited pipe holders must not make the observer itself hang.
        self.thread = threading.Thread(
            target=self.run, name="driver-" + destination.stem, daemon=True
        )

    def start(self):
        self.thread.start()

    def run(self):
        try:
            with self.destination.open("xb") as output:
                while raw := os.read(self.stream.fileno(), 64 * 1024):
                    self.observed += len(raw)
                    self.progress = {
                        "observed_bytes": self.observed,
                        "retained_bytes": self.retained,
                        "sha256": self.sha256.hexdigest(),
                    }
                    prefix = raw[: max(0, self.maximum - self.retained)]
                    output.write(prefix)
                    output.flush()
                    self.retained += len(prefix)
                    self.sha256.update(prefix)
                    self.progress = {
                        "observed_bytes": self.observed,
                        "retained_bytes": self.retained,
                        "sha256": self.sha256.hexdigest(),
                    }
                    if self.observed > self.maximum:
                        self.exceeded.set()
                self.eof = True
        except BaseException as error:
            self.error = {"type": type(error).__name__, "detail": str(error)}
        finally:
            try:
                self.stream.close()
            except BaseException as error:
                if self.error is None:
                    self.error = {"type": type(error).__name__, "detail": str(error)}

    def summary(self):
        return {
            "path": str(self.destination),
            **self.progress,
            "quota_bytes": self.maximum,
            "exceeded": self.exceeded.is_set(),
            "eof": self.eof,
            "reader_alive": self.thread.is_alive(),
            "error": self.error,
        }


def stage_records(directory, *, nonce, pid, driver, argv, python, isolated):
    records = []
    identities = []
    total = 0
    for number in range(1, 5):
        path = directory / f"stage-{number:04d}.json"
        if not path.exists():
            break
        raw = read(path, MAX_RECORD_BYTES)
        total += len(raw)
        require(total <= MAX_RECORD_BYTES, "lifecycle record byte budget exceeded")
        records.append(parse(raw))
        identities.append(
            {"path": str(path), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        )
    for index, row in enumerate(records):
        require(
            isinstance(row, dict)
            and row.get("schema_version") == 1
            and type(row.get("schema_version")) is int,
            "invalid lifecycle record",
        )
        require(
            type(row.get("operation_deadlines_seen")) is int
            and row["operation_deadlines_seen"] >= 0
            and (
                index == 0
                or row["operation_deadlines_seen"] >= records[index - 1]["operation_deadlines_seen"]
            ),
            "lifecycle deadline state is missing or decreased",
        )
        require(
            row.get("nonce") == nonce
            and type(row.get("pid")) is int
            and row["pid"] == pid
            and row.get("driver") == driver
            and type(row.get("sequence")) is int
            and row["sequence"] == index + 1,
            "lifecycle marker does not belong to this held process",
        )
        require(
            row.get("argv") == argv
            and row.get("python") == python
            and type(row.get("isolated")) is int
            and row["isolated"] == isolated,
            "lifecycle marker does not match the launched arguments or interpreter",
        )
    return records, identities


def operation_timeout_records(directory, *, pid, driver):
    records = []
    for number in range(1, MAX_TIMEOUT_RECORDS + 1):
        path = directory / f"operation-timeout-{number:04d}.json"
        if not path.exists() and not path.is_symlink():
            continue
        raw = read(path, MAX_TIMEOUT_RECORD_BYTES)
        value = parse(raw)
        require(
            isinstance(value, dict)
            and type(value.get("schema_version")) is int
            and value["schema_version"] == 1
            and value.get("scope") == "native_operation_deadline_thread_snapshot"
            and type(value.get("sequence")) is int
            and value["sequence"] == number
            and type(value.get("pid")) is int
            and value["pid"] == pid
            and canonical(value.get("driver")) == canonical(driver)
            and value.get("busy") is True
            and value.get("label") in {"native_wait_deadline", "native_cleanup_deadline"}
            and all(
                type(value.get(field)) in (int, float)
                and math.isfinite(value[field])
                and value[field] >= 0
                for field in ("elapsed_seconds", "timeout_seconds")
            ),
            "operation snapshot does not belong to this held driver deadline",
        )
        records.append(
            {
                "label": value["label"],
                "elapsed_seconds": value["elapsed_seconds"],
                "timeout_seconds": value["timeout_seconds"],
                "file": {
                    "path": str(path),
                    "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                },
            }
        )
    return records


def observe(
    command,
    *,
    driver,
    report,
    scope,
    output,
    timeout=7200,
    exit_timeout=120,
    trace_delay=15,
    stream_bytes=8 * 1024**2,
    cleanup_timeout=5,
):
    require(
        all(
            type(value) in (int, float) and math.isfinite(value) and value > 0
            for value in (timeout, exit_timeout, trace_delay, cleanup_timeout)
        ),
        "timeouts must be positive and finite",
    )
    require(
        trace_delay < exit_timeout and trace_delay <= 300, "trace must precede the exit deadline"
    )
    require(
        type(stream_bytes) is int and 0 < stream_bytes <= 64 * 1024**2, "invalid stream byte budget"
    )
    require(
        isinstance(command, list) and command and all(isinstance(item, str) for item in command),
        "expected an explicit command list",
    )
    require(
        os.path.normcase(command[0]) == os.path.normcase(str(Path(sys.executable).absolute())),
        "observer and driver must use the same explicit interpreter",
    )
    driver = plain_path(driver)
    matches = [i for i, item in enumerate(command) if i and Path(item).absolute() == driver]
    require(len(matches) == 1, "command must contain the exact driver once")
    require(
        command[1 : matches[0]] in ([], ["-I", "-B", "-X", "utf8"]),
        "unexpected driver isolation command",
    )
    actual_argv = command[matches[0] :]
    isolated = int("-I" in command[1 : matches[0]])
    report, output = plain_path(report, missing=True), plain_path(output, missing=True)
    require(
        not report.exists() and not output.exists(), "report and observation output must be fresh"
    )
    require(
        not report.is_relative_to(output)
        and not output.is_relative_to(report.parent)
        and not driver.is_relative_to(output),
        "observation output overlaps report or driver",
    )
    require(ENVIRONMENT not in os.environ, "nested or inherited observer configuration")
    before = descriptor(driver, MAX_SOURCE_BYTES)
    observer_before = descriptor(Path(__file__), MAX_SOURCE_BYTES)
    output.mkdir(parents=True)
    nonce = secrets.token_hex(32)
    started = time.monotonic()
    total_trace_margin = min(trace_delay, timeout / 2)
    total_trace = started + timeout - total_trace_margin
    configuration = {
        "directory": str(output),
        "nonce": nonce,
        "driver": before,
        "trace_delay": trace_delay,
        "total_trace_monotonic": total_trace,
    }
    environment = {**os.environ, ENVIRONMENT: canonical(configuration).decode().strip()}
    launch = {
        "schema_version": 1,
        "command": command,
        "cwd": str(Path.cwd()),
        "driver": before,
        "observer": observer_before,
        "nonce": nonce,
        "inherited_environment_unchanged_except": [ENVIRONMENT],
        "timeout_seconds": timeout,
        "post_verify_timeout_seconds": exit_timeout,
        "stream_quota_bytes": stream_bytes,
        "started_monotonic": started,
        "total_trace_monotonic": total_trace,
        "total_trace_margin_seconds": total_trace_margin,
    }
    write_new(output / "launch.json", launch)
    child = None
    captures = []
    failure = None
    cleanup = {"terminate_requested": False, "kill_requested": False, "unknown_descendants": True}
    code = None
    records = []
    marker_files = []
    trace_identity = None
    heartbeat = started
    post_verify_seen = None

    def fail(reason, error=None):
        nonlocal failure
        if failure is None:
            failure = {
                "schema_version": 1,
                "passed": False,
                "reason": reason,
                "error": error,
                "time_ns": time.time_ns(),
                "driver_pid": child.pid if child else None,
                "poll_at_failure": child.poll() if child else None,
                "streams": [capture.summary() for capture in captures],
            }
            try:
                write_new(output / "failure-before-cleanup.json", failure)
            except BaseException as recording_error:
                failure["recording_error"] = {
                    "type": type(recording_error).__name__,
                    "detail": str(recording_error),
                }
                print(
                    "Driver failure could not be sealed: " + repr(failure),
                    file=sys.stderr,
                    flush=True,
                )

    try:
        child = subprocess.Popen(
            command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0
        )
        for stream, name in ((child.stdout, "stdout.log"), (child.stderr, "stderr.log")):
            capture = PipeCapture(stream, output / name, stream_bytes)
            captures.append(capture)
            capture.start()
        while True:
            if any(capture.exceeded.is_set() or capture.error for capture in captures):
                fail("driver_stream_quota_or_capture_failed")
                break
            for name, maximum in (("shutdown-tracebacks.txt", MAX_TRACE_BYTES),):
                path = output / name
                if path.exists():
                    require(
                        plain_path(path).stat().st_size <= maximum,
                        "diagnostic byte budget exceeded",
                    )
            records, marker_files = stage_records(
                output,
                nonce=nonce,
                pid=child.pid,
                driver=before,
                argv=actual_argv,
                python=command[0],
                isolated=isolated,
            )
            if post_verify_seen is None and any(row["stage"] == "post_verify" for row in records):
                post_verify_seen = time.monotonic()
            if child.poll() is not None:
                code = child.wait(timeout=0)
                break
            now = time.monotonic()
            if now - heartbeat >= 30:
                print(
                    json.dumps(
                        {
                            "observing_driver_pid": child.pid,
                            "elapsed_seconds": round(now - started, 1),
                            "last_stage": records[-1]["stage"] if records else None,
                            "stream_bytes": [capture.observed for capture in captures],
                        }
                    ),
                    flush=True,
                )
                heartbeat = now
            if post_verify_seen is not None and now - post_verify_seen >= exit_timeout:
                fail("driver_did_not_exit_after_post_verify")
                break
            if now - started >= timeout:
                fail("driver_total_timeout")
                break
            time.sleep(0.05)
    except BaseException as error:
        fail("observation_failed", {"type": type(error).__name__, "detail": str(error)})
    finally:
        if child is not None and failure is not None and child.poll() is None:
            # Failure is already sealed. Only this held Popen is cleaned up;
            # neither action qualifies normal driver or business shutdown.
            try:
                cleanup["terminate_requested"] = True
                child.terminate()
                try:
                    code = child.wait(timeout=cleanup_timeout)
                except subprocess.TimeoutExpired:
                    cleanup["kill_requested"] = True
                    child.kill()
                    code = child.wait(timeout=cleanup_timeout)
            except BaseException as cleanup_error:
                cleanup["error"] = {
                    "type": type(cleanup_error).__name__,
                    "detail": str(cleanup_error),
                }
                cleanup["still_alive"] = child.poll() is None
        if child is not None and code is None and child.poll() is not None:
            code = child.wait(timeout=0)
        for capture in captures:
            if capture.thread.ident is not None:
                capture.thread.join(timeout=cleanup_timeout)
        if child is not None:
            active_readers = {capture.stream for capture in captures if capture.thread.is_alive()}
            for stream in (child.stdout, child.stderr):
                if stream is not None and stream not in active_readers:
                    try:
                        stream.close()
                    except BaseException as close_error:
                        cleanup.setdefault("pipe_errors", []).append(
                            {"type": type(close_error).__name__, "detail": str(close_error)}
                        )
    try:
        require(child is not None, "driver was not launched")
        require(failure is None, "driver observation already failed")
        require(code == 0, "driver exited nonzero")
        require(not cleanup.get("pipe_errors"), "driver pipe closure failed")
        require(
            all(
                capture.eof
                and not capture.thread.is_alive()
                and not capture.exceeded.is_set()
                and capture.error is None
                for capture in captures
            ),
            "driver pipes did not close normally within their budgets",
        )
        records, marker_files = stage_records(
            output,
            nonce=nonce,
            pid=child.pid,
            driver=before,
            argv=actual_argv,
            python=command[0],
            isolated=isolated,
        )
        returning = [row for row in records if row["stage"] == "main_returning"]
        require(
            [row["stage"] for row in records]
            == ["main_started", "post_verify", "main_returning", "atexit_reached"]
            and len(returning) == 1,
            "driver omitted or reordered its completion markers",
        )
        require(
            all(row["operation_deadlines_seen"] == 0 for row in records),
            "driver recorded an operation deadline before reporting success",
        )
        require(
            type(returning[0]["exit_code"]) is int and returning[0]["exit_code"] == 0,
            "driver did not declare a successful main return",
        )
        report_identity = descriptor(report, MAX_REPORT_BYTES)
        require(
            returning[0]["report"] == report_identity,
            "report differs from this process's main-returning bytes",
        )
        value = parse(read(report, MAX_REPORT_BYTES))
        require(
            isinstance(value, dict)
            and type(value.get("schema_version")) is int
            and value["schema_version"] == 1
            and value.get("passed") is True
            and value.get("scope") == scope
            and value.get("ready_for_user_acceptance") is False,
            "original scenario report did not pass its declared engineering scope",
        )
        require(
            descriptor(driver, MAX_SOURCE_BYTES) == before
            and descriptor(Path(__file__), MAX_SOURCE_BYTES) == observer_before,
            "driver or observer source changed",
        )
        require(
            descriptor(report, MAX_REPORT_BYTES) == report_identity,
            "scenario report changed during qualification",
        )
        for capture in captures:
            saved = descriptor(capture.destination, stream_bytes)
            require(
                saved["bytes"] == capture.retained
                and saved["sha256"] == capture.sha256.hexdigest(),
                "captured driver stream changed",
            )
        trace_identity = descriptor(output / "shutdown-tracebacks.txt", MAX_TRACE_BYTES)
    except BaseException as error:
        fail(
            "driver_exit_or_report_not_qualified",
            {"type": type(error).__name__, "detail": str(error)},
        )
    operation_timeouts, timeout_record_error = [], None
    try:
        operation_timeouts = operation_timeout_records(
            output, pid=child.pid if child else None, driver=before
        )
        if operation_timeouts:
            fail("native_operation_deadline_observed")
        for number in range(1, MAX_TIMEOUT_RECORDS + 1):
            pending = output / f"operation-timeout-{number:04d}.pending"
            if pending.exists() or pending.is_symlink():
                fail("native_operation_deadline_snapshot_incomplete")
    except BaseException as error:
        timeout_record_error = {"type": type(error).__name__, "detail": str(error)}
        fail("native_operation_deadline_snapshot_invalid", timeout_record_error)
    retained_artifacts, artifact_errors = [], []
    timeout_identities = {row["file"]["path"]: row["file"] for row in operation_timeouts}
    paths = [
        (output / "launch.json", MAX_RECORD_BYTES),
        (output / "failure-before-cleanup.json", MAX_RECORD_BYTES),
        (output / "shutdown-tracebacks.txt", MAX_TRACE_BYTES),
        (report, MAX_REPORT_BYTES),
        *((output / f"stage-{number:04d}.json", MAX_RECORD_BYTES) for number in range(1, 5)),
        *(
            (output / f"operation-timeout-{number:04d}.{suffix}", MAX_TIMEOUT_RECORD_BYTES)
            for number in range(1, MAX_TIMEOUT_RECORDS + 1)
            for suffix in ("json", "pending")
        ),
        *((capture.destination, stream_bytes) for capture in captures),
    ]
    for path, limit in paths:
        try:
            if path.exists():
                identity = descriptor(path, limit)
                if str(path) in timeout_identities:
                    require(identity == timeout_identities[str(path)], "operation snapshot changed")
                retained_artifacts.append(identity)
        except BaseException as error:
            artifact_errors.append(
                {"path": str(path), "type": type(error).__name__, "detail": str(error)}
            )
    if artifact_errors:
        fail("observer_artifact_binding_failed", artifact_errors)
    result = {
        "schema_version": 1,
        "scope": "held_engineering_driver_process_exit",
        "passed": failure is None,
        "ready_for_user_acceptance": False,
        "driver_pid": child.pid if child else None,
        "held_Popen_exit_code": code,
        "normal_exit_observed": code == 0
        and not cleanup["terminate_requested"]
        and not cleanup["kill_requested"],
        "cleanup": cleanup,
        "failure": failure,
        "launch": launch,
        "elapsed_seconds": time.monotonic() - started,
        "streams": [capture.summary() for capture in captures],
        "scenario_report": returning[0]["report"] if failure is None else None,
        "lifecycle_stages": [row["stage"] for row in records],
        "lifecycle_files": marker_files,
        "operation_timeouts": operation_timeouts,
        "operation_timeout_record_error": timeout_record_error,
        "shutdown_traceback": trace_identity,
        "retained_artifacts": retained_artifacts,
        "artifact_errors": artifact_errors,
    }
    write_new(output / "driver-exit.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--driver", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--scope", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=7200)
    parser.add_argument("--exit-timeout", type=float, default=120)
    parser.add_argument("--trace-delay", type=float, default=15)
    parser.add_argument("--stream-bytes", type=int, default=8 * 1024**2)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    result = observe(
        command,
        driver=args.driver,
        report=args.report,
        scope=args.scope,
        output=args.output,
        timeout=args.timeout,
        exit_timeout=args.exit_timeout,
        trace_delay=args.trace_delay,
        stream_bytes=args.stream_bytes,
    )
    print(
        json.dumps(
            {
                "passed": result["passed"],
                "driver_pid": result["driver_pid"],
                "held_Popen_exit_code": result["held_Popen_exit_code"],
                "receipt": str(args.output / "driver-exit.json"),
            }
        ),
        flush=True,
    )
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
