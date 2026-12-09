"""Once-at-most UA02 host observations, separate from execution and acceptance.

Only an explicitly reserved operation may sample. Fixed requests, snapshots and
receipts survive interrupted database commits; neither reads nor retries infer
success from an orphan or collect replacement host facts.
"""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

from .catalog import canonical_json, strict_json
from .feedback_bundle import _directories, _mkdir, _not_link, _publish, _read

MAX_ENVIRONMENT_OPERATIONS = 128
MAX_COMMAND_BYTES = 4096
MAX_SNAPSHOT_BYTES = 32 << 10
MAX_RECEIPT_BYTES = 48 << 10
MAX_STORE_BYTES = 64 << 20
_SCOPE = "workbench_host_environment_snapshot"
_RESOURCE_SCOPE = "workbench_host_snapshot_not_compatibility_or_reservation"
_FLAGS = (
    "live_compatibility_checked",
    "is_execution_attempt",
    "real_client_result",
    "ready_for_user_acceptance",
)
_UNVERIFIED = ["client", "character", "map", "display", "supported_combination"]
_BINDING_KEYS = {
    "ledger_id",
    "case_session_id",
    "case_id",
    "plan_sha256",
    "binding_sha256",
    "ledger_identity_sha256",
}
_ENVIRONMENT_KEYS = {
    "plan_sha256",
    "observed",
    "resources",
    "installed_wheel",
    "manifest_source_commit",
    "declared_requirements",
    "supported_combination_count",
    "live_compatibility_checked",
}
_REQUIREMENTS = {
    "minimum_supported_windows_environment",
    "minimum_free_storage",
    "installation_permissions",
    "installation_network_requirement",
}
_ERRORS = {
    "operation_conflict",
    "operation_not_found",
    "operation_invalid",
    "operation_io_error",
    "operation_storage_error",
    "operation_failed",
}
_RECEIPT_KEYS = {
    "schema_version",
    "operation_id",
    "command_sha256",
    "state",
    "snapshot_id",
    "result",
    "evidence",
    "error_code",
    "receipt_sha256",
}
_SNAPSHOT_KEYS = _ENVIRONMENT_KEYS | {
    "schema_version",
    "scope",
    "snapshot_id",
    "command_sha256",
    "case_binding",
    "observed_at_utc",
    "unverified",
    *_FLAGS,
}


class EnvironmentSnapshotConflict(ValueError):
    """The fixed operation, its storage or its case ownership cannot be verified."""


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _object(value: object, keys: set[str]) -> dict[str, Any]:
    if type(value) is not dict or set(value) != keys:
        raise ValueError("invalid environment evidence fields")
    return value


def _hex(value: object, length: int = 64) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{" + str(length) + "}", value) is None:
        raise ValueError("invalid environment evidence identity")
    return value


def _integer(value: object, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid environment evidence integer")
    return value


def _text(value: object, maximum: int = 1024) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value.encode("utf-8")) > maximum
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError("invalid environment evidence text")
    return value


def _bytes(value: object, maximum: int) -> bytes:
    remaining = [8192]

    def bounded(item: object, depth: int = 0) -> None:
        remaining[0] -= 1
        if remaining[0] < 0 or depth > 16:
            raise ValueError("environment JSON exceeds its structural limit")
        if item is None or type(item) is bool:
            return
        if type(item) is int and -(2**64) < item < 2**64:
            return
        if type(item) is float and math.isfinite(item):
            return
        if isinstance(item, str) and len(item) <= maximum:
            return
        if type(item) is list and len(item) <= 512:
            for entry in item:
                bounded(entry, depth + 1)
            return
        if type(item) is dict and len(item) <= 512:
            for key, entry in item.items():
                if not isinstance(key, str) or len(key) > 1024:
                    raise ValueError("invalid environment JSON object key")
                bounded(entry, depth + 1)
            return
        raise ValueError("environment evidence must be bounded finite JSON")

    bounded(value)
    try:
        raw = canonical_json(value).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError) as error:
        raise ValueError("environment evidence must be bounded finite JSON") from error
    if len(raw) > maximum:
        raise ValueError("environment evidence exceeds its byte limit")
    return raw


def _copy(value: dict[str, Any], maximum: int) -> dict[str, Any]:
    result = strict_json(_bytes(value, maximum).decode("utf-8"))
    if not isinstance(result, dict):
        raise ValueError("environment evidence must be an object")
    return result


def _binding(value: object) -> dict[str, Any]:
    binding = _object(value, _BINDING_KEYS)
    if binding["case_id"] != "UA02":
        raise ValueError("environment evidence only belongs to UA02")
    for field in _BINDING_KEYS - {"case_id"}:
        _hex(binding[field], 32 if field in {"ledger_id", "case_session_id"} else 64)
    return binding


def operation_command(value: object) -> tuple[dict[str, Any], bytes]:
    """Validate server-owned identity and the only explicitly confirmed action."""
    command = _object(value, {"action", "case_binding", "payload"})
    if command["action"] != "capture_environment":
        raise ValueError("unsupported environment operation")
    _binding(command["case_binding"])
    if _object(command["payload"], {"confirmed"})["confirmed"] is not True:
        raise ValueError("environment capture requires explicit confirmation")
    raw = _bytes(command, MAX_COMMAND_BYTES)
    return _copy(command, MAX_COMMAND_BYTES), raw


def _json_requirement(value: object, depth: int = 0) -> None:
    if depth > 6:
        raise ValueError("environment requirement exceeds nesting limit")
    if value is None or type(value) is bool:
        return
    if isinstance(value, str):
        _text(value)
    elif type(value) is int:
        _integer(value, -(2**53 - 1), 2**53 - 1)
    elif type(value) is float:
        _bytes(value, 64)
    elif type(value) is list and len(value) <= 64:
        for item in value:
            _json_requirement(item, depth + 1)
    elif type(value) is dict and len(value) <= 64:
        for key, item in value.items():
            _text(key, 80)
            _json_requirement(item, depth + 1)
    else:
        raise ValueError("invalid environment requirement JSON")


def _reading(value: object, name: str) -> None:
    reading = _object(value, {"value", "source", "unavailable_reason"})
    sources = {
        "logical_cpu_count": {"os.cpu_count"},
        "physical_memory_total_bytes": {
            "windows:GlobalMemoryStatusEx.ullTotalPhys",
            "linux:sysconf.SC_PHYS_PAGES*SC_PAGE_SIZE",
            "unavailable",
        },
        "workspace_free_bytes": {"shutil.disk_usage(active_workspace).free"},
    }
    if not isinstance(reading["source"], str) or reading["source"] not in sources[name]:
        raise ValueError("unknown environment resource source")
    count, reason = reading["value"], reading["unavailable_reason"]
    if count is None:
        expected = (
            "unsupported_platform" if reading["source"] == "unavailable" else "counter_unavailable"
        )
        if reason != expected:
            raise ValueError("unavailable resource requires its bounded reason")
    elif reason is not None or reading["source"] == "unavailable":
        raise ValueError("observed resource cannot also be unavailable")
    elif name == "logical_cpu_count":
        _integer(count, 1, 1_000_000)
    elif (
        not isinstance(count, str)
        or re.fullmatch(r"0|[1-9][0-9]{0,19}", count) is None
        or not int(name == "physical_memory_total_bytes") <= int(count) < 2**64
    ):
        raise ValueError("resource bytes must be canonical unsigned decimal strings")


def _environment(value: object, plan_sha256: str) -> dict[str, Any]:
    environment = _object(value, _ENVIRONMENT_KEYS)
    if environment["plan_sha256"] != plan_sha256:
        raise EnvironmentSnapshotConflict("environment sample belongs to another plan")
    if environment["live_compatibility_checked"] is not False:
        raise ValueError("host observation cannot claim client compatibility")
    observed = _object(environment["observed"], {"os", "python", "package"})
    for group, fields in {
        "os": {"system", "release", "version", "machine"},
        "python": {"implementation", "version"},
        "package": {"name", "version", "fingerprint_sha256"},
    }.items():
        item = _object(observed[group], fields)
        for key, item_value in item.items():
            if item_value is not None:
                _hex(item_value) if key == "fingerprint_sha256" else _text(item_value)
    if observed["package"]["name"] not in {None, "maple-vision-platform"}:
        raise ValueError("unexpected observed package")
    resources = _object(
        environment["resources"],
        {
            "observed_at_utc",
            "scope",
            "logical_cpu_count",
            "physical_memory_total_bytes",
            "workspace_free_bytes",
        },
    )
    stamp = _text(resources["observed_at_utc"], 40)
    if (
        re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", stamp
        )
        is None
        or datetime.fromisoformat(stamp).utcoffset() is None
        or resources["scope"] != _RESOURCE_SCOPE
    ):
        raise ValueError("invalid environment observation time or scope")
    for name in ("logical_cpu_count", "physical_memory_total_bytes", "workspace_free_bytes"):
        _reading(resources[name], name)
    wheel, commit = environment["installed_wheel"], environment["manifest_source_commit"]
    if wheel is None:
        if commit is not None:
            raise ValueError("source claim requires a verified installed wheel")
    else:
        wheel = _object(wheel, {"name", "sha256", "bytes"})
        name = _text(wheel["name"], 240)
        if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*\.whl", name) is None:
            raise ValueError("installed wheel identity must be a basename")
        _hex(wheel["sha256"])
        _integer(wheel["bytes"], 1, 2**53)
        _hex(commit, 40)
    requirements = _object(environment["declared_requirements"], _REQUIREMENTS)
    for requirement in requirements.values():
        _json_requirement(requirement)
    count = environment["supported_combination_count"]
    if count is not None:
        _integer(count, 0, 1_000_000)
    return _copy(environment, MAX_SNAPSHOT_BYTES)


def _snapshot(value: object, operation_id: str, command: dict[str, Any]) -> dict[str, Any]:
    snapshot = _object(value, _SNAPSHOT_KEYS)
    _, command_raw = operation_command(command)
    if (
        type(snapshot["schema_version"]) is not int
        or snapshot["schema_version"] != 1
        or snapshot["scope"] != _SCOPE
        or snapshot["snapshot_id"] != operation_id
        or snapshot["command_sha256"] != _sha(command_raw)
        or _bytes(_binding(snapshot["case_binding"]), MAX_COMMAND_BYTES)
        != _bytes(command["case_binding"], MAX_COMMAND_BYTES)
        or snapshot["unverified"] != _UNVERIFIED
        or any(snapshot[name] is not False for name in _FLAGS)
    ):
        raise EnvironmentSnapshotConflict("environment snapshot identity or boundary changed")
    _environment(
        {key: snapshot[key] for key in _ENVIRONMENT_KEYS}, command["case_binding"]["plan_sha256"]
    )
    if snapshot["observed_at_utc"] != snapshot["resources"]["observed_at_utc"]:
        raise ValueError("environment snapshot observation time changed")
    return _copy(snapshot, MAX_SNAPSHOT_BYTES)


def _evidence(snapshot: dict[str, Any], raw: bytes) -> dict[str, Any]:
    return {
        "scope": _SCOPE,
        "action": "capture_environment",
        "plan_sha256": snapshot["plan_sha256"],
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_sha256": _sha(raw),
        "bytes": len(raw),
        **dict.fromkeys(_FLAGS, False),
    }


def safe_evidence(value: object) -> dict[str, Any] | None:
    """Validate the bounded event projection; never copy the full host body into events."""
    if value is None:
        return None
    item = _object(
        value,
        {
            "scope",
            "action",
            "plan_sha256",
            "snapshot_id",
            "snapshot_sha256",
            "bytes",
            *_FLAGS,
        },
    )
    if (
        item["scope"] != _SCOPE
        or item["action"] != "capture_environment"
        or any(item[key] is not False for key in _FLAGS)
    ):
        raise ValueError("invalid environment evidence scope or boundary")
    _hex(item["snapshot_id"], 32)
    _hex(item["plan_sha256"])
    _hex(item["snapshot_sha256"])
    _integer(item["bytes"], 1, MAX_SNAPSHOT_BYTES)
    return _copy(item, MAX_COMMAND_BYTES)


def checked_receipt(value: object, operation_id: str, command: dict[str, Any]) -> dict[str, Any]:
    """Verify result bytes, projection and all operation/case ownership together."""
    _hex(operation_id, 32)
    frozen, command_raw = operation_command(command)
    receipt = _object(value, _RECEIPT_KEYS)
    if (
        type(receipt["schema_version"]) is not int
        or receipt["schema_version"] != 1
        or receipt["operation_id"] != operation_id
        or receipt["command_sha256"] != _sha(command_raw)
        or receipt["state"] not in ("completed", "failed", "unknown")
        or receipt["receipt_sha256"]
        != _sha(
            _bytes(
                {key: item for key, item in receipt.items() if key != "receipt_sha256"},
                MAX_RECEIPT_BYTES,
            )
        )
    ):
        raise EnvironmentSnapshotConflict("environment receipt identity changed")
    if receipt["state"] == "completed":
        if receipt["snapshot_id"] != operation_id or receipt["error_code"] is not None:
            raise EnvironmentSnapshotConflict("completed environment receipt identity changed")
        result = _object(receipt["result"], {"snapshot_id", "snapshot_sha256", "bytes", "snapshot"})
        snapshot = _snapshot(result["snapshot"], operation_id, frozen)
        raw = _bytes(snapshot, MAX_SNAPSHOT_BYTES)
        if (
            result["snapshot_id"] != operation_id
            or result["snapshot_sha256"] != _sha(raw)
            or _integer(result["bytes"], 1, MAX_SNAPSHOT_BYTES) != len(raw)
            or safe_evidence(receipt["evidence"]) != _evidence(snapshot, raw)
        ):
            raise EnvironmentSnapshotConflict("environment result differs from its evidence")
    elif (
        receipt["snapshot_id"] is not None
        or receipt["result"] is not None
        or receipt["evidence"] is not None
        or (receipt["state"] == "unknown" and receipt["error_code"] != "operation_incomplete")
        or (
            receipt["state"] == "failed"
            and (not isinstance(receipt["error_code"], str) or receipt["error_code"] not in _ERRORS)
        )
    ):
        raise ValueError("incomplete environment operation cannot claim a snapshot")
    return _copy(receipt, MAX_RECEIPT_BYTES)


def _receipt(
    operation_id: str,
    command: dict[str, Any],
    *,
    snapshot: dict[str, Any] | None = None,
    error_code: str = "operation_incomplete",
) -> dict[str, Any]:
    _, command_raw = operation_command(command)
    raw = _bytes(snapshot, MAX_SNAPSHOT_BYTES) if snapshot is not None else None
    value: dict[str, Any] = {
        "schema_version": 1,
        "operation_id": operation_id,
        "command_sha256": _sha(command_raw),
        "state": "completed"
        if snapshot is not None
        else "unknown"
        if error_code == "operation_incomplete"
        else "failed",
        "snapshot_id": operation_id if snapshot is not None else None,
        "result": {
            "snapshot_id": operation_id,
            "snapshot_sha256": _sha(raw),
            "bytes": len(raw),
            "snapshot": snapshot,
        }
        if raw is not None
        else None,
        "evidence": _evidence(snapshot, raw) if snapshot is not None and raw is not None else None,
        "error_code": None if snapshot is not None else error_code,
    }
    value["receipt_sha256"] = _sha(_bytes(value, MAX_RECEIPT_BYTES))
    return checked_receipt(value, operation_id, command)


def _error_code(error: Exception, *, verifying: bool = False) -> str:
    if isinstance(error, EnvironmentSnapshotConflict) or (
        verifying and isinstance(error, ValueError)
    ):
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


class EnvironmentSnapshotWorkbench:
    """A bounded local producer. Construction and historical reads never sample."""

    def __init__(
        self,
        root: Path,
        sampler: Callable[[], dict[str, Any]],
        *,
        binding_verifier: Callable[[dict[str, Any]], None],
    ) -> None:
        self.root = Path(root).absolute()
        if ".." in self.root.parts:
            raise ValueError("environment evidence root must be normalized")
        self.database = self.root / "environment.sqlite3"
        self._sampler = sampler
        self._binding_verifier = binding_verifier
        self._ancestors = _directories(self.root, missing=True)
        self._root_identity = _directories(self.root) if self.root.exists() else None
        self._database_identity: tuple[int, int] | None = None
        self._directory_identities: dict[str, tuple[tuple[int, int], ...]] = {}
        self._check_storage()

    def _check_storage(self) -> bool:
        ancestry = _directories(self.root, missing=True)
        if ancestry[: len(self._ancestors)] != self._ancestors:
            raise EnvironmentSnapshotConflict("environment evidence directory changed")
        if not self.root.exists():
            if self._root_identity is not None:
                raise EnvironmentSnapshotConflict("environment evidence directory is missing")
            return False
        identity = _directories(self.root)
        if self._root_identity is not None and identity != self._root_identity:
            raise EnvironmentSnapshotConflict("environment evidence directory changed")
        self._root_identity = identity
        for name in ("requests", "snapshots", "receipts"):
            directory = self.root / name
            if directory.exists() or directory.is_symlink():
                found = _directories(directory)
                if name in self._directory_identities and found != self._directory_identities[name]:
                    raise EnvironmentSnapshotConflict("environment output directory changed")
                self._directory_identities[name] = found
            elif name in self._directory_identities:
                raise EnvironmentSnapshotConflict("environment output directory is missing")
        exists = False
        for suffix in ("", "-journal", "-wal", "-shm"):
            try:
                info = (self.root / (self.database.name + suffix)).lstat()
            except FileNotFoundError:
                if not suffix and self._database_identity is not None:
                    raise EnvironmentSnapshotConflict(
                        "environment operation database is missing"
                    ) from None
                continue
            if (
                not _not_link(info)
                or not stat.S_ISREG(info.st_mode)
                or info.st_size > MAX_STORE_BYTES
            ):
                raise EnvironmentSnapshotConflict("invalid environment operation database")
            if not suffix:
                found_database = (info.st_dev, info.st_ino)
                if (
                    self._database_identity is not None
                    and found_database != self._database_identity
                ):
                    raise EnvironmentSnapshotConflict("environment operation database changed")
                self._database_identity, exists = found_database, True
        return exists

    def _initialize(self) -> None:
        self._check_storage()
        _mkdir(self.root)
        for name in ("requests", "snapshots", "receipts"):
            _mkdir(self.root / name)
        self._check_storage()
        # Only write operations initialize storage; read paths never create a DB.
        with closing(sqlite3.connect(self.database, timeout=5)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            self._check_storage()
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                tables = connection.execute("SELECT name FROM sqlite_master").fetchall()
                if tables or any(
                    any((self.root / name).iterdir())
                    for name in ("requests", "snapshots", "receipts")
                ):
                    raise EnvironmentSnapshotConflict(
                        "uninitialized environment storage has residual evidence"
                    )
                connection.execute(
                    "CREATE TABLE environment_operations ("
                    "operation_id TEXT PRIMARY KEY, case_key TEXT NOT NULL UNIQUE, "
                    "command TEXT NOT NULL, command_sha256 TEXT NOT NULL, "
                    "receipt TEXT NOT NULL, receipt_sha256 TEXT NOT NULL)"
                )
                connection.execute("PRAGMA user_version=1")
            self._check_schema(connection)
        self._check_storage()

    @staticmethod
    def _check_schema(connection: sqlite3.Connection) -> None:
        if connection.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise EnvironmentSnapshotConflict("unknown environment storage schema")
        columns = [
            tuple(row)[1:]
            for row in connection.execute("PRAGMA table_info(environment_operations)")
        ]
        expected = [
            (name, "TEXT", int(index > 0), None, int(index == 0))
            for index, name in enumerate(
                (
                    "operation_id",
                    "case_key",
                    "command",
                    "command_sha256",
                    "receipt",
                    "receipt_sha256",
                )
            )
        ]
        unique = {
            tuple(
                row[2]
                for row in connection.execute("SELECT * FROM pragma_index_info(?)", (index[1],))
            )
            for index in connection.execute("PRAGMA index_list(environment_operations)")
            if index[2] == 1 and index[4] == 0
        }
        objects = {
            (row[0], row[1])
            for row in connection.execute(
                "SELECT type,name FROM sqlite_master WHERE type != 'index'"
            )
        }
        if (
            columns != expected
            or unique != {("operation_id",), ("case_key",)}
            or objects != {("table", "environment_operations")}
        ):
            raise EnvironmentSnapshotConflict("invalid environment storage schema")

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if not self._check_storage():
            raise EnvironmentSnapshotConflict("environment operation database is missing")
        connection = sqlite3.connect(
            self.database.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=5
        )
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self._check_storage()
            self._check_schema(connection)
            yield connection
            self._check_storage()
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _case_key(command: dict[str, Any]) -> str:
        binding = command["case_binding"]
        return str(binding["ledger_id"]) + ":" + str(binding["case_session_id"])

    def _inventory(self, connection: sqlite3.Connection) -> tuple[set[str], set[str], int]:
        rows = connection.execute(
            "SELECT operation_id,case_key FROM environment_operations LIMIT ?",
            (MAX_ENVIRONMENT_OPERATIONS + 1,),
        ).fetchall()
        identities = {_hex(row["operation_id"], 32) for row in rows}
        cases = set()
        for row in rows:
            case_key = row["case_key"]
            if (
                not isinstance(case_key, str)
                or re.fullmatch(r"[0-9a-f]{32}:[0-9a-f]{32}", case_key) is None
            ):
                raise EnvironmentSnapshotConflict("invalid environment case reservation")
            cases.add(case_key)
        stages, total = 0, 0
        for directory in self.root.iterdir():
            if directory.name.startswith(self.database.name) and directory.name in {
                self.database.name + suffix for suffix in ("", "-journal", "-wal", "-shm")
            }:
                total += directory.stat().st_size
                continue
            if directory.name not in {"requests", "snapshots", "receipts"}:
                raise EnvironmentSnapshotConflict("unexpected environment storage entry")
            _directories(directory)
            for path in directory.iterdir():
                info = path.lstat()
                maximum = MAX_RECEIPT_BYTES if directory.name == "receipts" else MAX_SNAPSHOT_BYTES
                if not _not_link(info) or not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
                    raise EnvironmentSnapshotConflict("invalid environment evidence artifact")
                total += info.st_size
                if path.name.startswith(".maple-write-"):
                    stages += 1
                elif path.suffix == ".json":
                    identities.add(_hex(path.stem, 32))
                    if directory.name == "requests":
                        saved = _read(path, MAX_COMMAND_BYTES)
                        request = strict_json(saved.decode("utf-8"))
                        frozen, raw = operation_command(request)
                        if saved != raw:
                            raise EnvironmentSnapshotConflict("environment request changed")
                        cases.add(self._case_key(frozen))
                else:
                    raise EnvironmentSnapshotConflict("invalid environment artifact name")
                if len(identities) + stages > MAX_ENVIRONMENT_OPERATIONS or total > MAX_STORE_BYTES:
                    raise EnvironmentSnapshotConflict("environment evidence capacity exceeded")
        # Each unidentifiable leftover stage consumes a full operation slot.
        identities.update("stage:" + str(index) for index in range(stages))
        return identities, cases, total

    def _row(
        self, connection: sqlite3.Connection, operation_id: str, command: dict[str, Any], raw: bytes
    ) -> dict[str, Any] | None:
        row = connection.execute(
            "SELECT * FROM environment_operations WHERE operation_id=?", (operation_id,)
        ).fetchone()
        if row is None:
            return None
        if (
            row["command"] != raw.decode("utf-8")
            or row["command_sha256"] != _sha(raw)
            or row["case_key"] != self._case_key(command)
            or _read(self.root / "requests" / (operation_id + ".json"), MAX_COMMAND_BYTES) != raw
        ):
            raise EnvironmentSnapshotConflict("environment operation is bound to another command")
        if not isinstance(row["receipt"], str):
            raise EnvironmentSnapshotConflict("environment receipt is not canonical JSON text")
        receipt_raw = row["receipt"].encode("utf-8")
        if len(receipt_raw) > MAX_RECEIPT_BYTES or row["receipt_sha256"] != _sha(receipt_raw):
            raise EnvironmentSnapshotConflict("environment receipt database bytes changed")
        receipt = checked_receipt(strict_json(receipt_raw.decode("utf-8")), operation_id, command)
        if _bytes(receipt, MAX_RECEIPT_BYTES) != receipt_raw:
            raise EnvironmentSnapshotConflict("environment receipt encoding changed")
        if receipt["state"] != "unknown":
            if (
                _read(self.root / "receipts" / (operation_id + ".json"), MAX_RECEIPT_BYTES)
                != receipt_raw
            ):
                raise EnvironmentSnapshotConflict(
                    "environment fixed receipt differs from registration"
                )
        if receipt["state"] == "completed":
            snapshot_raw = _read(
                self.root / "snapshots" / (operation_id + ".json"), MAX_SNAPSHOT_BYTES
            )
            if snapshot_raw != _bytes(receipt["result"]["snapshot"], MAX_SNAPSHOT_BYTES):
                raise EnvironmentSnapshotConflict("environment snapshot differs from its receipt")
        return receipt

    def operation_receipt(
        self, operation_id: str, command: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Read only; a missing registration or unfinished commit is never replayed."""
        identity, (frozen, raw) = _hex(operation_id, 32), operation_command(command)
        if not self._check_storage():
            return None
        with self._transaction() as connection:
            return self._row(connection, identity, frozen, raw)

    def read_snapshot(self, operation_id: str, command: dict[str, Any]) -> dict[str, Any]:
        receipt = self.operation_receipt(operation_id, command)
        if receipt is None or receipt["state"] != "completed":
            raise KeyError("verified environment snapshot is not available")
        return _copy(receipt["result"]["snapshot"], MAX_SNAPSHOT_BYTES)

    def _complete(
        self,
        operation_id: str,
        command: dict[str, Any],
        *,
        snapshot: dict[str, Any] | None = None,
        error_code: str = "operation_incomplete",
    ) -> dict[str, Any]:
        _, raw = operation_command(command)
        receipt = _receipt(operation_id, command, snapshot=snapshot, error_code=error_code)
        receipt_raw = _bytes(receipt, MAX_RECEIPT_BYTES)
        with self._transaction(write=True) as connection:
            previous = self._row(connection, operation_id, command, raw)
            if previous is None or previous["state"] != "unknown":
                raise EnvironmentSnapshotConflict(
                    "environment reservation changed before completion"
                )
            _, _, used = self._inventory(connection)
            if used + MAX_SNAPSHOT_BYTES + 2 * MAX_RECEIPT_BYTES > MAX_STORE_BYTES:
                raise EnvironmentSnapshotConflict("environment evidence capacity exceeded")
            if snapshot is not None:
                self._publish(
                    "snapshots",
                    operation_id,
                    _bytes(snapshot, MAX_SNAPSHOT_BYTES),
                    MAX_SNAPSHOT_BYTES,
                )
            self._publish("receipts", operation_id, receipt_raw, MAX_RECEIPT_BYTES)
            connection.execute(
                "UPDATE environment_operations SET receipt=?,receipt_sha256=? WHERE operation_id=?",
                (receipt_raw.decode("utf-8"), _sha(receipt_raw), operation_id),
            )
        return receipt

    def _publish(self, directory: str, operation_id: str, raw: bytes, maximum: int) -> None:
        self._check_storage()
        parent = self.root / directory
        _publish(
            parent / (operation_id + ".json"),
            raw,
            maximum,
            "environment evidence",
            _directories(parent),
        )
        self._check_storage()

    def execute_operation(self, operation_id: str, command: dict[str, Any]) -> dict[str, Any]:
        """Reserve durably, verify binding twice, and sample at most once between them."""
        identity, (frozen, raw) = _hex(operation_id, 32), operation_command(command)
        self._initialize()
        with self._transaction(write=True) as connection:
            existing = self._row(connection, identity, frozen, raw)
            if existing is not None:
                return existing
            identities, cases, used = self._inventory(connection)
            if identity in identities or self._case_key(frozen) in cases:
                raise EnvironmentSnapshotConflict("environment operation or case already reserved")
            if (
                len(identities) >= MAX_ENVIRONMENT_OPERATIONS
                or used + MAX_SNAPSHOT_BYTES + 2 * MAX_RECEIPT_BYTES > MAX_STORE_BYTES
            ):
                raise EnvironmentSnapshotConflict("environment evidence capacity exceeded")
            pending = _bytes(_receipt(identity, frozen), MAX_RECEIPT_BYTES)
            self._publish("requests", identity, raw, MAX_COMMAND_BYTES)
            connection.execute(
                "INSERT INTO environment_operations VALUES (?,?,?,?,?,?)",
                (
                    identity,
                    self._case_key(frozen),
                    raw.decode("utf-8"),
                    _sha(raw),
                    pending.decode("utf-8"),
                    _sha(pending),
                ),
            )
        # No producer DB transaction spans another component's verifier or probe.
        verifying = True
        try:
            self._binding_verifier(deepcopy(frozen["case_binding"]))
            verifying = False
            sample = deepcopy(self._sampler())
            verifying = True
            self._binding_verifier(deepcopy(frozen["case_binding"]))
            verifying = False
            observed = _environment(sample, frozen["case_binding"]["plan_sha256"])
            snapshot = _snapshot(
                {
                    **observed,
                    "schema_version": 1,
                    "scope": _SCOPE,
                    "snapshot_id": identity,
                    "command_sha256": _sha(raw),
                    "case_binding": frozen["case_binding"],
                    "observed_at_utc": observed["resources"]["observed_at_utc"],
                    "unverified": list(_UNVERIFIED),
                    **dict.fromkeys(_FLAGS, False),
                },
                identity,
                frozen,
            )
        except Exception as error:
            return self._complete(
                identity, frozen, error_code=_error_code(error, verifying=verifying)
            )
        # Publication/commit failures after a sample preserve the pending receipt.
        return self._complete(identity, frozen, snapshot=snapshot)
