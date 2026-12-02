"""Fresh-install ownership and bounded removal of one fixed private environment.

The manager proves process exit before calling this module. This module never
starts/stops a process and never grants deletion authority to a legacy scan.
The original bundle, installation receipt and all data remain outside its scope.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from functools import cache
from pathlib import Path
from typing import Any
from uuid import uuid4

from manager_storage import _bundle, _canonical, _digest, _identity, _json, _path
from preview_common import relative_path

MAX_PROGRAM_ENTRIES = 40_000
MAX_PROGRAM_BYTES = 2 * 1024 * 1024 * 1024
MAX_PROGRAM_FILE_BYTES = 256 * 1024 * 1024
MAX_PROGRAM_RECEIPT_BYTES = 16 * 1024 * 1024
MAX_PROGRAM_OPERATIONS = 32
MAX_MAINTENANCE_DATABASE_BYTES = 256 * 1024 * 1024
CLAIM = "program-installation-claim.json"
OWNERSHIP = "program-ownership.json"
DATABASE = "program-maintenance.sqlite"
LOCK = "program-maintenance.lock"
REMOVALS = "program-removals"
_RETAINED = ("installation_media", "receipts", "workspaces", "snapshots")


class ProgramOwnershipConflict(ValueError):
    """Ownership, current bytes or a confirmation no longer agree."""


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _equal(left: object, right: object) -> bool:
    return _canonical(left) == _canonical(right)


def _sealed(value: dict[str, Any]) -> dict[str, Any]:
    return {**value, "receipt_sha256": _sha(_canonical(value))}


def _decoded(raw: bytes) -> dict[str, Any]:
    value = _json(raw)
    unsigned = {key: item for key, item in value.items() if key != "receipt_sha256"}
    if (
        raw != _canonical(value)
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or value.get("receipt_sha256") != _sha(_canonical(unsigned))
    ):
        raise ProgramOwnershipConflict("Maintenance receipt changed")
    return value


def _present(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _plain(info: os.stat_result) -> bool:
    return not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400)


def _posix_id(info: os.stat_result) -> dict[str, Any]:
    return {"platform": "posix", "device": str(info.st_dev), "file_id": str(info.st_ino)}


class _Windows:
    """Wide-path handles; FileIdInfo uses the actual 128-bit native file identity."""

    def __init__(self) -> None:
        self.api, self.info_type, self.id_type = self._bindings()

    @staticmethod
    @cache
    def _bindings() -> tuple[Any, Any, Any]:
        # These declarations carry no file or path state. Handles, identity
        # queries and read buffers stay local to each operation.
        from ctypes import wintypes

        class Info(ctypes.Structure):
            _fields_ = [
                ("attributes", wintypes.DWORD),
                ("creation", wintypes.FILETIME),
                ("access", wintypes.FILETIME),
                ("write", wintypes.FILETIME),
                ("volume", wintypes.DWORD),
                ("size_high", wintypes.DWORD),
                ("size_low", wintypes.DWORD),
                ("links", wintypes.DWORD),
                ("index_high", wintypes.DWORD),
                ("index_low", wintypes.DWORD),
            ]

        class FileId(ctypes.Structure):
            _fields_ = [("volume", ctypes.c_ulonglong), ("identifier", ctypes.c_ubyte * 16)]

        api = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
        api.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        api.CreateFileW.restype = wintypes.HANDLE
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        api.CloseHandle.restype = wintypes.BOOL
        api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(Info)]
        api.GetFileInformationByHandle.restype = wintypes.BOOL
        api.GetFileInformationByHandleEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        api.GetFileInformationByHandleEx.restype = wintypes.BOOL
        api.ReadFile.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        api.ReadFile.restype = wintypes.BOOL
        api.SetFileInformationByHandle.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        api.SetFileInformationByHandle.restype = wintypes.BOOL
        return api, Info, FileId

    @staticmethod
    def error() -> OSError:
        error: OSError = getattr(ctypes, "WinError")(getattr(ctypes, "get_last_error")())
        return error

    def open(
        self,
        path: Path,
        *,
        directory: bool = False,
        delete: bool = False,
        shared_write: bool = False,
    ) -> Any:
        # Local fixed environments only. Do not imply remote filesystem guarantees.
        text = str(path.absolute())
        if text.startswith("\\\\"):
            raise ValueError("Program ownership requires a local volume")
        # FILE_READ_DATA / FILE_LIST_DIRECTORY (0x1) must accompany attributes:
        # metadata-only handles do not participate in delete-sharing checks
        # (Microsoft MS-FSA 2.1.5.1.2.1), so they cannot pin a pathname.
        access = 0x81 if directory or shared_write else 0x80000000
        if delete:
            access |= 0x10000
        handle = self.api.CreateFileW(
            "\\\\?\\" + text,
            access,
            0 if delete else (3 if directory or shared_write else 1),
            None,
            3,
            0x00200000 | (0x02000000 if directory else 0),
            None,
        )
        if handle == ctypes.c_void_p(-1).value:
            raise self.error()
        return handle

    def close(self, handle: Any) -> None:
        if not self.api.CloseHandle(handle):
            raise self.error()

    def facts(self, handle: Any, *, directory: bool) -> dict[str, Any]:
        info, file_id = self.info_type(), self.id_type()
        if not self.api.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise self.error()
        if not self.api.GetFileInformationByHandleEx(
            handle, 18, ctypes.byref(file_id), ctypes.sizeof(file_id)
        ):
            raise self.error()
        if info.attributes & 0x400 or bool(info.attributes & 0x10) != directory:
            raise ProgramOwnershipConflict("Program handle is a reparse point or wrong kind")
        value: dict[str, Any] = {
            "identity": {
                "platform": "windows",
                "volume": str(file_id.volume),
                "file_id": bytes(file_id.identifier).hex(),
            }
        }
        if not directory:
            if info.links != 1:
                raise ProgramOwnershipConflict("Program files must not be hard linked")
            value.update(
                {
                    "bytes": info.size_high * 2**32 + info.size_low,
                    "mtime": str(info.write.dwHighDateTime * 2**32 + info.write.dwLowDateTime),
                }
            )
        return value

    def digest(self, handle: Any, maximum: int) -> tuple[str, int]:
        from ctypes import wintypes

        digest, size = hashlib.sha256(), 0
        if not 0 <= maximum <= MAX_PROGRAM_FILE_BYTES:
            raise ValueError("Program file byte budget exceeded")
        buffer = ctypes.create_string_buffer(min(maximum + 1, 1024 * 1024))
        view = memoryview(buffer).cast("B")
        while True:
            count = wintypes.DWORD()
            if not self.api.ReadFile(handle, buffer, len(buffer), ctypes.byref(count), None):
                raise self.error()
            if not count.value:
                break
            size += count.value
            if size > maximum:
                raise ValueError("Program file byte budget exceeded")
            digest.update(view[: count.value])
        return digest.hexdigest(), size

    def dispose(self, handle: Any) -> None:
        # FILE_DISPOSITION_INFO is one BOOLEAN. The same verified handle, with
        # exclusive sharing, stays open until the deletion request is committed.
        flag = ctypes.c_ubyte(1)
        if not self.api.SetFileInformationByHandle(handle, 4, ctypes.byref(flag), 1):
            raise self.error()


@contextmanager
def _directories(path: Path) -> Iterator[dict[str, Any]]:
    """Hold ancestors, rejecting links. Windows handles deny ancestor renames."""
    path = _path(path)
    handles: list[Any] = []
    identities: list[dict[str, Any]] = []
    api = _Windows() if os.name == "nt" else None
    try:
        for item in (*reversed(path.parents), path):
            if api is not None:
                handle = api.open(item, directory=True)
                handles.append(handle)
                identity = api.facts(handle, directory=True)["identity"]
            else:
                descriptor = os.open(item, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                handles.append(descriptor)
                info = os.fstat(descriptor)
                if not stat.S_ISDIR(info.st_mode):
                    raise ProgramOwnershipConflict("Program ancestor is not a directory")
                identity = _posix_id(info)
                if not _equal(identity, _posix_id(item.lstat())):
                    raise ProgramOwnershipConflict("Program ancestor changed")
            identities.append({"path": str(item), "identity": identity})
        yield {"ancestors": identities, "handle": handles[-1], "api": api}
        if api is None:
            for ancestor in identities:
                info = Path(ancestor["path"]).lstat()
                if not _plain(info) or not _equal(ancestor["identity"], _posix_id(info)):
                    raise ProgramOwnershipConflict("Program ancestor changed")
    finally:
        for handle in reversed(handles):
            if api is not None:
                api.close(handle)
            else:
                os.close(handle)


def _directory_identity(path: Path) -> dict[str, Any]:
    with _directories(path) as guard:
        return dict(guard["ancestors"][-1]["identity"])


def _entry(path: Path, name: str, *, allow_alias: bool = False) -> dict[str, Any]:
    relative_path(name)
    with _directories(path.parent):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode) and _plain(info):
            return {"path": name, "kind": "directory", "identity": _directory_identity(path)}
        if stat.S_ISLNK(info.st_mode):
            if not (
                os.name != "nt"
                and allow_alias
                and name == ".venv/lib64"
                and os.readlink(path) == "lib"
            ):
                raise ProgramOwnershipConflict("Program link is not the fixed venv alias")
            _directory_identity(path.parent / "lib")
            return {
                "path": name,
                "kind": "symlink",
                "identity": _posix_id(info),
                "target": "lib",
                "bytes": 3,
                "sha256": _sha(b"lib"),
            }
        if not _plain(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ProgramOwnershipConflict("Program entry is not an exclusive regular file")
        if not 0 <= info.st_size <= MAX_PROGRAM_FILE_BYTES:
            raise ValueError("Program file byte budget exceeded")
        if os.name == "nt":
            api = _Windows()
            handle = api.open(path)
            try:
                before = api.facts(handle, directory=False)
                digest, size = api.digest(handle, before["bytes"])
                after = api.facts(handle, directory=False)
            finally:
                api.close(handle)
        else:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "rb") as stream:
                opened = os.fstat(stream.fileno())
                before = {
                    "identity": _posix_id(opened),
                    "bytes": opened.st_size,
                    "mtime": str(opened.st_mtime_ns),
                }
                if opened.st_nlink != 1 or not _equal(before["identity"], _posix_id(info)):
                    raise ProgramOwnershipConflict("Program file changed before reading")
                digestor, size = hashlib.sha256(), 0
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_PROGRAM_FILE_BYTES:
                        raise ValueError("Program file byte budget exceeded")
                    digestor.update(chunk)
                digest = digestor.hexdigest()
                ended = os.fstat(stream.fileno())
                after = {
                    "identity": _posix_id(ended),
                    "bytes": ended.st_size,
                    "mtime": str(ended.st_mtime_ns),
                }
                final = path.lstat()
                if (
                    not _plain(final)
                    or final.st_nlink != 1
                    or not _equal(
                        after,
                        {
                            "identity": _posix_id(final),
                            "bytes": final.st_size,
                            "mtime": str(final.st_mtime_ns),
                        },
                    )
                ):
                    raise ProgramOwnershipConflict("Program file changed after reading")
        if not _equal(before, after) or size != before["bytes"]:
            raise ProgramOwnershipConflict("Program bytes changed during reading")
        return {"path": name, "kind": "file", **before, "sha256": digest}


def _scan(bundle: Path) -> list[dict[str, Any]]:
    root = bundle / ".venv"
    if not _present(root):
        return []
    entries = [_entry(root, ".venv")]
    if entries[0]["kind"] != "directory":
        raise ProgramOwnershipConflict("Program root is not a directory")
    pending, names, total = [root], {".venv"}, 0
    while pending:
        parent = pending.pop()
        with _directories(parent):
            for path in sorted(parent.iterdir()):
                name = relative_path(path.relative_to(bundle).as_posix())
                if name.casefold() in names or len(entries) >= MAX_PROGRAM_ENTRIES:
                    raise ValueError("Program path collision or entry budget exceeded")
                names.add(name.casefold())
                row = _entry(path, name, allow_alias=True)
                entries.append(row)
                total += row.get("bytes", 0)
                if total > MAX_PROGRAM_BYTES:
                    raise ValueError("Program total byte budget exceeded")
                if row["kind"] == "directory":
                    pending.append(path)
    return sorted(entries, key=lambda row: row["path"])


def _read(path: Path, maximum: int = MAX_PROGRAM_RECEIPT_BYTES) -> bytes:
    # Captured record bytes are additionally bound to the persistent database.
    with _directories(path.parent):
        before = _entry(path, "record")
        if before["bytes"] > maximum:
            raise ValueError("Maintenance record budget exceeded")
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            # The captured entry already bounds size; retain its full before/
            # after digests while avoiding a policy-sized buffer per receipt.
            raw = stream.read(before["bytes"] + 1)
        after = _entry(path, "record")
        if (
            len(raw) != before["bytes"]
            or _sha(raw) != before["sha256"]
            or not _equal(before, after)
        ):
            raise ProgramOwnershipConflict("Maintenance record changed while reading")
        return raw


def _mkdir(path: Path) -> None:
    with _directories(path.parent):
        path.mkdir(mode=0o700)
        _directory_identity(path)


def _write(path: Path, raw: bytes) -> None:
    with _directories(path.parent):
        descriptor = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600
        )
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if _read(path) != raw:
            raise ProgramOwnershipConflict("New maintenance record changed")


@contextmanager
def _locked(bundle: Path) -> Iterator[None]:
    with _directories(bundle):
        path = bundle / LOCK
        before = _entry(path, LOCK)
        if before["bytes"] != 1 or before["sha256"] != _sha(b"\0"):
            raise ProgramOwnershipConflict("Maintenance lock changed")
        api = _Windows() if os.name == "nt" else None
        held = api.open(path, shared_write=True) if api is not None else None
        try:
            descriptor = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            try:
                if os.name == "nt":
                    import msvcrt

                    getattr(msvcrt, "locking")(descriptor, getattr(msvcrt, "LK_NBLCK"), 1)
                else:
                    import fcntl

                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if not _equal(_database_identity(path), before["identity"]):
                    raise ProgramOwnershipConflict("Maintenance lock changed")
                yield
            finally:
                # Closing releases the advisory lock even on interruption.
                os.close(descriptor)
        finally:
            # Also release the native pin if descriptor acquisition or closing
            # fails. Nested finally blocks preserve the original error chain.
            if api is not None:
                api.close(held)


def _release(bundle: Path, release: dict[str, Any]) -> dict[str, Any]:
    for key in ("release_id",):
        _identity(release.get(key))
    for key in ("code_id", "bundle_sha256", "bundle_manifest_sha256", "manifest_sha256"):
        _digest(release.get(key))
    manifest = _bundle(bundle, release["bundle_manifest_sha256"])
    for key in ("package", "source_checkout"):
        if not _equal(manifest[key], release.get(key)):
            raise ProgramOwnershipConflict("Program release differs from its bundle")
    return _json(
        _canonical(
            {
                key: release[key]
                for key in (
                    "release_id",
                    "code_id",
                    "bundle_sha256",
                    "bundle_manifest_sha256",
                    "manifest_sha256",
                    "package",
                    "source_checkout",
                )
            }
        )
    )


def _database_identity(path: Path) -> dict[str, Any]:
    with _directories(path.parent):
        info = path.lstat()
        if not _plain(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ProgramOwnershipConflict("Maintenance database is not an exclusive file")
        if not 0 <= info.st_size <= MAX_MAINTENANCE_DATABASE_BYTES:
            raise ValueError("Maintenance database budget exceeded")
        if os.name != "nt":
            return _posix_id(info)
        api = _Windows()
        handle = api.open(path, shared_write=True)
        try:
            return dict(api.facts(handle, directory=False)["identity"])
        finally:
            api.close(handle)


@contextmanager
def _pinned_database(path: Path) -> Iterator[dict[str, Any]]:
    """Keep SQLite's main file at the verified name while a connection is open."""
    if os.name == "nt":
        api = _Windows()
        handle = api.open(path, shared_write=True)
        try:
            identity = api.facts(handle, directory=False)["identity"]
            if not _equal(identity, _database_identity(path)):
                raise ProgramOwnershipConflict("Maintenance database path changed")
            yield identity
        finally:
            api.close(handle)
    else:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            identity = _posix_id(os.fstat(descriptor))
            if not _equal(identity, _database_identity(path)):
                raise ProgramOwnershipConflict("Maintenance database path changed")
            yield identity
        finally:
            os.close(descriptor)


class _Store:
    def __init__(self, bundle: Path, *, create: bool = False):
        self.bundle, self.path = bundle, bundle / DATABASE
        if create:
            _write(self.path, b"")
        self.identity = _database_identity(self.path)
        with self.db(write=True if create else False, initializing=create) as db:
            if create:
                db.execute(
                    "CREATE TABLE records(name TEXT PRIMARY KEY,"
                    "raw BLOB NOT NULL,sha TEXT NOT NULL)"
                )
                db.execute(
                    "CREATE TABLE operations(id TEXT PRIMARY KEY,"
                    "plan_sha TEXT NOT NULL,state TEXT NOT NULL)"
                )
                db.execute("PRAGMA user_version=1")

    @contextmanager
    def db(
        self, *, write: bool = False, initializing: bool = False
    ) -> Iterator[sqlite3.Connection]:
        with _directories(self.bundle), _pinned_database(self.path) as identity:
            if not _equal(self.identity, identity):
                raise ProgramOwnershipConflict("Maintenance database identity changed")
            for suffix in ("-wal", "-shm", "-journal"):
                if _present(Path(str(self.path) + suffix)):
                    _database_identity(Path(str(self.path) + suffix))
            with closing(
                sqlite3.connect(
                    self.path.as_uri() + ("?mode=rw" if write else "?mode=ro"),
                    uri=True,
                    timeout=1,
                )
            ) as db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if not initializing and (
                    db.execute("PRAGMA user_version").fetchone()[0] != 1
                    or {
                        tuple(row)
                        for row in db.execute(
                            "SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                        )
                    }
                    != {("table", "records"), ("table", "operations")}
                ):
                    raise ProgramOwnershipConflict("Unknown program-maintenance schema")
                yield db
                if not _equal(self.identity, _database_identity(self.path)):
                    raise ProgramOwnershipConflict("Maintenance database changed during use")
                if write:
                    db.commit()

    def read(self, name: str, db: sqlite3.Connection | None = None) -> dict[str, Any]:
        relative_path(name)
        with self.db() if db is None else nullcontext(db) as connection:
            row = connection.execute("SELECT raw,sha FROM records WHERE name=?", (name,)).fetchone()
        if row is None:
            raise ProgramOwnershipConflict("Maintenance record is not registered")
        raw = bytes(row[0])
        if (
            len(raw) > MAX_PROGRAM_RECEIPT_BYTES
            or _sha(raw) != row[1]
            or _read(self.bundle / name) != raw
        ):
            raise ProgramOwnershipConflict("Maintenance record differs from registered bytes")
        return _decoded(raw)

    def save(self, name: str, value: dict[str, Any], db: sqlite3.Connection | None = None) -> None:
        raw = _canonical(value)
        if len(raw) > MAX_PROGRAM_RECEIPT_BYTES:
            raise ValueError("Maintenance receipt budget exceeded")
        _decoded(raw)
        _write(self.bundle / name, raw)
        if db is None:
            with self.db(write=True) as connection:
                connection.execute("INSERT INTO records VALUES (?,?,?)", (name, raw, _sha(raw)))
        else:
            db.execute("INSERT INTO records VALUES (?,?,?)", (name, raw, _sha(raw)))


def begin_installation_ownership(
    bundle: Path, release: dict[str, Any], *, operation_id: str
) -> dict[str, Any]:
    bundle, operation_id = _path(bundle), _identity(operation_id)
    with _directories(bundle) as guard:
        identity = _release(bundle, release)
        if any(
            _present(bundle / name)
            for name in (
                ".venv",
                "installation.json",
                "manager-install-failure.json",
                CLAIM,
                OWNERSHIP,
                DATABASE,
                LOCK,
                REMOVALS,
            )
        ):
            raise ProgramOwnershipConflict("Only a fresh installation can claim program ownership")
        _write(bundle / LOCK, b"\0")
        with _locked(bundle):
            store = _Store(bundle, create=True)
            value = _sealed(
                {
                    "schema_version": 1,
                    "kind": "fresh_program_installation_claim",
                    "release": identity,
                    "operation_id": operation_id,
                    "nonce": uuid4().hex,
                    "bundle": str(bundle),
                    "ancestors": guard["ancestors"],
                    "database_identity": store.identity,
                    "lock_identity": _database_identity(bundle / LOCK),
                    "program_root": str(bundle / ".venv"),
                    "scope": "installed_environment_only",
                    "ready_for_user_acceptance": False,
                }
            )
            store.save(CLAIM, value)
            return _json(_canonical(value))


def _claim(store: _Store, release: dict[str, Any]) -> dict[str, Any]:
    value = store.read(CLAIM)
    with _directories(store.bundle) as guard:
        if (
            not _equal(value["release"], _release(store.bundle, release))
            or value["bundle"] != str(store.bundle)
            or value["program_root"] != str(store.bundle / ".venv")
            or not _equal(value["ancestors"], guard["ancestors"])
            or not _equal(value["database_identity"], store.identity)
            or not _equal(value["lock_identity"], _database_identity(store.bundle / LOCK))
        ):
            raise ProgramOwnershipConflict("Fresh installation claim identity changed")
    return value


def _installation(bundle: Path, release: dict[str, Any], identity: dict[str, Any]) -> bytes:
    raw = _read(bundle / "installation.json")
    receipt = _json(raw)
    prefix = bundle / ".venv"
    python = prefix / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    module = identity.get("module")
    if (
        receipt.get("installed") is not True
        or receipt.get("manager_installed") is not True
        or type(receipt.get("schema_version")) is not int
        or receipt["schema_version"] != 1
        or not _equal(receipt.get("package"), release["package"])
        or not _equal(receipt.get("source_checkout"), release["source_checkout"])
        or not _equal(receipt.get("installed_identity"), identity)
        or identity.get("version") != release["package"]["version"]
        or identity.get("prefix") != str(prefix)
        or identity.get("python") != str(python)
        or not isinstance(module, str)
        or not _path(Path(module)).is_relative_to(prefix)
        or type(identity.get("package_files")) is not int
        or not 1 <= identity["package_files"] <= 2048
        or _present(bundle / "manager-install-failure.json")
    ):
        raise ProgramOwnershipConflict("Trusted installed identity is incomplete or changed")
    _digest(identity.get("package_tree_sha256"))
    _digest(identity.get("runner_sha256"))
    _entry(python, python.relative_to(bundle).as_posix())
    _entry(Path(module), Path(module).relative_to(bundle).as_posix())
    return raw


def complete_installation_ownership(
    bundle: Path, release: dict[str, Any], claim: dict[str, Any], installed_identity: dict[str, Any]
) -> dict[str, Any]:
    bundle = _path(bundle)
    with _locked(bundle):
        store = _Store(bundle)
        saved = _claim(store, release)
        if not _equal(saved, claim) or _present(bundle / OWNERSHIP):
            raise ProgramOwnershipConflict("Installation claim was reused or changed")
        raw = _installation(bundle, release, installed_identity)
        entries = _scan(bundle)
        if not entries or not _equal(entries, _scan(bundle)):
            raise ProgramOwnershipConflict("Program inventory changed during capture")
        if _read(bundle / "installation.json") != raw:
            raise ProgramOwnershipConflict("Installation receipt changed during capture")
        value = _sealed(
            {
                "schema_version": 1,
                "kind": "fresh_installed_program_ownership",
                "release": saved["release"],
                "claim_sha256": saved["receipt_sha256"],
                "program_root": saved["program_root"],
                "installed_identity": installed_identity,
                "installation_sha256": _sha(raw),
                "installation_bytes": len(raw),
                "entries": entries,
                "scope": "installed_environment_only",
                "retained": list(_RETAINED),
                "ready_for_user_acceptance": False,
            }
        )
        store.save(OWNERSHIP, value)
        return _json(_canonical(value))


def _history(store: _Store, inventory: dict[str, Any], db: sqlite3.Connection) -> dict[str, Any]:
    rows = {row["path"]: row for row in inventory["entries"]}
    removed: set[str] = set()
    incomplete, anomaly, revision, chain, last_state = False, False, 0, "0" * 64, None
    operations = db.execute("SELECT id,plan_sha,state FROM operations ORDER BY rowid").fetchall()
    if len(operations) > MAX_PROGRAM_OPERATIONS:
        raise ValueError("Program removal operation budget exceeded")
    for operation_id, plan_sha, state in operations:
        _identity(operation_id)
        root = f"{REMOVALS}/{operation_id}"
        start = store.read(root + "/started.json", db)
        if (
            start["operation_id"] != operation_id
            or start["plan_sha256"] != plan_sha
            or start["inventory_sha256"] != inventory["receipt_sha256"]
            or start["removal_revision"] != revision
        ):
            raise ProgramOwnershipConflict("Program removal history identity changed")
        names = [
            row[0]
            for row in db.execute(
                "SELECT name FROM records WHERE name LIKE ? ORDER BY name", (root + "/events/%",)
            )
        ]
        event_directory = store.bundle / root / "events"
        quarantine = store.bundle / root / "quarantine"
        _directory_identity(event_directory)
        _directory_identity(quarantine)
        if {path.name for path in event_directory.iterdir()} != {Path(name).name for name in names}:
            anomaly = True
        if any(quarantine.iterdir()):
            anomaly = True
        previous = start["receipt_sha256"]
        for sequence, name in enumerate(names, 1):
            if name != root + f"/events/{sequence:06d}.json":
                raise ProgramOwnershipConflict("Program removal event sequence changed")
            event = store.read(name, db)
            path = event["entry"]["path"]
            if (
                event["operation_id"] != operation_id
                or event["sequence"] != sequence
                or event["previous_sha256"] != previous
                or path not in rows
                or not _equal(event["entry"], rows[path])
            ):
                raise ProgramOwnershipConflict("Program removal event changed")
            if event["outcome"] == "removed":
                if path in removed:
                    raise ProgramOwnershipConflict("Program deletion was counted twice")
                removed.add(path)
            elif event["outcome"] != "failed":
                raise ProgramOwnershipConflict("Unknown program removal event outcome")
            previous = event["receipt_sha256"]
        if state == "completed":
            result = store.read(root + "/result.json", db)
            if (
                result["operation_id"] != operation_id
                or result["events"] != len(names)
                or result["event_head_sha256"] != previous
                or result["inventory_sha256"] != inventory["receipt_sha256"]
                or result["plan_sha256"] != plan_sha
            ):
                raise ProgramOwnershipConflict("Program removal completion changed")
            if result["state"] not in {"removed", "partial", "unknown"}:
                raise ProgramOwnershipConflict("Unknown removal completion state")
            last_state = result["state"]
            chain = result["receipt_sha256"]
        elif state == "pending":
            incomplete = True
            chain = previous
        else:
            raise ProgramOwnershipConflict("Unknown program operation state")
        revision += 1
    # A filesystem receipt which never committed is evidence of an unknown window,
    # not permission to infer a successful deletion or silently replay the call.
    parent = store.bundle / REMOVALS
    if _present(parent):
        _directory_identity(parent)
        ids = {row[0] for row in operations}
        for child in parent.iterdir():
            _identity(child.name)
            _directory_identity(child)
            if child.name not in ids:
                incomplete, anomaly = True, True
    return {
        "removed": removed,
        "incomplete": incomplete,
        "revision": revision,
        "chain": chain,
        "last_state": last_state,
        "anomaly": anomaly,
    }


def _inspect(store: _Store, release: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    claim = _claim(store, release)
    inventory = store.read(OWNERSHIP)
    if (
        inventory["claim_sha256"] != claim["receipt_sha256"]
        or not _equal(inventory["release"], claim["release"])
        or inventory["program_root"] != str(store.bundle / ".venv")
    ):
        raise ProgramOwnershipConflict("Program inventory identity changed")
    raw = _read(store.bundle / "installation.json")
    if _sha(raw) != inventory["installation_sha256"] or len(raw) != inventory["installation_bytes"]:
        raise ProgramOwnershipConflict("Original installation receipt changed")
    # A history is one read-only SQLite snapshot. Each event still has to
    # match its separately verified current file and the previous event hash.
    with store.db() as db:
        revision = db.execute("PRAGMA data_version").fetchone()
        history = _history(store, inventory, db)
        # WAL permits an external writer to commit during a read transaction.
        # Leave the snapshot to observe that change on this same pinned connection.
        db.rollback()
        if db.execute("PRAGMA data_version").fetchone() != revision:
            raise ProgramOwnershipConflict("Maintenance database changed during history replay")
    expected = {row["path"]: row for row in inventory["entries"]}
    current = {row["path"]: row for row in _scan(store.bundle)}
    removed = history["removed"]
    unknown = set(current) - (set(expected) - removed)
    missing = set(expected) - removed - set(current)
    changed = {
        name for name in set(expected) & set(current) if not _equal(expected[name], current[name])
    }
    if unknown or changed:
        state, reason = "invalid", "program_bytes_or_inventory_changed"
    elif (
        missing or history["incomplete"] or history["anomaly"] or history["last_state"] == "unknown"
    ):
        state, reason = "unknown", "unrecorded_missing_or_interrupted_removal"
    elif not current:
        state, reason = "removed", None
    elif removed or history["last_state"] == "partial":
        state, reason = "partial", "verified_remaining_programs"
    else:
        state, reason = "installed", None
    nondirs = [row for row in current.values() if row["kind"] != "directory"]
    result = {
        "state": state,
        "can_remove": state in {"installed", "partial"},
        "reason": reason,
        "inventory_sha256": inventory["receipt_sha256"],
        "remaining_files": len(nondirs),
        "remaining_bytes": sum(row["bytes"] for row in nondirs),
        "removed_files": sum(expected[name]["kind"] != "directory" for name in removed),
        "unknown_files": len(unknown | changed | missing),
        "remaining_directories": sum(row["kind"] == "directory" for row in current.values()),
        "program_root": str(store.bundle / ".venv"),
        "scope": "installed_environment_only",
        "retained": list(_RETAINED),
        "ready_for_user_acceptance": False,
    }
    private = {"inventory": inventory, "history": history, "current": current}
    return result, private


def program_status(bundle: Path, release: dict[str, Any]) -> dict[str, Any]:
    bundle = _path(bundle)
    result: dict[str, Any] = {
        "state": "unsupported",
        "can_remove": False,
        "reason": "trusted_fresh_inventory_unavailable",
        "inventory_sha256": None,
        "remaining_files": None,
        "remaining_bytes": None,
        "removed_files": 0,
        "unknown_files": 0,
        "program_root": str(bundle / ".venv"),
        "scope": "installed_environment_only",
        "retained": list(_RETAINED),
        "ready_for_user_acceptance": False,
    }
    try:
        with _directories(bundle):
            if not any(_present(bundle / name) for name in (CLAIM, OWNERSHIP, DATABASE, LOCK)):
                return result
            if not _present(bundle / OWNERSHIP):
                return result
            with _locked(bundle):
                result, _ = _inspect(_Store(bundle), release)
                return result
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return {
            **result,
            "state": "invalid",
            "can_remove": False,
            "reason": "ownership_or_current_bytes_unverified",
        }


def _plan(store: _Store, release: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    status, private = _inspect(store, release)
    if not status["can_remove"]:
        raise ProgramOwnershipConflict("Program state does not permit a new removal plan")
    history = private["history"]
    state_sha = _sha(
        _canonical(
            {
                "current": list(private["current"].values()),
                "removed": sorted(history["removed"]),
                "head": history["chain"],
            }
        )
    )
    value = {
        "schema_version": 1,
        "release_id": release["release_id"],
        "code_id": release["code_id"],
        "program_root": status["program_root"],
        "remaining_files": status["remaining_files"],
        "remaining_bytes": status["remaining_bytes"],
        "remaining_directories": status["remaining_directories"],
        "inventory_sha256": status["inventory_sha256"],
        "state_sha256": state_sha,
        "removal_revision": history["revision"],
        "scope": "installed_environment_only",
        "retained": list(_RETAINED),
        "ready_for_user_acceptance": False,
    }
    return {**value, "plan_sha256": _sha(_canonical(value))}, private


def plan_program_removal(bundle: Path, release: dict[str, Any]) -> dict[str, Any]:
    bundle = _path(bundle)
    with _locked(bundle):
        plan, _ = _plan(_Store(bundle), release)
        return plan


def _rename_no_replace(source_fd: int, source: str, target_fd: int, target: str) -> None:
    library = ctypes.CDLL(None, use_errno=True)
    rename = getattr(library, "renameat2", None)
    if rename is None:
        raise ValueError("Safe private quarantine rename is unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(source_fd, os.fsencode(source), target_fd, os.fsencode(target), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _remove_entry(bundle: Path, entry: dict[str, Any], quarantine: Path) -> None:
    """Remove only the captured object, never a replacement at the public path."""
    path = bundle / entry["path"]
    with _directories(path.parent) as parent:
        if not _equal(_entry(path, entry["path"], allow_alias=True), entry):
            raise ProgramOwnershipConflict("Program entry changed before removal")
        if os.name == "nt":
            api = _Windows()
            directory = entry["kind"] == "directory"
            handle = api.open(path, directory=directory, delete=True)
            try:
                actual = api.facts(handle, directory=directory)
                if not directory:
                    digest, size = api.digest(handle, actual["bytes"])
                    actual["sha256"] = digest
                    if size != actual["bytes"]:
                        raise ProgramOwnershipConflict(
                            "Program changed while opening delete handle"
                        )
                if not _equal(
                    actual,
                    {key: value for key, value in entry.items() if key not in {"path", "kind"}},
                ):
                    raise ProgramOwnershipConflict("Delete handle is not the owned program object")
                api.dispose(handle)
            finally:
                api.close(handle)
            if _present(path):
                raise ProgramOwnershipConflict(
                    "Deleted program path was replaced or remains pending"
                )
            return
        with _directories(quarantine) as target:
            name = uuid4().hex
            _rename_no_replace(parent["handle"], path.name, target["handle"], name)
            held = quarantine / name
            try:
                # The alias is now elsewhere: verify lstat/readlink, without traversal.
                if entry["kind"] == "symlink":
                    info = held.lstat()
                    actual = {**entry, "identity": _posix_id(info), "target": os.readlink(held)}
                    if not stat.S_ISLNK(info.st_mode) or not _equal(actual, entry):
                        raise ProgramOwnershipConflict("Quarantined alias changed")
                else:
                    actual = _entry(held, entry["path"])
                    if not _equal(actual, entry):
                        raise ProgramOwnershipConflict("Quarantined object is not the owned object")
                if entry["kind"] == "directory":
                    os.rmdir(name, dir_fd=target["handle"])
                else:
                    os.unlink(name, dir_fd=target["handle"])
            except BaseException:
                # Restore only without replacing anything. Otherwise retain unknown
                # bytes in the private quarantine and record the actual failed step.
                try:
                    _rename_no_replace(target["handle"], name, parent["handle"], path.name)
                except OSError:
                    pass
                raise


def _error(exc: BaseException) -> str:
    if isinstance(exc, ProgramOwnershipConflict):
        return "program_identity_changed"
    if getattr(exc, "winerror", None) in {32, 33}:
        return "sharing_violation"
    if getattr(exc, "errno", None) in {errno.EACCES, errno.EPERM}:
        return "access_denied"
    if isinstance(exc, FileNotFoundError):
        return "program_path_missing"
    if isinstance(exc, ValueError):
        return "program_contract_rejected"
    return "program_io_error"


def remove_programs(
    bundle: Path, release: dict[str, Any], *, expected_plan: dict[str, Any], operation_id: str
) -> dict[str, Any]:
    bundle, operation_id = _path(bundle), _identity(operation_id)
    with _locked(bundle):
        store = _Store(bundle)
        with store.db() as db:
            previous = db.execute(
                "SELECT plan_sha,state FROM operations WHERE id=?", (operation_id,)
            ).fetchone()
        root = f"{REMOVALS}/{operation_id}"
        if previous is not None:
            if previous[0] != expected_plan.get("plan_sha256"):
                raise ProgramOwnershipConflict("Removal operation was reused with another plan")
            start = store.read(root + "/started.json")
            if not _equal(start["plan"], expected_plan):
                raise ProgramOwnershipConflict("Removal operation parameters changed")
            _inspect(store, release)
            if previous[1] != "completed":
                raise ProgramOwnershipConflict("Interrupted removal is not automatically replayed")
            return store.read(root + "/result.json")
        plan, private = _plan(store, release)
        if not _equal(plan, expected_plan):
            raise ProgramOwnershipConflict("Program removal plan is stale")
        if plan["removal_revision"] >= MAX_PROGRAM_OPERATIONS:
            raise ValueError("Program removal operation budget exceeded")
        if not _present(bundle / REMOVALS):
            _mkdir(bundle / REMOVALS)
        directory = bundle / root
        _mkdir(directory)
        _mkdir(directory / "events")
        _mkdir(directory / "quarantine")
        start = _sealed(
            {
                "schema_version": 1,
                "kind": "program_removal_started",
                "operation_id": operation_id,
                "plan": plan,
                "plan_sha256": plan["plan_sha256"],
                "inventory_sha256": plan["inventory_sha256"],
                "removal_revision": plan["removal_revision"],
                "ready_for_user_acceptance": False,
            }
        )
        with store.db(write=True) as db:
            store.save(root + "/started.json", start, db)
            db.execute(
                "INSERT INTO operations VALUES (?,?,?)",
                (operation_id, plan["plan_sha256"], "pending"),
            )
        entries = list(private["current"].values())
        order = sorted(
            (row for row in entries if row["kind"] != "directory"), key=lambda row: row["path"]
        )
        order += sorted(
            (row for row in entries if row["kind"] == "directory"),
            key=lambda row: (-row["path"].count("/"), row["path"]),
        )
        chain, count, removed_count, error = start["receipt_sha256"], 0, 0, None
        for sequence, entry in enumerate(order, 1):
            outcome = "removed"
            try:
                _remove_entry(bundle, entry, directory / "quarantine")
            except (OSError, ValueError) as exc:
                outcome, error = "failed", _error(exc)
            event = _sealed(
                {
                    "schema_version": 1,
                    "kind": "program_removal_entry",
                    "operation_id": operation_id,
                    "sequence": sequence,
                    "previous_sha256": chain,
                    "entry": entry,
                    "outcome": outcome,
                    "error_code": error,
                    "ready_for_user_acceptance": False,
                }
            )
            # A crash after removal and before this commit remains unknown. Never
            # reconstruct a success from an absent path on a later launch.
            store.save(root + f"/events/{sequence:06d}.json", event)
            chain, count = event["receipt_sha256"], sequence
            if outcome == "removed" and entry["kind"] != "directory":
                removed_count += 1
            if outcome == "failed":
                break
        # The operation is deliberately still pending while inspecting. Determine
        # actual remaining entries, without using pending as an inferred success.
        try:
            status, current = _inspect(store, release)
            history = current["history"]
            expected = {row["path"] for row in current["inventory"]["entries"]}
            names = set(current["current"])
            known = expected - history["removed"]
            clean = names == known and status["state"] != "invalid" and not history["anomaly"]
            state = ("removed" if not names else "partial") if clean else "unknown"
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            # The actual failed entry event is retained even if a replacement
            # now prevents a complete inventory. Unknown quantities stay null.
            state = "unknown"
            error = error or _error(exc)
            previous_rows = {row["path"]: row for row in private["inventory"]["entries"]}
            total_removed = removed_count + sum(
                previous_rows[name]["kind"] != "directory" for name in private["history"]["removed"]
            )
            status = {
                "removed_files": total_removed,
                "remaining_files": None,
                "remaining_bytes": None,
            }
        value = _sealed(
            {
                "schema_version": 1,
                "kind": "program_removal_result",
                "state": state,
                "operation_id": operation_id,
                "plan_sha256": plan["plan_sha256"],
                "inventory_sha256": plan["inventory_sha256"],
                "removed_files": removed_count,
                "total_removed_files": status["removed_files"],
                "remaining_files": status["remaining_files"],
                "remaining_bytes": status["remaining_bytes"],
                "error_code": error,
                "events": count,
                "event_head_sha256": chain,
                "scope": "installed_environment_only",
                "retained": list(_RETAINED),
                "ready_for_user_acceptance": False,
            }
        )
        with store.db(write=True) as db:
            store.save(root + "/result.json", value, db)
            db.execute("UPDATE operations SET state='completed' WHERE id=?", (operation_id,))
        return value
