"""Bounded, explicit capture of a stopped standalone preview workspace.

Only the empty rollback-mode owner database is opened by SQLite at the source.
Its held read transaction excludes the original preview's BEGIN EXCLUSIVE.
Other databases and WAL files are copied as bytes, then validated and backed up
inside private staging. The source Workbench is never instantiated. An imported
copy is not evidence of a normal source-process exit.
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from manager_storage import (
    _DATABASE_PATHS,
    _SIDECARS,
    _SQLITE,
    MAX_DATABASE_BYTES,
    MAX_FILE_BYTES,
    MIN_FREE_BYTES,
    ManagerStorageConflict,
    _canonical,
    _complete_databases,
    _copy_tree,
    _digest,
    _directory,
    _inventory,
    _json,
    _logical,
    _mkdir,
    _path,
    _read,
    _regular,
    _sha,
    _sidecar,
    _stamp,
    _write,
)

MAX_REVIEW_STAGES = 3
MAX_OWNER_BACKUP_SECONDS = 10
MAX_OPERATION_RECEIPT_BYTES = 64 * 1024
_TERMINAL_JOBS = {"finished", "error", "cancelled", "interrupted"}
_OBSERVATION_OWNER = "desktop-observations/owner.sqlite"
_LEASE_MUTEX = threading.Lock()
_LEASED_SOURCES: set[tuple[int, int]] = set()


class LegacySourceConflict(ManagerStorageConflict):
    """The source is unavailable, unsupported, busy or changed since review."""


@dataclass(frozen=True)
class LegacyCapture:
    data: Path
    manifest: dict[str, Any]
    summary: dict[str, Any]


def _source_path(source: Path, manager_root: Path) -> tuple[Path, Path]:
    source, manager_root = _path(source), _path(manager_root)
    _directory(manager_root)
    _directory(source)
    if (
        source == manager_root
        or source.is_relative_to(manager_root)
        or manager_root.is_relative_to(source)
    ):
        raise LegacySourceConflict("旧数据目录不能包含管理器目录，也不能位于管理器目录内。")
    if source.drive.startswith("\\\\"):
        raise LegacySourceConflict("旧数据导入只支持本机目录，不能使用网络共享目录。")
    observation_owner = source / _OBSERVATION_OWNER
    if observation_owner.exists() or observation_owner.is_symlink():
        # This older capture protocol holds only the original root owner lease.
        # Never silently admit a second independently owned runtime through the
        # shared managed-storage database allowlist.
        raise LegacySourceConflict("旧目录导入尚不支持含窗口观察记录的目录；原数据已保留。")
    return source, manager_root


def _owner_sidecars_absent(source: Path) -> None:
    for suffix in _SIDECARS:
        path = source / ("owner.sqlite" + suffix)
        if path.exists() or path.is_symlink():
            raise LegacySourceConflict(
                "旧工作台可能仍在使用该目录，或归属锁留有协调文件；当前不能导入。"
            )


class _SourceLease:
    def __init__(self, source: Path):
        self.source = source
        self.root_identity = _directory(source)
        self.owner_path = source / "owner.sqlite"
        self.owner_stamp = _stamp(_regular(self.owner_path, MAX_DATABASE_BYTES))
        _owner_sidecars_absent(source)
        # Ordinary open/read/close MUST finish before taking the SQLite lock.
        # Closing an ordinary descriptor for this database can cancel the
        # process's POSIX SQLite locks, even from another thread.
        raw = _read(self.owner_path, MAX_DATABASE_BYTES)
        if raw and (len(raw) < 100 or not raw.startswith(_SQLITE) or raw[18:20] != b"\x01\x01"):
            raise LegacySourceConflict("旧数据的归属锁不是受支持的回滚日志格式。")
        self.connection = sqlite3.connect(
            self.owner_path.as_uri() + "?mode=ro", uri=True, timeout=0
        )
        try:
            self.connection.execute("PRAGMA query_only=ON")
            self.connection.execute("BEGIN")
            # BEGIN alone takes no lock. These actual schema reads take the
            # SHARED lock. Never use immutable=1 to bypass SQLite locking.
            self.owner_logical = _logical(self.connection, "owner.sqlite")
            if self.connection.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                raise LegacySourceConflict("旧数据的归属锁日志模式不受支持。")
            self.verify_owner()
        except BaseException:
            self.connection.close()
            raise

    def verify_owner(self) -> None:
        if (
            _directory(self.source) != self.root_identity
            or _stamp(_regular(self.owner_path, MAX_DATABASE_BYTES)) != self.owner_stamp
            or _logical(self.connection, "owner.sqlite") != self.owner_logical
        ):
            raise LegacySourceConflict("旧数据目录或归属锁在读取期间发生变化。")
        _owner_sidecars_absent(self.source)

    def copy_owner(self, destination: Path) -> None:
        _mkdir(destination.parent)
        deadline = time.monotonic() + MAX_OWNER_BACKUP_SECONDS
        page_size = self.connection.execute("PRAGMA page_size").fetchone()[0]

        def budget(status: int, remaining: int, total: int) -> None:
            if total * page_size > MAX_DATABASE_BYTES or time.monotonic() > deadline:
                raise LegacySourceConflict("旧数据归属锁副本超出大小或等待上限。")

        with closing(sqlite3.connect(destination)) as copied:
            self.connection.backup(copied, pages=64, progress=budget, sleep=0.01)
            if _logical(copied, "owner.sqlite") != self.owner_logical:
                raise LegacySourceConflict("旧数据归属锁副本与已读取的结构不符。")

    def close(self) -> None:
        self.connection.close()


@contextmanager
def _source_lease(source: Path) -> Iterator[_SourceLease]:
    identity = _directory(source)
    with _LEASE_MUTEX:
        if identity in _LEASED_SOURCES:
            raise LegacySourceConflict("当前进程正在审查或复制此旧目录，请等待已有操作结束。")
        # A second importer must not ordinary-open/close the owner header while
        # the first importer holds a POSIX SQLite lock on that same inode.
        _LEASED_SOURCES.add(identity)
    lease = None
    try:
        try:
            lease = _SourceLease(source)
        except sqlite3.OperationalError as exc:
            raise LegacySourceConflict("旧工作台仍在使用该目录，或归属锁当前无法读取。") from exc
        yield lease
    finally:
        if lease is not None:
            lease.close()
        with _LEASE_MUTEX:
            _LEASED_SOURCES.remove(identity)


def _capture_manifest(
    lease: _SourceLease, target: Path | None = None, *, databases_only: bool = False
) -> dict[str, Any]:
    lease.verify_owner()
    before = _inventory(lease.source)
    if any(
        name in before
        for name in (_OBSERVATION_OWNER, *(_OBSERVATION_OWNER + suffix for suffix in _SIDECARS))
    ):
        # This decision is made from the fixed inventory, not a second racy
        # exists check. Never ordinary-open a newly appeared independent owner:
        # closing that descriptor could cancel this process's POSIX SQLite lock.
        raise LegacySourceConflict("旧目录导入尚不支持含窗口观察记录的目录；原数据已保留。")
    _complete_databases(before)
    if "owner.sqlite" not in before or "sessions.sqlite" not in before:
        raise LegacySourceConflict("所选目录缺少旧工作台的归属锁或任务数据库。")
    if any(name == database + "-journal" for name in before for database in _DATABASE_PATHS):
        raise LegacySourceConflict("旧数据含未确认结束的回滚日志，不能作为本次导入来源。")
    if target is not None:
        _mkdir(target)
        # Review writes only database/WAL inputs and their normalized copy.
        # Execution also needs all captured files and a new managed workspace.
        required = sum(
            info[2]
            for name, info in before.items()
            if not databases_only or name in _DATABASE_PATHS or _sidecar(name)
        )
        if (
            shutil.disk_usage(target).free
            < required * (2 if databases_only else 3) + MIN_FREE_BYTES
        ):
            raise LegacySourceConflict("磁盘空间不足以创建独立旧数据副本。")
    files: list[dict[str, Any]] = []
    directories: list[dict[str, Any]] = []
    for name, info in sorted(before.items()):
        if name.endswith("/"):
            directories.append({"path": name, "identity": list(info[:2])})
            if target is not None and not databases_only:
                _mkdir(target / name)
            continue
        if name == "owner.sqlite":
            # No ordinary source-owner descriptor is opened while leased.
            if target is not None:
                lease.copy_owner(target / name)
            continue
        raw = _read(lease.source / name, MAX_FILE_BYTES)
        if _stamp(_regular(lease.source / name, MAX_FILE_BYTES)) != info:
            raise LegacySourceConflict("旧数据文件在读取期间发生变化。")
        if (
            name not in _DATABASE_PATHS
            and not _sidecar(name)
            and (
                raw.startswith(_SQLITE)
                or Path(name).suffix.lower() in {".db", ".sqlite", ".sqlite3"}
            )
        ):
            raise LegacySourceConflict("旧目录中含无法识别的数据库，不能猜测其迁移方式。")
        files.append({"path": name, "stamp": list(info), "bytes": len(raw), "sha256": _sha(raw)})
        # Record source SHM bytes, but rebuild this derived index privately.
        is_shm = any(name == database + "-shm" for database in _DATABASE_PATHS)
        copy_database = name in _DATABASE_PATHS or any(
            name == database + "-wal" for database in _DATABASE_PATHS
        )
        if target is not None and not is_shm and (not databases_only or copy_database):
            _write(target / name, raw)
    if _inventory(lease.source) != before:
        raise LegacySourceConflict("旧数据文件清单在读取期间发生变化。")
    lease.verify_owner()
    return {
        "schema_version": 1,
        "source_path": str(lease.source),
        "source_identity": list(lease.root_identity),
        "owner": {"stamp": list(lease.owner_stamp), "logical": lease.owner_logical},
        "directories": directories,
        "files": files,
    }


def _source_digest(manifest: dict[str, Any]) -> str:
    return _sha(_canonical(manifest))


def _terminal_operation_receipt(value: object) -> bytes:
    if not isinstance(value, str):
        raise LegacySourceConflict("旧目录含尚未完成的操作收据，本次不会重放。")
    raw = value.encode("utf-8")
    if len(raw) > MAX_OPERATION_RECEIPT_BYTES:
        raise LegacySourceConflict("旧目录操作收据超出受支持的大小。")
    receipt = _json(raw)
    if (
        _canonical(receipt) != raw
        or type(receipt.get("schema_version")) is not int
        or receipt["schema_version"] != 1
        or receipt.get("state") not in {"completed", "failed"}
    ):
        raise LegacySourceConflict("旧目录含未完成或未知状态的操作，本次不会修复或重放。")
    return raw


def _record_counts(data: Path) -> tuple[dict[str, int], int | None]:
    with closing(sqlite3.connect((data / "sessions.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        states = dict(db.execute("SELECT state,COUNT(*) FROM jobs GROUP BY state"))
        if any(state not in _TERMINAL_JOBS for state in states):
            raise LegacySourceConflict("旧目录含排队、运行中或未知状态的任务；本次不会改写或续跑。")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name in ("run_evidence_registrations", "owned_route_evidence_registrations"):
            if (
                name in tables
                and db.execute(
                    "SELECT 1 FROM " + name + " WHERE state NOT IN ('registered','error') LIMIT 1"
                ).fetchone()
            ):
                raise LegacySourceConflict("旧目录含未结束的证据登记，本次不会修复或重放。")
    counts = {
        "tasks": sum(states.values()),
        "completed_tasks": states.get("finished", 0),
        "ledgers": 0,
    }
    acceptance = data / "acceptance" / "acceptance.sqlite"
    schema: int | None = None
    if acceptance.exists():
        with closing(sqlite3.connect(acceptance.as_uri() + "?mode=ro", uri=True)) as db:
            schema = db.execute("PRAGMA user_version").fetchone()[0]
            counts["ledgers"] = db.execute("SELECT COUNT(*) FROM acceptance_ledgers").fetchone()[0]
            if schema == 2:
                for (receipt,) in db.execute("SELECT receipt_json FROM acceptance_case_operations"):
                    _terminal_operation_receipt(receipt)
    practice = data / "feedback-practice" / "practice.sqlite3"
    if practice.exists():
        with closing(sqlite3.connect(practice.as_uri() + "?mode=ro", uri=True)) as db:
            tables = {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if "practice_operations" in tables:
                for receipt, digest in db.execute(
                    "SELECT receipt,receipt_sha256 FROM practice_operations"
                ):
                    raw = _terminal_operation_receipt(receipt)
                    if _sha(raw) != digest:
                        raise LegacySourceConflict("旧目录的反馈操作收据字节与登记不符。")
    environment = data / "acceptance" / "environment-snapshots" / "environment.sqlite3"
    if environment.exists():
        with closing(sqlite3.connect(environment.as_uri() + "?mode=ro", uri=True)) as db:
            for receipt, digest in db.execute(
                "SELECT receipt,receipt_sha256 FROM environment_operations"
            ):
                raw = _terminal_operation_receipt(receipt)
                if _sha(raw) != digest:
                    raise LegacySourceConflict("旧目录的环境记录收据字节与登记不符。")
    return counts, schema


def _summary(manifest: dict[str, Any], data: Path) -> dict[str, Any]:
    counts, schema = _record_counts(data)
    return {
        "schema_version": 1,
        "source_path": manifest["source_path"],
        "source_format": "recognized_preview_workspace",
        "producer_version": None,
        "source_sha256": _source_digest(manifest),
        "file_count": len(manifest["files"]) + 1,
        "total_bytes": sum(row["bytes"] for row in manifest["files"])
        + manifest["owner"]["stamp"][2],
        "acceptance_schema": schema,
        "record_counts": counts,
        "external_paths_followed": False,
        "normal_stop_snapshot": False,
        "source_modified": False,
        "tasks_automatically_started": False,
    }


def _verify_source(lease: _SourceLease, manifest: dict[str, Any]) -> None:
    if _canonical(_capture_manifest(lease)) != _canonical(manifest):
        raise LegacySourceConflict("旧数据已发生变化，请重新读取来源后再确认导入。")


@contextmanager
def _review_stage(manager_root: Path) -> Iterator[Path]:
    parent = manager_root / "runtime" / "legacy-source-reviews"
    _mkdir(parent)
    children = list(parent.iterdir())
    for child in children:
        _directory(child)
        if not child.name.startswith(".review-"):
            raise LegacySourceConflict("旧数据审查暂存目录含未识别条目。")
    if len(children) >= MAX_REVIEW_STAGES:
        raise LegacySourceConflict("旧数据审查异常暂存已达到上限，请先保留并处理失败记录。")
    stage = Path(tempfile.mkdtemp(prefix=".review-", dir=parent))
    identity = _directory(stage)
    try:
        yield stage
    finally:
        if stage.exists() and _directory(stage) == identity:
            shutil.rmtree(stage)


def inspect_legacy_source(source: Path, *, manager_root: Path) -> dict[str, Any]:
    """Review without a registered workspace or lasting ordinary-file copy."""
    source, manager_root = _source_path(source, manager_root)
    with _review_stage(manager_root) as stage, _source_lease(source) as lease:
        manifest = _capture_manifest(lease, stage / "input", databases_only=True)
        _copy_tree(stage / "input", stage / "data")
        result = _summary(manifest, stage / "data")
        _verify_source(lease, manifest)
        return result


@contextmanager
def capture_legacy_source(
    source: Path,
    staging: Path,
    *,
    manager_root: Path,
    expected_sha256: str,
) -> Iterator[LegacyCapture]:
    """Retain execution stages and revalidate before caller activation.

    Create the independent managed workspace inside this context. Only after
    successful context exit may the caller migrate, check or activate it.
    """
    source, manager_root = _source_path(source, manager_root)
    expected_sha256 = _digest(expected_sha256)
    staging = _path(staging)
    runtime = manager_root / "runtime"
    if not staging.is_relative_to(runtime) or staging == runtime:
        raise LegacySourceConflict("执行暂存必须位于管理器自己的运行记录目录内。")
    _mkdir(staging)
    if any(staging.iterdir()):
        raise LegacySourceConflict("执行暂存已被使用；失败操作不能自动重放。")
    _write(
        staging / "started.json",
        _canonical(
            {"schema_version": 1, "source_path": str(source), "expected_sha256": expected_sha256}
        ),
    )
    phase = "source_lock"
    try:
        with _source_lease(source) as lease:
            phase = "source_capture"
            manifest = _capture_manifest(lease, staging / "input")
            _write(staging / "source-review.json", _canonical(manifest))
            if _source_digest(manifest) != expected_sha256:
                raise LegacySourceConflict("旧数据与已确认的审查摘要不符，请重新读取并确认。")
            phase = "copy_validation"
            frozen = _copy_tree(staging / "input", staging / "data")
            summary = _summary(manifest, staging / "data")
            _verify_source(lease, manifest)
            _write(staging / "capture.json", _canonical({"summary": summary, "manifest": frozen}))
            phase = "workspace_copy"
            yield LegacyCapture(staging / "data", frozen, summary)
            phase = "source_revalidation"
            _verify_source(lease, manifest)
            _write(
                staging / "source-verified.json",
                _canonical({"source_sha256": expected_sha256, "source_unchanged": True}),
            )
    except BaseException as exc:
        _write(
            staging / "failure.json",
            _canonical(
                {
                    "schema_version": 1,
                    "phase": phase,
                    "error_code": type(exc).__name__,
                    "source_writes_performed": False,
                    "normal_stop_snapshot": False,
                    "staging_retained": True,
                }
            ),
        )
        raise
