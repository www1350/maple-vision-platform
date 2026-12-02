"""One bounded raw-window job, explicit selection, and passive saved playback.

The worker never sends input. Its independent SQLite lease outlives a requested
close if a synchronous native capture has not returned. Interrupted evidence is
retained, counted, and never automatically resumed or removed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from .desktop_observation_series import (
    MAX_HEIGHT,
    MAX_IMAGE_BYTES,
    MAX_METADATA_BYTES,
    MAX_WIDTH,
    MAX_WINDOW_IDENTITY_BYTES,
    RESERVED_FINAL_BYTES,
    ObservationSeriesConfig,
    capture_observation_series,
    raw_window_series_session,
    verify_observation_series,
)
from .desktop_window import (
    DesktopWindowBackend,
    DesktopWindowSession,
    NativeWindowsBackend,
    WindowIdentity,
)

MAX_JOBS = 8
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_RECORD_BYTES = 32 * 1024
JOB_RECORD_RESERVE = 2 * MAX_RECORD_BYTES
SELECTION_TTL_MS = 30_000
PREPARE_DELAY_MS = 3_000
MAX_WINDOWS = 128
SCOPE = "workbench_read_only_raw_window"
_ID = re.compile(r"[a-f0-9]{32}\Z")
_FRAME_MEMBER = re.compile(
    r"frames/(?:[0-9]{6}|incomplete-[0-9]{6})/"
    r"(?:capture\.png|tracks\.png|capture\.json|observation\.json)\Z"
)
_NORMAL_REASONS = {"frame_limit", "duration_limit", "manual_stop", "focus_lost"}


class DesktopObservationConflict(ValueError):
    """The selected window, capacity, or saved evidence is no longer available."""


class DesktopObservationUnavailable(OSError):
    """This host cannot enumerate or capture native Windows windows."""


def _encoded(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
        + "\n"
    ).encode("utf-8")


def _document(data: bytes) -> dict[str, Any]:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate observation workbench record key")
            result[key] = value
        return result

    def bad_constant(value: str) -> Any:
        raise ValueError(f"non-finite observation record: {value}")

    try:
        result = json.loads(data, object_pairs_hook=pairs, parse_constant=bad_constant)
    except (UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise ValueError("invalid or excessively nested observation workbench record") from exc
    if not isinstance(result, dict):
        raise ValueError("observation workbench record must be an object")
    return result


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _redirected(path: Path) -> bool:
    junction = getattr(path, "is_junction", None)
    return path.is_symlink() or (callable(junction) and bool(junction()))


def _identity(path: Path, *, directory: bool) -> tuple[int, int]:
    metadata = path.lstat()
    if _redirected(path) or (
        not stat.S_ISDIR(metadata.st_mode)
        if directory
        else not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
    ):
        raise DesktopObservationConflict("观察保存位置包含链接或不受支持的文件，现场已保留。")
    return metadata.st_dev, metadata.st_ino


class DesktopObservationWorkbench:
    """A workspace-owned single worker; paths and capture settings are server-owned."""

    def __init__(
        self,
        root: Path,
        *,
        backend_factory: Callable[[], DesktopWindowBackend] = NativeWindowsBackend,
        clock: Callable[[], int] = time.monotonic_ns,
        wait: Callable[[float], None] = time.sleep,
        config: ObservationSeriesConfig | None = None,
    ) -> None:
        self.root = root.absolute() / "desktop-observations"
        self.root.mkdir(parents=True, exist_ok=True)
        for parent in (self.root, *self.root.parents):
            _identity(parent, directory=True)
        self._root_identity = _identity(self.root, directory=True)
        self.config = config or ObservationSeriesConfig()
        self.available = sys.platform == "win32" or backend_factory is not NativeWindowsBackend
        self._backend_factory = backend_factory
        self._clock = clock
        self._wait = wait
        self._lock = threading.RLock()
        self._tokens: dict[str, tuple[WindowIdentity, int]] = {}
        self._worker: threading.Thread | None = None
        self._reaper: threading.Thread | None = None
        self._live: dict[str, Any] | None = None
        self._unsealed_failures: dict[str, dict[str, Any]] = {}
        self._stop = threading.Event()
        self._closing = False
        self._lease: sqlite3.Connection | None = None
        lease_path = self.root / "owner.sqlite"
        if lease_path.exists() or _redirected(lease_path):
            _identity(lease_path, directory=False)
        lease = sqlite3.connect(lease_path, timeout=0, check_same_thread=False)
        try:
            lease.execute("BEGIN EXCLUSIVE")
            _identity(lease_path, directory=False)
        except (sqlite3.Error, OSError, ValueError) as exc:
            lease.close()
            raise DesktopObservationConflict(
                "这个工作区已有只读观察服务占用，尚未确认退出。"
            ) from exc
        self._lease = lease

    def _root_check(self) -> None:
        if _identity(self.root, directory=True) != self._root_identity:
            raise DesktopObservationConflict("观察保存目录已被替换；不会继续写入或清理。")
        for parent in self.root.parents:
            _identity(parent, directory=True)

    def _chain(self, path: Path) -> list[tuple[Path, tuple[int, int]]]:
        self._root_check()
        relative = path.relative_to(self.root)
        chain = [(self.root, self._root_identity)]
        current = self.root
        for part in relative.parts[:-1]:
            current = current / part
            chain.append((current, _identity(current, directory=True)))
        return chain

    def _read(self, path: Path, maximum: int) -> bytes:
        chain = self._chain(path)
        expected = _identity(path, directory=False)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
                or metadata.st_size > maximum
                or (metadata.st_dev, metadata.st_ino) != expected
            ):
                raise DesktopObservationConflict("观察文件已变化或超过大小上限，拒绝读取。")
            data = stream.read(maximum + 1)
        if len(data) > maximum or _identity(path, directory=False) != expected:
            raise DesktopObservationConflict("观察文件在读取时发生变化。")
        if any(_identity(item, directory=True) != identity for item, identity in chain):
            raise DesktopObservationConflict("观察目录在读取时发生变化。")
        return data

    def _create(self, path: Path, value: object) -> bytes:
        """Create only; a partial write remains evidence, never a deletion target."""
        data = _encoded(value)
        if len(data) > MAX_RECORD_BYTES:
            raise ValueError("observation workbench record exceeds its byte limit")
        chain = self._chain(path)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if any(_identity(item, directory=True) != identity for item, identity in chain):
            raise DesktopObservationConflict("观察目录在保存时发生变化，已保留现场。")
        return data

    def _inventory(self) -> tuple[int, int]:
        self._root_check()
        total = 0
        jobs = 0
        pending = [(self.root, 0)]
        seen = 0
        while pending:
            directory, depth = pending.pop()
            _identity(directory, directory=True)
            for path in directory.iterdir():
                if depth == 0 and path.name in {"owner.sqlite", "owner.sqlite-journal"}:
                    _identity(path, directory=False)
                    continue
                if depth == 0:
                    jobs += 1
                seen += 1
                if seen > MAX_JOBS * 1510 or depth > 4:
                    raise DesktopObservationConflict("保存目录超过有界库存，拒绝追加，原件已保留。")
                metadata = path.lstat()
                if stat.S_ISDIR(metadata.st_mode):
                    _identity(path, directory=True)
                    pending.append((path, depth + 1))
                else:
                    _identity(path, directory=False)
                    total += metadata.st_size
                if total > MAX_TOTAL_BYTES:
                    raise DesktopObservationConflict("观察库存已超过总空间上限，原件已保留。")
        return jobs, total

    @property
    def limits(self) -> dict[str, int]:
        return {
            **asdict(self.config),
            "max_jobs": MAX_JOBS,
            "max_total_bytes": MAX_TOTAL_BYTES,
            "prepare_delay_ms": PREPARE_DELAY_MS,
            "selection_ttl_ms": SELECTION_TTL_MS,
        }

    def _blank(self, identity: str) -> dict[str, Any]:
        return {
            "id": identity,
            "state": "interrupted",
            "terminal": True,
            "mode": "raw-window",
            "input_enabled": False,
            "owner_identity": "unconfirmed",
            "model_calls": 0,
            "recognition_enabled": False,
            "completed_frames": 0,
            "stop_requested": False,
            "ready_in_ms": 0,
            "terminal_reason": "process_interrupted",
            "error": "上次观察没有完成封存；已保留现场，不会自动继续。",
            "verified": False,
            "viewer_member": None,
            "window_title": "未完成的观察",
            "created_at": "",
            "revision": 0,
        }

    @staticmethod
    def _valid_id(identity: str) -> None:
        if not isinstance(identity, str) or _ID.fullmatch(identity) is None:
            raise ValueError("observation id must be 32 lowercase hexadecimal characters")

    def _job_directory(self, identity: str) -> Path:
        self._valid_id(identity)
        self._root_check()
        directory = self.root / identity
        if not directory.exists() and not _redirected(directory):
            raise KeyError(identity)
        _identity(directory, directory=True)
        return directory

    def _records(self, identity: str) -> tuple[dict[str, Any], dict[str, Any]]:
        directory = self._job_directory(identity)
        request_raw = self._read(directory / "request.json", MAX_RECORD_BYTES)
        request = _document(request_raw)
        result = _document(self._read(directory / "result.json", MAX_RECORD_BYTES))
        if (
            request.get("id") != identity
            or request.get("scope") != SCOPE
            or type(request.get("schema_version")) is not int
            or request["schema_version"] != 1
            or request.get("mode") != "raw-window"
            or request.get("input_enabled") is not False
            or request.get("owner_identity") != "unconfirmed"
            or not isinstance(request.get("created_at"), str)
            or not isinstance(request.get("window"), dict)
            or not isinstance(request["window"].get("title"), str)
            or result.get("request_sha256") != _sha(request_raw)
            or result.get("id") != identity
            or result.get("scope") != SCOPE
            or type(result.get("schema_version")) is not int
            or result["schema_version"] != 1
            or not isinstance(result.get("detail"), dict)
        ):
            raise DesktopObservationConflict("观察封存记录与原始请求不一致。")
        detail = result["detail"]
        if (
            set(detail) != set(self._blank(identity))
            or detail.get("id") != identity
            or detail.get("mode") != "raw-window"
            or detail.get("input_enabled") is not False
            or detail.get("owner_identity") != "unconfirmed"
            or type(detail.get("model_calls")) is not int
            or detail.get("model_calls") != 0
            or detail.get("recognition_enabled") is not False
            or detail.get("terminal") is not True
            or detail.get("state") not in {"finished", "failed"}
            or not isinstance(detail.get("created_at"), str)
            or detail["created_at"] != request["created_at"]
            or not isinstance(detail.get("window_title"), str)
            or detail["window_title"] != request["window"]["title"]
            or type(detail.get("completed_frames")) is not int
            or not 0 <= detail["completed_frames"] <= 300
            or type(detail.get("stop_requested")) is not bool
            or type(detail.get("ready_in_ms")) is not int
            or detail["ready_in_ms"] != 0
            or not (
                detail.get("terminal_reason") is None or isinstance(detail["terminal_reason"], str)
            )
            or not (detail.get("error") is None or isinstance(detail["error"], str))
            or type(detail.get("revision")) is not int
            or not 0 <= detail["revision"] < 2**53
            or type(detail.get("verified")) is not bool
            or detail.get("viewer_member") != ("index.html" if detail["verified"] else None)
        ):
            raise DesktopObservationConflict("观察封存状态不符合只读合同。")
        return request, result

    def _bound_report(self, identity: str, result: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
        raw = self._read(
            self._job_directory(identity) / "evidence" / "series.json", RESERVED_FINAL_BYTES // 2
        )
        if result.get("series_sha256") != _sha(raw):
            raise DesktopObservationConflict("观察包与原封存摘要不一致，拒绝回看改写的文件。")
        report = _document(raw)
        if not isinstance(report.get("files"), dict):
            raise DesktopObservationConflict("观察包缺少已封存文件清单。")
        return raw, report

    def detail(self, identity: str) -> dict[str, Any]:
        self._job_directory(identity)
        with self._lock:
            if self._live is not None and self._live["id"] == identity:
                if self._worker is not None and self._worker.is_alive():
                    result = _document(_encoded(self._live))
                    if result["state"] == "preparing":
                        result["ready_in_ms"] = max(
                            0, (result.pop("_ready_at_ns") - self._clock() + 999_999) // 1_000_000
                        )
                    else:
                        result.pop("_ready_at_ns", None)
                    # A receipt can be sealed a few instructions before the
                    # owned thread returns. Report that final gap truthfully.
                    if result["terminal"]:
                        result.update(state="finalizing", terminal=False)
                    return result
            if identity in self._unsealed_failures:
                return _document(_encoded(self._unsealed_failures[identity]))
        fallback = self._blank(identity)
        directory = self._job_directory(identity)
        try:
            request = _document(self._read(directory / "request.json", MAX_RECORD_BYTES))
            if request.get("id") == identity:
                if isinstance(request.get("created_at"), str):
                    fallback["created_at"] = request["created_at"]
                window = request.get("window")
                if isinstance(window, dict) and isinstance(window.get("title"), str):
                    fallback["window_title"] = window["title"]
            _, sealed = self._records(identity)
            detail = sealed["detail"]
            if detail.get("verified") is True:
                self._bound_report(identity, sealed)
            return dict(detail)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return fallback

    def catalog(self) -> dict[str, Any]:
        self._root_check()
        with self._lock:
            active = (
                self._live["id"]
                if self._live is not None and self._worker is not None and self._worker.is_alive()
                else None
            )
            closing = self._closing
        identities = [path.name for path in self.root.iterdir() if _ID.fullmatch(path.name)]
        if len(identities) > MAX_JOBS:
            raise DesktopObservationConflict("保存目录超过作业上限；保留现场并停止追加。")
        rows = []
        for identity in identities:
            try:
                rows.append(self.detail(identity))
            except (OSError, ValueError):
                row = self._blank(identity)
                row["error"] = "观察位置已变化或无法读取；现场已保留。"
                rows.append(row)
        rows.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
        return {
            "scope": SCOPE,
            "available": self.available,
            "unavailable_reason": None
            if self.available
            else "当前系统只能回看；采集需要 Windows。",
            "closing": closing,
            "active_id": active,
            "sessions": rows,
            "limits": self.limits,
            "input_enabled": False,
            "owner_identity": "unconfirmed",
            "recognition_enabled": False,
        }

    def busy_jobs(self) -> list[dict[str, str]]:
        """Project only the owned live worker; no file or desktop operations."""
        with self._lock:
            if self._worker is None or not self._worker.is_alive() or self._live is None:
                return []
            return [
                {
                    "id": self._live["id"],
                    "state": "finalizing" if self._live["terminal"] else self._live["state"],
                }
            ]

    def _require_open(self) -> None:
        if self._closing or self._lease is None:
            raise DesktopObservationConflict("只读观察服务正在关闭或已经关闭。")
        if not self.available:
            raise DesktopObservationUnavailable("窗口采集仅支持 Windows；已有记录仍可只读回看。")

    def list_windows(self) -> dict[str, Any]:
        with self._lock:
            self._require_open()
            backend = self._backend_factory()
            windows = backend.list_windows()
            self._tokens.clear()
            now = self._clock()
            rows: list[dict[str, Any]] = []
            omitted = 0
            for window in windows:
                bounds = window.client_bounds
                if (
                    len(rows) >= MAX_WINDOWS
                    or len(_encoded(window.manifest())) > MAX_WINDOW_IDENTITY_BYTES
                    or not 1 <= bounds[2] - bounds[0] <= MAX_WIDTH
                    or not 1 <= bounds[3] - bounds[1] <= MAX_HEIGHT
                ):
                    omitted += 1
                    continue
                token = uuid4().hex
                self._tokens[token] = (window, now + SELECTION_TTL_MS * 1_000_000)
                rows.append(
                    {
                        "selection_token": token,
                        "expires_in_ms": SELECTION_TTL_MS,
                        "identity": window.manifest(),
                    }
                )
            return {"windows": rows, "omitted_count": omitted, "scope": SCOPE}

    def start(self, selection_token: str) -> dict[str, Any]:
        self._valid_id(selection_token)
        with self._lock:
            self._require_open()
            if self._worker is not None and self._worker.is_alive():
                raise DesktopObservationConflict("已有观察仍在运行或保存，请等待它真正结束。")
            selected = self._tokens.pop(selection_token, None)
            now = self._clock()
            if (
                selected is None
                or not selected[1] - SELECTION_TTL_MS * 1_000_000 <= now < selected[1]
            ):
                raise DesktopObservationConflict("窗口选择已过期或已使用，请重新刷新并选择。")
            window = selected[0]
            backend = self._backend_factory()
            current = backend.describe(window.handle)
            if current is None or current.stable_token != window.stable_token:
                raise DesktopObservationConflict(
                    "窗口身份、标题、尺寸或显示设置已变化，请重新选择。"
                )
            jobs, used = self._inventory()
            if (
                jobs >= MAX_JOBS
                or used + self.config.max_bytes + JOB_RECORD_RESERVE > MAX_TOTAL_BYTES
            ):
                raise DesktopObservationConflict(
                    "只读观察保存容量已满；失败现场也占容量，不会自动删除。"
                )
            identity = uuid4().hex
            directory = self.root / identity
            directory.mkdir()
            created = datetime.now(UTC).isoformat()
            request = {
                "schema_version": 1,
                "scope": SCOPE,
                "id": identity,
                "created_at": created,
                "window": window.manifest(),
                "mode": "raw-window",
                "limits": asdict(self.config),
                "prepare_delay_ms": PREPARE_DELAY_MS,
                "input_enabled": False,
                "owner_identity": "unconfirmed",
            }
            request_raw = self._create(directory / "request.json", request)
            live = self._blank(identity)
            live.update(
                state="preparing",
                terminal=False,
                terminal_reason=None,
                error=None,
                ready_in_ms=PREPARE_DELAY_MS,
                _ready_at_ns=self._clock() + PREPARE_DELAY_MS * 1_000_000,
                window_title=window.title,
                created_at=created,
            )
            self._live = live
            self._stop = threading.Event()
            self._worker = threading.Thread(
                target=self._run,
                args=(backend, window, request_raw),
                name="maple-readonly-window",
                daemon=True,
            )
            response = _document(_encoded(live))
            response.pop("_ready_at_ns")
            self._worker.start()
            return response

    def _update(self, **changes: Any) -> None:
        with self._lock:
            assert self._live is not None
            self._live.update(changes)
            self._live["revision"] += 1

    def _run(
        self, backend: DesktopWindowBackend, selected: WindowIdentity, request_raw: bytes
    ) -> None:
        assert self._live is not None
        identity = self._live["id"]
        directory = self.root / identity
        desktop = DesktopWindowSession(backend, release_key=lambda _: None, clock=self._clock)
        report: dict[str, Any] | None = None
        checked: dict[str, object] | None = None
        series_sha: str | None = None
        reason = "observation_failed"
        error: str | None = None
        try:
            actual = desktop.select(selected.handle)
            if actual.stable_token != selected.stable_token:
                raise DesktopObservationConflict("窗口在开始观察前已变化，请重新选择。")
            deadline = self._live["_ready_at_ns"]
            previous = self._clock()
            while self._clock() < deadline and not self._stop.is_set():
                now = self._clock()
                if now < previous:
                    raise ValueError("observation preparation clock moved backwards")
                previous = now
                self._wait(min(0.05, (deadline - now) / 1_000_000_000))
            if self._stop.is_set():
                reason = "manual_stop"
            else:
                receipt = desktop.confirm()
                self._update(
                    state="stop_requested" if self._stop.is_set() else "running", ready_in_ms=0
                )
                report = capture_observation_series(
                    raw_window_series_session(desktop),
                    directory / "evidence",
                    receipt=receipt,
                    config=self.config,
                    should_stop=self._stop.is_set,
                    wait=self._wait,
                    on_progress=lambda count: self._update(completed_frames=count),
                )
                reason = report["terminal"]["reason"]
                self._update(state="finalizing", ready_in_ms=0)
                checked = verify_observation_series(directory / "evidence")
                raw = self._read(directory / "evidence" / "series.json", RESERVED_FINAL_BYTES // 2)
                if _encoded(_document(raw)) != _encoded(report):
                    raise DesktopObservationConflict("封存期间观察记录已变化，保留原件并停止。")
                series_sha = _sha(raw)
        except Exception as exc:
            reason = (
                (desktop.reason or "observation_failed")
                if desktop.state == "paused"
                else "observation_failed"
            )
            error = (
                "目标窗口没有保持前台或原身份，已停止观察。"
                if desktop.state == "paused"
                else f"观察或保存未完成（{type(exc).__name__}）；已保留现场。"
            )
        finally:
            desktop.close()
        self._update(state="finalizing", ready_in_ms=0)
        with self._lock:
            assert self._live is not None
            final = _document(_encoded(self._live))
        final.pop("_ready_at_ns", None)
        final.update(
            state="finished" if reason in _NORMAL_REASONS and error is None else "failed",
            terminal=True,
            terminal_reason=reason,
            error=error,
            verified=checked is not None,
            viewer_member="index.html" if checked is not None else None,
            ready_in_ms=0,
            revision=final["revision"] + 1,
        )
        result = {
            "schema_version": 1,
            "scope": SCOPE,
            "id": identity,
            "request_sha256": _sha(request_raw),
            "series_sha256": series_sha,
            "detail": final,
        }
        try:
            self._create(directory / "result.json", result)
        except (OSError, ValueError):
            final.update(
                state="failed",
                verified=False,
                viewer_member=None,
                terminal_reason="seal_failed",
                error="最终记录未能保存，已保留完整前缀与失败现场；重开不会自动继续。",
            )
            with self._lock:
                self._unsealed_failures[identity] = _document(_encoded(final))
        with self._lock:
            self._live = final

    def stop(self, identity: str) -> dict[str, Any]:
        self._job_directory(identity)
        with self._lock:
            if (
                self._live is not None
                and self._live["id"] == identity
                and self._worker is not None
                and self._worker.is_alive()
            ):
                self._stop.set()
                if not self._live["terminal"]:
                    self._update(state="stop_requested", stop_requested=True, ready_in_ms=0)
        return self.detail(identity)

    def saved_member(self, identity: str, name: str) -> tuple[bytes, str]:
        self._valid_id(identity)
        if name not in {
            "index.html",
            "session.json",
            "series.json",
        } and not _FRAME_MEMBER.fullmatch(name):
            raise KeyError(name)
        try:
            _, result = self._records(identity)
            if result["detail"].get("verified") is not True:
                raise DesktopObservationConflict("本次观察尚无可核验的封存回看，原件已保留。")
            report_raw, report = self._bound_report(identity, result)
            if name == "series.json":
                return report_raw, "application/json"
            member = report["files"].get(name)
            if member is None:
                raise KeyError(name)
            maximum = (
                RESERVED_FINAL_BYTES // 2
                if name == "index.html"
                else MAX_IMAGE_BYTES
                if name.endswith(".png")
                else MAX_METADATA_BYTES
            )
            raw = self._read(self._job_directory(identity) / "evidence" / name, maximum)
            if member != {"sha256": _sha(raw), "size": len(raw)}:
                raise DesktopObservationConflict("保存文件与封存摘要不一致，拒绝回看。")
            media = (
                "text/html"
                if name == "index.html"
                else "image/png"
                if name.endswith(".png")
                else "application/json"
            )
            return raw, media
        except (OSError, ValueError, TypeError) as exc:
            if isinstance(exc, DesktopObservationConflict):
                raise
            raise DesktopObservationConflict(
                "观察原件缺失、改写或无法安全读取；现场已保留。"
            ) from exc

    def _release_after_worker(self, worker: threading.Thread) -> None:
        worker.join()
        with self._lock:
            if self._lease is not None:
                self._lease.close()
                self._lease = None

    def close(self) -> dict[str, object]:
        """Request stop without claiming a blocked native call has exited."""
        with self._lock:
            self._closing = True
            self._tokens.clear()
            self._stop.set()
            alive = self._worker is not None and self._worker.is_alive()
            if alive:
                assert self._worker is not None
                if self._live is not None and not self._live["terminal"]:
                    self._update(state="stop_requested", stop_requested=True, ready_in_ms=0)
                if self._reaper is None:
                    self._reaper = threading.Thread(
                        target=self._release_after_worker,
                        args=(self._worker,),
                        name="maple-readonly-window-close",
                        daemon=True,
                    )
                    self._reaper.start()
            elif self._lease is not None:
                self._lease.close()
                self._lease = None
            return {"closed": self._lease is None, "worker_alive": alive, "stop_requested": True}
