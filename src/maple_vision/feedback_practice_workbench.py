"""Independent, explicitly chosen feedback practice using fixed packaged bytes.

This session registry is not an acceptance ledger or an execution registry. It
never starts a task, observes a game, or changes an acceptance result. The
small environment snapshot describes the process at session creation only.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import io
import os
import platform
import re
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import uuid4

from .catalog import canonical_json, strict_json
from .feedback_bundle import (
    _SAFE_PACKAGE_VERSION,
    MAX_IMAGE_SIDE,
    MAX_MANIFEST_BYTES,
    MAX_MASKS,
    MAX_SELECTED,
    MAX_SELECTED_FIELDS,
    MAX_TEXT_LINES,
    MAX_TOTAL_BYTES,
    FeedbackConflict,
    FeedbackStore,
    _context,
    _digest,
    _directories,
    _encoded,
    _identity,
    _integer,
    _mkdir,
    _not_link,
    _object,
    _parts,
    _practice_environment,
    _publish,
    _read,
    _redactions,
)
from .feedback_practice import (
    FeedbackPracticeConflict,
    capture_feedback_practice,
    feedback_practice_catalog,
    validate_feedback_practice_metadata,
)

MAX_PRACTICE_SESSIONS = 128
MAX_PRACTICE_RECEIPT_BYTES = 64 * 1024
MAX_PRACTICE_OPERATIONS = 256
MAX_PRACTICE_OPERATION_BYTES = 64 * 1024
_SESSION_KIND = "local_feedback_practice_session"
_OPERATION_ERRORS = {
    "operation_conflict",
    "operation_not_found",
    "operation_invalid",
    "operation_io_error",
    "operation_storage_error",
    "operation_failed",
}
_OPERATION_KEYS = {
    "schema_version",
    "operation_id",
    "command_sha256",
    "state",
    "practice_id",
    "result",
    "evidence",
    "error_code",
    "receipt_sha256",
}


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _operation_bytes(value: object) -> bytes:
    try:
        raw = canonical_json(value).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("practice operation must contain bounded finite JSON") from exc
    if len(raw) > MAX_PRACTICE_OPERATION_BYTES:
        raise ValueError("practice operation exceeds its byte limit")
    return raw


def _operation_command(value: object) -> tuple[dict[str, Any], bytes]:
    command = _object(value, "practice operation", {"action", "practice_id", "payload"})
    action = command["action"]
    if not isinstance(action, str) or action not in {"start", "preview", "export", "download"}:
        raise ValueError("unsupported practice operation")
    if action == "start":
        if command["practice_id"] is not None:
            raise ValueError("practice start cannot reuse a session")
    else:
        _identity(command["practice_id"])
    fields = {
        "start": {"example_id", "confirmed"},
        "preview": {"selections"},
        "export": {"preview_id", "expected_preview_sha256", "confirmed"},
        "download": {"export_id"},
    }
    payload = _object(command["payload"], "practice operation payload", fields[action])
    if action in {"start", "export"} and payload["confirmed"] is not True:
        raise ValueError("practice operation needs explicit confirmation")
    if action == "start":
        example = payload["example_id"]
        if not isinstance(example, str) or re.fullmatch(r"[a-z][a-z0-9-]{0,63}", example) is None:
            raise ValueError("invalid practice example identifier")
    elif action == "export":
        _identity(payload["preview_id"])
        _digest(payload["expected_preview_sha256"])
    elif action == "download":
        _identity(payload["export_id"])
    else:
        selections = payload["selections"]
        if not isinstance(selections, list) or not 1 <= len(selections) <= MAX_SELECTED:
            raise ValueError("practice operation requires bounded selections")
        for selection in selections:
            item = _object(selection, "practice operation selection")
            if not {"source_id", "expected_sha256"} <= set(item) or set(item) - {
                "source_id",
                "expected_sha256",
                "rectangles",
                "line_numbers",
                "json_fields",
                "redact_literals",
            }:
                raise ValueError("invalid practice operation selection fields")
            _digest(item["source_id"])
            _digest(item["expected_sha256"])
            for field, maximum in (
                ("rectangles", MAX_MASKS),
                ("line_numbers", 512),
                ("json_fields", MAX_SELECTED_FIELDS),
                ("redact_literals", 64),
            ):
                entries = item.get(field, [])
                if not isinstance(entries, list) or len(entries) > maximum:
                    raise ValueError("practice operation selection exceeds its limits")
            for rectangle in item.get("rectangles", []):
                box = _object(rectangle, "practice rectangle", {"x", "y", "width", "height"})
                for coordinate in ("x", "y", "width", "height"):
                    _integer(
                        box[coordinate],
                        int(coordinate in {"width", "height"}),
                        MAX_IMAGE_SIDE,
                        "practice rectangle",
                    )
            for line in item.get("line_numbers", []):
                _integer(line, 1, MAX_TEXT_LINES, "practice source line")
            for field in item.get("json_fields", []):
                selected = _object(field, "practice JSON field", {"line", "pointer"})
                _integer(selected["line"], 1, MAX_TEXT_LINES, "practice JSON line")
                _parts(selected["pointer"])
            _redactions(item.get("redact_literals", []))
    raw = _operation_bytes(command)
    return _object(strict_json(raw.decode("utf-8")), "practice operation"), raw


def _operation_value(
    operation_id: str,
    command_sha256: str,
    state: str,
    practice_id: str | None,
    result: dict[str, Any] | None,
    evidence: dict[str, Any] | None,
    error_code: str | None,
) -> dict[str, Any]:
    value = {
        "schema_version": 1,
        "operation_id": operation_id,
        "command_sha256": command_sha256,
        "state": state,
        "practice_id": practice_id,
        "result": result,
        "evidence": evidence,
        "error_code": error_code,
    }
    value["receipt_sha256"] = _sha(_operation_bytes(value))
    return _object(strict_json(_operation_bytes(value).decode("utf-8")), "operation receipt")


def _operation_error(error: Exception) -> str:
    if isinstance(error, FeedbackConflict | FeedbackPracticeConflict):
        return "operation_conflict"
    if isinstance(error, KeyError):
        return "operation_not_found"
    if isinstance(error, sqlite3.Error):
        return "operation_storage_error"
    if isinstance(error, OSError):
        return "operation_io_error"
    if isinstance(error, ValueError | TypeError):
        return "operation_invalid"
    return "operation_failed"


def observed_practice_environment() -> dict[str, Any]:
    """Observe only enumerated platform traits and exportable version numbers."""
    system = platform.system()
    implementation = platform.python_implementation()
    machine = platform.machine().lower()
    architecture = {
        "x86_64": "x86_64",
        "amd64": "x86_64",
        "x86": "x86",
        "i386": "x86",
        "i686": "x86",
        "aarch64": "arm64",
        "arm64": "arm64",
        "armv7l": "arm",
        "armv6l": "arm",
    }.get(machine, "other")
    try:
        version: str | None = importlib.metadata.version("maple-vision-platform")
    except importlib.metadata.PackageNotFoundError:
        version = None
    if version is not None and _SAFE_PACKAGE_VERSION.fullmatch(version) is None:
        version = None
    return _practice_environment(
        {
            "operating_system": system if system in ("Windows", "Linux", "Darwin") else "other",
            "architecture": architecture,
            "python_implementation": implementation
            if implementation in ("CPython", "PyPy")
            else "other",
            "python_version": platform.python_version(),
            "package_name": "maple-vision-platform",
            "package_version": version,
        }
    )


class FeedbackPracticeWorkbench:
    """Create-only local practice sessions, separately bounded from real evidence."""

    def __init__(
        self,
        root: Path,
        *,
        environment_provider: Callable[[], dict[str, Any]] | None = None,
    ):
        self.root = Path(root).absolute()
        if ".." in self.root.parts:
            raise ValueError("practice root must be normalized")
        _mkdir(self.root)
        self._root_identity = _directories(self.root)
        self._environment = environment_provider or observed_practice_environment
        self.database = self.root / "practice.sqlite3"
        self._check_database()
        with closing(sqlite3.connect(self.database, timeout=10)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS practice_sessions ("
                "practice_id TEXT PRIMARY KEY, receipt TEXT NOT NULL, "
                "receipt_sha256 TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS practice_operations ("
                "operation_id TEXT PRIMARY KEY, command TEXT NOT NULL, "
                "command_sha256 TEXT NOT NULL, receipt TEXT NOT NULL, "
                "receipt_sha256 TEXT NOT NULL)"
            )
        info = self.database.lstat()
        self._database_identity = (info.st_dev, info.st_ino)
        self._check_database()

    def _check_database(self) -> None:
        if _directories(self.root) != self._root_identity:
            raise FeedbackPracticeConflict("反馈演练目录发生变化。")
        for suffix in ("", "-journal", "-wal", "-shm"):
            path = self.root / ("practice.sqlite3" + suffix)
            try:
                info = path.lstat()
            except FileNotFoundError:
                if suffix == "" and hasattr(self, "_database_identity"):
                    raise FeedbackPracticeConflict("反馈演练登记文件缺失。") from None
                continue
            if (
                not _not_link(info)
                or not stat.S_ISREG(info.st_mode)
                or info.st_size > MAX_TOTAL_BYTES
            ):
                raise FeedbackPracticeConflict("反馈演练登记文件无效。")
            if suffix == "" and hasattr(self, "_database_identity"):
                if (info.st_dev, info.st_ino) != self._database_identity:
                    raise FeedbackPracticeConflict("反馈演练登记文件发生变化。")

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        self._check_database()
        mode = "rw" if write else "ro"
        connection = sqlite3.connect(self.database.as_uri() + "?mode=" + mode, uri=True, timeout=10)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self._check_database()
            yield connection
            self._check_database()
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _operation_count(self, connection: sqlite3.Connection) -> int:
        identities = {
            _identity(row[0])
            for row in connection.execute(
                "SELECT operation_id FROM practice_operations LIMIT ?",
                (MAX_PRACTICE_OPERATIONS + 1,),
            )
        }
        directory = self.root / "operations"
        if directory.exists():
            _directories(directory)
            for path in directory.iterdir():
                info = path.lstat()
                if (
                    path.suffix != ".json"
                    or not _not_link(info)
                    or not stat.S_ISREG(info.st_mode)
                    or info.st_size > MAX_PRACTICE_OPERATION_BYTES
                ):
                    raise FeedbackPracticeConflict("反馈演练操作收据目录无效。")
                identities.add(_identity(path.stem))
                if len(identities) > MAX_PRACTICE_OPERATIONS:
                    break
        return len(identities)

    def _operation_row(
        self,
        connection: sqlite3.Connection,
        operation_id: str,
        command: dict[str, Any],
        command_raw: bytes,
    ) -> dict[str, Any] | None:
        row = connection.execute(
            "SELECT command, command_sha256, receipt, receipt_sha256 "
            "FROM practice_operations WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
        if row is None:
            return None
        try:
            if row["command"].encode("utf-8") != command_raw or _digest(
                row["command_sha256"]
            ) != _sha(command_raw):
                raise FeedbackPracticeConflict("反馈演练操作标识已绑定其他参数。")
            raw = row["receipt"].encode("utf-8")
            if len(raw) > MAX_PRACTICE_OPERATION_BYTES or _sha(raw) != _digest(
                row["receipt_sha256"]
            ):
                raise FeedbackPracticeConflict("反馈演练操作收据字节发生变化。")
            value = _object(strict_json(raw.decode("utf-8")), "operation receipt", _OPERATION_KEYS)
            if (
                _operation_bytes(value) != raw
                or type(value["schema_version"]) is not int
                or value["schema_version"] != 1
                or value["operation_id"] != operation_id
                or value["command_sha256"] != _sha(command_raw)
                or _digest(value["receipt_sha256"])
                != _sha(
                    _operation_bytes(
                        {key: item for key, item in value.items() if key != "receipt_sha256"}
                    )
                )
            ):
                raise FeedbackPracticeConflict("反馈演练操作收据身份发生变化。")
            state = value["state"]
            if state not in ("completed", "failed", "unknown"):
                raise FeedbackPracticeConflict("反馈演练操作状态无效。")
            if state != "completed":
                if (
                    value["practice_id"] != command["practice_id"]
                    or value["result"] is not None
                    or value["evidence"] is not None
                    or (state == "unknown" and value["error_code"] != "operation_incomplete")
                    or (state == "failed" and value["error_code"] not in _OPERATION_ERRORS)
                ):
                    raise FeedbackPracticeConflict("反馈演练未完成操作不能声明成果。")
            else:
                _identity(value["practice_id"])
                _object(value["result"], "operation result")
                _object(value["evidence"], "operation evidence")
                if value["error_code"] is not None or (
                    command["action"] != "start" and value["practice_id"] != command["practice_id"]
                ):
                    raise FeedbackPracticeConflict("反馈演练操作会话发生变化。")
            if (
                state != "unknown"
                and _read(
                    self.root / "operations" / (operation_id + ".json"),
                    MAX_PRACTICE_OPERATION_BYTES,
                )
                != raw
            ):
                raise FeedbackPracticeConflict("反馈演练操作登记与固定收据不一致。")
            return value
        except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError) as exc:
            raise FeedbackPracticeConflict("反馈演练操作收据不可读或不匹配。") from exc

    def _operation_evidence(
        self,
        action: str,
        receipt: dict[str, Any],
        manifest: dict[str, Any] | None = None,
        manifest_sha256: str | None = None,
        exported: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        assets = self._assets(receipt)
        source_ids = (
            set(assets) if manifest is None else {row["source_id"] for row in manifest["files"]}
        )
        sources = [
            {key: asset[key] for key in ("asset_id", "source_id", "sha256", "bytes")}
            for asset in sorted(assets.values(), key=lambda item: item["asset_id"])
            if asset["source_id"] in source_ids
        ]
        preview = (
            None
            if manifest is None
            else {
                "preview_id": manifest["preview_id"],
                "preview_sha256": manifest_sha256,
                "files": [
                    {key: entry[key] for key in ("file_id", "source_id", "sha256", "bytes")}
                    for entry in manifest["files"]
                ],
            }
        )
        exported_evidence = (
            None
            if exported is None
            else {key: exported[key] for key in ("export_id", "sha256", "bytes", "manifest_sha256")}
        )
        metadata = receipt["example"]
        return {
            "scope": "self_authored_feedback_practice_operation",
            "action": action,
            "example_id": metadata["example_id"],
            "source_manifest_sha256": metadata["source_manifest_sha256"],
            "capture_sha256": metadata["capture_sha256"],
            "sources": sources,
            "preview": preview,
            "export": exported_evidence,
            "is_execution_attempt": False,
            "real_client_result": False,
            "ready_for_user_acceptance": False,
        }

    def _operation_preview_parameters(
        self,
        receipt: dict[str, Any],
        store: FeedbackStore,
        selections: list[dict[str, Any]],
        manifest: dict[str, Any],
    ) -> None:
        if len(selections) != len(manifest["files"]):
            raise FeedbackPracticeConflict("反馈演练预览与原操作选择不一致。")
        for selection, entry in zip(selections, manifest["files"], strict=True):
            self._source(receipt, selection["source_id"], selection["expected_sha256"])
            source = store._capture(selection["source_id"], selection["expected_sha256"])
            # Pure in-memory verification of the saved output. Never call
            # preview/export here: recovery must not publish or retry a command.
            raw, transform, dimensions = store._transform(source, selection)
            expected = {
                "source_id": source.source_id,
                "source_sha256": source.sha256,
                "source_bytes": len(source.raw),
                "sha256": _sha(raw),
                "bytes": len(raw),
                "transform": transform,
                **dimensions,
            }
            if any(
                canonical_json(entry.get(key)) != canonical_json(value)
                for key, value in expected.items()
            ):
                raise FeedbackPracticeConflict("反馈演练预览字节不是原操作参数的输出。")

    def _operation_export(
        self,
        receipt: dict[str, Any],
        store: FeedbackStore,
        export_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        content, media_type = store.read_export(_identity(export_id))
        if media_type != "application/zip":
            raise FeedbackPracticeConflict("反馈演练导出类型发生变化。")
        with zipfile.ZipFile(io.BytesIO(content)) as bundle:
            raw = bundle.read("manifest.json")
        manifest = _object(strict_json(raw.decode("utf-8")), "practice export manifest")
        self._bound_manifest(receipt, manifest)
        digest = _sha(raw)
        exported = {
            "export_id": export_id,
            "preview_id": export_id,
            "sha256": _sha(content),
            "bytes": len(content),
            "manifest_sha256": digest,
            "scope": manifest["scope"],
            "external_upload": False,
            "ready_for_user_acceptance": False,
            "download_url": "/api/feedback-practice/sessions/"
            + receipt["practice_id"]
            + "/exports/"
            + export_id,
        }
        return exported, manifest, digest

    def _operation_artifacts(
        self,
        connection: sqlite3.Connection,
        command: dict[str, Any],
        result: dict[str, Any],
    ) -> tuple[str, dict[str, Any], dict[str, Any]]:
        action, payload = command["action"], command["payload"]
        identity = _identity(
            result.get("practice_id") if action == "start" else command["practice_id"]
        )
        receipt = self._session(connection, identity)
        store = self._store(identity, receipt["example"])
        if action == "start":
            if receipt["example"]["example_id"] != payload["example_id"]:
                raise FeedbackPracticeConflict("反馈演练开始操作与样例不同。")
            current = self._dto(receipt, store)
            evidence = self._operation_evidence(action, receipt)
        elif action == "preview":
            self._inventory(receipt, store)
            current = self._preview(receipt, store, _identity(result.get("preview_id")))
            self._operation_preview_parameters(
                receipt, store, payload["selections"], current["manifest"]
            )
            evidence = self._operation_evidence(
                action, receipt, current["manifest"], current["preview_sha256"]
            )
        else:
            export_id = payload["preview_id"] if action == "export" else payload["export_id"]
            exported, manifest, digest = self._operation_export(receipt, store, export_id)
            if action == "export":
                if digest != payload["expected_preview_sha256"]:
                    raise FeedbackPracticeConflict("反馈演练导出不是原操作确认的预览。")
                current = exported
            else:
                current = {key: exported[key] for key in ("export_id", "sha256", "bytes")}
                current["media_type"] = "application/zip"
            evidence = self._operation_evidence(action, receipt, manifest, digest, exported)
        if _operation_bytes(current) != _operation_bytes(result):
            raise FeedbackPracticeConflict("反馈演练操作结果与实际固定文件不一致。")
        return identity, current, evidence

    def _checked_operation(
        self,
        connection: sqlite3.Connection,
        identity: str,
        command: dict[str, Any],
        raw: bytes,
    ) -> dict[str, Any] | None:
        receipt = self._operation_row(connection, identity, command, raw)
        if receipt is not None and receipt["state"] == "completed":
            try:
                practice_id, _, evidence = self._operation_artifacts(
                    connection, command, receipt["result"]
                )
                if practice_id != receipt["practice_id"] or _operation_bytes(
                    evidence
                ) != _operation_bytes(receipt["evidence"]):
                    raise FeedbackPracticeConflict("反馈演练操作证据与实际文件不一致。")
            except (
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                OSError,
                RecursionError,
            ) as exc:
                raise FeedbackPracticeConflict("反馈演练操作成果不可读或发生变化。") from exc
        return receipt

    def operation_receipt(
        self, operation_id: str, command: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Read an exact operation and its artifacts without running a business command."""
        identity = _identity(operation_id)
        frozen, raw = _operation_command(command)
        with self._transaction(write=False) as connection:
            return self._checked_operation(connection, identity, frozen, raw)

    def _complete_operation(
        self,
        operation_id: str,
        command: dict[str, Any],
        result: dict[str, Any] | None,
        error_code: str | None,
    ) -> dict[str, Any]:
        raw = _operation_bytes(command)
        with self._transaction() as connection:
            previous = self._operation_row(connection, operation_id, command, raw)
            if previous is None or previous["state"] != "unknown":
                raise FeedbackPracticeConflict("反馈演练操作预留状态发生变化。")
            practice_id, evidence = command["practice_id"], None
            if error_code is None:
                if result is None:
                    raise FeedbackPracticeConflict("反馈演练操作缺少实际结果。")
                practice_id, result, evidence = self._operation_artifacts(
                    connection, command, result
                )
                state = "completed"
            else:
                if error_code not in _OPERATION_ERRORS or result is not None:
                    raise ValueError("invalid practice operation failure")
                state = "failed"
            receipt = _operation_value(
                operation_id, _sha(raw), state, practice_id, result, evidence, error_code
            )
            receipt_raw = _operation_bytes(receipt)
            directory = self.root / "operations"
            _mkdir(directory)
            _publish(
                directory / (operation_id + ".json"),
                receipt_raw,
                MAX_PRACTICE_OPERATION_BYTES,
                "practice operation receipt",
                _directories(directory),
            )
            connection.execute(
                "UPDATE practice_operations SET receipt=?, receipt_sha256=? WHERE operation_id=?",
                (receipt_raw.decode("utf-8"), _sha(receipt_raw), operation_id),
            )
        return receipt

    def execute_operation(self, operation_id: str, command: dict[str, Any]) -> dict[str, Any]:
        """Trusted Python-only once-at-most bridge; it never writes an acceptance ledger."""
        identity = _identity(operation_id)
        frozen, raw = _operation_command(command)
        with self._transaction() as connection:
            existing = self._checked_operation(connection, identity, frozen, raw)
            if existing is not None:
                return existing
            published = self.root / "operations" / (identity + ".json")
            if published.exists() or published.is_symlink():
                # A lost registration never authorizes reusing a published ID.
                # Keep the orphan as evidence, rather than guessing its outcome.
                raise FeedbackPracticeConflict("反馈演练操作标识已有未登记的固定收据。")
            if self._operation_count(connection) >= MAX_PRACTICE_OPERATIONS:
                raise FeedbackPracticeConflict("反馈演练操作数量已达到上限。")
            pending = _operation_value(
                identity,
                _sha(raw),
                "unknown",
                frozen["practice_id"],
                None,
                None,
                "operation_incomplete",
            )
            pending_raw = _operation_bytes(pending)
            connection.execute(
                "INSERT INTO practice_operations VALUES (?, ?, ?, ?, ?)",
                (
                    identity,
                    raw.decode("utf-8"),
                    _sha(raw),
                    pending_raw.decode("utf-8"),
                    _sha(pending_raw),
                ),
            )
        # Only the creator of the committed reservation reaches this block.
        # A crash or lost response leaves unknown; reads never look for 'latest'.
        payload, practice_id = frozen["payload"], frozen["practice_id"]
        try:
            if frozen["action"] == "start":
                result = self.create(payload["example_id"], confirmed=payload["confirmed"])
            elif frozen["action"] == "preview":
                result = self.preview(practice_id, payload["selections"])
            elif frozen["action"] == "export":
                result = self.export(practice_id, **payload)
            else:
                content, media_type = self.read_export(practice_id, payload["export_id"])
                result = {
                    "export_id": payload["export_id"],
                    "sha256": _sha(content),
                    "bytes": len(content),
                    "media_type": media_type,
                }
        except Exception as exc:
            return self._complete_operation(identity, frozen, None, _operation_error(exc))
        # If verification or receipt publication fails after business success,
        # do not turn that uncertainty into a failure or replay the operation.
        return self._complete_operation(identity, frozen, result, None)

    def catalog(self) -> dict[str, Any]:
        return feedback_practice_catalog()

    def _paths(self, practice_id: str, metadata: dict[str, Any]) -> list[str]:
        return [f"sessions/{practice_id}/sources/{asset['file']}" for asset in metadata["assets"]]

    def _session_count(self, connection: sqlite3.Connection) -> int:
        identities = {
            row[0]
            for row in connection.execute(
                "SELECT practice_id FROM practice_sessions LIMIT ?", (MAX_PRACTICE_SESSIONS + 1,)
            )
        }
        directory = self.root / "sessions"
        if directory.exists():
            _directories(directory)
            for path in directory.iterdir():
                _identity(path.name)
                _directories(path)
                identities.add(path.name)
                if len(identities) > MAX_PRACTICE_SESSIONS:
                    raise FeedbackPracticeConflict("本地反馈演练存储数量超出上限。")
        # A process crash can leave an inaccessible stage or renamed directory.
        # Both still consume capacity; retries cannot create unbounded orphans.
        staged = 0
        staging = self.root / "staging"
        if staging.exists():
            _directories(staging)
            for path in staging.iterdir():
                _directories(path)
                staged += 1
                if staged + len(identities) > MAX_PRACTICE_SESSIONS:
                    raise FeedbackPracticeConflict("本地反馈演练存储数量超出上限。")
        return len(identities) + staged

    def _store(self, practice_id: str, metadata: dict[str, Any]) -> FeedbackStore:
        return FeedbackStore(
            self.root,
            self.root / "sessions" / practice_id / "feedback",
            source_paths=self._paths(practice_id, metadata),
        )

    def _assets(self, receipt: dict[str, Any]) -> dict[str, dict[str, Any]]:
        result = {}
        for relative, asset in zip(
            self._paths(receipt["practice_id"], receipt["example"]),
            receipt["example"]["assets"],
            strict=True,
        ):
            source_id = _sha(b"maple-feedback-source-v1\0" + relative.encode("utf-8"))
            result[source_id] = {**deepcopy(asset), "source_id": source_id}
        return result

    def _session(self, connection: sqlite3.Connection, practice_id: str) -> dict[str, Any]:
        identity = _identity(practice_id)
        row = connection.execute(
            "SELECT receipt, receipt_sha256 FROM practice_sessions WHERE practice_id = ?",
            (identity,),
        ).fetchone()
        if row is None:
            raise KeyError("unknown feedback practice session")
        try:
            raw = row["receipt"].encode("utf-8")
            if len(raw) > MAX_PRACTICE_RECEIPT_BYTES or _sha(raw) != _digest(row["receipt_sha256"]):
                raise FeedbackPracticeConflict("反馈演练会话收据发生变化。")
            receipt = _object(
                strict_json(raw.decode("utf-8")),
                "practice session receipt",
                {"schema_version", "kind", "practice_id", "example", "observed_environment"},
            )
            if (
                type(receipt["schema_version"]) is not int
                or receipt["schema_version"] != 1
                or receipt["kind"] != _SESSION_KIND
                or receipt["practice_id"] != identity
                or _read(
                    self.root / "sessions" / identity / "session.json",
                    MAX_PRACTICE_RECEIPT_BYTES,
                )
                != raw
            ):
                raise FeedbackPracticeConflict("反馈演练会话收据发生变化。")
            receipt["example"] = validate_feedback_practice_metadata(receipt["example"])
            receipt["observed_environment"] = _practice_environment(receipt["observed_environment"])
        except (ValueError, RecursionError, TypeError, AttributeError) as exc:
            raise FeedbackPracticeConflict("反馈演练会话收据不可读。") from exc
        return receipt

    def _inventory(self, receipt: dict[str, Any], store: FeedbackStore) -> dict[str, Any]:
        assets = self._assets(receipt)
        directory = self.root / "sessions" / receipt["practice_id"] / "sources"
        try:
            _directories(directory)
            if {path.name for path in directory.iterdir()} != {
                asset["file"] for asset in assets.values()
            }:
                raise FeedbackPracticeConflict("反馈演练素材清单发生变化。")
            inventory = store.inventory()
        except (OSError, ValueError) as exc:
            raise FeedbackPracticeConflict("反馈演练固定素材缺失或发生变化。") from exc
        if {source["source_id"] for source in inventory["sources"]} != set(assets):
            raise FeedbackPracticeConflict("反馈演练素材身份发生变化。")
        for source in inventory["sources"]:
            asset = assets[source["source_id"]]
            keys: tuple[str, ...] = ("kind", "sha256", "bytes", "media_type")
            if asset["kind"] == "png":
                keys += ("width", "height")
            if any(canonical_json(source[key]) != canonical_json(asset[key]) for key in keys):
                raise FeedbackPracticeConflict("反馈演练固定素材发生变化。")
            source["local_label"] = asset["label"]
        return inventory

    def _dto(self, receipt: dict[str, Any], store: FeedbackStore) -> dict[str, Any]:
        inventory = self._inventory(receipt, store)
        selections = []
        for source in inventory["sources"]:
            selection = {
                "source_id": source["source_id"],
                "expected_sha256": source["sha256"],
                "rectangles": [],
                "line_numbers": [],
                "json_fields": [],
                "redact_literals": [],
            }
            if source["kind"] == "json":
                detail = store.source_detail(source["source_id"], source["sha256"])
                selection["json_fields"] = [
                    {"line": field["line"], "pointer": field["pointer"]}
                    for field in detail["fields"]
                    if field["selectable"] is True
                ]

                if not 1 <= len(selection["json_fields"]) <= MAX_SELECTED_FIELDS:
                    raise FeedbackPracticeConflict("演练默认文字选择超出固定预算。")
            selections.append(selection)
        example = deepcopy(receipt["example"])
        example["assets"] = list(self._assets(receipt).values())
        return {
            **inventory,
            "practice_id": receipt["practice_id"],
            "scope": "self_authored_feedback_practice",
            "example": example,
            "observed_environment": deepcopy(receipt["observed_environment"]),
            "environment_observed_at": "practice_session_creation",
            "default_selections": selections,
            "is_execution_attempt": False,
            "real_client_result": False,
            "attempt_denominator_contribution": 0,
        }

    def create(self, example_id: str, *, confirmed: bool) -> dict[str, Any]:
        if type(confirmed) is not bool or confirmed is not True:
            raise ValueError("请明确确认使用随包自制的反馈演练样例。")
        captured = capture_feedback_practice(example_id)
        metadata = validate_feedback_practice_metadata(captured.metadata)
        if set(captured.files) != {asset["file"] for asset in metadata["assets"]}:
            raise FeedbackPracticeConflict("反馈演练捕获素材清单不一致。")
        environment = _practice_environment(self._environment())
        identity = uuid4().hex
        receipt = {
            "schema_version": 1,
            "kind": _SESSION_KIND,
            "practice_id": identity,
            "example": metadata,
            "observed_environment": environment,
        }
        raw = _encoded(receipt, MAX_PRACTICE_RECEIPT_BYTES, "practice session receipt")
        with self._transaction() as connection:
            count = self._session_count(connection)
            if count >= MAX_PRACTICE_SESSIONS:
                raise FeedbackPracticeConflict("本地反馈演练会话数量已达到上限。")
            staging_parent, sessions_parent = self.root / "staging", self.root / "sessions"
            _mkdir(staging_parent)
            _mkdir(sessions_parent)
            sessions_identity = _directories(sessions_parent)
            stage = Path(tempfile.mkdtemp(prefix="practice-", dir=staging_parent))
            stage_identity = _directories(stage)
            destination = sessions_parent / identity
            try:
                _mkdir(stage / "sources")
                source_parent_identity = _directories(stage / "sources")
                for asset in metadata["assets"]:
                    content = captured.files[asset["file"]]
                    if (
                        not isinstance(content, bytes)
                        or _sha(content) != asset["sha256"]
                        or len(content) != asset["bytes"]
                    ):
                        raise FeedbackPracticeConflict("反馈演练捕获字节发生变化。")
                    _publish(
                        stage / "sources" / asset["file"],
                        content,
                        MAX_TOTAL_BYTES,
                        "practice source",
                        source_parent_identity,
                    )
                _publish(
                    stage / "session.json",
                    raw,
                    MAX_PRACTICE_RECEIPT_BYTES,
                    "practice receipt",
                    stage_identity,
                )
                # Use the actual downstream reader, including per-text/image and
                # total inventory limits, before the directory becomes visible.
                staged_store = FeedbackStore(
                    stage,
                    stage / "feedback",
                    ["sources/" + asset["file"] for asset in metadata["assets"]],
                )
                inventory = staged_store.inventory()
                expected = {"sources/" + asset["file"]: asset for asset in metadata["assets"]}
                for source in inventory["sources"]:
                    asset = expected[source["source_path"]]
                    if source["sha256"] != asset["sha256"] or source["bytes"] != asset["bytes"]:
                        raise FeedbackPracticeConflict("反馈演练暂存字节发生变化。")
                if (
                    _directories(sessions_parent) != sessions_identity
                    or _directories(stage) != stage_identity
                    or destination.exists()
                    or destination.is_symlink()
                ):
                    raise FeedbackPracticeConflict("反馈演练发布目录发生变化。")
                connection.execute(
                    "INSERT INTO practice_sessions VALUES (?, ?, ?)",
                    (identity, raw.decode("utf-8"), _sha(raw)),
                )
                os.rename(stage, destination)
                # The registration transaction is the publication marker. A
                # failed transaction cannot expose an orphan directory via HTTP.
                result = self._dto(receipt, self._store(identity, metadata))
            finally:
                if stage.exists() and _directories(stage) == stage_identity:
                    shutil.rmtree(stage)
        return result

    def get(self, practice_id: str) -> dict[str, Any]:
        with self._transaction() as connection:
            receipt = self._session(connection, practice_id)
            return self._dto(receipt, self._store(practice_id, receipt["example"]))

    def _source(
        self, receipt: dict[str, Any], source_id: object, expected_sha256: object
    ) -> dict[str, Any]:
        source = self._assets(receipt).get(_digest(source_id))
        if source is None:
            raise KeyError("unknown practice source")
        if _digest(expected_sha256) != source["sha256"]:
            raise FeedbackPracticeConflict("反馈演练来源不是登记时的固定字节。")
        return source

    def source_detail(
        self, practice_id: str, source_id: str, expected_sha256: str
    ) -> dict[str, Any]:
        with self._transaction() as connection:
            receipt = self._session(connection, practice_id)
            self._source(receipt, source_id, expected_sha256)
            store = self._store(practice_id, receipt["example"])
            self._inventory(receipt, store)
            return store.source_detail(source_id, expected_sha256)

    def read_source(
        self, practice_id: str, source_id: str, expected_sha256: str
    ) -> tuple[bytes, str]:
        with self._transaction() as connection:
            receipt = self._session(connection, practice_id)
            self._source(receipt, source_id, expected_sha256)
            store = self._store(practice_id, receipt["example"])
            self._inventory(receipt, store)
            return store.read_source(source_id, expected_sha256)

    def _context(self, receipt: dict[str, Any], source_ids: Sequence[str]) -> dict[str, Any]:
        assets = self._assets(receipt)
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("duplicate practice source selection")
        selected = []
        for source_id in source_ids:
            asset = assets.get(_digest(source_id))
            if asset is None:
                raise KeyError("unknown practice source")
            selected.append(
                {
                    key: deepcopy(asset[key])
                    for key in ("source_id", "asset_id", "kind", "frame_sequence", "event_ids")
                }
                | {
                    "coverage": "visible_pixels_only"
                    if asset["kind"] == "png"
                    else "selected_fields_only"
                }
            )
        selected.sort(key=lambda row: row["asset_id"])
        included = {asset["asset_id"] for asset in selected}
        metadata = receipt["example"]
        result = _context(
            {
                "context_scope": "feedback_practice_only",
                "practice_id": receipt["practice_id"],
                "practice": {
                    "example_id": metadata["example_id"],
                    "source_manifest_sha256": metadata["source_manifest_sha256"],
                    "capture_sha256": metadata["capture_sha256"],
                    "scope": metadata["scope"],
                    "selected_assets": selected,
                    "omitted_asset_ids": sorted(
                        asset["asset_id"]
                        for asset in assets.values()
                        if asset["asset_id"] not in included
                    ),
                    "events": [
                        {
                            key: deepcopy(event[key])
                            for key in (
                                "event_id",
                                "sequence",
                                "illustrated_time_ms",
                                "frame_asset_id",
                                "code",
                            )
                        }
                        for event in metadata["events"]
                    ],
                    "event_links_are_source_associations_only": True,
                    "is_execution_attempt": False,
                    "real_client_result": False,
                    "claims_action_success": False,
                    "attempt_denominator_contribution": 0,
                },
                "observed_environment": deepcopy(receipt["observed_environment"]),
                "ready_for_user_acceptance": False,
            }
        )
        assert result is not None
        return result

    def preview(self, practice_id: str, selections: Sequence[dict[str, Any]]) -> dict[str, Any]:
        with self._transaction() as connection:
            receipt = self._session(connection, practice_id)
            store = self._store(practice_id, receipt["example"])
            self._inventory(receipt, store)
            if not isinstance(selections, list | tuple):
                raise ValueError("practice selections must be an array")
            for selection in selections:
                row = _object(selection, "practice selection")
                self._source(receipt, row.get("source_id"), row.get("expected_sha256"))
            context = self._context(receipt, [selection["source_id"] for selection in selections])
            return store.preview(selections, context=context)

    def _bound_manifest(self, receipt: dict[str, Any], manifest: dict[str, Any]) -> None:
        files = manifest["files"]
        expected = self._context(receipt, [entry["source_id"] for entry in files])
        if canonical_json(manifest["context"]) != canonical_json(expected):
            raise FeedbackPracticeConflict("反馈演练预览不属于此会话或固定来源。")
        assets = self._assets(receipt)
        for entry in files:
            asset = assets[entry["source_id"]]
            if (
                entry["source_sha256"] != asset["sha256"]
                or entry["source_bytes"] != asset["bytes"]
                or entry["kind"] != asset["kind"]
            ):
                raise FeedbackPracticeConflict("反馈演练预览来源字节与登记不符。")

    def _preview(
        self, receipt: dict[str, Any], store: FeedbackStore, preview_id: str
    ) -> dict[str, Any]:
        _identity(preview_id)
        if not (store.storage_root / "previews" / preview_id).exists():
            raise KeyError("unknown practice preview")
        result = store.get_preview(preview_id)
        self._bound_manifest(receipt, result["manifest"])
        return result

    def get_preview(self, practice_id: str, preview_id: str) -> dict[str, Any]:
        with self._transaction() as connection:
            receipt = self._session(connection, practice_id)
            store = self._store(practice_id, receipt["example"])
            self._inventory(receipt, store)
            return self._preview(receipt, store, preview_id)

    def read_preview_asset(
        self, practice_id: str, preview_id: str, file_id: str
    ) -> tuple[bytes, str]:
        with self._transaction() as connection:
            receipt = self._session(connection, practice_id)
            store = self._store(practice_id, receipt["example"])
            self._inventory(receipt, store)
            before = self._preview(receipt, store, preview_id)
            content = store.read_preview_asset(preview_id, file_id)
            after = self._preview(receipt, store, preview_id)
            if canonical_json(before) != canonical_json(after):
                raise FeedbackPracticeConflict("反馈演练预览在读取过程中发生变化。")
            entry = next((entry for entry in before["files"] if entry["file_id"] == file_id), None)
            if (
                entry is None
                or _sha(content[0]) != entry["sha256"]
                or len(content[0]) != entry["bytes"]
            ):
                raise FeedbackPracticeConflict("反馈演练实际预览字节与固定清单不符。")
            return content

    def export(
        self, practice_id: str, *, preview_id: str, expected_preview_sha256: str, confirmed: bool
    ) -> dict[str, Any]:
        with self._transaction() as connection:
            receipt = self._session(connection, practice_id)
            store = self._store(practice_id, receipt["example"])
            self._inventory(receipt, store)
            preview = self._preview(receipt, store, preview_id)
            if _digest(expected_preview_sha256) != preview["preview_sha256"]:
                raise FeedbackConflict("反馈演练预览已改变，请重新检查实际输出。")
            exported = store.export(preview_id, expected_preview_sha256, confirmed)
            return {
                **exported,
                "download_url": "/api/feedback-practice/sessions/"
                + practice_id
                + "/exports/"
                + exported["export_id"],
            }

    def read_export(self, practice_id: str, export_id: str) -> tuple[bytes, str]:
        with self._transaction() as connection:
            receipt = self._session(connection, practice_id)
            store = self._store(practice_id, receipt["example"])
            _identity(export_id)
            if not (store.storage_root / "exports" / (export_id + ".json")).exists():
                raise KeyError("unknown practice export")
            content, media_type = store.read_export(export_id)
            # The completed ZIP is independently readable after source drift,
            # but its already-validated manifest must still name this session.
            with zipfile.ZipFile(io.BytesIO(content)) as bundle:
                raw = bundle.read("manifest.json")
                if len(raw) > MAX_MANIFEST_BYTES:
                    raise FeedbackPracticeConflict("反馈演练导出清单超出预算。")
                manifest = _object(strict_json(raw.decode("utf-8")), "practice export manifest")
            self._bound_manifest(receipt, manifest)
            return content, media_type
