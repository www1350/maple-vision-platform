"""Bounded immutable authored maps inside the leased Workbench workspace.

The Workbench owner database excludes a second writer process. This lock covers
HTTP readers, quota checks and publication in that process. Directory/file
identities are checked again before publishing or admitting saved bytes.
"""

import ctypes
import os
import re
import stat
import threading
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from .catalog import canonical_json
from .map_pack import MAX_MAP_PACK_BYTES, MapPack, parse_map_pack

MAX_WORKSPACE_MAP_FILES = 32
MAX_WORKSPACE_MAP_BYTES = 4 * 1024 * 1024
MAP_SELECTION_PREFIX = "workspace-"
_FILE = re.compile(r"([0-9a-f]{64})\.json\Z")
_SELECTION = re.compile(r"workspace-([0-9a-f]{64})\Z")


class WorkspaceMapConflict(ValueError):
    """The owned library is unavailable, changed or at capacity."""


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


@dataclass
class WorkspaceMapSnapshot:
    packs: dict[str, MapPack]
    public: dict[str, Any]


@dataclass
class _DirectoryAccess:
    path: Path
    descriptor: int | None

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

    def link(self, source: str, target: str) -> None:
        if self.descriptor is None:
            os.link(self.path / source, self.path / target, follow_symlinks=False)
        else:
            os.link(
                source,
                target,
                src_dir_fd=self.descriptor,
                dst_dir_fd=self.descriptor,
                follow_symlinks=False,
            )

    def unlink(self, name: str) -> None:
        if self.descriptor is None:
            (self.path / name).unlink()
        else:
            os.unlink(name, dir_fd=self.descriptor)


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
        close(handle)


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

    def _read(self, name: str, expected: os.stat_result) -> MapPack:
        match = _FILE.fullmatch(name)
        if match is None:
            raise ValueError("invalid saved map filename")
        self._guard()
        path = self.directory / name
        with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as stream:
            before = os.fstat(stream.fileno())
            if not _regular(before) or not _same_file_across_apis(expected, before):
                raise WorkspaceMapConflict("读取地图前文件已改变。")
            raw = stream.read(MAX_MAP_PACK_BYTES + 1)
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
        pack = parse_map_pack(raw)
        if pack.content_sha256 != match[1]:
            raise WorkspaceMapConflict("地图内容与已保存版本的身份不符。")
        return pack

    def snapshot(self) -> WorkspaceMapSnapshot:
        with self.lock:
            packs: dict[str, MapPack] = {}
            unavailable = []
            problem = None
            try:
                inventory = self._inventory()
                for name, info in sorted(inventory.items()):
                    match = _FILE.fullmatch(name)
                    if match is None:
                        # Incomplete stages/unknown files occupy quota but are never choices.
                        continue
                    identity = MAP_SELECTION_PREFIX + match[1]
                    try:
                        packs[identity] = self._read(name, info)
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
                return self._read(name, inventory[name])
            except OSError as exc:
                raise WorkspaceMapConflict("保存的地图已改变或无法读取。") from exc

    def _remove_owned(
        self, directory: _DirectoryAccess, name: str, identity: tuple[int, int]
    ) -> None:
        try:
            info = directory.stat(name)
            if _not_link(info) and stat.S_ISREG(info.st_mode) and _identity(info) == identity:
                directory.unlink(name)
        except (OSError, ValueError):
            # Do not touch a replacement path. Residual stages cannot be selected.
            pass

    def _publish(self, raw: bytes, pack: MapPack, directory: _DirectoryAccess) -> None:
        self._guard()
        descriptor, stage = directory.create_stage()
        identity = _identity(os.fstat(descriptor))
        target = pack.content_sha256 + ".json"
        published_identity = None
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            self._guard()
            info = directory.stat(stage)
            if not _regular(info) or _identity(info) != identity:
                raise WorkspaceMapConflict("暂存地图文件已改变。")
            # Create-only publication cannot replace a prior version, even on collision.
            directory.link(stage, target)
            published_identity = identity
            target_info = directory.stat(target)
            stage_info = directory.stat(stage)
            if (
                _identity(target_info) != identity
                or _identity(stage_info) != identity
                or not _not_link(target_info)
                or not _not_link(stage_info)
            ):
                raise WorkspaceMapConflict("发布时暂存地图被替换，未登记新版本。")
            self._remove_owned(directory, stage, identity)
            self._guard()
            if self._read(target, directory.stat(target)) != pack:
                raise WorkspaceMapConflict("发布后的地图内容与提交不一致。")
        except BaseException:
            if published_identity is not None:
                self._remove_owned(directory, target, published_identity)
            raise
        finally:
            self._remove_owned(directory, stage, identity)

    def save(self, data: bytes) -> dict[str, Any]:
        # Parse the actual upload before touching storage, including duplicate keys.
        pack = parse_map_pack(data)
        raw = canonical_json(pack.to_dict()).encode("utf-8")
        with self.lock:
            try:
                with self._publication_directory() as directory:
                    inventory = self._inventory()
                    name = pack.content_sha256 + ".json"
                    created = name not in inventory
                    if not created:
                        if self._read(name, inventory[name]) != pack:
                            raise WorkspaceMapConflict("已存在的地图版本不一致，不能覆盖。")
                    else:
                        if (
                            len(inventory) >= MAX_WORKSPACE_MAP_FILES
                            or sum(info.st_size for info in inventory.values()) + len(raw)
                            > MAX_WORKSPACE_MAP_BYTES
                        ):
                            raise WorkspaceMapConflict(
                                "地图目录已满（最多 32 个文件、4 MiB），未保存新图。"
                            )
                        self._publish(raw, pack, directory)
                return {**_entry(pack), "created": created, "manifest": pack.manifest()}
            except OSError as exc:
                raise WorkspaceMapConflict("地图未保存：工作区存储不可用或空间不足。") from exc
