"""Bounded immutable authored maps inside the leased Workbench workspace.

The Workbench owner database excludes a second writer process. This lock covers
HTTP readers, quota checks and publication in that process. Directory/file
identities are checked again before publishing or admitting saved bytes.
"""

import ctypes
import hashlib
import os
import re
import stat
import threading
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from .catalog import canonical_json
from .map_pack import MAX_MAP_PACK_BYTES, MapPack, parse_map_pack

MAX_WORKSPACE_MAP_FILES = 32
MAX_WORKSPACE_MAP_BYTES = 4 * 1024 * 1024
MAX_MAP_COMMIT_BYTES = 256
MAP_SELECTION_PREFIX = "workspace-"
_FILE = re.compile(r"([0-9a-f]{64})\.json\Z")
_SELECTION = re.compile(r"workspace-([0-9a-f]{64})\Z")


class WorkspaceMapConflict(ValueError):
    """The owned library is unavailable, changed or at capacity."""


class WorkspaceMapUnconfirmed(WorkspaceMapConflict):
    """A receipt moved, but the actual committed bytes could not be confirmed."""


class _CommitMismatch(WorkspaceMapConflict):
    """Stable saved bytes do not form a valid completed map."""


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _file_identity(info: os.stat_result) -> tuple[int, ...]:
    return (*_identity(info), info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns)


def _stamp(info: os.stat_result) -> tuple[int | float | None, ...]:
    return (
        *_file_identity(info),
        info.st_ctime_ns,
        getattr(info, "st_birthtime_ns", None),
        getattr(info, "st_birthtime", None),
    )


def _same_file_across_apis(left: os.stat_result, right: os.stat_result) -> bool:
    # Windows path stat may expose creation time as ctime while fd stat exposes
    # change time. Each API's complete before/after stamp still includes ctime.
    # Only digest-named JSON is read here, so executable suffix mode synthesis
    # does not apply (unlike the separately scoped Windows program installer).
    return _file_identity(left) == _file_identity(right) and all(
        not hasattr(left, field)
        or not hasattr(right, field)
        or getattr(left, field) == getattr(right, field)
        for field in ("st_birthtime_ns", "st_birthtime")
    )


def _not_link(info: os.stat_result) -> bool:
    return not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400


def _regular(info: os.stat_result) -> bool:
    return _not_link(info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _entry(pack: MapPack) -> dict[str, Any]:
    return {
        "selection_id": MAP_SELECTION_PREFIX + pack.content_sha256,
        "pack_id": pack.id,
        "version": pack.version,
        "content_sha256": pack.content_sha256,
        "map_ids": list(pack.map_ids),
        "scope": "synthetic_fixture",
    }


def _commit_name(digest: str) -> str:
    return ".committed-" + digest + ".json"


def _commit_bytes(pack: MapPack, raw: bytes) -> bytes:
    return canonical_json(
        {
            "schema_version": 1,
            "content_sha256": pack.content_sha256,
            "map_sha256": hashlib.sha256(raw).hexdigest(),
            "map_bytes": len(raw),
        }
    ).encode("utf-8")


@dataclass
class WorkspaceMapSnapshot:
    packs: dict[str, MapPack]
    public: dict[str, Any]


@dataclass
class _DirectoryAccess:
    path: Path
    descriptor: int | None
    commit_state: Literal["pending", "unconfirmed", "committed"] = "pending"

    def stat(self, name: str) -> os.stat_result:
        if self.descriptor is None:
            return (self.path / name).lstat()
        return os.stat(name, dir_fd=self.descriptor, follow_symlinks=False)

    def create_stage(self) -> tuple[int, str]:
        name = ".pending-" + uuid4().hex
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        if self.descriptor is None:
            return os.open(self.path / name, flags, 0o600), name
        return os.open(name, flags | getattr(os, "O_NOFOLLOW"), 0o600, dir_fd=self.descriptor), name

    def rename(self, source: str, target: str) -> None:
        """Move an entry atomically without replacing any destination object."""
        if self.descriptor is None:
            # Windows rename rejects an existing target, including an empty file.
            os.rename(self.path / source, self.path / target)
            return
        library = ctypes.CDLL(None, use_errno=True)
        rename = getattr(library, "renameat2", None)
        if rename is None:
            raise WorkspaceMapConflict("当前文件系统不支持安全的拒覆盖发布。")
        rename.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        rename.restype = ctypes.c_int
        if rename(self.descriptor, os.fsencode(source), self.descriptor, os.fsencode(target), 1):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))


@contextmanager
def _hold_windows_directory(path: Path) -> Iterator[None]:
    """Keep this component from being renamed while paths below it are used."""
    before = path.lstat()
    if not _not_link(before) or not stat.S_ISDIR(before.st_mode):
        raise WorkspaceMapConflict("地图路径不能经过链接或重解析点。")
    kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    create.restype = ctypes.c_void_p
    close = kernel.CloseHandle
    close.argtypes, close.restype = [ctypes.c_void_p], ctypes.c_int
    # FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES participates in delete-sharing
    # checks; metadata-only access does not (Microsoft MS-FSA 2.1.5.1.2.1).
    # Share read/write but not DELETE to forbid rename. OPEN_REPARSE_POINT avoids
    # following a replaced component; recheck its identity after the hold.
    handle = create(str(path), 0x81, 0x3, None, 3, 0x02000000 | 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value or handle is None:
        raise WorkspaceMapConflict("无法保持工作区目录身份，地图未保存。")
    try:
        after = path.lstat()
        if not _not_link(after) or _identity(before) != _identity(after):
            raise WorkspaceMapConflict("保持目录期间路径已改变。")
        yield
    finally:
        if not close(handle):
            raise OSError("无法关闭工作区目录句柄。")


class WorkspaceMaps:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.directory = workspace / "map-library"
        self._workspace_identity = _identity(workspace.lstat())
        self._directory_identity: tuple[int, int] | None = None
        self.lock = threading.RLock()

    def _guard(self, *, create: bool = False) -> bool:
        info = self.workspace.lstat()
        if (
            not _not_link(info)
            or not stat.S_ISDIR(info.st_mode)
            or _identity(info) != self._workspace_identity
            or self.workspace.resolve(strict=True) != self.workspace
        ):
            raise WorkspaceMapConflict("工作区目录已改变，地图未保存。")
        try:
            info = self.directory.lstat()
        except FileNotFoundError:
            if self._directory_identity is not None:
                raise WorkspaceMapConflict("已打开的地图目录已消失。") from None
            if not create:
                return False
            self.directory.mkdir(exist_ok=True)
            info = self.directory.lstat()
        if not _not_link(info) or not stat.S_ISDIR(info.st_mode):
            raise WorkspaceMapConflict("地图目录不能是链接、重解析点或其他文件。")
        identity = _identity(info)
        if self._directory_identity is not None and identity != self._directory_identity:
            raise WorkspaceMapConflict("已打开的地图目录已被替换。")
        self._directory_identity = identity
        return True

    def _inventory(self) -> dict[str, os.stat_result]:
        if not self._guard():
            return {}
        result: dict[str, os.stat_result] = {}
        total = 0
        with os.scandir(self.directory) as entries:
            for entry in entries:
                if len(result) >= MAX_WORKSPACE_MAP_FILES:
                    raise WorkspaceMapConflict("工作区地图目录超过 32 个文件的容量。")
                # Windows DirEntry.stat caches zero inode/device/link counts.
                # Read the actual entry without following a substituted link.
                info = (self.directory / entry.name).lstat()
                if not _regular(info):
                    raise WorkspaceMapConflict("地图目录包含链接、共享硬链接或非普通文件。")
                if info.st_size > MAX_MAP_PACK_BYTES:
                    raise WorkspaceMapConflict("地图目录包含超过 128 KiB 的文件。")
                total += info.st_size
                if total > MAX_WORKSPACE_MAP_BYTES:
                    raise WorkspaceMapConflict("工作区地图目录超过 4 MiB 的容量。")
                result[entry.name] = info
        self._guard()
        return result

    @contextmanager
    def _publication_directory(self) -> Iterator[_DirectoryAccess]:
        """Pin the actual destination before any mkdir or stage byte is written."""
        with ExitStack() as held:
            if os.name == "nt":
                # Hold each ancestor too: replacing an ancestor must not redirect
                # the path after the immediate parent was checked.
                for path in (*reversed(self.workspace.parents), self.workspace):
                    held.enter_context(_hold_windows_directory(path))
                self._guard(create=True)
                held.enter_context(_hold_windows_directory(self.directory))
                self._guard()
                yield _DirectoryAccess(self.directory, None)
            else:
                # These POSIX protections are required; do not supply fallback flags.
                flags = os.O_RDONLY | getattr(os, "O_DIRECTORY") | getattr(os, "O_NOFOLLOW")
                root = os.open(self.workspace, flags)
                held.callback(os.close, root)
                if _identity(os.fstat(root)) != self._workspace_identity:
                    raise WorkspaceMapConflict("工作区目录已改变。")
                exists = self._guard()
                if not exists:
                    os.mkdir("map-library", 0o700, dir_fd=root)
                directory = os.open("map-library", flags, dir_fd=root)
                held.callback(os.close, directory)
                self._guard()
                if _identity(os.fstat(directory)) != self._directory_identity:
                    raise WorkspaceMapConflict("地图目录已改变。")
                yield _DirectoryAccess(self.directory, directory)

    def _read_bytes(self, name: str, expected: os.stat_result, maximum: int) -> bytes:
        if not _regular(expected) or expected.st_size > maximum:
            raise _CommitMismatch("保存的地图文件不符合类型或大小限制。")
        self._guard()
        path = self.directory / name
        with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as stream:
            before = os.fstat(stream.fileno())
            if not _regular(before) or not _same_file_across_apis(expected, before):
                raise WorkspaceMapConflict("读取地图前文件已改变。")
            raw = stream.read(maximum + 1)
            after = os.fstat(stream.fileno())
        self._guard()
        current = path.lstat()
        if (
            not _regular(current)
            or len(raw) != expected.st_size
            or _stamp(before) != _stamp(after)
            or _stamp(expected) != _stamp(current)
        ):
            raise WorkspaceMapConflict("读取地图时文件已改变。")
        return raw

    def _read(self, name: str, expected: os.stat_result) -> MapPack:
        match = _FILE.fullmatch(name)
        if match is None:
            raise ValueError("invalid saved map filename")
        raw = self._read_bytes(name, expected, MAX_MAP_PACK_BYTES)
        try:
            pack = parse_map_pack(raw)
        except ValueError as exc:
            raise _CommitMismatch("保存的地图内容未通过校验。") from exc
        if pack.content_sha256 != match[1] or raw != canonical_json(pack.to_dict()).encode("utf-8"):
            raise _CommitMismatch("地图内容与已保存版本的身份不符。")
        return pack

    def _read_committed(self, name: str, inventory: dict[str, os.stat_result]) -> MapPack:
        pack = self._read(name, inventory[name])
        receipt = _commit_name(pack.content_sha256)
        if receipt not in inventory:
            raise _CommitMismatch("该地图尚未完成保存，原文件已保留。")
        actual = self._read_bytes(receipt, inventory[receipt], MAX_MAP_COMMIT_BYTES)
        raw = canonical_json(pack.to_dict()).encode("utf-8")
        if actual != _commit_bytes(pack, raw):
            raise _CommitMismatch("地图保存凭据与内容不一致，原文件已保留。")
        self._guard()
        if _stamp((self.directory / name).lstat()) != _stamp(inventory[name]):
            raise WorkspaceMapConflict("核对地图保存凭据时内容已改变。")
        return pack

    def snapshot(self) -> WorkspaceMapSnapshot:
        with self.lock:
            packs: dict[str, MapPack] = {}
            unavailable = []
            problem = None
            try:
                inventory = self._inventory()
                for name in sorted(inventory):
                    match = _FILE.fullmatch(name)
                    if match is None:
                        # Incomplete stages/unknown files occupy quota but are never choices.
                        continue
                    identity = MAP_SELECTION_PREFIX + match[1]
                    try:
                        packs[identity] = self._read_committed(name, inventory)
                    except (OSError, ValueError):
                        unavailable.append(
                            {
                                "selection_id": identity,
                                "reason": "保存的地图缺失、改变或未通过校验。",
                            }
                        )
                self._guard()
            except (OSError, ValueError):
                packs.clear()
                problem = "工作区地图目录不可用；请保留原文件并检查目录或容量。"
            return WorkspaceMapSnapshot(
                packs,
                {
                    "scope": "synthetic_fixture",
                    "entries": [_entry(pack) for pack in packs.values()],
                    "unavailable": unavailable,
                    "problem": problem,
                    "limits": {
                        "files": MAX_WORKSPACE_MAP_FILES,
                        "total_bytes": MAX_WORKSPACE_MAP_BYTES,
                        "map_bytes": MAX_MAP_PACK_BYTES,
                    },
                },
            )

    def get(self, selection: str) -> MapPack:
        match = _SELECTION.fullmatch(selection)
        if match is None:
            raise KeyError(selection)
        with self.lock:
            try:
                inventory = self._inventory()
                name = match[1] + ".json"
                if name not in inventory:
                    raise KeyError(selection)
                return self._read_committed(name, inventory)
            except OSError as exc:
                raise WorkspaceMapConflict("保存的地图已改变或无法读取。") from exc

    @staticmethod
    def _write_stage(directory: _DirectoryAccess, raw: bytes) -> tuple[str, tuple[int, int]]:
        descriptor, name = directory.create_stage()
        with os.fdopen(descriptor, "wb") as stream:
            identity = _identity(os.fstat(stream.fileno()))
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        return name, identity

    def _verify_stage(
        self, directory: _DirectoryAccess, name: str, identity: tuple[int, int], raw: bytes
    ) -> None:
        info = directory.stat(name)
        if not _regular(info) or _identity(info) != identity:
            raise WorkspaceMapConflict("暂存地图文件已改变，原文件已保留。")
        if self._read_bytes(name, info, len(raw)) != raw:
            raise WorkspaceMapConflict("暂存地图字节已改变，原文件已保留。")

    def _publish(self, raw: bytes, pack: MapPack, directory: _DirectoryAccess) -> None:
        self._guard()
        receipt = _commit_bytes(pack, raw)
        if len(receipt) > MAX_MAP_COMMIT_BYTES:
            raise WorkspaceMapConflict("地图保存凭据超过大小限制。")
        stage, identity = self._write_stage(directory, raw)
        receipt_stage, receipt_identity = self._write_stage(directory, receipt)
        target = pack.content_sha256 + ".json"
        published = False
        try:
            self._verify_stage(directory, stage, identity, raw)
            self._verify_stage(directory, receipt_stage, receipt_identity, receipt)
            directory.rename(stage, target)
            published = True
            self._verify_stage(directory, target, identity, raw)
            if self._read(target, directory.stat(target)) != pack:
                raise WorkspaceMapConflict("发布后的地图内容与提交不一致。")
            self._verify_stage(directory, receipt_stage, receipt_identity, receipt)
            self._guard()
            # Only the actual valid pair is a committed map. A successful rename
            # alone is insufficient if its source name was externally replaced.
            directory.commit_state = "unconfirmed"
            try:
                directory.rename(receipt_stage, _commit_name(pack.content_sha256))
            except OSError as exc:
                # The operation may have taken effect before reporting an I/O
                # error. Preserve both locations; never roll back a possible commit.
                raise WorkspaceMapUnconfirmed(
                    "地图保存结果未确认；请保留工作区，重新打开后核对已保存版本，不要重复保存。"
                ) from exc
            try:
                actual = self._read_committed(
                    target,
                    {
                        target: directory.stat(target),
                        _commit_name(pack.content_sha256): directory.stat(
                            _commit_name(pack.content_sha256)
                        ),
                    },
                )
                if actual != pack:
                    raise _CommitMismatch("实际保存的地图与提交不一致。")
            except _CommitMismatch:
                directory.commit_state = "pending"
                raise
            except (OSError, ValueError) as exc:
                raise WorkspaceMapUnconfirmed(
                    "地图保存结果未确认；请保留工作区，重新打开后核对已保存版本，不要重复保存。"
                ) from exc
            directory.commit_state = "committed"
        except BaseException:
            if published and directory.commit_state == "pending":
                try:
                    directory.rename(target, ".pending-failed-" + uuid4().hex)
                except (OSError, ValueError):
                    # Even if retention fails, raw without its commit receipt
                    # remains unselectable after restart. Never unlink a path.
                    pass
            raise

    def save(self, data: bytes) -> dict[str, Any]:
        # Parse the actual upload before touching storage, including duplicate keys.
        pack = parse_map_pack(data)
        raw = canonical_json(pack.to_dict()).encode("utf-8")
        receipt = _commit_bytes(pack, raw)
        response = {**_entry(pack), "created": False, "manifest": pack.manifest()}
        with self.lock:
            directory: _DirectoryAccess | None = None
            try:
                with self._publication_directory() as directory:
                    inventory = self._inventory()
                    name = pack.content_sha256 + ".json"
                    created = name not in inventory
                    response["created"] = created
                    if not created:
                        if self._read_committed(name, inventory) != pack:
                            raise WorkspaceMapConflict("已存在的地图版本不一致，不能覆盖。")
                        directory.commit_state = "committed"
                    else:
                        if _commit_name(pack.content_sha256) in inventory:
                            raise WorkspaceMapConflict("保存凭据已有对应名称，原文件已保留。")
                        if (
                            len(inventory) + 2 > MAX_WORKSPACE_MAP_FILES
                            or sum(info.st_size for info in inventory.values())
                            + len(raw)
                            + len(receipt)
                            > MAX_WORKSPACE_MAP_BYTES
                        ):
                            raise WorkspaceMapConflict(
                                "地图目录已满（最多 32 个文件、4 MiB），未保存新图。"
                            )
                        self._publish(raw, pack, directory)
                return response
            except OSError as exc:
                if directory is not None and directory.commit_state == "committed":
                    return {
                        **response,
                        "storage_warning": (
                            "地图版本已保存，但关闭存储时出现异常；"
                            "请保留工作区并正常关闭后重新打开。"
                        ),
                    }
                if directory is not None and directory.commit_state == "unconfirmed":
                    raise WorkspaceMapUnconfirmed(
                        "地图保存结果未确认；请保留工作区，重新打开后核对已保存版本，不要重复保存。"
                    ) from exc
                raise WorkspaceMapConflict("地图未保存：工作区存储不可用或空间不足。") from exc
