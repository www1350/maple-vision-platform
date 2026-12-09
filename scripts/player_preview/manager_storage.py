"""Bounded version/workspace storage; no installer, process, model or task execution.

The runtime must stop its owned writers before copying a workspace. SQLite backup
includes committed WAL rows; it is not a promise of a cross-process stopped state.
An active workspace is mutable. Its creation receipt describes the initial copy,
whereas a snapshot is frozen and every restored byte is verified again.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from preview_common import MAX_PAYLOAD_BYTES, relative_path, verify_bundle

MAX_ARCHIVE_BYTES = MAX_PAYLOAD_BYTES + 8 * 1024 * 1024
MAX_TREE_BYTES = 2 * 1024 * 1024 * 1024
MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_DATABASE_BYTES = 256 * 1024 * 1024
MAX_TREE_PATHS = 10_000
MAX_DATABASE_ROWS = 100_000
MAX_RECEIPT_BYTES = 8 * 1024 * 1024
MAX_RELEASES = 8
MAX_WORKSPACES = 32
MAX_SNAPSHOTS = 32
MIN_FREE_BYTES = 16 * 1024 * 1024
_ID = re.compile(r"[0-9a-f]{32}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_SQLITE = b"SQLite format 3\x00"
_SIDECARS = ("-wal", "-shm", "-journal")
_DATABASE_PATHS = {
    "sessions.sqlite",
    "owner.sqlite",
    "desktop-observations/owner.sqlite",
    "acceptance/acceptance.sqlite",
    "acceptance/environment-snapshots/environment.sqlite3",
    "feedback-practice/practice.sqlite3",
    "owned-desktop-feedback/feedback.sqlite3",
}

# These declarations are a storage allowlist, not application migrations. The
# installed application alone owns domain validation and explicit v1 -> v2 copy.
_TABLES = {
    "jobs": """id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL,
        created TEXT NOT NULL, config TEXT NOT NULL, outcome TEXT, error TEXT""",
    "key_steps": """sim_id TEXT NOT NULL, revision INTEGER NOT NULL, sequence INTEGER NOT NULL,
        key_name TEXT NOT NULL, skill TEXT, accepted INTEGER NOT NULL, reason TEXT NOT NULL,
        events TEXT NOT NULL, profile_id TEXT, PRIMARY KEY(sim_id, revision)""",
    "boss_timer_records": """id TEXT PRIMARY KEY, boss TEXT NOT NULL, channel INTEGER NOT NULL,
        recorded_at INTEGER NOT NULL, interval_seconds INTEGER""",
    "sims": """id TEXT PRIMARY KEY, version INTEGER NOT NULL, initial TEXT NOT NULL,
        current TEXT NOT NULL, saved TEXT""",
    "run_evidence_registrations": """job_id TEXT PRIMARY KEY, state TEXT NOT NULL,
        attempts INTEGER NOT NULL, manifest_sha256 TEXT, receipt TEXT, error TEXT,
        updated TEXT NOT NULL""",
    "owned_route_evidence_registrations": """attempt_id TEXT PRIMARY KEY, state TEXT NOT NULL,
        attempts INTEGER NOT NULL, manifest_sha256 TEXT, receipt TEXT, error TEXT,
        updated TEXT NOT NULL""",
    "acceptance_ledgers": """id TEXT PRIMARY KEY, created_at TEXT NOT NULL, plan_raw TEXT NOT NULL,
        plan_sha256 TEXT NOT NULL, binding_json TEXT NOT NULL, binding_sha256 TEXT NOT NULL,
        identity_sha256 TEXT NOT NULL, revision INTEGER NOT NULL""",
    "acceptance_results": """ledger_id TEXT NOT NULL REFERENCES acceptance_ledgers(id),
        revision INTEGER NOT NULL, entry_json TEXT NOT NULL, entry_sha256 TEXT NOT NULL,
        PRIMARY KEY(ledger_id, revision)""",
    "acceptance_case_sessions": """id TEXT PRIMARY KEY,
        ledger_id TEXT NOT NULL REFERENCES acceptance_ledgers(id), case_id TEXT NOT NULL,
        request_id TEXT NOT NULL, header_json TEXT NOT NULL, header_sha256 TEXT NOT NULL,
        revision INTEGER NOT NULL, head_sha256 TEXT NOT NULL, UNIQUE(ledger_id, request_id)""",
    "acceptance_case_events": """
        case_session_id TEXT NOT NULL REFERENCES acceptance_case_sessions(id),
        revision INTEGER NOT NULL, event_json TEXT NOT NULL, event_sha256 TEXT NOT NULL,
        PRIMARY KEY(case_session_id, revision)""",
    "acceptance_case_operations": """operation_id TEXT PRIMARY KEY,
        case_session_id TEXT NOT NULL REFERENCES acceptance_case_sessions(id),
        request_id TEXT NOT NULL, action TEXT NOT NULL, command_json TEXT NOT NULL,
        command_sha256 TEXT NOT NULL, requested_revision INTEGER NOT NULL, receipt_json TEXT,
        UNIQUE(case_session_id, request_id)""",
    "practice_sessions": """practice_id TEXT PRIMARY KEY, receipt TEXT NOT NULL,
        receipt_sha256 TEXT NOT NULL""",
    "practice_operations": """operation_id TEXT PRIMARY KEY, command TEXT NOT NULL,
        command_sha256 TEXT NOT NULL, receipt TEXT NOT NULL, receipt_sha256 TEXT NOT NULL""",
    "feedback_sessions": """id TEXT PRIMARY KEY, receipt TEXT NOT NULL,
        receipt_sha256 TEXT NOT NULL""",
    "environment_operations": """operation_id TEXT PRIMARY KEY, case_key TEXT NOT NULL UNIQUE,
        command TEXT NOT NULL, command_sha256 TEXT NOT NULL, receipt TEXT NOT NULL,
        receipt_sha256 TEXT NOT NULL""",
}


class ManagerStorageConflict(ValueError):
    """A registered identity, byte inventory or activation precondition changed."""


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(raw: bytes) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def invalid(value: str) -> Any:
        raise ValueError("Invalid JSON constant")

    value = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _identity(value: Any) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ValueError("Invalid manager identity")
    return value


def _digest(value: Any) -> str:
    if not isinstance(value, str) or _SHA.fullmatch(value) is None:
        raise ValueError("Invalid SHA256")
    return value


def _not_link(info: os.stat_result) -> bool:
    return not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400)


def _path(path: Path) -> Path:
    value = Path(path).absolute()
    if ".." in value.parts:
        raise ValueError("Manager paths must be normalized")
    return value


def _directory(path: Path) -> tuple[int, int]:
    path = _path(path)
    for item in (*reversed(path.parents), path):
        info = item.lstat()
        if not _not_link(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Manager directories cannot cross links or reparse points")
    return info.st_dev, info.st_ino


def _mkdir(path: Path) -> None:
    path = _path(path)
    if not path.exists() and not path.is_symlink():
        _mkdir(path.parent)
        parent = _directory(path.parent)
        try:
            path.mkdir()
        except FileExistsError:
            pass
        if _directory(path.parent) != parent:
            raise ManagerStorageConflict("Parent directory changed")
    _directory(path)


def _regular(path: Path, maximum: int) -> os.stat_result:
    _directory(path.parent)
    info = path.lstat()
    if (
        not _not_link(info)
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or not 0 <= info.st_size <= maximum
    ):
        raise ValueError("Expected a bounded regular file without links")
    return info


def _stamp(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _read(path: Path, maximum: int) -> bytes:
    before = _regular(path, maximum)
    parent = _directory(path.parent)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        if _stamp(os.fstat(stream.fileno())) != _stamp(before):
            raise ManagerStorageConflict("File changed before reading")
        # Preserve the original ceiling and change checks without allocating
        # that ceiling for every small bundle member or workspace receipt.
        raw = stream.read(before.st_size + 1)
        if len(raw) != before.st_size or _stamp(os.fstat(stream.fileno())) != _stamp(before):
            raise ManagerStorageConflict("File changed while reading")
    if _directory(path.parent) != parent or _stamp(_regular(path, maximum)) != _stamp(before):
        raise ManagerStorageConflict("File changed after reading")
    return raw


def _write(path: Path, raw: bytes) -> None:
    _mkdir(path.parent)
    parent = _directory(path.parent)
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    if _directory(path.parent) != parent or _read(path, len(raw)) != raw:
        raise ManagerStorageConflict("Published bytes changed")


def _publish(stage: Path, target: Path) -> None:
    """Create-only directory rename, including an empty destination collision."""
    if os.name == "nt":
        os.rename(stage, target)
        return
    import ctypes

    library = ctypes.CDLL(None, use_errno=True)
    rename = getattr(library, "renameat2", None)
    if rename is None:
        raise ValueError("Atomic create-only publication is unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(stage), -100, os.fsencode(target), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _inventory(root: Path) -> dict[str, tuple[int, int, int, int]]:
    _directory(root)
    result: dict[str, tuple[int, int, int, int]] = {}
    names: set[str] = set()
    pending = [root]
    total = 0
    while pending:
        parent = pending.pop()
        _directory(parent)
        for path in sorted(parent.iterdir()):
            name = relative_path(path.relative_to(root).as_posix())
            if name.casefold() in names:
                raise ValueError("Case-colliding workspace paths")
            names.add(name.casefold())
            if len(names) > MAX_TREE_PATHS:
                raise ValueError("Workspace path budget exceeded")
            info = path.lstat()
            if not _not_link(info):
                raise ValueError("Workspace contains a link or reparse point")
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
                result[name + "/"] = (info.st_dev, info.st_ino, 0, 0)
            else:
                info = _regular(path, MAX_FILE_BYTES)
                total += info.st_size
                if total > MAX_TREE_BYTES:
                    raise ValueError("Workspace byte budget exceeded")
                result[name] = _stamp(info)
    return result


def _sidecar(name: str) -> bool:
    return any(name == database + suffix for database in _DATABASE_PATHS for suffix in _SIDECARS)


def _sidecars(path: Path) -> None:
    for suffix in _SIDECARS:
        item = Path(str(path) + suffix)
        if item.exists() or item.is_symlink():
            _regular(item, MAX_DATABASE_BYTES)


def _complete_databases(inventory: dict[str, tuple[int, int, int, int]]) -> None:
    for name in inventory:
        if _sidecar(name) and not any(
            name == database + suffix and database in inventory
            for database in _DATABASE_PATHS
            for suffix in _SIDECARS
        ):
            raise ValueError("Orphan database sidecar cannot be omitted")


def _bundle(root: Path, expected_manifest_sha256: str) -> dict[str, Any]:
    raw = _read(root / "manifest.json", 4 * 1024 * 1024)
    if _sha(raw) != expected_manifest_sha256:
        raise ManagerStorageConflict("Registered bundle manifest changed")
    captured = _json(raw)
    validated = verify_bundle(root)
    if _canonical(captured) != _canonical(validated):
        raise ManagerStorageConflict("Bundle manifest changed between reads")
    if _canonical(captured["prerequisites"]) != _canonical(
        {
            "python": "3.12",
            "python_bits": 64,
            "tk_required": True,
            "dependency_install_requires_network": True,
        }
    ):
        raise ValueError("Invalid typed bundle prerequisites")
    observed = {}
    for row in captured["files"]:
        path = root / relative_path(row["path"])
        value = _read(path, MAX_PAYLOAD_BYTES)
        if len(value) != row["bytes"] or _sha(value) != row["sha256"]:
            raise ManagerStorageConflict("Actual bundle bytes changed")
        observed[row["path"]] = _stamp(_regular(path, MAX_PAYLOAD_BYTES))
    if _read(root / "manifest.json", 4 * 1024 * 1024) != raw or any(
        _stamp(_regular(root / name, MAX_PAYLOAD_BYTES)) != info for name, info in observed.items()
    ):
        raise ManagerStorageConflict("Bundle changed during verification")
    return captured


def _schema(connection: sqlite3.Connection, name: str) -> tuple[int, list[str], str]:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    objects = connection.execute(
        "SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    if any(row[0] != "table" for row in objects):
        raise ValueError("Unknown workspace database objects")
    tables = {row[1] for row in objects}
    if name in {"owner.sqlite", "desktop-observations/owner.sqlite"}:
        valid = version == 0 and not tables
    elif name == "sessions.sqlite":
        valid = version == 0 and {"jobs", "key_steps", "sims"} <= tables <= {
            "jobs",
            "key_steps",
            "sims",
            "run_evidence_registrations",
            "owned_route_evidence_registrations",
            "boss_timer_records",
        }
    elif name == "feedback-practice/practice.sqlite3":
        valid = version == 0 and tables in (
            {"practice_sessions"},
            {"practice_sessions", "practice_operations"},
        )
    elif name == "owned-desktop-feedback/feedback.sqlite3":
        valid = version == 0 and tables == {"feedback_sessions"}
    elif name == "acceptance/environment-snapshots/environment.sqlite3":
        valid = version == 1 and tables == {"environment_operations"}
    elif name == "acceptance/acceptance.sqlite":
        base = {"acceptance_ledgers", "acceptance_results"}
        valid = (version == 1 and tables == base) or (
            version == 2
            and tables
            == base
            | {"acceptance_case_sessions", "acceptance_case_events", "acceptance_case_operations"}
        )
    else:
        valid = False
    if not valid:
        raise ValueError("Unknown workspace database schema or version")
    with closing(sqlite3.connect(":memory:")) as reference:
        for table in sorted(tables):
            reference.execute("CREATE TABLE " + table + " (" + _TABLES[table] + ")")
            expected = reference.execute("PRAGMA table_info(" + table + ")").fetchall()
            actual = connection.execute("PRAGMA table_info(" + table + ")").fetchall()
            if actual != expected:
                raise ValueError("Unknown workspace database columns")
            # Reject altered constraints as well as views/triggers and columns.
            expected_sql = reference.execute(
                "SELECT sql FROM sqlite_master WHERE name=?", (table,)
            ).fetchone()[0]
            actual_sql = next(row[2] for row in objects if row[1] == table)

            def normalize(text: str) -> str:
                return re.sub(r"\s+", "", text).casefold()

            if normalize(actual_sql) != normalize(expected_sql):
                raise ValueError("Unknown workspace database constraints")
    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("Workspace database integrity check failed")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("Workspace database contains orphan rows")
    return version, sorted(tables), _sha(_canonical([version, objects]))


def _logical(connection: sqlite3.Connection, name: str) -> dict[str, Any]:
    version, tables, schema_sha = _schema(connection, name)
    digest = hashlib.sha256()
    count = 0
    for table in tables:
        digest.update(table.encode() + b"\0")
        for row in connection.execute("SELECT * FROM " + table + " ORDER BY rowid"):
            count += 1
            if count > MAX_DATABASE_ROWS:
                raise ValueError("Workspace database row budget exceeded")
            raw = _canonical(list(row))
            digest.update(len(raw).to_bytes(8, "big") + raw)
    return {
        "path": name,
        "user_version": version,
        "schema_sha256": schema_sha,
        "rows_sha256": digest.hexdigest(),
        "rows": count,
    }


def _database_copy(source: Path, target: Path, name: str) -> dict[str, Any]:
    before = _regular(source, MAX_DATABASE_BYTES)
    _sidecars(source)
    _mkdir(target.parent)
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1)) as original:
        original.execute("BEGIN")
        result = _logical(original, name)
        page_size = original.execute("PRAGMA page_size").fetchone()[0]

        def budget(status: int, remaining: int, total: int) -> None:
            if total * page_size > MAX_DATABASE_BYTES:
                raise ValueError("Workspace database byte budget exceeded")

        with closing(sqlite3.connect(target)) as copied:
            original.backup(copied, pages=64, progress=budget, sleep=0.01)
    with closing(sqlite3.connect(target)) as copied:
        copied.execute("PRAGMA journal_mode=DELETE")
        if _canonical(_logical(copied, name)) != _canonical(result):
            raise ManagerStorageConflict("SQLite backup changed workspace rows")
    after = _regular(source, MAX_DATABASE_BYTES)
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
        raise ManagerStorageConflict("Source database was replaced")
    return result


def _verify_tree(root: Path, receipt: dict[str, Any]) -> None:
    inventory = _inventory(root)
    expected = {row["path"] for row in receipt["files"]} | set(receipt["directories"])
    if set(inventory) != expected:
        raise ManagerStorageConflict("Fixed workspace inventory changed")
    for row in receipt["files"]:
        raw = _read(root / row["path"], MAX_FILE_BYTES)
        if len(raw) != row["bytes"] or _sha(raw) != row["sha256"]:
            raise ManagerStorageConflict("Fixed workspace bytes changed")
    if _inventory(root) != inventory:
        raise ManagerStorageConflict("Fixed workspace changed during verification")


def _copy_tree(
    source: Path | None, target: Path, *, frozen: dict[str, Any] | None = None
) -> dict[str, Any]:
    _mkdir(target)
    if source is None:
        return {"files": [], "directories": [], "sqlite": []}
    source = _path(source)
    source_identity = _directory(source)
    if frozen is not None:
        _verify_tree(source, frozen)
    inventory = _inventory(source)
    _complete_databases(inventory)
    if (
        shutil.disk_usage(target).free
        < sum(info[2] for info in inventory.values()) + MIN_FREE_BYTES
    ):
        raise ValueError("Insufficient space for an independent workspace copy")
    files: list[dict[str, Any]] = []
    databases: list[dict[str, Any]] = []
    directories = [name for name in sorted(inventory) if name.endswith("/")]
    for name in directories:
        _mkdir(target / name)
    for name in sorted(inventory):
        if name.endswith("/") or _sidecar(name):
            continue
        if name in _DATABASE_PATHS and frozen is None:
            databases.append(_database_copy(source / name, target / name, name))
            raw = _read(target / name, MAX_FILE_BYTES)
        else:
            raw = _read(source / name, MAX_FILE_BYTES)
            if name not in _DATABASE_PATHS and (
                raw.startswith(_SQLITE)
                or Path(name).suffix.lower() in {".db", ".sqlite", ".sqlite3"}
            ):
                raise ValueError("Unknown workspace database cannot be copied or upgraded")
            _write(target / name, raw)
        files.append({"path": name, "bytes": len(raw), "sha256": _sha(raw)})
    after = _inventory(source)
    _complete_databases(after)
    if {n: v for n, v in inventory.items() if not _sidecar(n) and n not in _DATABASE_PATHS} != {
        n: v for n, v in after.items() if not _sidecar(n) and n not in _DATABASE_PATHS
    }:
        raise ManagerStorageConflict("Source workspace inventory changed during copy")
    if {n for n in inventory if n in _DATABASE_PATHS} != {n for n in after if n in _DATABASE_PATHS}:
        raise ManagerStorageConflict("Source database inventory changed during copy")
    for row in files:
        name = row["path"]
        if name not in _DATABASE_PATHS or frozen is not None:
            if _sha(_read(source / name, MAX_FILE_BYTES)) != row["sha256"]:
                raise ManagerStorageConflict("Source workspace bytes changed during copy")
    for database in databases:
        name = database["path"]
        with closing(
            sqlite3.connect((source / name).as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as connection:
            connection.execute("BEGIN")
            if _canonical(_logical(connection, name)) != _canonical(database):
                raise ManagerStorageConflict("Workspace writer changed data during copy")
    if frozen is not None:
        databases = frozen["sqlite"]
        _verify_tree(source, frozen)
    if _directory(source) != source_identity:
        raise ManagerStorageConflict("Source workspace directory changed")
    result = {"files": files, "directories": directories, "sqlite": databases}
    _verify_tree(target, result)
    return result


class ManagerStorage:
    """Single-manager CAS registry with independent release and data directories."""

    def __init__(self, root: Path, *, allow_create: bool = True):
        self.root = _path(root)
        _mkdir(self.root)
        self._root_identity = _directory(self.root)
        for name in ("releases", "workspaces", "snapshots"):
            _mkdir(self.root / name)
        self.database = self.root / "manager.sqlite"
        if self.database.exists() or self.database.is_symlink():
            _regular(self.database, MAX_DATABASE_BYTES)
        _sidecars(self.database)
        mode = "rwc" if allow_create else "rw"
        with closing(
            sqlite3.connect(f"{self.database.as_uri()}?mode={mode}", uri=True, timeout=10)
        ) as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            objects = db.execute(
                "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            ).fetchall()
            if version == 0 and not objects:
                if not allow_create:
                    raise ManagerStorageConflict(
                        f"原管理数据库 {self.database.name} 缺少已登记的表。"
                    )
                db.execute(
                    "CREATE TABLE entries(kind TEXT NOT NULL,id TEXT NOT NULL,"
                    "raw TEXT NOT NULL,sha256 TEXT NOT NULL,PRIMARY KEY(kind,id))"
                )
                db.execute(
                    "CREATE TABLE active(id INTEGER PRIMARY KEY,raw TEXT NOT NULL,"
                    "sha256 TEXT NOT NULL)"
                )
                value = {
                    "schema_version": 1,
                    "revision": 0,
                    "release_id": None,
                    "workspace_id": None,
                    "nonce": uuid4().hex,
                }
                raw = _canonical(value)
                db.execute("INSERT INTO active VALUES (1,?,?)", (raw.decode(), _sha(raw)))
                db.execute("PRAGMA user_version=1")
            self._check_schema(db)
            db.commit()
        info = _regular(self.database, MAX_DATABASE_BYTES)
        self._database_identity = info.st_dev, info.st_ino

    @staticmethod
    def _check_schema(db: sqlite3.Connection) -> None:
        if db.execute("PRAGMA user_version").fetchone()[0] != 1 or {
            tuple(row)
            for row in db.execute(
                "SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            )
        } != {("table", "entries"), ("table", "active")}:
            raise ValueError("Unknown manager storage schema")

    @contextmanager
    def _db(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if _directory(self.root) != self._root_identity:
            raise ManagerStorageConflict("Manager root changed")
        info = _regular(self.database, MAX_DATABASE_BYTES)
        if (info.st_dev, info.st_ino) != self._database_identity:
            raise ManagerStorageConflict("Manager database changed")
        _sidecars(self.database)
        with closing(
            sqlite3.connect(
                self.database.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=10
            )
        ) as db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self._check_schema(db)
            yield db
            if write:
                db.commit()

    def _state(self, db: sqlite3.Connection) -> dict[str, Any]:
        rows = db.execute("SELECT id,raw,sha256 FROM active").fetchall()
        if len(rows) != 1 or rows[0][0] != 1:
            raise ManagerStorageConflict("Active state changed")
        raw = rows[0][1].encode()
        if len(raw) > 4096 or _sha(raw) != rows[0][2]:
            raise ManagerStorageConflict("Active state bytes changed")
        value = _json(raw)
        if (
            set(value) != {"schema_version", "revision", "release_id", "workspace_id", "nonce"}
            or type(value["schema_version"]) is not int
            or value["schema_version"] != 1
            or type(value["revision"]) is not int
            or not 0 <= value["revision"] < 2**53
            or (value["release_id"] is None) != (value["workspace_id"] is None)
            or _canonical(value) != raw
        ):
            raise ManagerStorageConflict("Invalid active state")
        _identity(value["nonce"])
        if value["release_id"] is not None:
            _identity(value["release_id"])
            _identity(value["workspace_id"])
        return value

    def state(self) -> dict[str, Any]:
        with self._db() as db:
            return self._state(db)

    def _entry(self, db: sqlite3.Connection, kind: str, identity: str) -> dict[str, Any]:
        _identity(identity)
        row = db.execute(
            "SELECT raw,sha256 FROM entries WHERE kind=? AND id=?", (kind, identity)
        ).fetchone()
        if row is None:
            raise KeyError(identity)
        raw = row[0].encode()
        path = self.root / kind / identity / "receipt.json"
        if (
            len(raw) > MAX_RECEIPT_BYTES
            or _sha(raw) != row[1]
            or _read(path, MAX_RECEIPT_BYTES) != raw
        ):
            raise ManagerStorageConflict("Manager receipt bytes changed")
        result = _json(raw)
        if result.get("kind") != kind or result.get("id") != identity or _canonical(result) != raw:
            raise ManagerStorageConflict("Manager receipt identity changed")
        return result

    def _capacity(self, db: sqlite3.Connection, kind: str) -> None:
        limits = {
            "releases": MAX_RELEASES,
            "workspaces": MAX_WORKSPACES,
            "snapshots": MAX_SNAPSHOTS,
        }
        names = {row[0] for row in db.execute("SELECT id FROM entries WHERE kind=?", (kind,))}
        parent = self.root / kind
        _directory(parent)
        for path in parent.iterdir():
            _directory(path)
            if _ID.fullmatch(path.name) is None and not path.name.startswith(".stage-"):
                raise ValueError("Unknown manager storage directory")
            names.add(path.name)
        if len(names) >= limits[kind]:
            raise ValueError("Manager storage capacity exceeded")

    def _save(self, db: sqlite3.Connection, stage: Path, receipt: dict[str, Any]) -> None:
        raw = _canonical(receipt)
        if len(raw) > MAX_RECEIPT_BYTES:
            raise ValueError("Manager receipt budget exceeded")
        _write(stage / "receipt.json", raw)
        if receipt["kind"] == "releases":
            _bundle(stage / "bundle", receipt["bundle_manifest_sha256"])
            if _sha(_read(stage / "archive.zip", MAX_ARCHIVE_BYTES)) != receipt["bundle_sha256"]:
                raise ManagerStorageConflict("Staged bundle archive changed")
        else:
            _verify_tree(stage / "data", receipt)
        if (
            _directory(self.root) != self._root_identity
            or _read(stage / "receipt.json", MAX_RECEIPT_BYTES) != raw
        ):
            raise ManagerStorageConflict("Manager receipt changed before publication")
        _directory(stage.parent)
        _publish(stage, self.root / receipt["kind"] / receipt["id"])
        db.execute(
            "INSERT INTO entries VALUES (?,?,?,?)",
            (receipt["kind"], receipt["id"], raw.decode(), _sha(raw)),
        )

    @contextmanager
    def _stage(self, kind: str) -> Iterator[Path]:
        parent = self.root / kind
        _directory(parent)
        stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=parent))
        identity = _directory(stage)
        try:
            yield stage
        finally:
            if stage.exists() and _directory(stage) == identity:
                shutil.rmtree(stage)

    @staticmethod
    def _dto(receipt: dict[str, Any]) -> dict[str, Any]:
        result = {
            key: value
            for key, value in receipt.items()
            if key not in {"files", "directories", "id", "kind"}
        }
        key = {"releases": "release_id", "workspaces": "workspace_id", "snapshots": "snapshot_id"}[
            receipt["kind"]
        ]
        result[key] = receipt["id"]
        result["manifest_sha256"] = _sha(_canonical(receipt))
        if "files" in receipt:
            result["files"] = len(receipt["files"])
            result["bytes"] = sum(row["bytes"] for row in receipt["files"])
        return _json(_canonical(result))

    def import_release(
        self, zip_path: Path, expected_sha256: str, *, new_installation_attempt: bool = False
    ) -> dict[str, Any]:
        if type(new_installation_attempt) is not bool:
            raise ValueError("New installation attempt must be an explicit boolean")
        expected_sha256 = _digest(expected_sha256)
        raw = _read(_path(zip_path), MAX_ARCHIVE_BYTES)
        if _sha(raw) != expected_sha256:
            raise ManagerStorageConflict("Bundle bytes do not match the selected SHA256")
        with self._db(write=True) as db:
            same_code_as = None
            for row in db.execute("SELECT id FROM entries WHERE kind='releases'").fetchall():
                receipt = self._entry(db, "releases", row[0])
                if receipt["bundle_sha256"] == expected_sha256:
                    if not new_installation_attempt:
                        self._verify_release(receipt)
                        return self._dto(receipt)
                    same_code_as = _identity(
                        receipt["id"]
                        if receipt["same_code_as"] is None
                        else receipt["same_code_as"]
                    )
                    break
            if new_installation_attempt and same_code_as is None:
                raise ValueError("A new installation attempt needs the same registered bundle")
            self._capacity(db, "releases")
            with self._stage("releases") as stage:
                bundle = stage / "bundle"
                _mkdir(bundle)
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    records = archive.infolist()
                    if not 1 <= len(records) <= 129 or archive.comment:
                        raise ValueError("Invalid bundle ZIP inventory")
                    names: set[str] = set()
                    total = 0
                    for item in records:
                        name = relative_path(item.filename)
                        mode = item.external_attr >> 16
                        if (
                            item.is_dir()
                            or name.casefold() in names
                            or item.flag_bits & 1
                            or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                            or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                            or not 0 <= item.file_size <= MAX_PAYLOAD_BYTES
                        ):
                            raise ValueError("Unsafe or duplicate bundle ZIP entry")
                        names.add(name.casefold())
                        total += item.file_size
                        if total > MAX_PAYLOAD_BYTES + MAX_RECEIPT_BYTES:
                            raise ValueError("Bundle extraction byte budget exceeded")
                        with archive.open(item) as stream:
                            data = stream.read(item.file_size + 1)
                        if len(data) != item.file_size:
                            raise ValueError("Bundle ZIP size changed")
                        _write(bundle / name, data)
                manifest_raw = _read(bundle / "manifest.json", 4 * 1024 * 1024)
                manifest = _bundle(bundle, _sha(manifest_raw))
                expected = {item["path"].casefold() for item in manifest["files"]} | {
                    "manifest.json"
                }
                if names != expected:
                    raise ValueError("Bundle ZIP contains unregistered files")
                receipt = {
                    "schema_version": 1,
                    "kind": "releases",
                    "id": uuid4().hex,
                    "bundle_sha256": expected_sha256,
                    "bundle_manifest_sha256": _sha(manifest_raw),
                    "source_checkout": manifest["source_checkout"],
                    "package": manifest["package"],
                    "code_id": _sha(
                        _canonical(
                            {
                                "source_commit": manifest["source_checkout"]["commit"],
                                "wheel_sha256": manifest["package"]["wheel_sha256"],
                            }
                        )
                    ),
                    "same_code_as": same_code_as,
                    "scope": manifest["scope"],
                    "ready_for_user_acceptance": False,
                }
                for row in db.execute("SELECT id FROM entries WHERE kind='releases'").fetchall():
                    old = self._entry(db, "releases", row[0])
                    if old["bundle_sha256"] == expected_sha256:
                        # An explicit retry may repair damaged installed bytes,
                        # but never invent a new registration for the same ZIP.
                        # Rebuild every immutable receipt field from the fully
                        # verified fresh input, preserving only saved IDs.
                        if old["same_code_as"] is not None:
                            _identity(old["same_code_as"])
                        expected_receipt = {
                            **receipt,
                            "id": old["id"],
                            "same_code_as": old["same_code_as"],
                        }
                        if _canonical(old) != _canonical(expected_receipt):
                            raise ManagerStorageConflict(
                                "Registered release differs from the fresh bundle"
                            )
                    if (
                        old["source_checkout"]["commit"] == manifest["source_checkout"]["commit"]
                        or old["package"]["wheel_sha256"] == manifest["package"]["wheel_sha256"]
                    ):
                        if not new_installation_attempt or old["bundle_sha256"] != expected_sha256:
                            raise ValueError(
                                "This code version is already registered; "
                                "it is not a second version"
                            )
                if same_code_as is not None:
                    original = self._entry(db, "releases", same_code_as)
                    expected_original = {**receipt, "id": same_code_as, "same_code_as": None}
                    if _canonical(original) != _canonical(expected_original):
                        raise ManagerStorageConflict("Original code registration changed")
                _write(stage / "archive.zip", raw)
                self._save(db, stage, receipt)
                return self._dto(receipt)

    def _verify_release(self, receipt: dict[str, Any]) -> Path:
        root = self.root / "releases" / _identity(receipt["id"])
        if _sha(_read(root / "archive.zip", MAX_ARCHIVE_BYTES)) != receipt["bundle_sha256"]:
            raise ManagerStorageConflict("Registered bundle archive changed")
        bundle = root / "bundle"
        manifest = _bundle(bundle, receipt["bundle_manifest_sha256"])
        if _canonical(manifest["package"]) != _canonical(receipt["package"]) or _canonical(
            manifest["source_checkout"]
        ) != _canonical(receipt["source_checkout"]):
            raise ManagerStorageConflict("Registered release identity changed")
        return bundle

    def release_with_path(self, release_id: str) -> tuple[dict[str, Any], Path]:
        """Bind both results to the same freshly checked receipt, archive and material tree."""
        with self._db() as db:
            receipt = self._entry(db, "releases", release_id)
            bundle = self._verify_release(receipt)
            return self._dto(receipt), bundle

    def release(self, release_id: str) -> dict[str, Any]:
        release, _ = self.release_with_path(release_id)
        return release

    def release_path(self, release_id: str) -> Path:
        with self._db() as db:
            return self._verify_release(self._entry(db, "releases", release_id))

    def _new_tree(
        self,
        kind: str,
        source: Path | None,
        *,
        parent_workspace_id: str | None = None,
        snapshot_id: str | None = None,
        source_workspace_id: str | None = None,
        frozen: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._db(write=True) as db:
            self._capacity(db, kind)
            if parent_workspace_id is not None:
                self._entry(db, "workspaces", parent_workspace_id)
            with self._stage(kind) as stage:
                copied = _copy_tree(source, stage / "data", frozen=frozen)
                receipt = {
                    "schema_version": 1,
                    "kind": kind,
                    "id": uuid4().hex,
                    "manifest_scope": "creation_copy"
                    if kind == "workspaces"
                    else "frozen_snapshot",
                    "parent_workspace_id": parent_workspace_id,
                    "snapshot_id": snapshot_id,
                    "source_workspace_id": source_workspace_id,
                    "sqlite_coordination_sidecars_may_change": True,
                    "tasks_automatically_started": False,
                    "ready_for_user_acceptance": False,
                    **copied,
                }
                _verify_tree(stage / "data", receipt)
                self._save(db, stage, receipt)
                return self._dto(receipt)

    def create_workspace(
        self, source: Path | None = None, *, parent_workspace_id: str | None = None
    ) -> dict[str, Any]:
        if source is not None:
            source = _path(source)
            if source == self.root or self.root.is_relative_to(source):
                raise ValueError("Workspace source cannot contain manager storage")
        if parent_workspace_id is not None and source != self.workspace_path(parent_workspace_id):
            raise ValueError("Parent workspace identity differs from the copied source")
        return self._new_tree("workspaces", source, parent_workspace_id=parent_workspace_id)

    def create_workspace_from_capture(
        self, source: Path, manifest: dict[str, Any]
    ) -> dict[str, Any]:
        """Create checked external bytes without inventing a normal snapshot.

        The caller finishes source-lease revalidation before migration or
        activation. Ordinary workspace/snapshot copying is unchanged.
        """
        source = _path(source)
        if source == self.root or self.root.is_relative_to(source):
            raise ValueError("Workspace capture cannot contain manager storage")
        frozen = _json(_canonical(manifest))
        if set(frozen) != {"files", "directories", "sqlite"}:
            raise ValueError("Unknown workspace capture manifest")
        _verify_tree(source, frozen)
        databases = {row["path"]: row for row in frozen["sqlite"]}
        names = {row["path"] for row in frozen["files"]} & _DATABASE_PATHS
        if len(databases) != len(frozen["sqlite"]) or set(databases) != names:
            raise ValueError("Workspace capture database manifest differs from its files")
        for name in sorted(names):
            with closing(
                sqlite3.connect((source / name).as_uri() + "?mode=ro", uri=True, timeout=1)
            ) as connection:
                connection.execute("BEGIN")
                if _canonical(_logical(connection, name)) != _canonical(databases[name]):
                    raise ManagerStorageConflict("Workspace capture database rows changed")
        return self._new_tree("workspaces", source, frozen=frozen)

    def workspace(self, workspace_id: str) -> dict[str, Any]:
        with self._db() as db:
            receipt = self._entry(db, "workspaces", workspace_id)
            _directory(self.root / "workspaces" / workspace_id / "data")
            return self._dto(receipt)

    def workspace_path(self, workspace_id: str) -> Path:
        self.workspace(workspace_id)
        return self.root / "workspaces" / workspace_id / "data"

    def snapshot_workspace(self, workspace_id: str) -> dict[str, Any]:
        source = self.workspace_path(workspace_id)
        return self._new_tree("snapshots", source, source_workspace_id=workspace_id)

    def snapshot(self, snapshot_id: str) -> dict[str, Any]:
        with self._db() as db:
            receipt = self._entry(db, "snapshots", snapshot_id)
            _verify_tree(self.root / "snapshots" / snapshot_id / "data", receipt)
            return self._dto(receipt)

    def snapshot_path(self, snapshot_id: str) -> Path:
        self.snapshot(snapshot_id)
        return self.root / "snapshots" / snapshot_id / "data"

    def restore_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        with self._db() as db:
            receipt = self._entry(db, "snapshots", snapshot_id)
            path = self.root / "snapshots" / snapshot_id / "data"
            _verify_tree(path, receipt)
        return self._new_tree(
            "workspaces",
            path,
            parent_workspace_id=receipt["source_workspace_id"],
            snapshot_id=snapshot_id,
            frozen=receipt,
        )

    def _list(self, kind: str) -> list[dict[str, Any]]:
        with self._db() as db:
            return [
                self._dto(self._entry(db, kind, row[0]))
                for row in db.execute(
                    "SELECT id FROM entries WHERE kind=? ORDER BY id", (kind,)
                ).fetchall()
            ]

    def list_releases(self) -> list[dict[str, Any]]:
        return self._list("releases")

    def list_workspaces(self) -> list[dict[str, Any]]:
        return self._list("workspaces")

    def list_snapshots(self) -> list[dict[str, Any]]:
        return self._list("snapshots")

    def activate(
        self, release_id: str, workspace_id: str, *, expected_revision: int, expected_nonce: str
    ) -> dict[str, Any]:
        if type(expected_revision) is not int or not 0 <= expected_revision < 2**53:
            raise ValueError("Activation revision must be an exact nonnegative integer")
        _identity(expected_nonce)
        with self._db(write=True) as db:
            previous = self._state(db)
            if previous["revision"] != expected_revision or previous["nonce"] != expected_nonce:
                raise ManagerStorageConflict("Activation state or nonce changed")
            release = self._entry(db, "releases", release_id)
            bundle = self._verify_release(release)
            # Existing schema-1 releases remain readable. A fresh ownership
            # claim, however, cannot be ignored when a partial removal left an
            # interpreter and installation.json behind.
            if any(
                (bundle / name).exists() or (bundle / name).is_symlink()
                for name in (
                    "program-installation-claim.json",
                    "program-ownership.json",
                    "program-maintenance.sqlite",
                    "program-maintenance.lock",
                    "program-removals",
                )
            ):
                from manager_programs import program_status

                if program_status(bundle, self._dto(release))["state"] != "installed":
                    raise ManagerStorageConflict("Program ownership does not permit activation")
            installation = _json(_read(bundle / "installation.json", MAX_RECEIPT_BYTES))
            if (
                installation.get("installed") is not True
                or _canonical(installation.get("package")) != _canonical(release["package"])
                or _canonical(installation.get("source_checkout"))
                != _canonical(release["source_checkout"])
            ):
                raise ValueError("Release installation has not completed for this exact bundle")
            python = bundle / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            _regular(python, MAX_FILE_BYTES)
            self._entry(db, "workspaces", workspace_id)
            data = self.root / "workspaces" / workspace_id / "data"
            inventory = _inventory(data)
            _complete_databases(inventory)
            for name in inventory:
                if name in _DATABASE_PATHS:
                    with closing(
                        sqlite3.connect((data / name).as_uri() + "?mode=ro", uri=True, timeout=1)
                    ) as connection:
                        connection.execute("BEGIN")
                        _logical(connection, name)
                elif not name.endswith("/") and not _sidecar(name):
                    raw = _read(data / name, MAX_FILE_BYTES)
                    if raw.startswith(_SQLITE) or Path(name).suffix.lower() in {
                        ".sqlite",
                        ".sqlite3",
                        ".db",
                    }:
                        raise ValueError("Unknown workspace database cannot be activated")
            value = {
                "schema_version": 1,
                "release_id": release_id,
                "workspace_id": workspace_id,
                "revision": expected_revision + 1,
                "nonce": uuid4().hex,
            }
            raw = _canonical(value)
            db.execute("UPDATE active SET raw=?,sha256=? WHERE id=1", (raw.decode(), _sha(raw)))
            return value

    def deactivate(
        self, release_id: str, *, expected_revision: int, expected_nonce: str
    ) -> dict[str, Any]:
        """Clear only the confirmed active pointer; retain every data registration."""
        _identity(release_id)
        _identity(expected_nonce)
        if type(expected_revision) is not int or not 0 <= expected_revision < 2**53:
            raise ValueError("Deactivation revision must be an exact nonnegative integer")
        with self._db(write=True) as db:
            previous = self._state(db)
            if (
                previous["revision"] != expected_revision
                or previous["nonce"] != expected_nonce
                or previous["release_id"] != release_id
            ):
                raise ManagerStorageConflict("Deactivation identity, state or nonce changed")
            self._entry(db, "releases", release_id)
            value = {
                "schema_version": 1,
                "release_id": None,
                "workspace_id": None,
                "revision": expected_revision + 1,
                "nonce": uuid4().hex,
            }
            raw = _canonical(value)
            db.execute("UPDATE active SET raw=?,sha256=? WHERE id=1", (raw.decode(), _sha(raw)))
            return value
