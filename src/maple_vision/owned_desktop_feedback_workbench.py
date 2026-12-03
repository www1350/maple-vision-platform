"""Independent local D08 registration for actual sealed owned desktop records.

One feedback worker serializes disk publication and capacity checks. Its held
Future, rather than a written receipt, is the shutdown fact. The native control
mutex is never held during these operations, so stopping a new practice remains
independent of inspecting or exporting an older record.
"""

from __future__ import annotations

import hashlib
import io
import os
import sqlite3
import stat
import tempfile
import threading
import zipfile
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any, TypeVar

from .catalog import canonical_json, strict_json
from .feedback_bundle import (
    MAX_FILE_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_SELECTION_BYTES,
    MAX_TOTAL_BYTES,
    FeedbackConflict,
    FeedbackStore,
    _digest,
    _directories,
    _encoded,
    _identity,
    _mkdir,
    _not_link,
    _object,
    _publish,
    _read,
    _Source,
)
from .owned_desktop_feedback import (
    CONTEXT_SCOPE,
    MAX_METADATA_BYTES,
    MAX_SELECTED,
    SCOPE,
    CapturedOwnedDesktopFeedback,
    owned_desktop_feedback_summary,
    validate_owned_desktop_feedback_context,
    validate_owned_desktop_feedback_metadata,
)
from .owned_desktop_workbench import OwnedDesktopWorkbench
from .workbench import Workbench

MAX_FEEDBACK_SESSIONS = 8
MAX_STORAGE_BYTES = 512 * 1024 * 1024
MAX_STORAGE_FILES = 20_000
MAX_PENDING = 16
_WRITE_RESERVE = MAX_TOTAL_BYTES + 2 * MAX_MANIFEST_BYTES
_KIND = "local_owned_desktop_feedback_session"
_OWNER = "_owned_desktop_feedback_owner"
_T = TypeVar("_T")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _single_file(path: Path) -> tuple[int, int]:
    info = path.lstat()
    if not _not_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise FeedbackConflict("反馈文件必须保持独立普通文件，原件已保留。")
    return info.st_dev, info.st_ino


class _BoundFeedbackStore(FeedbackStore):
    """Recheck the original seal at the existing preview/export read gates."""

    def __init__(self, *args: Any, source_check: Callable[[], None], **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._source_check = source_check

    def _capture(self, source_id: object, expected_sha256: object = None) -> _Source:
        identity = _digest(source_id)
        if identity not in self._sources:
            raise KeyError("unknown owned desktop feedback source")
        path = self.evidence_root / self._sources[identity]
        before = _single_file(path)
        captured = super()._capture(source_id, expected_sha256)
        if _single_file(path) != before:
            raise FeedbackConflict("反馈来源文件在读取过程中被替换。")
        return captured

    def _load(self, preview_id: str) -> tuple[dict[str, Any], bytes, dict[str, bytes]]:
        self._source_check()
        directory = self.storage_root / "previews" / _identity(preview_id)
        _directories(directory)
        members = {path.name: _single_file(path) for path in directory.iterdir()}
        captured = super()._load(preview_id)
        if {path.name: _single_file(path) for path in directory.iterdir()} != members:
            raise FeedbackConflict("反馈预览文件在读取过程中被替换。")
        self._source_check()
        return captured


class OwnedDesktopFeedbackWorkbench:
    def __init__(self, manager: Workbench, owned_desktop: OwnedDesktopWorkbench) -> None:
        if owned_desktop.manager is not manager or not manager.guard.in_transaction:
            raise FeedbackConflict("反馈必须使用仍实际占用工作区的同一练习宿主。")
        self.manager = manager
        self.owned_desktop = owned_desktop
        self.root = manager.root / "owned-desktop-feedback"
        self._lock = threading.RLock()
        self._closing = False
        self._futures: list[Future[Any]] = []
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="maple-owned-feedback"
        )
        with manager.lock:
            previous = getattr(manager, _OWNER, None)
            if previous is not None and (
                not isinstance(previous, OwnedDesktopFeedbackWorkbench)
                or not previous._closing
                or previous.busy_jobs()
            ):
                self._executor.shutdown(wait=False)
                raise FeedbackConflict("此工作区的反馈服务尚未实际关闭。")
            setattr(manager, _OWNER, self)
        try:
            _mkdir(self.root)
            self._root_identity = _directories(self.root)
            self.database = self.root / "feedback.sqlite3"
            self._check_database()
            with closing(sqlite3.connect(self.database, timeout=10)) as connection, connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS feedback_sessions ("
                    "id TEXT PRIMARY KEY, receipt TEXT NOT NULL, receipt_sha256 TEXT NOT NULL)"
                )
            info = self.database.lstat()
            self._database_identity = (info.st_dev, info.st_ino)
            self._check_database()
        except BaseException:
            self.close(wait=False)
            raise

    def _call(self, function: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
        with self._lock:
            self._futures = [future for future in self._futures if not future.done()]
            try:
                held = self.manager.guard.in_transaction
            except sqlite3.Error:
                held = False
            if self._closing or not held or getattr(self.manager, _OWNER, None) is not self:
                raise FeedbackConflict("反馈服务正在关闭或工作区占用已结束。")
            if len(self._futures) >= MAX_PENDING:
                raise FeedbackConflict("本地反馈处理队列已满，请等待当前操作结束。")
            admitted: Future[_T] = self._executor.submit(function, *args, **kwargs)
            self._futures.append(admitted)
        return admitted.result()

    def busy_jobs(self) -> list[dict[str, str]]:
        with self._lock:
            pending = any(not future.done() for future in self._futures)
        return [{"id": "owned-desktop-feedback", "state": "running"}] if pending else []

    def close(self, *, wait: bool = True) -> dict[str, bool]:
        if type(wait) is not bool:
            raise ValueError("feedback close wait must be boolean")
        with self._lock:
            self._closing = True
        # No control lock or service lock surrounds the actual worker join.
        self._executor.shutdown(wait=wait, cancel_futures=False)
        running = bool(self.busy_jobs())
        return {"closed": not running, "job_running": running}

    def _check_database(self) -> None:
        if _directories(self.root) != self._root_identity:
            raise FeedbackConflict("反馈登记目录发生变化。")
        for suffix in ("", "-journal", "-wal", "-shm"):
            path = self.root / ("feedback.sqlite3" + suffix)
            try:
                info = path.lstat()
            except FileNotFoundError:
                if suffix == "" and hasattr(self, "_database_identity"):
                    raise FeedbackConflict("反馈登记文件缺失。") from None
                continue
            if (
                not _not_link(info)
                or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > MAX_TOTAL_BYTES
            ):
                raise FeedbackConflict("反馈登记文件无效。")
            if (
                suffix == ""
                and hasattr(self, "_database_identity")
                and (info.st_dev, info.st_ino) != self._database_identity
            ):
                raise FeedbackConflict("反馈登记文件发生变化。")

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        self._check_database()
        connection = sqlite3.connect(self.database.as_uri() + "?mode=rw", uri=True, timeout=10)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN IMMEDIATE")
            self._check_database()
            yield connection
            self._check_database()
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _storage_bytes(self, *, reserve: int = 0) -> int:
        total = files = 0
        pending = [self.root]
        while pending:
            directory = pending.pop()
            _directories(directory)
            for path in directory.iterdir():
                info = path.lstat()
                if not _not_link(info):
                    raise FeedbackConflict("反馈保存位置包含链接，原件已保留。")
                files += 1
                if files > MAX_STORAGE_FILES:
                    raise FeedbackConflict("反馈保存文件数量已达上限。")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    total += info.st_size
                else:
                    raise FeedbackConflict("反馈保存位置包含未知文件，原件已保留。")
                if total + reserve > MAX_STORAGE_BYTES:
                    raise FeedbackConflict("本地反馈实际累计保存容量已达上限。")
        return total

    def _capacity(self, connection: sqlite3.Connection) -> tuple[int, list[str]]:
        identities = {
            _identity(row[0])
            for row in connection.execute(
                "SELECT id FROM feedback_sessions LIMIT ?", (MAX_FEEDBACK_SESSIONS + 1,)
            )
        }
        directories: list[Path] = []
        sessions = self.root / "sessions"
        if sessions.exists():
            _directories(sessions)
            for path in sessions.iterdir():
                identities.add(_identity(path.name))
                _directories(path)
                directories.append(path)
        staged = 0
        staging = self.root / "staging"
        if staging.exists():
            _directories(staging)
            for path in staging.iterdir():
                _directories(path)
                directories.append(path)
                staged += 1
        if len(identities) + staged > MAX_FEEDBACK_SESSIONS:
            raise FeedbackConflict("反馈登记及未完成残留数量已达上限。")
        sources: list[str] = []
        for directory in directories:
            source_root = directory / "sources"
            if not source_root.exists():
                continue
            _directories(source_root)
            for path in source_root.iterdir():
                info = path.lstat()
                if not _not_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise FeedbackConflict("反馈候选素材位置无效。")
                sources.append(path.relative_to(self.root).as_posix())
        # Use the real downstream inventory limits across all prepared native
        # sessions and inaccessible crash remnants, not just this new slice.
        FeedbackStore(self.root, self.root / "capacity-output", sources).inventory()
        self._storage_bytes()
        return len(identities) + staged, sources

    def _paths(self, metadata: dict[str, Any]) -> list[str]:
        return [
            f"sessions/{metadata['id']}/sources/{asset['file']}" for asset in metadata["assets"]
        ]

    def _assets(self, metadata: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {
            _sha(b"maple-feedback-source-v1\0" + relative.encode("utf-8")): deepcopy(asset)
            for relative, asset in zip(self._paths(metadata), metadata["assets"], strict=True)
        }

    def _capture(self, identity: str) -> CapturedOwnedDesktopFeedback:
        _identity(identity)
        try:
            captured = self.owned_desktop.capture_feedback(identity)
            metadata = validate_owned_desktop_feedback_metadata(captured.metadata)
            if metadata["id"] != identity or set(captured.files) != {
                asset["file"] for asset in metadata["assets"]
            }:
                raise ValueError("captured feedback identity or inventory changed")
            files: dict[str, bytes] = {}
            for asset in metadata["assets"]:
                raw = captured.files[asset["file"]]
                if (
                    type(raw) is not bytes
                    or len(raw) != asset["bytes"]
                    or _sha(raw) != asset["sha256"]
                ):
                    raise ValueError("captured feedback bytes changed")
                files[asset["file"]] = raw
            return CapturedOwnedDesktopFeedback(metadata, files)
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            raise FeedbackConflict("练习尚未完整结束，或原封存记录已变化，不能准备反馈。") from exc

    def _current(self, receipt: dict[str, Any]) -> None:
        current = self._capture(receipt["id"])
        if canonical_json(current.metadata) != canonical_json(receipt["projection"]):
            raise FeedbackConflict("反馈来源不再是登记时的同一次练习封存。")

    def _session(self, connection: sqlite3.Connection, identity: str) -> dict[str, Any]:
        _identity(identity)
        row = connection.execute(
            "SELECT receipt,receipt_sha256 FROM feedback_sessions WHERE id=?", (identity,)
        ).fetchone()
        if row is None:
            raise KeyError("unknown owned desktop feedback registration")
        try:
            raw = row["receipt"].encode("utf-8")
            if len(raw) > MAX_METADATA_BYTES or _sha(raw) != _digest(row["receipt_sha256"]):
                raise ValueError("feedback registration digest changed")
            receipt = _object(
                strict_json(raw.decode("utf-8")),
                "owned desktop feedback receipt",
                {"schema_version", "kind", "id", "projection"},
            )
            session_path = self.root / "sessions" / identity / "session.json"
            session_identity = _single_file(session_path)
            if (
                type(receipt["schema_version"]) is not int
                or receipt["schema_version"] != 1
                or receipt["kind"] != _KIND
                or receipt["id"] != identity
                or _read(session_path, MAX_METADATA_BYTES) != raw
                or _single_file(session_path) != session_identity
            ):
                raise ValueError("feedback registration receipt changed")
            receipt["projection"] = validate_owned_desktop_feedback_metadata(receipt["projection"])
            if receipt["projection"]["id"] != identity:
                raise ValueError("feedback projection belongs to another job")
            return receipt
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            raise FeedbackConflict("已登记反馈的固定收据缺失或发生变化。") from exc

    def _store(self, receipt: dict[str, Any], *, bind_source: bool = True) -> FeedbackStore:
        args = (
            self.root,
            self.root / "sessions" / receipt["id"] / "feedback",
            self._paths(receipt["projection"]),
        )
        if not bind_source:
            return FeedbackStore(*args)
        return _BoundFeedbackStore(*args, source_check=lambda: self._current(receipt))

    def _inventory(self, receipt: dict[str, Any], store: FeedbackStore) -> dict[str, Any]:
        metadata = receipt["projection"]
        assets = self._assets(metadata)
        directory = self.root / "sessions" / receipt["id"] / "sources"
        try:
            _directories(directory)
            if {path.name for path in directory.iterdir()} != {
                asset["file"] for asset in assets.values()
            }:
                raise ValueError("prepared feedback source inventory changed")
            inventory = store.inventory()
            if {source["source_id"] for source in inventory["sources"]} != set(assets):
                raise ValueError("prepared feedback source identities changed")
            for source in inventory["sources"]:
                asset = assets[source["source_id"]]
                keys = (
                    ("kind", "sha256", "bytes", "width", "height")
                    if asset["kind"] == "png"
                    else ("kind", "sha256", "bytes")
                )
                if any(canonical_json(source[key]) != canonical_json(asset[key]) for key in keys):
                    raise ValueError("prepared feedback source bytes changed")
                source["local_label"] = (
                    "练习公开回看（逐字段选择）"
                    if asset["kind"] == "json"
                    else f"已保存画面 {asset['frame_sequence']}"
                )
                if asset["kind"] == "png":
                    source.update(
                        {
                            key: asset[key]
                            for key in (
                                "frame_sequence",
                                "capture_started_ns",
                                "captured_monotonic_ns",
                            )
                        }
                    )
            inventory["limits"]["selected_sources"] = MAX_SELECTED
            return inventory
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise FeedbackConflict("已登记反馈素材缺失或发生变化，原件已保留。") from exc

    def _dto(self, receipt: dict[str, Any], store: FeedbackStore) -> dict[str, Any]:
        return {
            **self._inventory(receipt, store),
            "id": receipt["id"],
            "scope": SCOPE,
            "owned_desktop": owned_desktop_feedback_summary(receipt["projection"]),
            "default_selections": [],
            "is_execution_attempt": False,
            "attempt_denominator_contribution": 0,
            "real_client_result": False,
        }

    def prepare(self, identity: str, *, expected_run_id: str, confirmed: bool) -> dict[str, Any]:
        _identity(identity)
        _identity(expected_run_id)
        if type(confirmed) is not bool or confirmed is not True:
            raise ValueError("请明确选择这次已结束练习的反馈素材。")
        return self._call(self._prepare, identity, expected_run_id)

    def _prepare(self, identity: str, expected_run_id: str) -> dict[str, Any]:
        captured = self._capture(identity)
        metadata = captured.metadata
        if metadata["run_id"] != expected_run_id:
            raise FeedbackConflict("所选练习来源已变化，请重新查看该次记录。")
        with self._transaction() as connection:
            if (
                connection.execute(
                    "SELECT 1 FROM feedback_sessions WHERE id=?", (identity,)
                ).fetchone()
                is not None
            ):
                receipt = self._session(connection, identity)
                if canonical_json(receipt["projection"]) != canonical_json(metadata):
                    raise FeedbackConflict("此练习已登记另一组封存字节，不能重建或覆盖。")
                return self._dto(receipt, self._store(receipt))
            count, existing_sources = self._capacity(connection)
            if count >= MAX_FEEDBACK_SESSIONS:
                raise FeedbackConflict("本地反馈登记及未完成残留数量已达上限。")
            receipt = {"schema_version": 1, "kind": _KIND, "id": identity, "projection": metadata}
            raw = _encoded(receipt, MAX_METADATA_BYTES, "owned desktop feedback receipt")
            self._storage_bytes(
                reserve=sum(len(content) for content in captured.files.values())
                + len(raw)
                + MAX_METADATA_BYTES
            )
            sessions, staging = self.root / "sessions", self.root / "staging"
            _mkdir(sessions)
            _mkdir(staging)
            sessions_identity = _directories(sessions)
            destination = sessions / identity
            if destination.exists() or destination.is_symlink():
                raise FeedbackConflict("此练习已有未完成登记残留，不能覆盖原件。")
            stage = Path(tempfile.mkdtemp(prefix="owned-feedback-", dir=staging))
            stage_identity = _directories(stage)
            _mkdir(stage / "sources")
            source_identity = _directories(stage / "sources")
            for asset in metadata["assets"]:
                _publish(
                    stage / "sources" / asset["file"],
                    captured.files[asset["file"]],
                    MAX_FILE_BYTES,
                    "owned desktop feedback source",
                    source_identity,
                )
            _publish(
                stage / "session.json",
                raw,
                MAX_METADATA_BYTES,
                "owned desktop feedback receipt",
                stage_identity,
            )
            staged_paths = [
                (stage / "sources" / asset["file"]).relative_to(self.root).as_posix()
                for asset in metadata["assets"]
            ]
            FeedbackStore(
                self.root, self.root / "capacity-output", [*existing_sources, *staged_paths]
            ).inventory()
            if (
                _directories(sessions) != sessions_identity
                or _directories(stage) != stage_identity
                or destination.exists()
                or destination.is_symlink()
            ):
                raise FeedbackConflict("反馈登记发布位置发生变化。")
            connection.execute(
                "INSERT INTO feedback_sessions VALUES (?,?,?)",
                (identity, raw.decode("utf-8"), _sha(raw)),
            )
            os.rename(stage, destination)
            # A rollback leaves an inaccessible, counted directory. There is
            # deliberately no cleanup along a mutable path and no auto retry.
            result = self._dto(receipt, self._store(receipt))
            self._storage_bytes()
            return result

    def get(self, identity: str) -> dict[str, Any]:
        return self._call(self._get, identity)

    def _get(self, identity: str) -> dict[str, Any]:
        with self._transaction() as connection:
            receipt = self._session(connection, identity)
            self._current(receipt)
            return self._dto(receipt, self._store(receipt))

    def _source(
        self, receipt: dict[str, Any], source_id: object, expected_sha256: object
    ) -> dict[str, Any]:
        asset = self._assets(receipt["projection"]).get(_digest(source_id))
        if asset is None:
            raise KeyError("source does not belong to this owned desktop feedback")
        if asset["sha256"] != _digest(expected_sha256):
            raise FeedbackConflict("所选反馈素材与登记时的字节不一致。")
        return asset

    def source_detail(self, identity: str, source_id: str, expected_sha256: str) -> dict[str, Any]:
        return self._call(self._source_detail, identity, source_id, expected_sha256)

    def _source_detail(self, identity: str, source_id: str, expected_sha256: str) -> dict[str, Any]:
        with self._transaction() as connection:
            receipt = self._session(connection, identity)
            self._current(receipt)
            self._source(receipt, source_id, expected_sha256)
            store = self._store(receipt)
            self._inventory(receipt, store)
            return store.source_detail(source_id, expected_sha256)

    def read_source(self, identity: str, source_id: str, expected_sha256: str) -> tuple[bytes, str]:
        return self._call(self._read_source, identity, source_id, expected_sha256)

    def _read_source(
        self, identity: str, source_id: str, expected_sha256: str
    ) -> tuple[bytes, str]:
        with self._transaction() as connection:
            receipt = self._session(connection, identity)
            self._current(receipt)
            self._source(receipt, source_id, expected_sha256)
            store = self._store(receipt)
            self._inventory(receipt, store)
            return store.read_source(source_id, expected_sha256)

    def _context(self, receipt: dict[str, Any], source_ids: Sequence[str]) -> dict[str, Any]:
        assets = self._assets(receipt["projection"])
        if len(set(source_ids)) != len(source_ids):
            raise ValueError("duplicate owned desktop feedback selection")
        selected = []
        for source_id in sorted(source_ids):
            asset = assets.get(_digest(source_id))
            if asset is None:
                raise KeyError("source does not belong to this owned desktop feedback")
            selected.append(
                {
                    "source_id": source_id,
                    **{
                        key: asset[key]
                        for key in (
                            "kind",
                            "frame_sequence",
                            "capture_started_ns",
                            "captured_monotonic_ns",
                        )
                    },
                }
            )
        sequences = {row["frame_sequence"] for row in selected if row["kind"] == "png"}
        return validate_owned_desktop_feedback_context(
            {
                "context_scope": CONTEXT_SCOPE,
                "owned_desktop": {
                    **owned_desktop_feedback_summary(receipt["projection"]),
                    "selected_assets": selected,
                    "omitted_frame_sequences": sorted(
                        set(range(receipt["projection"]["counts"]["frames"])) - sequences
                    ),
                    "review_selected": any(row["kind"] == "json" for row in selected),
                },
                "is_execution_attempt": False,
                "attempt_denominator_contribution": 0,
                "real_client_result": False,
                "ready_for_user_acceptance": False,
            }
        )

    def preview(
        self,
        identity: str,
        selections: Sequence[dict[str, Any]],
        *,
        expected_projection_sha256: str,
    ) -> dict[str, Any]:
        if not isinstance(selections, list | tuple) or not 1 <= len(selections) <= MAX_SELECTED:
            raise ValueError("本次反馈请选择 1 至 16 个已登记素材。")
        raw = _encoded(selections, MAX_SELECTION_BYTES, "owned desktop feedback selection")
        detached: list[dict[str, Any]] = strict_json(raw.decode("utf-8"))
        return self._call(self._preview_create, identity, detached, expected_projection_sha256)

    def _preview_create(
        self, identity: str, selections: list[dict[str, Any]], expected_projection_sha256: str
    ) -> dict[str, Any]:
        with self._transaction() as connection:
            receipt = self._session(connection, identity)
            self._current(receipt)
            if _digest(expected_projection_sha256) != receipt["projection"]["projection_sha256"]:
                raise FeedbackConflict("反馈选择不属于当前固定投影。")
            store = self._store(receipt)
            self._inventory(receipt, store)
            for selection in selections:
                row = _object(selection, "owned desktop feedback selection")
                self._source(receipt, row.get("source_id"), row.get("expected_sha256"))
            context = self._context(receipt, [selection["source_id"] for selection in selections])
            self._storage_bytes(reserve=_WRITE_RESERVE)
            result = store.preview(selections, context=context)
            self._bound_manifest(receipt, result["manifest"])
            self._storage_bytes()
            return result

    def _bound_manifest(self, receipt: dict[str, Any], manifest: dict[str, Any]) -> None:
        entries = manifest["files"]
        expected = self._context(receipt, [entry["source_id"] for entry in entries])
        if canonical_json(manifest["context"]) != canonical_json(expected):
            raise FeedbackConflict("反馈预览不属于此练习或固定封存来源。")
        assets = self._assets(receipt["projection"])
        for entry in entries:
            asset = assets[entry["source_id"]]
            if (
                entry["source_sha256"] != asset["sha256"]
                or type(entry["source_bytes"]) is not int
                or entry["source_bytes"] != asset["bytes"]
                or entry["kind"] != asset["kind"]
            ):
                raise FeedbackConflict("反馈预览来源字节与固定登记不符。")

    def _preview(
        self, receipt: dict[str, Any], store: FeedbackStore, preview_id: str
    ) -> dict[str, Any]:
        _identity(preview_id)
        if not (store.storage_root / "previews" / preview_id).exists():
            raise KeyError("unknown owned desktop feedback preview")
        result = store.get_preview(preview_id)
        self._bound_manifest(receipt, result["manifest"])
        return result

    def get_preview(self, identity: str, preview_id: str) -> dict[str, Any]:
        return self._call(self._get_preview, identity, preview_id)

    def _get_preview(self, identity: str, preview_id: str) -> dict[str, Any]:
        with self._transaction() as connection:
            receipt = self._session(connection, identity)
            store = self._store(receipt)
            self._inventory(receipt, store)
            return self._preview(receipt, store, preview_id)

    def read_preview_asset(self, identity: str, preview_id: str, file_id: str) -> tuple[bytes, str]:
        return self._call(self._read_preview_asset, identity, preview_id, file_id)

    def _read_preview_asset(
        self, identity: str, preview_id: str, file_id: str
    ) -> tuple[bytes, str]:
        with self._transaction() as connection:
            receipt = self._session(connection, identity)
            store = self._store(receipt)
            self._inventory(receipt, store)
            before = self._preview(receipt, store, preview_id)
            content, media = store.read_preview_asset(preview_id, file_id)
            after = self._preview(receipt, store, preview_id)
            entry = next((entry for entry in before["files"] if entry["file_id"] == file_id), None)
            if (
                canonical_json(before) != canonical_json(after)
                or entry is None
                or _sha(content) != entry["sha256"]
                or len(content) != entry["bytes"]
            ):
                raise FeedbackConflict("实际反馈预览字节在读取过程中发生变化。")
            return content, media

    def export(
        self, identity: str, *, preview_id: str, expected_preview_sha256: str, confirmed: bool
    ) -> dict[str, Any]:
        return self._call(self._export, identity, preview_id, expected_preview_sha256, confirmed)

    def _export(
        self, identity: str, preview_id: str, expected_preview_sha256: str, confirmed: bool
    ) -> dict[str, Any]:
        with self._transaction() as connection:
            receipt = self._session(connection, identity)
            store = self._store(receipt)
            self._inventory(receipt, store)
            preview = self._preview(receipt, store, preview_id)
            if _digest(expected_preview_sha256) != preview["preview_sha256"]:
                raise FeedbackConflict("反馈预览已经变化，请重新检查实际输出。")
            self._storage_bytes(reserve=_WRITE_RESERVE)
            exported = store.export(preview_id, expected_preview_sha256, confirmed)
            self._storage_bytes()
            return {
                **exported,
                "download_url": f"/api/owned-desktop-practice/sessions/{identity}/feedback/exports/"
                + exported["export_id"],
            }

    def read_export(self, identity: str, export_id: str) -> tuple[bytes, str]:
        return self._call(self._read_export, identity, export_id)

    def _read_export(self, identity: str, export_id: str) -> tuple[bytes, str]:
        with self._transaction() as connection:
            receipt = self._session(connection, identity)
            # Completed ZIPs are read independently of the original seal and
            # copied source files. Their fixed receipt/context must still bind
            # this exact registered job, run and projection.
            store = self._store(receipt, bind_source=False)
            _identity(export_id)
            if not (store.storage_root / "exports" / (export_id + ".json")).exists():
                raise KeyError("unknown owned desktop feedback export")
            paths = [
                store.storage_root / "exports" / (export_id + extension)
                for extension in (".json", ".zip")
            ]
            identities = [_single_file(path) for path in paths]
            content, media = store.read_export(export_id)
            if [_single_file(path) for path in paths] != identities:
                raise FeedbackConflict("反馈导出文件在读取过程中被替换。")
            with zipfile.ZipFile(io.BytesIO(content)) as bundle:
                raw = bundle.read("manifest.json")
                if len(raw) > MAX_MANIFEST_BYTES:
                    raise FeedbackConflict("反馈导出清单超出固定预算。")
                manifest = _object(
                    strict_json(raw.decode("utf-8")), "owned desktop feedback export manifest"
                )
            self._bound_manifest(receipt, manifest)
            return content, media
