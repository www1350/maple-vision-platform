"""One bounded raw-window job, explicit selection, and passive saved playback.

The worker never sends input. Its independent SQLite lease outlives a requested
close if a synchronous native capture has not returned. Interrupted evidence is
retained, counted, and never automatically resumed or removed.
"""

from __future__ import annotations

import hashlib
import io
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

from PIL import Image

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
PREVIEW_APPROVAL_TTL_MS = 30_000
PREVIEW_PROCESSING_LIMIT_MS = 500
MAX_WINDOWS = 128
SCOPE = "workbench_read_only_raw_window"
PREVIEW_SCOPE = "workbench_read_only_window_preview"
_ID = re.compile(r"[a-f0-9]{32}\Z")
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_FRAME_MEMBER = re.compile(
    r"frames/(?:[0-9]{6}|incomplete-[0-9]{6})/"
    r"(?:capture\.png|tracks\.png|capture\.json|observation\.json)\Z"
)
_NORMAL_REASONS = {"frame_limit", "duration_limit", "manual_stop", "focus_lost"}


class DesktopObservationConflict(ValueError):
    """The selected window, capacity, or saved evidence is no longer available."""


class DesktopObservationUnavailable(OSError):
    """This host cannot enumerate or capture native Windows windows."""


class _ApprovalCaptureGuard:
    """Recheck approval at the first actual native capture, after any blocking checks."""

    def __init__(
        self, backend: DesktopWindowBackend, clock: Callable[[], int], earliest: int, expires: int
    ) -> None:
        self.backend = backend
        self.clock = clock
        self.earliest = earliest
        self.expires = expires
        self.started = False
        self.expired = False

    def list_windows(self) -> tuple[WindowIdentity, ...]:
        return self.backend.list_windows()

    def describe(self, handle: int) -> WindowIdentity | None:
        return self.backend.describe(handle)

    def foreground_handle(self) -> int | None:
        return self.backend.foreground_handle()

    def capture(self, identity: WindowIdentity) -> Image.Image:
        if not self.started:
            if not self.earliest <= self.clock() < self.expires:
                self.expired = True
                raise DesktopObservationConflict("确认画面已过期，未开始新的窗口采集。")
            self.started = True
        return self.backend.capture(identity)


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


def _http_window(window: dict[str, Any]) -> dict[str, Any]:
    """Preserve native FILETIME precision across JSON/JavaScript boundaries."""
    result = _document(_encoded(window))
    result["process_started_100ns"] = str(window["process_started_100ns"])
    return result


def _integer(value: Any, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _utc(value: Any) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= 40:
        return False
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.utcoffset() == UTC.utcoffset(parsed)
    except ValueError:
        return False


def _checked_preview_confirmation(value: Any, window: Any) -> dict[str, Any]:
    """Strict new-job metadata; legacy requests are never rewritten or upgraded."""
    fields = {
        "schema_version",
        "scope",
        "preview_id",
        "window",
        "window_sha256",
        "created_at_utc",
        "captured_at_utc",
        "approved_at_utc",
        "capture_elapsed_ms",
        "approval_ttl_ms",
        "approved_age_ms",
        "confirmed",
        "image_member",
        "image",
    }
    if not isinstance(value, dict) or set(value) != fields:
        raise DesktopObservationConflict("已确认预览的保存字段不完整或已变化。")
    native = value["window"]
    image = value["image"]
    if (
        type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["scope"] != PREVIEW_SCOPE
        or not isinstance(value["preview_id"], str)
        or _ID.fullmatch(value["preview_id"]) is None
        or not isinstance(native, dict)
        or set(native)
        != {
            "handle",
            "process_id",
            "process_started_100ns",
            "thread_id",
            "class_name",
            "title",
            "client_bounds",
            "dpi",
        }
        or _encoded(native) != _encoded(window)
        or len(_encoded(native)) > MAX_WINDOW_IDENTITY_BYTES
        or not all(
            _integer(native[key], 1, 2**64 - 1)
            for key in (
                "handle",
                "process_id",
                "thread_id",
            )
        )
        or not _integer(native["process_started_100ns"], 0, 2**64 - 1)
        or not _integer(native["dpi"], 1, 65535)
        or not isinstance(native["class_name"], str)
        or not isinstance(native["title"], str)
        or not isinstance(native["client_bounds"], list)
        or len(native["client_bounds"]) != 4
        or not all(_integer(part, -(2**31), 2**31 - 1) for part in native["client_bounds"])
        or value["window_sha256"] != _sha(_encoded(native))
        or not all(
            _utc(value[key])
            for key in (
                "created_at_utc",
                "captured_at_utc",
                "approved_at_utc",
            )
        )
        or not _integer(value["capture_elapsed_ms"], 0, PREVIEW_PROCESSING_LIMIT_MS)
        or type(value["approval_ttl_ms"]) is not int
        or value["approval_ttl_ms"] != PREVIEW_APPROVAL_TTL_MS
        or not _integer(value["approved_age_ms"], 0, PREVIEW_APPROVAL_TTL_MS - 1)
        or value["confirmed"] is not True
        or value["image_member"] != "preview.png"
        or not isinstance(image, dict)
        or set(image) != {"png_sha256", "rgb_sha256", "bytes", "width", "height"}
        or not all(
            isinstance(image[key], str) and _SHA.fullmatch(image[key])
            for key in (
                "png_sha256",
                "rgb_sha256",
            )
        )
        or not _integer(image["bytes"], 1, MAX_IMAGE_BYTES)
        or not _integer(image["width"], 1, MAX_WIDTH)
        or not _integer(image["height"], 1, MAX_HEIGHT)
    ):
        raise DesktopObservationConflict("已确认预览的身份、时间或图片说明已变化。")
    left, top, right, bottom = native["client_bounds"]
    if (right - left, bottom - top) != (image["width"], image["height"]):
        raise DesktopObservationConflict("已确认预览的图片与客户区尺寸不同。")
    return value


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
        self._worker_kind: str | None = None
        self._reaper: threading.Thread | None = None
        self._live: dict[str, Any] | None = None
        self._preview: dict[str, Any] | None = None
        self._preview_window: WindowIdentity | None = None
        self._preview_png: bytes | None = None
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

    def _create_preview_image(self, path: Path, raw: bytes) -> None:
        if not 1 <= len(raw) <= MAX_IMAGE_BYTES:
            raise DesktopObservationConflict("已确认预览的图片超过保存上限。")
        chain = self._chain(path)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if any(_identity(item, directory=True) != identity for item, identity in chain):
            raise DesktopObservationConflict("保存确认画面时目录发生变化，现场已保留。")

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
            "preview_approval_ttl_ms": PREVIEW_APPROVAL_TTL_MS,
            "preview_processing_limit_ms": PREVIEW_PROCESSING_LIMIT_MS,
            "preview_max_image_bytes": MAX_IMAGE_BYTES,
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
            or request["schema_version"] not in {1, 2}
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
            or result["schema_version"] != request["schema_version"]
            or not isinstance(result.get("detail"), dict)
        ):
            raise DesktopObservationConflict("观察封存记录与原始请求不一致。")
        if request["schema_version"] == 2:
            if set(request) != {
                "schema_version",
                "scope",
                "id",
                "created_at",
                "window",
                "mode",
                "limits",
                "prepare_delay_ms",
                "input_enabled",
                "owner_identity",
                "preview_confirmation",
            } or set(result) != {
                "schema_version",
                "scope",
                "id",
                "request_sha256",
                "series_sha256",
                "detail",
            }:
                raise DesktopObservationConflict("新版观察的确认记录字段已变化。")
            _checked_preview_confirmation(request["preview_confirmation"], request["window"])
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

    def _bound_preview(self, identity: str, request: dict[str, Any]) -> bytes:
        if request["schema_version"] != 2:
            raise KeyError("this historical observation has no confirmed preview")
        confirmation = _checked_preview_confirmation(
            request["preview_confirmation"], request["window"]
        )
        meta = confirmation["image"]
        raw = self._read(self._job_directory(identity) / "preview.png", MAX_IMAGE_BYTES)
        if len(raw) != meta["bytes"] or _sha(raw) != meta["png_sha256"]:
            raise DesktopObservationConflict("已确认预览的原始图片与保存摘要不同。")
        # Read the bounded PNG header before Pillow can allocate pixels or raise
        # its decompression-bomb exception. Matching a stored digest alone does
        # not make a self-consistent but malformed image safe to decode.
        if (
            len(raw) < 33
            or raw[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            or (int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big"))
            != (meta["width"], meta["height"])
        ):
            raise DesktopObservationConflict("已确认预览的图片头与有界尺寸不同。")
        try:
            with Image.open(io.BytesIO(raw)) as image:
                if (
                    image.format != "PNG"
                    or image.mode != "RGB"
                    or image.size != (meta["width"], meta["height"])
                    or getattr(image, "n_frames", 1) != 1
                    or _sha(image.tobytes()) != meta["rgb_sha256"]
                ):
                    raise ValueError("preview pixels changed")
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise DesktopObservationConflict("已确认预览的原始像素无法核验。") from exc
        return raw

    def saved_preview(self, identity: str) -> dict[str, Any]:
        """Read the fixed, explicitly approved image associated with a sealed job."""
        try:
            request, _ = self._records(identity)
            self._bound_preview(identity, request)
            result = _document(_encoded(request["preview_confirmation"]))
            result["window"] = _http_window(result["window"])
            return result
        except (OSError, ValueError, TypeError) as exc:
            if isinstance(exc, DesktopObservationConflict):
                raise
            raise DesktopObservationConflict("已确认预览尚未封存或原件无法核验。") from exc

    def detail(self, identity: str) -> dict[str, Any]:
        self._job_directory(identity)
        with self._lock:
            if self._live is not None and self._live["id"] == identity:
                if (
                    self._worker_kind == "observation"
                    and self._worker is not None
                    and self._worker.is_alive()
                ):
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
            request, sealed = self._records(identity)
            detail = sealed["detail"]
            if request["schema_version"] == 2:
                self._bound_preview(identity, request)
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
                if self._worker_kind == "observation"
                and self._live is not None
                and self._worker is not None
                and self._worker.is_alive()
                else None
            )
            closing = self._closing
            busy = self._worker is not None and self._worker.is_alive()
            preview = self._preview_detail_locked() if self._preview is not None else None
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
            "busy": busy,
            "preview": preview,
            "sessions": rows,
            "limits": self.limits,
            "input_enabled": False,
            "owner_identity": "unconfirmed",
            "recognition_enabled": False,
        }

    def busy_jobs(self) -> list[dict[str, str]]:
        """Project only the owned live worker; no file or desktop operations."""
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                return []
            if self._worker_kind == "preview" and self._preview is not None:
                preview = self._preview_detail_locked()
                return [{"id": preview["id"], "state": preview["state"]}]
            if self._live is None:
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
            if self._worker is not None and self._worker.is_alive():
                raise DesktopObservationConflict("预览或观察尚未实际结束，请先停止并等待。")
            self._preview = None
            self._preview_window = None
            self._preview_png = None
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
                        "identity": _http_window(window.manifest()),
                        "window_sha256": _sha(_encoded(window.manifest())),
                    }
                )
            return {"windows": rows, "omitted_count": omitted, "scope": SCOPE}

    def _preview_detail_locked(self) -> dict[str, Any]:
        assert self._preview is not None
        saved = self._preview
        now = self._clock()
        if saved["state"] == "ready" and (
            now < saved["_captured_ns"] or now < saved["_last_ns"] or now >= saved["_expires_ns"]
        ):
            saved.update(state="expired", _token=None, error_code="preview_expired")
        saved["_last_ns"] = max(now, saved["_last_ns"])
        result = {key: value for key, value in saved.items() if not key.startswith("_")}
        busy = (
            self._worker_kind == "preview" and self._worker is not None and self._worker.is_alive()
        )
        result["busy"] = busy
        result["terminal"] = not busy and saved["state"] in {
            "ready",
            "cancelled",
            "expired",
            "failed",
            "consumed",
        }
        if busy and saved["state"] in {"ready", "cancelled", "expired", "failed"}:
            result["state"] = "finalizing"
        result["ready_in_ms"] = (
            max(0, (saved["_ready_at_ns"] - now + 999_999) // 1_000_000)
            if saved["state"] == "preparing"
            else 0
        )
        result["age_ms"] = (
            max(0, (now - saved["_captured_ns"]) // 1_000_000)
            if saved["_captured_ns"] is not None
            else None
        )
        ready = result["terminal"] and saved["state"] == "ready" and not self._closing
        result["expires_in_ms"] = max(0, (saved["_expires_ns"] - now) // 1_000_000) if ready else 0
        result["confirmation_token"] = saved["_token"] if ready else None
        return _document(_encoded(result))

    def preview_detail(self, identity: str) -> dict[str, Any]:
        self._valid_id(identity)
        with self._lock:
            if self._preview is None or self._preview["id"] != identity:
                raise KeyError(identity)
            return self._preview_detail_locked()

    def preview_image(self, identity: str) -> bytes:
        with self._lock:
            detail = self.preview_detail(identity)
            if detail["busy"] or detail["image"] is None or self._preview_png is None:
                raise DesktopObservationConflict("本次预览尚无可读取的固定画面。")
            return self._preview_png

    def fixed_preview_source(
        self, identity: str, expected_window_sha256: str, expected_png_sha256: str
    ) -> tuple[dict[str, Any], bytes]:
        """Copy one already completed frame as historical reference, never authorization.

        The observation approval token is neither accepted nor returned. Expiry
        does not destroy historical pixels; this method cannot renew the token,
        select a window, take a frame, or start an observation.
        """
        self._valid_id(identity)
        if any(
            not isinstance(value, str) or _SHA.fullmatch(value) is None
            for value in (expected_window_sha256, expected_png_sha256)
        ):
            raise ValueError("固定预览摘要无效。")
        with self._lock:
            detail = self.preview_detail(identity)
            if (
                self._closing
                or detail["busy"]
                or detail["state"] not in {"ready", "expired", "consumed"}
                or self._preview_window is None
                or self._preview_png is None
                or detail["image"] is None
            ):
                raise DesktopObservationConflict("本次预览没有可保存的已完成参考画面。")
            if (
                detail["window_sha256"] != expected_window_sha256
                or detail["image"]["png_sha256"] != expected_png_sha256
                or _sha(self._preview_png) != expected_png_sha256
            ):
                raise DesktopObservationConflict("固定预览与所选窗口或图片摘要不一致。")
            metadata = {
                "preview_id": identity,
                "preview_state_at_save": detail["state"],
                "captured_at_utc": detail["captured_at_utc"],
                "capture_elapsed_ms": detail["capture_elapsed_ms"],
                "window": self._preview_window.manifest(),
                "window_sha256": detail["window_sha256"],
                "image": detail["image"],
            }
            return _document(_encoded(metadata)), self._preview_png

    def cancel_preview(self, identity: str) -> dict[str, Any]:
        with self._lock:
            self.preview_detail(identity)
            assert self._preview is not None
            if self._preview["state"] == "consumed":
                raise DesktopObservationConflict("预览已用于一次观察，请使用该观察的停止入口。")
            alive = (
                self._worker_kind == "preview"
                and self._worker is not None
                and self._worker.is_alive()
            )
            if alive:
                self._stop.set()
            self._preview.update(
                state="stop_requested" if alive else "cancelled",
                stop_requested=True,
                _token=None,
                image=None,
                error_code="preview_cancelled",
            )
            self._preview_png = None
            return self._preview_detail_locked()

    def preview(self, selection_token: str) -> dict[str, Any]:
        self._valid_id(selection_token)
        with self._lock:
            self._require_open()
            self._root_check()
            if self._worker is not None and self._worker.is_alive():
                raise DesktopObservationConflict("预览或观察尚未实际结束，请先停止并等待。")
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
            identity = uuid4().hex
            self._preview_window = window
            self._preview_png = None
            self._preview = {
                "schema_version": 1,
                "scope": PREVIEW_SCOPE,
                "id": identity,
                "state": "preparing",
                "terminal": False,
                "busy": True,
                "stop_requested": False,
                "window": _http_window(window.manifest()),
                "window_sha256": _sha(_encoded(window.manifest())),
                "created_at_utc": datetime.now(UTC).isoformat(),
                "captured_at_utc": None,
                "capture_elapsed_ms": None,
                "age_ms": None,
                "ready_in_ms": PREPARE_DELAY_MS,
                "expires_in_ms": 0,
                "confirmation_token": None,
                "image": None,
                "started_session_id": None,
                "error_code": None,
                "input_enabled": False,
                "owner_identity": "unconfirmed",
                "recognition_enabled": False,
                "model_calls": 0,
                "_ready_at_ns": now + PREPARE_DELAY_MS * 1_000_000,
                "_captured_ns": None,
                "_expires_ns": None,
                "_token": None,
                "_last_ns": now,
            }
            self._stop = threading.Event()
            self._worker_kind = "preview"
            self._worker = threading.Thread(
                target=self._run_preview,
                args=(backend, window, identity),
                name="maple-window-preview",
                daemon=True,
            )
            response = self._preview_detail_locked()
            response.update(busy=True, terminal=False)
            self._worker.start()
            return response

    def _run_preview(
        self, backend: DesktopWindowBackend, selected: WindowIdentity, identity: str
    ) -> None:
        desktop = DesktopWindowSession(backend, release_key=lambda _: None, clock=self._clock)
        failure = "preview_failed"
        png: bytes | None = None
        meta: dict[str, Any] | None = None
        captured_ns: int | None = None
        captured_at: str | None = None
        elapsed_ms: int | None = None
        processing_started: int | None = None
        processing_checked: int | None = None
        try:
            actual = desktop.select(selected.handle)
            if actual.stable_token != selected.stable_token:
                failure = "window_identity_changed"
                raise ValueError("preview window changed")
            with self._lock:
                assert self._preview is not None and self._preview["id"] == identity
                deadline = self._preview["_ready_at_ns"]
                accepted_at = self._preview["_last_ns"]
            previous = self._clock()
            if previous < accepted_at:
                failure = "clock_changed"
                raise ValueError("preview clock moved backwards before preparation")
            while self._clock() < deadline and not self._stop.is_set():
                now = self._clock()
                if now < previous:
                    failure = "clock_changed"
                    raise ValueError("preview clock moved backwards")
                previous = now
                self._wait(min(0.05, (deadline - now) / 1_000_000_000))
            if not self._stop.is_set():
                desktop.confirm()
                with self._lock:
                    assert self._preview is not None
                    if not self._stop.is_set():
                        self._preview["state"] = "capturing"
                if not self._stop.is_set():
                    started = self._clock()
                    processing_started = started
                    frame = desktop.observe()
                    try:
                        ended = self._clock()
                        elapsed = ended - started
                        if elapsed < 0:
                            failure = "clock_changed"
                            raise ValueError("preview clock moved backwards during capture")
                        if elapsed > PREVIEW_PROCESSING_LIMIT_MS * 1_000_000:
                            failure = "capture_too_slow"
                            raise ValueError("native capture returned too late")
                        captured_ns = frame.captured_monotonic_ns
                        captured_at = datetime.now(UTC).isoformat()
                        left, top, right, bottom = selected.client_bounds
                        if frame.image.size != (right - left, bottom - top):
                            failure = "image_invalid"
                            raise ValueError("native capture dimensions changed")
                        with io.BytesIO() as encoded:
                            frame.image.save(encoded, format="PNG")
                            png = encoded.getvalue()
                        if not 1 <= len(png) <= MAX_IMAGE_BYTES:
                            failure = "image_invalid"
                            raise ValueError("preview PNG exceeds its byte limit")
                        meta = {
                            "png_sha256": _sha(png),
                            "rgb_sha256": frame.rgb_sha256,
                            "bytes": len(png),
                            "width": frame.image.width,
                            "height": frame.image.height,
                        }
                        finished = self._clock()
                        if finished < ended:
                            failure = "clock_changed"
                            raise ValueError("preview clock moved backwards during processing")
                        if finished - started > PREVIEW_PROCESSING_LIMIT_MS * 1_000_000:
                            failure = "capture_too_slow"
                            raise ValueError("preview processing returned too late")
                        processing_checked = finished
                        desktop.validate_observation(frame)
                    finally:
                        frame.image.close()
        except Exception:
            if desktop.reason in {"window_identity_changed", "focus_lost", "frame_stale"}:
                failure = desktop.reason
            png = None
            meta = None
        finally:
            desktop.close()
        with self._lock:
            assert self._preview is not None and self._preview["id"] == identity
            token = uuid4().hex
            finished = self._clock()
            if png is not None and meta is not None:
                assert processing_started is not None and processing_checked is not None
                if finished < processing_checked:
                    failure = "clock_changed"
                    png = meta = None
                elif finished - processing_started > PREVIEW_PROCESSING_LIMIT_MS * 1_000_000:
                    failure = "capture_too_slow"
                    png = meta = None
                else:
                    # This public duration includes PNG encoding, hashing,
                    # validation and cleanup, not only the native call itself.
                    elapsed_ms = (finished - processing_started + 999_999) // 1_000_000
            if self._stop.is_set() or self._closing:
                self._preview.update(
                    state="cancelled",
                    stop_requested=True,
                    _token=None,
                    image=None,
                    error_code="preview_cancelled",
                )
                self._preview_png = None
            elif png is None or meta is None or captured_ns is None:
                self._preview.update(state="failed", _token=None, error_code=failure)
            else:
                self._preview_png = png
                self._preview.update(
                    state="ready",
                    captured_at_utc=captured_at,
                    capture_elapsed_ms=elapsed_ms,
                    image=meta,
                    _captured_ns=captured_ns,
                    _expires_ns=captured_ns + PREVIEW_APPROVAL_TTL_MS * 1_000_000,
                    _last_ns=finished,
                    _token=token,
                )

    def start(self, preview_id: str, *, confirmation_token: str, confirmed: bool) -> dict[str, Any]:
        self._valid_id(preview_id)
        self._valid_id(confirmation_token)
        if confirmed is not True:
            raise ValueError("explicit preview confirmation is required")
        with self._lock:
            self._require_open()
            if self._worker is not None and self._worker.is_alive():
                raise DesktopObservationConflict("预览或观察尚未实际结束，请先停止并等待。")
            try:
                approved = self.preview_detail(preview_id)
            except KeyError:
                raise DesktopObservationConflict("预览已失效，请重新选择并查看画面。") from None
            if (
                approved["state"] != "ready"
                or not approved["terminal"]
                or approved["expires_in_ms"] <= 0
                or approved["confirmation_token"] != confirmation_token
                or self._preview_window is None
                or self._preview_png is None
            ):
                raise DesktopObservationConflict("预览已过期、取消或已使用，请重新确认画面。")
            assert self._preview is not None
            window = self._preview_window
            raw_png = self._preview_png
            approval_expires = self._preview["_expires_ns"]
            approval_confirmed = self._preview["_last_ns"]
            confirmation = {
                "schema_version": 1,
                "scope": PREVIEW_SCOPE,
                "preview_id": preview_id,
                "window": window.manifest(),
                "window_sha256": approved["window_sha256"],
                "created_at_utc": approved["created_at_utc"],
                "captured_at_utc": approved["captured_at_utc"],
                "approved_at_utc": datetime.now(UTC).isoformat(),
                "capture_elapsed_ms": approved["capture_elapsed_ms"],
                "approval_ttl_ms": PREVIEW_APPROVAL_TTL_MS,
                "approved_age_ms": approved["age_ms"],
                "confirmed": True,
                "image_member": "preview.png",
                "image": approved["image"],
            }
            confirmation = _document(_encoded(confirmation))
            _checked_preview_confirmation(confirmation, window.manifest())
            # A well-formed explicit approval is single-use even when persistence
            # fails. Any created directory remains counted and is never replayed.
            self._preview.update(state="consumed", _token=None)
            backend = self._backend_factory()
            current = backend.describe(window.handle)
            if current is None or current.stable_token != window.stable_token:
                raise DesktopObservationConflict("窗口身份、标题、尺寸或显示设置已变化。")
            jobs, used = self._inventory()
            if (
                jobs >= MAX_JOBS
                or used + self.config.max_bytes + JOB_RECORD_RESERVE + MAX_IMAGE_BYTES
                > MAX_TOTAL_BYTES
            ):
                raise DesktopObservationConflict(
                    "只读观察保存容量已满；失败现场也占容量，不会自动删除。"
                )
            identity = uuid4().hex
            directory = self.root / identity
            directory.mkdir()
            self._preview["started_session_id"] = identity
            created = datetime.now(UTC).isoformat()
            request = {
                "schema_version": 2,
                "scope": SCOPE,
                "id": identity,
                "created_at": created,
                "window": window.manifest(),
                "mode": "raw-window",
                "limits": asdict(self.config),
                "prepare_delay_ms": PREPARE_DELAY_MS,
                "input_enabled": False,
                "owner_identity": "unconfirmed",
                "preview_confirmation": confirmation,
            }
            request_raw = self._create(directory / "request.json", request)
            self._create_preview_image(directory / "preview.png", raw_png)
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
            self._worker_kind = "observation"
            self._worker = threading.Thread(
                target=self._run,
                args=(backend, window, request_raw, approval_confirmed, approval_expires),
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
        self,
        backend: DesktopWindowBackend,
        selected: WindowIdentity,
        request_raw: bytes,
        approval_confirmed_ns: int,
        approval_expires_ns: int,
    ) -> None:
        assert self._live is not None
        identity = self._live["id"]
        directory = self.root / identity
        guarded = _ApprovalCaptureGuard(
            backend, self._clock, approval_confirmed_ns, approval_expires_ns
        )
        desktop = DesktopWindowSession(guarded, release_key=lambda _: None, clock=self._clock)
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
            if previous < approval_confirmed_ns:
                raise ValueError("observation clock moved backwards before preparation")
            while self._clock() < deadline and not self._stop.is_set():
                now = self._clock()
                if now < previous:
                    raise ValueError("observation preparation clock moved backwards")
                previous = now
                self._wait(min(0.05, (deadline - now) / 1_000_000_000))
            confirmation_started = self._clock()
            if self._stop.is_set():
                reason = "manual_stop"
            elif (
                not max(previous, approval_confirmed_ns)
                <= confirmation_started
                < approval_expires_ns
            ):
                reason = "preview_expired"
                error = "确认画面在准备期间已过期；请重新预览后再开始。"
            else:
                receipt = desktop.confirm()
                # Native identity/focus queries may block. Their eventual return
                # does not extend the user's approval or excuse clock rollback.
                confirmation_finished = self._clock()
                if not confirmation_started <= confirmation_finished < approval_expires_ns:
                    reason = "preview_expired"
                    error = "确认画面在窗口检查期间已过期；未开始连续采集。"
                else:
                    guarded.earliest = confirmation_finished
                    self._update(
                        state="stop_requested" if self._stop.is_set() else "running",
                        ready_in_ms=0,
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
                    if guarded.expired:
                        reason = "preview_expired"
                        error = "确认画面在首帧采集前已过期；未读取新的窗口画面。"
                    self._update(state="finalizing", ready_in_ms=0)
                    checked = verify_observation_series(directory / "evidence")
                    raw = self._read(
                        directory / "evidence" / "series.json", RESERVED_FINAL_BYTES // 2
                    )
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
            "schema_version": 2,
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
                self._worker_kind == "observation"
                and self._live is not None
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
            "preview.png",
        } and not _FRAME_MEMBER.fullmatch(name):
            raise KeyError(name)
        try:
            request, result = self._records(identity)
            if name == "preview.png":
                return self._bound_preview(identity, request), "image/png"
            if request["schema_version"] == 2:
                self._bound_preview(identity, request)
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
            if self._preview is not None and self._preview["state"] != "consumed":
                self.cancel_preview(self._preview["id"])
            alive = self._worker is not None and self._worker.is_alive()
            if alive:
                assert self._worker is not None
                if (
                    self._worker_kind == "observation"
                    and self._live is not None
                    and not self._live["terminal"]
                ):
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
