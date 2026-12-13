"""Explicit self-authored desktop practice hosted by the workspace executor.

The root Workbench lease outlives every admitted function. Saved reads do not
construct a loop or use simulator truth; only closed, bound evidence is shown.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import sys
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from uuid import uuid4

from .owned_desktop_evidence import MAX_PNG_BYTES
from .owned_desktop_evidence import MAX_TOTAL_BYTES as EVIDENCE_BYTES
from .owned_desktop_loop import OwnedDesktopLoop
from .owned_desktop_protocol import SCOPE, canonical, strict_json
from .owned_desktop_review import build_owned_desktop_review, capture_owned_desktop_review
from .workbench import Workbench

if TYPE_CHECKING:
    from .owned_desktop_feedback import CapturedOwnedDesktopFeedback

MAX_JOBS = 8
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_RECORD_BYTES = 512 * 1024
JOB_RESERVE = EVIDENCE_BYTES + 3 * MAX_RECORD_BYTES
_ID = re.compile(r"[0-9a-f]{32}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_REASON = re.compile(r"[a-z][a-z0-9_]{0,239}\Z")
_LIMITS = {"moves": 40, "casts": 1, "capture_attempts": 60, "duration_ms": 10000}
_COUNTS = {"move": 40, "cast": 1, "frames": 60, "unconfirmed": 41, "capture_attempts": 60}


class OwnedDesktopConflict(ValueError):
    """The requested practice transition or exact saved record is unavailable."""


class OwnedDesktopUnavailable(OSError):
    """This host cannot run its own native Windows practice window."""


class PracticeLoop(Protocol):
    run_id: str

    @property
    def active(self) -> bool: ...

    @property
    def owned_work_active(self) -> bool: ...

    def start(self) -> dict[str, Any]: ...

    def step(self) -> dict[str, Any] | None: ...

    def stop(self, reason: str = "manual_takeover") -> None: ...

    def close(self) -> dict[str, Any]: ...


@dataclass
class _Job:
    id: str
    loop: PracticeLoop
    request: dict[str, Any]
    request_sha256: str
    state: str = "queued"
    stop_requested: bool = False
    future: Future[None] | None = None
    result: dict[str, Any] | None = None

    @property
    def pending(self) -> bool:
        return self.future is None or not self.future.done()


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _encoded(value: object) -> bytes:
    return canonical(value) + b"\n"


def _object(raw: bytes) -> dict[str, Any]:
    try:
        value = strict_json(raw)
    except (ValueError, TypeError, RecursionError) as exc:
        raise OwnedDesktopConflict("练习记录格式无法核对，原件已保留。") from exc
    if type(value) is not dict:
        raise OwnedDesktopConflict("练习记录必须是独立对象。")
    return value


def _redirected(path: Path) -> bool:
    junction = getattr(path, "is_junction", None)
    return path.is_symlink() or (callable(junction) and bool(junction()))


def _identity(path: Path, *, directory: bool) -> tuple[int, int]:
    metadata = path.lstat()
    regular = stat.S_ISDIR(metadata.st_mode) if directory else stat.S_ISREG(metadata.st_mode)
    if _redirected(path) or not regular or (not directory and metadata.st_nlink != 1):
        raise OwnedDesktopConflict("练习保存位置包含链接或未知文件，原件已保留。")
    return metadata.st_dev, metadata.st_ino


def _valid_counts(value: object) -> bool:
    return (
        type(value) is dict
        and set(value) == set(_COUNTS)
        and all(
            type(value[key]) is int and 0 <= value[key] <= high for key, high in _COUNTS.items()
        )
        and value["capture_attempts"] >= value["frames"]
    )


class OwnedDesktopWorkbench:
    """One fixed loop at a time, submitted to the actual workspace executor."""

    def __init__(
        self,
        manager: Workbench,
        *,
        loop_factory: Callable[[Path], PracticeLoop] = OwnedDesktopLoop,
    ) -> None:
        if not manager.guard.in_transaction:
            raise OwnedDesktopConflict("工作区没有保持实际归属占用，不能准备练习。")
        self.manager = manager
        self.root = manager.root / "owned-desktop-practice"
        self.root.mkdir(exist_ok=True)
        self._root_identity = _identity(self.root, directory=True)
        self._factory = loop_factory
        self.available = sys.platform == "win32" or loop_factory is not OwnedDesktopLoop
        self._lock = threading.RLock()
        self._jobs: dict[str, _Job] = {}
        self._closing = False
        self._root_check()
        # There may be only one controller for a workspace executor. A new
        # wrapper must not relabel an older wrapper's live request as saved
        # history or hide it from the managed process shutdown inventory.
        # Job admission also holds manager.lock, so this inspection cannot
        # race a new entry; Future.done() is the actual task completion fact.
        with manager.lock:
            previous = getattr(manager, "_owned_desktop_practice_owner", None)
            if previous is not None and (
                not isinstance(previous, OwnedDesktopWorkbench)
                or not previous._closing
                or any(job.pending for job in previous._jobs.values())
            ):
                raise OwnedDesktopConflict("此工作区的练习控制器尚未关闭，不能另建控制器。")
            manager._owned_desktop_practice_owner = self

    def _root_check(self) -> None:
        if _identity(self.root, directory=True) != self._root_identity:
            raise OwnedDesktopConflict("练习保存目录已变化，停止继续读取或写入。")
        for parent in self.root.parents:
            _identity(parent, directory=True)

    def _path(self, identity: str) -> Path:
        if type(identity) is not str or _ID.fullmatch(identity) is None:
            raise KeyError("unknown owned desktop practice")
        self._root_check()
        path = self.root / identity
        try:
            _identity(path, directory=True)
        except FileNotFoundError as exc:
            raise KeyError(identity) from exc
        return path

    def _chain(self, path: Path) -> list[tuple[Path, tuple[int, int]]]:
        self._root_check()
        relative = path.relative_to(self.root)
        chain = [(self.root, self._root_identity)]
        current = self.root
        for part in relative.parts[:-1]:
            current /= part
            chain.append((current, _identity(current, directory=True)))
        return chain

    def _read(self, path: Path, maximum: int = MAX_RECORD_BYTES) -> bytes:
        chain = self._chain(path)
        expected = _identity(path, directory=False)
        descriptor = os.open(
            path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        )
        with os.fdopen(descriptor, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
                or metadata.st_size > maximum
                or (metadata.st_dev, metadata.st_ino) != expected
            ):
                raise OwnedDesktopConflict("练习文件已变化或超出保存上限。")
            raw = stream.read(maximum + 1)
        if (
            len(raw) > maximum
            or _identity(path, directory=False) != expected
            or any(_identity(item, directory=True) != identity for item, identity in chain)
        ):
            raise OwnedDesktopConflict("练习文件在读取期间发生变化。")
        return raw

    def _create(self, path: Path, value: object) -> bytes:
        raw = _encoded(value)
        if len(raw) > MAX_RECORD_BYTES:
            raise OwnedDesktopConflict("练习记录超出大小上限。")
        chain = self._chain(path)
        descriptor = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600
        )
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if any(_identity(item, directory=True) != identity for item, identity in chain):
            raise OwnedDesktopConflict("保存期间目录发生变化，部分现场已保留。")
        return raw

    def _inventory(self) -> tuple[int, int]:
        self._root_check()
        pending = [(self.root, 0)]
        total = entries = seen = 0
        while pending:
            directory, depth = pending.pop()
            _identity(directory, directory=True)
            for path in directory.iterdir():
                seen += 1
                entries += int(depth == 0)
                if seen > MAX_JOBS * 160 or depth > 4:
                    raise OwnedDesktopConflict("练习库存超出可核对范围，原件已保留。")
                metadata = path.lstat()
                if stat.S_ISDIR(metadata.st_mode):
                    _identity(path, directory=True)
                    pending.append((path, depth + 1))
                else:
                    _identity(path, directory=False)
                    total += metadata.st_size
                if total > MAX_TOTAL_BYTES:
                    raise OwnedDesktopConflict("练习保存空间已达到上限，原件已保留。")
        return entries, total

    def _request(self, identity: str) -> tuple[dict[str, Any], str]:
        raw = self._read(self._path(identity) / "request.json")
        row = _object(raw)
        if (
            set(row) != {"schema_version", "id", "run_id", "created_at", "scope", "limits"}
            or type(row["schema_version"]) is not int
            or row["schema_version"] != 1
            or row["id"] != identity
            or type(row["run_id"]) is not str
            or _ID.fullmatch(row["run_id"]) is None
            or row["scope"] != SCOPE
            or type(row["created_at"]) is not str
            or len(row["created_at"]) > 100
            or canonical(row["limits"]) != canonical(_LIMITS)
        ):
            raise OwnedDesktopConflict("练习请求身份或固定范围无法核对。")
        return row, _sha(raw)

    def _record(self, identity: str) -> tuple[dict[str, Any], dict[str, Any]]:
        request, request_sha = self._request(identity)
        row = _object(self._read(self._path(identity) / "result.json"))
        required = {
            "schema_version",
            "id",
            "run_id",
            "scope",
            "request_sha256",
            "state",
            "reason",
            "counts",
            "verified",
            "result_status",
            "stop_requested",
            "manifest_sha256",
            "review_sha256",
            "frame_members",
            "real_client_result",
            "ready_for_user_acceptance",
        }
        if (
            set(row) != required
            or type(row["schema_version"]) is not int
            or row["schema_version"] != 1
            or any(row[key] != request[key] for key in ("id", "run_id", "scope"))
            or row["request_sha256"] != request_sha
            or row["state"] not in {"finished", "failed"}
            or type(row["reason"]) is not str
            or _REASON.fullmatch(row["reason"]) is None
            or type(row["verified"]) is not bool
            or type(row["stop_requested"]) is not bool
            or row["real_client_result"] is not False
            or row["ready_for_user_acceptance"] is not False
            or (row["counts"] is not None and not _valid_counts(row["counts"]))
            or type(row["frame_members"]) is not list
        ):
            raise OwnedDesktopConflict("练习结果与原请求不一致。")
        if row["verified"]:
            if (
                not _valid_counts(row["counts"])
                or row["result_status"] not in {"prefix_saved", "stopped", "failed"}
                or any(
                    type(row[key]) is not str or _HASH.fullmatch(row[key]) is None
                    for key in ("manifest_sha256", "review_sha256")
                )
                or len(row["frame_members"]) != row["counts"]["frames"]
                or (row["state"] == "failed") != (row["result_status"] == "failed")
            ):
                raise OwnedDesktopConflict("已核验练习结果缺少准确保存关联。")
            for sequence, member in enumerate(row["frame_members"]):
                if (
                    type(member) is not dict
                    or set(member) != {"sequence", "path", "bytes", "sha256"}
                    or type(member["sequence"]) is not int
                    or member["sequence"] != sequence
                    or member["path"] != f"frames/{sequence:06d}.png"
                    or type(member["bytes"]) is not int
                    or not 0 < member["bytes"] <= MAX_PNG_BYTES
                    or type(member["sha256"]) is not str
                    or _HASH.fullmatch(member["sha256"]) is None
                ):
                    raise OwnedDesktopConflict("练习图片清单不完整。")
        elif (
            row["manifest_sha256"] is not None
            or row["review_sha256"] is not None
            or row["frame_members"]
            or row["result_status"] is not None
            or (row["counts"] is not None and any(row["counts"].values()))
        ):
            raise OwnedDesktopConflict("未封存结果不能声明已验证图片或动作。")
        return request, row

    def _base(self, identity: str, created: str | None = None) -> dict[str, Any]:
        return {
            "id": identity,
            "scope": SCOPE,
            "state": "interrupted",
            "terminal": True,
            "created_at": created,
            "stop_requested": False,
            "reason": "process_interrupted",
            "counts": None,
            "verified": False,
            "review_available": False,
            "result_status": None,
            "real_client_result": False,
            "ready_for_user_acceptance": False,
        }

    def _result_detail(self, request: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        row = self._base(request["id"], request["created_at"])
        row.update(
            {
                name: result[name]
                for name in (
                    "state",
                    "stop_requested",
                    "reason",
                    "counts",
                    "verified",
                    "result_status",
                )
            }
        )
        row["review_available"] = result["verified"]
        return _object(_encoded(row))

    def _live_detail(self, job: _Job) -> dict[str, Any]:
        row = self._base(job.id, job.request["created_at"])
        if job.pending:
            row.update(
                state=job.state, terminal=False, stop_requested=job.stop_requested, reason=None
            )
        elif job.result is not None:
            # These are this controller's observed completion facts, retained
            # even if a file is later lost. Every actual review/frame response
            # separately rechecks the saved original bytes and projection.
            row = self._result_detail(job.request, job.result)
            row["stop_requested"] = row["stop_requested"] or job.stop_requested
        return row

    def detail(self, identity: str) -> dict[str, Any]:
        if type(identity) is not str or _ID.fullmatch(identity) is None:
            raise KeyError(identity)
        with self._lock:
            job = self._jobs.get(identity)
            if job is not None:
                return self._live_detail(job)
        # Saved file I/O never holds the stop/admission mutex. A blocked disk
        # read or passive verification must not block stopping another job.
        self._path(identity)
        try:
            request, result = self._record(identity)
            return self._result_detail(request, result)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return self._base(identity)

    def busy_jobs(self) -> list[dict[str, str]]:
        with self._lock:
            return [
                {"id": job.id, "state": job.state} for job in self._jobs.values() if job.pending
            ]

    def catalog(self) -> dict[str, Any]:
        self._root_check()
        names: list[str] = []
        unknown = 0
        for index, path in enumerate(self.root.iterdir()):
            if index >= MAX_JOBS * 2:
                unknown += 1
                break
            if _ID.fullmatch(path.name) is not None and path.is_dir() and not _redirected(path):
                names.append(path.name)
            else:
                unknown += 1
        saved = {}
        for name in sorted(names):
            try:
                saved[name] = self.detail(name)
            except (OSError, ValueError, KeyError, TypeError):
                saved[name] = self._base(name)
        with self._lock:
            # Overlay one memory-only snapshot, including an accepted request
            # that appeared during the directory read. IDs and states share
            # this snapshot; no storage access extends the mutex lifetime.
            for identity, job in self._jobs.items():
                saved[identity] = self._live_detail(job)
            sessions = list(saved.values())
            sessions.sort(key=lambda row: (row["created_at"] or "", row["id"]), reverse=True)
            busy = [row for row in sessions if not row["terminal"]]
            return {
                "available": self.available,
                "closing": self._closing,
                "scope": SCOPE,
                "active_id": None if not busy else busy[0]["id"],
                "sessions": sessions,
                "limits": {"max_jobs": MAX_JOBS, "max_total_bytes": MAX_TOTAL_BYTES},
                "unknown_entries": unknown,
                "real_client_result": False,
                "ready_for_user_acceptance": False,
            }

    def start(self) -> dict[str, Any]:
        with self._lock, self.manager.lock:
            if self._closing or self.busy_jobs():
                raise OwnedDesktopConflict("已有练习尚未结束，不能再次开始。")
            if not self.available:
                raise OwnedDesktopUnavailable("此设备只能回看已有记录；自有窗口练习需要 Windows。")
            if not self.manager.guard.in_transaction:
                raise OwnedDesktopConflict("工作区占用已结束，不能开始练习。")
            with self.manager.db() as db:
                if db.execute(
                    "SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running')"
                ).fetchone()[0]:
                    raise OwnedDesktopConflict("请先等待当前工作区任务结束。")
            entries, total = self._inventory()
            if entries >= MAX_JOBS or total + JOB_RESERVE > MAX_TOTAL_BYTES:
                raise OwnedDesktopConflict("练习保存容量已满，原记录已保留。")
            identity = uuid4().hex
            directory = self.root / identity
            loop = self._factory(directory / "evidence")
            if type(loop.run_id) is not str or _ID.fullmatch(loop.run_id) is None:
                raise OwnedDesktopConflict("自有窗口尝试身份无效。")
            directory.mkdir()
            request = {
                "schema_version": 1,
                "id": identity,
                "run_id": loop.run_id,
                "created_at": datetime.now(UTC).isoformat(),
                "scope": SCOPE,
                "limits": _LIMITS,
            }
            request_raw = self._create(directory / "request.json", request)
            job = _Job(identity, loop, _object(request_raw), _sha(request_raw))
            self._jobs[identity] = job
            try:
                job.future = self.manager.executor.submit(self._run, job)
            except Exception:
                job.future = Future()
                job.result = self._failed(job, "submission_failed")
                try:
                    self._create(directory / "result.json", job.result)
                finally:
                    job.future.set_result(None)
                raise
            return self.detail(identity)

    def _set_state(self, job: _Job, state: str) -> None:
        with self._lock:
            job.state = (
                "stop_requested"
                if job.stop_requested and state in {"starting", "running"}
                else state
            )

    def _save_failure(self, job: _Job, stage: str, exc: Exception) -> None:
        """Best-effort create-only private diagnostic; never rewrite a result."""
        try:
            self._create(
                self.root / job.id / ("failure-" + stage + ".json"),
                {
                    "schema_version": 1,
                    "id": job.id,
                    "run_id": job.loop.run_id,
                    "stage": stage,
                    "exception_type": type(exc).__name__,
                    "message": str(exc)[:2048],
                },
            )
        except Exception:
            pass

    def _await_quiescence(self, job: _Job) -> None:
        waiter = threading.Event()
        unknown_saved = False
        while True:
            try:
                if not job.loop.owned_work_active:
                    return
            except Exception as exc:
                if not unknown_saved:
                    self._save_failure(job, "exit-state", exc)
                    unknown_saved = True
            # A failed state query is not a proof of exit. The executor and
            # its workspace lease remain held while actual owned work is
            # alive or unconfirmed; there is no seal or command retry here.
            waiter.wait(0.05)

    def _failed(self, job: _Job, reason: str, *, cancelled: bool = False) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "id": job.id,
            "run_id": job.loop.run_id,
            "scope": SCOPE,
            "request_sha256": job.request_sha256,
            "state": "finished" if cancelled else "failed",
            "reason": reason,
            "counts": dict.fromkeys(_COUNTS, 0) if cancelled else None,
            "verified": False,
            "result_status": None,
            "stop_requested": job.stop_requested,
            "manifest_sha256": None,
            "review_sha256": None,
            "frame_members": [],
            "real_client_result": False,
            "ready_for_user_acceptance": False,
        }

    def _run(self, job: _Job) -> None:
        directory = self.root / job.id
        started = False
        error: str | None = None
        try:
            with self._lock:
                cancelled = job.stop_requested or self._closing
                self._set_state(job, "starting")
            if cancelled:
                result = self._failed(job, "cancelled_before_start", cancelled=True)
            else:
                failure_stage = "start_failed"
                try:
                    started = True
                    job.loop.start()
                    failure_stage = "execution_failed"
                    self._set_state(job, "running")
                    while job.loop.active:
                        job.loop.step()
                except Exception as exc:
                    error = failure_stage
                    self._save_failure(job, "execution", exc)
                finally:
                    self._set_state(job, "finalizing")
                    try:
                        job.loop.close()
                    except Exception as exc:
                        # A rejected ready message can also prevent sealing.
                        # Keep both private diagnostics and surface the first error.
                        error = error or "seal_failed"
                        self._save_failure(job, "seal", exc)
                    # A failed close is not permission to release the root
                    # workspace lease. Wait for the actual held work only;
                    # never retry actions, adopt a PID, or backfill a seal.
                    self._await_quiescence(job)
                if error is not None:
                    result = self._failed(job, error)
                else:
                    captured = build_owned_desktop_review(directory / "evidence")
                    review = captured["review"]
                    if review["run_id"] != job.loop.run_id or review["scope"] != SCOPE:
                        raise OwnedDesktopConflict("回看来源不属于本次明确请求。")
                    review = {**review, "id": job.id}
                    review_raw = self._create(directory / "review.json", review)
                    result = {
                        **self._failed(job, review["reason"]),
                        "state": "failed" if review["result_status"] == "failed" else "finished",
                        "counts": review["counts"],
                        "verified": True,
                        "result_status": review["result_status"],
                        "manifest_sha256": captured["manifest_sha256"],
                        "review_sha256": _sha(review_raw),
                        "frame_members": captured["frame_members"],
                    }
            self._set_state(job, "finalizing")
            job.result = result
            self._create(directory / "result.json", result)
        except Exception as exc:
            # Keep every original and partial file. An incomplete result is
            # never reconstructed from simulator truth or retried on reopen.
            job.result = self._failed(job, "result_save_failed")
            self._save_failure(job, "result", exc)
            if started:
                try:
                    job.loop.stop("service_failed")
                finally:
                    self._await_quiescence(job)
        finally:
            self._set_state(job, "finalizing")

    def stop(self, identity: str, reason: str = "manual_takeover") -> dict[str, Any]:
        with self._lock:
            if type(identity) is not str or _ID.fullmatch(identity) is None:
                raise KeyError(identity)
            job = self._jobs.get(identity)
            pending = job is not None and job.pending
            if pending:
                assert job is not None
                job.stop_requested = True
                job.state = "stop_requested" if job.state != "finalizing" else "finalizing"
        if not pending:
            return self.detail(identity)
        assert job is not None
        job.loop.stop(reason)
        # Stopping held work must not depend on a still-readable save path.
        # Return actual live state even if another process moved that path.
        with self._lock:
            if job.pending:
                row = self._base(identity, job.request["created_at"])
                row.update(state=job.state, terminal=False, stop_requested=True, reason=None)
                return row
        try:
            answer = self.detail(identity)
            answer["stop_requested"] = True
            return answer
        except (OSError, ValueError, KeyError, TypeError):
            # The held function may return during stop while its saved path
            # is missing. The stop still happened; report that known fact and
            # the actual return, without inventing a readable result or counts.
            row = self._base(identity, job.request["created_at"])
            row.update(state="failed", reason="result_unavailable", stop_requested=True)
            return row

    def close(self) -> dict[str, bool]:
        with self._lock:
            self._closing = True
            active = [job.id for job in self._jobs.values() if job.pending]
        for identity in active:
            self.stop(identity, "service_closed")
        running = bool(self.busy_jobs())
        return {"closed": not running, "job_running": running}

    def _capture_saved(
        self, identity: str, *, include_frames: bool = False
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, bytes]]:
        with self._lock:
            job = self._jobs.get(identity)
            if job is not None and job.pending:
                raise OwnedDesktopConflict("练习尚未确认结束，暂不能回看。")
        _, result = self._record(identity)
        if not result["verified"]:
            raise OwnedDesktopConflict("本次没有完整封存的回看，原始现场已保留。")
        directory = self._path(identity)
        manifest_raw = self._read(directory / "evidence" / "manifest.json")
        if _sha(manifest_raw) != result["manifest_sha256"]:
            raise OwnedDesktopConflict("练习封存摘要已变化，拒绝回看。")
        manifest = _object(manifest_raw)
        if manifest.get("run_id") != result["run_id"] or manifest.get("producer") != SCOPE:
            raise OwnedDesktopConflict("练习封存不属于本次请求。")
        raw = self._read(directory / "review.json")
        if _sha(raw) != result["review_sha256"]:
            raise OwnedDesktopConflict("练习回看记录已变化。")
        review = _object(raw)
        if any(
            review.get(name) != result[name]
            for name in ("id", "run_id", "scope", "result_status", "reason", "counts")
        ):
            raise OwnedDesktopConflict("练习回看与结果记录不一致。")
        # A rewritten result.json cannot certify its own rewritten public
        # projection. Reopen the original sealed bytes with the passive
        # verifier and derive the allowed projection from that one exact
        # capture. This also checks the source summary, trace and PNGs;
        # normal catalog polling intentionally does not perform this work.
        try:
            if include_frames:
                captured, frames = capture_owned_desktop_review(directory / "evidence")
            else:
                captured, frames = build_owned_desktop_review(directory / "evidence"), {}
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            raise OwnedDesktopConflict("原练习证据无法完整核对，拒绝回看。") from exc
        expected_review = {**captured["review"], "id": identity}
        if (
            captured["manifest_sha256"] != result["manifest_sha256"]
            or raw != _encoded(expected_review)
            or canonical(result["frame_members"]) != canonical(captured["frame_members"])
        ):
            raise OwnedDesktopConflict("回看投影或图片清单与原始封存不一致。")
        return result, review, frames

    def _saved(self, identity: str) -> tuple[dict[str, Any], dict[str, Any]]:
        result, review, _ = self._capture_saved(identity)
        return result, review

    def capture_feedback(self, identity: str) -> CapturedOwnedDesktopFeedback:
        """Capture a closed, registered run without holding the control mutex.

        This trusted service seam accepts only an existing job identifier. It
        never starts a loop and returns no private evidence or filesystem path.
        """
        from .owned_desktop_feedback import build_owned_desktop_feedback

        result, review, frames = self._capture_saved(identity, include_frames=True)
        return build_owned_desktop_feedback(identity, result, review, frames)

    def review(self, identity: str) -> dict[str, Any]:
        return self._saved(identity)[1]

    def frame(self, identity: str, sequence: int) -> bytes:
        if type(sequence) is not int or not 0 <= sequence < 60:
            raise KeyError("unknown practice frame")
        result, _ = self._saved(identity)
        members = result["frame_members"]
        if sequence >= len(members):
            raise KeyError("this exact frame was not saved")
        member = members[sequence]
        raw = self._read(self._path(identity) / "evidence" / member["path"], MAX_PNG_BYTES)
        if len(raw) != member["bytes"] or _sha(raw) != member["sha256"]:
            raise OwnedDesktopConflict("该练习图片已变化，拒绝返回。")
        return raw
