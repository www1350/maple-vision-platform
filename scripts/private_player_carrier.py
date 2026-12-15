"""Fixed-location, offline engineering carrier launcher (standard library only).

The externally published carrier ZIP identity is the trust boundary. This file
does not authenticate a replaced interpreter, launcher or entire distribution.
All application helpers are loaded from the complete approved bundle's captured
bytes, after verification; application/dependency wheels are never imported here.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.abc
import importlib.util
import io
import json
import os
import re
import stat
import sys
import unicodedata
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

MAX_FILE = 256 * 1024 * 1024
MAX_TOTAL = 768 * 1024 * 1024
MAX_FILES = 18000
MAX_JSON = 8 * 1024 * 1024
MANIFEST = "carrier-manifest.json"
LOCATION = "carrier-location.json"
ENTRY = "打开 Maple Vision.cmd"
LAUNCHER = "launch.py"
APP_ZIP = "materials/application.zip"
APP = "application"
RUNTIME = "runtime"
MATERIALS = "materials/runtime"
WHEELHOUSE = "wheelhouse"
SCOPE = "fixed_location_offline_private_player_carrier_v1"
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_GIT = re.compile(r"[0-9a-f]{40}\Z")
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "123456789¹²³"
}
HELPERS = (
    "preview_common",
    "manager_dependencies",
    "manager_private_installation",
    "manager_storage",
    "manager_programs",
    "manager_legacy",
    "manager_runtime",
    "version_manager",
    "manager_ui",
)


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def json_object(raw: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "材料 JSON 含重复字段。")
            result[key] = value
        return result

    value = json.loads(
        raw,
        object_pairs_hook=unique,
        parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("材料 JSON 含非有限值。")),
    )
    require(isinstance(value, dict), "材料 JSON 必须是对象。")
    return value


def record(raw: bytes) -> dict:
    return {
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "git_blob": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
    }


def relative(name: object) -> str:
    require(isinstance(name, str) and bool(name), "材料路径不能为空。")
    path = PurePosixPath(name)
    require(
        bool(path.parts)
        and not path.is_absolute()
        and str(path) == name
        and "\\" not in name
        and ":" not in name
        and unicodedata.normalize("NFC", name) == name
        and all(
            part not in {".", ".."}
            and not part.endswith((".", " "))
            and part.split(".", 1)[0].rstrip(" ").upper() not in _RESERVED
            and not any(ord(char) < 32 or char in '<>"|?*' for char in part)
            for part in path.parts
        ),
        "材料路径含别名、保留名称或不安全字符。",
    )
    return name


def plain(path: Path, *, missing: bool = False) -> Path:
    path = Path(path).absolute()
    require(".." not in path.parts and "\0" not in str(path), "路径含父目录跳转或 NUL。")
    for item in reversed((path, *path.parents)):
        try:
            info = item.lstat()
        except FileNotFoundError:
            require(missing, "缺少必要的材料或目录：" + str(item))
            continue
        require(
            not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
            "路径不能经过链接或重解析点：" + str(item),
        )
        require(
            stat.S_ISDIR(info.st_mode)
            if item != path
            else stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
            "路径必须是普通目录或单链接文件：" + str(item),
        )
    return path


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
    )


def _stamp(info):
    return (
        *_identity(info),
        info.st_ctime_ns,
        getattr(info, "st_birthtime_ns", None),
        getattr(info, "st_birthtime", None),
    )


def _same_file(path, before, held):
    identity = _identity(before)
    if (
        os.name == "nt"
        and path.name.lower().endswith((".exe", ".bat", ".cmd", ".com"))
        and stat.S_ISREG(before.st_mode)
        and stat.S_ISREG(held.st_mode)
        and before.st_mode & 0o111 == 0o111
        and held.st_mode & 0o111 == 0
    ):
        identity = (*identity[:2], before.st_mode & ~0o111, *identity[3:])
    return identity == _identity(held) and all(
        not hasattr(before, key)
        or not hasattr(held, key)
        or getattr(before, key) == getattr(held, key)
        for key in ("st_birthtime_ns", "st_birthtime")
    )


def read(path: Path, limit: int = MAX_FILE) -> bytes:
    path = plain(path)
    before = path.lstat()
    require(
        stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size <= limit,
        "材料必须是有界的单链接普通文件：" + str(path),
    )
    with path.open("rb") as stream:
        held = os.fstat(stream.fileno())
        require(_same_file(path, before, held), "材料在打开时已替换。")
        raw = stream.read(before.st_size + 1)
        require(_stamp(os.fstat(stream.fileno())) == _stamp(held), "材料在读取时已改变。")
    require(
        _stamp(plain(path).lstat()) == _stamp(before) and len(raw) == before.st_size,
        "材料路径或长度在读取时已改变。",
    )
    return raw


def write_new(path: Path, raw: bytes) -> None:
    plain(path.parent)
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(read(path, max(len(raw), 1)) == raw, "新文件写入后复读不一致。")


def directory_identity(path: Path) -> dict:
    info = plain(path).lstat()
    require(stat.S_ISDIR(info.st_mode), "要求普通目录。")
    return {"device": info.st_dev, "inode": info.st_ino}


def parent_directories(names) -> list[str]:
    directories = set()
    for name in names:
        relative(name)
        directories.update(
            str(parent) for parent in PurePosixPath(name).parents if str(parent) != "."
        )
    return sorted(directories)


def inventory(root: Path, *, omit: frozenset[str] = frozenset()) -> tuple[dict, list[str]]:
    root = plain(root)
    root_identity = directory_identity(root)
    files, directories, aliases, total = {}, [], set(), 0
    pending = [root]
    while pending:
        parent = plain(pending.pop())
        for path in sorted(parent.iterdir()):
            name = relative(path.relative_to(root).as_posix())
            require(name.casefold() not in aliases, "材料树含大小写路径别名。")
            aliases.add(name.casefold())
            require(len(aliases) <= MAX_FILES * 2, "材料树超过路径数上限。")
            info = plain(path).lstat()
            if stat.S_ISDIR(info.st_mode):
                directories.append(name)
                pending.append(path)
            elif name not in omit:
                files[name] = record(read(path))
                total += files[name]["bytes"]
                require(
                    len(files) <= MAX_FILES and total <= MAX_TOTAL, "材料树超过字节或文件数上限。"
                )
    require(directory_identity(root) == root_identity, "材料根目录在读取时已替换。")
    return dict(sorted(files.items())), sorted(directories)


def archive_members(raw: bytes, *, maximum_files: int, maximum_bytes: int) -> dict[str, bytes]:
    payload, aliases, total = {}, set(), 0
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        require(1 <= len(archive.infolist()) <= maximum_files, "ZIP 成员数量超限。")
        for item in archive.infolist():
            name = relative(item.filename)
            require(
                item.orig_filename == item.filename
                and not item.is_dir()
                and name.casefold() not in aliases
                and stat.S_IFMT(item.external_attr >> 16) in {0, stat.S_IFREG}
                and not item.flag_bits & 1
                and item.compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED},
                "ZIP 原名、类型或路径别名无效。",
            )
            aliases.add(name.casefold())
            total += item.file_size
            require(item.file_size <= MAX_FILE and total <= maximum_bytes, "ZIP 展开字节超限。")
            content = archive.read(item)
            require(len(content) == item.file_size, "ZIP 长度与真实内容不一致。")
            payload[name] = content
    all_paths = [*payload, *parent_directories(payload)]
    require(len({name.casefold() for name in all_paths}) == len(all_paths), "ZIP 目录含路径别名。")
    return payload


def application_payload(raw: bytes, manifest_sha256: str) -> tuple[dict, dict[str, bytes]]:
    payload = archive_members(raw, maximum_files=129, maximum_bytes=MAX_FILE)
    manifest_raw = payload.get("manifest.json", b"")
    require(hashlib.sha256(manifest_raw).hexdigest() == manifest_sha256, "原应用清单身份不匹配。")
    manifest = json_object(manifest_raw)
    rows = manifest.get("files")
    require(isinstance(rows, list) and len(rows) == len(payload) - 1, "原应用完整清单不匹配。")
    names = set()
    for row in rows:
        require(
            isinstance(row, dict) and set(row) == {"path", "bytes", "sha256"},
            "原应用文件记录无效。",
        )
        name = relative(row["path"])
        require(
            name in payload and name not in names and name != "manifest.json",
            "原应用路径重复或缺失。",
        )
        names.add(name)
        require(
            type(row["bytes"]) is int
            and row["bytes"] == len(payload[name])
            and hashlib.sha256(payload[name]).hexdigest() == row["sha256"],
            "原应用文件字节不匹配：" + name,
        )
    require(names == set(payload) - {"manifest.json"}, "原应用含未登记文件。")
    require(all(name + ".py" in names for name in HELPERS), "缺少完整私有版本管理模块。")
    require(
        manifest.get("package", {}).get("version") == "0.16.0"
        and canonical(manifest.get("private_offline_installation"))
        == canonical(
            {
                "schema_version": 1,
                "mode": "explicit_private_runtime_offline",
                "runtime_candidate": "private-cpython-3.12.16-windows-amd64-v1",
                "dependency_materials_schema": 1,
                "automatic_network_fallback": False,
            }
        ),
        "本载体只接受完整 0.16.0 私有离线应用合同。",
    )
    return manifest, payload


class _CapturedModules(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, root, sources):
        self.root, self.sources = root, sources

    def find_spec(self, fullname, path=None, target=None):
        if fullname in HELPERS:
            return importlib.util.spec_from_file_location(
                fullname, self.root / (fullname + ".py"), loader=self
            )
        return None

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        # Compile the exact bytes that were validated, not a fresh import read.
        raw = self.sources[module.__name__ + ".py"]
        exec(compile(raw, module.__file__, "exec", dont_inherit=True), module.__dict__)


@contextmanager
def manager_modules(root: Path, payload: dict[str, bytes]):
    require(not any(name in sys.modules for name in HELPERS), "管理模块在完整材料核验前已被加载。")
    finder = _CapturedModules(root, payload)
    before_path, before_meta = list(sys.path), list(sys.meta_path)
    sys.meta_path.insert(0, finder)
    try:
        modules = {name: importlib.import_module(name) for name in HELPERS}
        require(
            all(
                Path(value.__file__).absolute() == root / (name + ".py")
                for name, value in modules.items()
            ),
            "管理模块来源偏离完整应用目录。",
        )
        yield modules
    finally:
        sys.path[:] = before_path
        sys.meta_path[:] = before_meta
        for name in HELPERS:
            sys.modules.pop(name, None)


def command_bytes(manifest_sha256: str) -> bytes:
    require(
        isinstance(manifest_sha256, str) and _SHA.fullmatch(manifest_sha256), "缺少批准的载体摘要。"
    )
    return (
        "@echo off\r\n"
        "setlocal DisableDelayedExpansion\r\n"
        "chcp 65001 >nul\r\n"
        "set TCL_LIBRARY=\r\nset TK_LIBRARY=\r\nset PYTHONHOME=\r\nset PYTHONPATH=\r\n"
        "set __PYVENV_LAUNCHER__=\r\nset VIRTUAL_ENV=\r\n"
        'set "PATH=%SystemRoot%\\System32;%SystemRoot%"\r\n'
        '"%~dp0runtime\\python.exe" -I -B -X utf8 "%~dp0launch.py" --manifest-sha256 '
        + manifest_sha256
        + '\r\nset "MAPLE_CARRIER_EXIT=%ERRORLEVEL%"\r\n'
        + 'if not "%MAPLE_CARRIER_EXIT%"=="0" (\r\n'
        + "  echo 无法打开 Maple Vision。材料与数据已保留；请保留此错误窗口。\r\n"
        + "  pause\r\n)\r\nexit /b %MAPLE_CARRIER_EXIT%\r\n"
    ).encode("utf-8")


def validate_manifest(raw: bytes, expected_sha256: str) -> dict:
    require(
        isinstance(expected_sha256, str) and _SHA.fullmatch(expected_sha256),
        "必须明确批准载体清单摘要。",
    )
    require(hashlib.sha256(raw).hexdigest() == expected_sha256, "载体清单已改变。")
    manifest = json_object(raw)
    require(
        set(manifest)
        == {
            "schema_version",
            "scope",
            "components",
            "files",
            "directories",
            "file_count",
            "total_bytes",
            "product_qualified",
            "ready_for_user_acceptance",
            "clean_machine_verified",
        }
        and type(manifest["schema_version"]) is int
        and manifest["schema_version"] == 1
        and manifest["scope"] == SCOPE
        and all(
            manifest[key] is False
            for key in ("product_qualified", "ready_for_user_acceptance", "clean_machine_verified")
        ),
        "载体合同或工程范围无效。",
    )
    files = manifest["files"]
    require(isinstance(files, dict) and 1 <= len(files) <= MAX_FILES, "载体完整文件清单无效。")
    for name, value in files.items():
        relative(name)
        require(
            name not in {MANIFEST, ENTRY, LOCATION}
            and isinstance(value, dict)
            and set(value) == {"bytes", "sha256", "git_blob"}
            and type(value["bytes"]) is int
            and 0 <= value["bytes"] <= MAX_FILE
            and isinstance(value["sha256"], str)
            and _SHA.fullmatch(value["sha256"])
            and isinstance(value["git_blob"], str)
            and _GIT.fullmatch(value["git_blob"]),
            "载体文件记录无效。",
        )
    require(
        {
            LAUNCHER,
            APP_ZIP,
            "说明.txt",
            f"{APP}/manifest.json",
            f"{WHEELHOUSE}/wheelhouse.json",
            f"{RUNTIME}/python.exe",
            f"{MATERIALS}/runtime-manifest.json",
            f"{MATERIALS}/runtime-reuse-lock.json",
            f"{MATERIALS}/runtime-source-lock.json",
        }
        <= files.keys()
        and type(manifest["file_count"]) is int
        and manifest["file_count"] == len(files)
        and type(manifest["total_bytes"]) is int
        and manifest["total_bytes"] == sum(row["bytes"] for row in files.values()) <= MAX_TOTAL
        and manifest["directories"] == parent_directories(files),
        "载体缺少固定材料或完整统计。",
    )
    components = manifest["components"]
    paths = {
        "application_zip": APP_ZIP,
        "application_manifest": f"{APP}/manifest.json",
        "wheelhouse_manifest": f"{WHEELHOUSE}/wheelhouse.json",
        "runtime_manifest": f"{MATERIALS}/runtime-manifest.json",
        "runtime_reuse_lock": f"{MATERIALS}/runtime-reuse-lock.json",
        "runtime_source_lock": f"{MATERIALS}/runtime-source-lock.json",
    }
    require(
        isinstance(components, dict)
        and set(components) == set(paths)
        and all(
            canonical(components[key]) == canonical({"path": path, **files[path]})
            for key, path in paths.items()
        ),
        "载体材料身份与批准清单不一致。",
    )
    return manifest


def verify_carrier(
    root: Path, expected_sha256: str, *, state: Path | None = None
) -> tuple[dict, dict[str, bytes]]:
    root = plain(root)
    before = directory_identity(root)
    raw_manifest = read(root / MANIFEST, MAX_JSON)
    manifest = validate_manifest(raw_manifest, expected_sha256)
    if state is not None:
        check_location(root, state, expected_sha256)
    else:
        require(not (root / LOCATION).exists(), "已绑定位置的载体不能当作新的未启动候选。")
    files, directories = inventory(root, omit=frozenset({LOCATION}))
    expected = {
        **manifest["files"],
        MANIFEST: record(raw_manifest),
        ENTRY: record(command_bytes(expected_sha256)),
    }
    require(
        files == expected and directories == manifest["directories"],
        "载体有缺失、改变或额外文件／目录。",
    )
    application_raw = read(root / APP_ZIP)
    require(record(application_raw) == files[APP_ZIP], "原应用 ZIP 在完整核验后已改变。")
    _, payload = application_payload(
        application_raw, manifest["components"]["application_manifest"]["sha256"]
    )
    require(
        {name[len(APP) + 1 :]: value for name, value in files.items() if name.startswith(APP + "/")}
        == {name: record(raw) for name, raw in payload.items()},
        "启动模块不等于完整原应用 ZIP。",
    )
    require(
        read(root / MANIFEST, MAX_JSON) == raw_manifest and directory_identity(root) == before,
        "载体在核验时已替换。",
    )
    return manifest, payload


def state_paths(
    carrier: Path, manifest_sha256: str, local_appdata: str | None
) -> tuple[Path, Path]:
    require(bool(local_appdata), "本机 LOCALAPPDATA 不可用，不能选择其他数据位置。")
    local = Path(local_appdata)
    require(
        local.is_absolute() and ".." not in local.parts, "LOCALAPPDATA 必须是明确的本机绝对路径。"
    )
    local = plain(local)
    require(local.is_dir(), "LOCALAPPDATA 必须是普通目录。")
    if os.name == "nt":
        require(
            re.fullmatch(r"[A-Za-z]:", local.drive) is not None, "此候选仅支持本地 DOS 盘数据目录。"
        )
    require(_SHA.fullmatch(manifest_sha256) is not None, "载体身份无效。")
    base = plain(local / "MapleVision" / "private-carrier-v1", missing=True)
    carrier = plain(carrier)
    require(
        not base.is_relative_to(carrier) and not carrier.is_relative_to(base),
        "数据与协调目录必须和整个载体分离。",
    )
    return base / manifest_sha256, base / (manifest_sha256 + ".lock")


@contextmanager
def held_launch_lock(path: Path):
    path = plain(path, missing=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    plain(path.parent)
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        try:
            require(read(path, 1) == b"1", "启动锁身份无效；保留原文件，不能接管。")
            descriptor = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
        except (PermissionError, BlockingIOError) as error:
            # Windows byte-range locks can reject the preliminary read itself.
            # Do not interpret that as a stale lock or remove/recreate the file.
            raise ValueError(
                "启动锁正被占用或不可读取；请保留原窗口与锁文件，不会接管。"
            ) from error
    else:
        try:
            require(os.write(descriptor, b"1") == 1, "启动锁写入不完整。")
            os.fsync(descriptor)
        except BaseException:
            os.close(descriptor)
            raise
    try:
        require(
            _same_file(path, plain(path).lstat(), os.fstat(descriptor)), "启动锁在打开时已替换。"
        )
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError("此离线载体已打开，或无法独占启动锁；不会接管已有进程。") from error
        require(
            _same_file(path, plain(path).lstat(), os.fstat(descriptor)), "持有的启动锁路径已替换。"
        )
        yield
    finally:
        os.close(descriptor)


def location_record(carrier: Path, state: Path, manifest_sha256: str) -> dict:
    carrier, state = plain(carrier), plain(state, missing=True)
    require(
        not state.is_relative_to(carrier) and not carrier.is_relative_to(state),
        "状态根与载体重叠。",
    )
    require(_SHA.fullmatch(manifest_sha256) is not None, "载体身份无效。")
    return {
        "schema_version": 1,
        "scope": "fixed_carrier_location_before_environment_creation",
        "carrier_manifest_sha256": manifest_sha256,
        "carrier_path": str(carrier),
        "carrier_identity": directory_identity(carrier),
        "runtime_path": str(carrier / RUNTIME),
        "runtime_identity": directory_identity(carrier / RUNTIME),
        "state_path": str(state),
        "manager_path": str(state / "manager"),
    }


def check_location(carrier: Path, state: Path, manifest_sha256: str) -> dict | None:
    expected = location_record(carrier, state, manifest_sha256)
    carrier_record, state_record = carrier / LOCATION, state / LOCATION
    has_carrier = carrier_record.exists() or carrier_record.is_symlink()
    has_state = state.exists() or state.is_symlink()
    if has_carrier or has_state:
        require(has_carrier and has_state, "位置绑定不完整；保留现场，不自动补写或接管。")
        original = read(carrier_record, 64 * 1024)
        require(
            canonical(json_object(original)) == canonical(expected)
            and read(state_record, 64 * 1024) == original
            and read(carrier_record, 64 * 1024) == original,
            "载体位置或数据绑定已改变；请保留原目录，不能移动后继续使用。",
        )
        require(
            set(item.name for item in state.iterdir()) <= {LOCATION, "manager"},
            "独立状态根包含未知内容。",
        )
        return expected
    return None


def bind_location(carrier: Path, state: Path, manifest_sha256: str) -> dict:
    existing = check_location(carrier, state, manifest_sha256)
    if existing is not None:
        return existing
    expected = location_record(carrier, state, manifest_sha256)
    carrier_record, state_record = carrier / LOCATION, state / LOCATION
    if existing is None:
        state.mkdir()
        raw = canonical(expected) + b"\n"
        write_new(state_record, raw)
        write_new(carrier_record, raw)
    return expected


def _cleanup_startup(root, service, view, original: BaseException) -> None:
    """Try only ordinary owned close; never turn failed cleanup into success."""
    try:
        controller = getattr(view, "controller", None)
        if controller is not None and controller.busy:
            # Only join this UI's own already-submitted worker. Do not cancel,
            # replay its result or stop an application to manufacture a close.
            controller.tasks._pool.shutdown(wait=True)
            controller.tasks.poll()
        if service is not None:
            service.close()
        if controller is not None:
            controller.closed = True
            controller.tasks.close()
        if view is not None and hasattr(view, "_poll_after") and hasattr(view, "progress"):
            view.dispose()
        elif root is not None:
            root.destroy()
    except BaseException as error:
        original.add_note(
            "启动清理未完成，原始错误保留：" + type(error).__name__ + ": " + str(error)
        )


def open_manager_service(manager: Path, mode, modules: dict):
    # The bundled manager creates both databases before it writes its private runtime binding.
    # Once that binding exists, a missing or empty database must not start a second history.
    marker = plain(
        manager / "runtime" / modules["manager_runtime"].PRIVATE_RUNTIME_MARKER, missing=True
    )
    if marker.exists():
        for name in ("manager.sqlite", "manager-runtime.sqlite"):
            path = plain(manager / name, missing=True)
            require(
                path.is_file() and path.stat().st_size > 0,
                f"原管理数据库 {name} 缺失或为空。请保留当前数据目录，从备份恢复后再打开。",
            )
    return modules["version_manager"].VersionManager(manager, private_installation=mode)


def open_manager(
    carrier: Path, state: Path, manifest: dict, modules: dict, manifest_sha256: str
) -> None:
    private, dependencies = modules["manager_private_installation"], modules["manager_dependencies"]
    runtime = private.bind_private_runtime(
        carrier / RUNTIME,
        manifest_path=carrier / MATERIALS / "runtime-manifest.json",
        expected_manifest_sha256=manifest["components"]["runtime_manifest"]["sha256"],
    )
    source = dependencies.verify_dependency_source(
        carrier / WHEELHOUSE,
        bundle=carrier / APP,
        target=dependencies.WindowsCP312Target("3.12.16"),
        expected_manifest_sha256=manifest["components"]["wheelhouse_manifest"]["sha256"],
    )
    mode = private.PrivateInstallation(runtime=runtime, dependency_sources=(source,))
    import tkinter as tk
    from tkinter import ttk

    require(
        record(read(carrier / MANIFEST, MAX_JSON))["sha256"] == manifest_sha256,
        "载体清单在绑定位置前已改变。",
    )
    bind_location(carrier, state, manifest_sha256)
    root, service, view = None, None, None
    try:
        service = open_manager_service(state / "manager", mode, modules)
        root = tk.Tk()
        root.withdraw()
        window_type = modules["manager_ui"].VersionManagerWindow
        view = window_type.__new__(window_type)
        window_type.__init__(view, root, service)
        root.title("Maple Vision · 离线工程预览")
        view.choose_button.configure(
            text="审查内置离线安装",
            command=lambda: view.controller.prepare_import(carrier / APP_ZIP),
        )
        ttk.Label(
            root,
            text=(
                "本机工程预览 · 仅自有合成练习，统一用户验收尚未开放。\n"
                "载体位置已固定；数据单独保留。安装、启动和旧数据导入均需在界面明确确认。"
            ),
            padding=(20, 8),
            wraplength=800,
        ).grid(row=1, column=0, sticky="ew")
        root.deiconify()
        root.mainloop()
        require(
            view.controller.closed and view._disposed and not view.controller.busy,
            "界面没有完成正常关闭。",
        )
    except BaseException as error:
        _cleanup_startup(root, service, view, error)
        raise


def startup_error(error: BaseException) -> None:
    message = "无法打开 Maple Vision 离线工程预览。\n\n" + str(error)[:4096]
    message += "\n\n材料与数据已保留。不会寻找系统 Python、联网补齐依赖或恢复旧任务。"
    print(message, file=sys.stderr)
    for note in getattr(error, "__notes__", ()):
        print(note, file=sys.stderr)
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "Maple Vision · 启动失败", 0x10)
        except (AttributeError, OSError):
            pass


def restricted_environment(environ: dict[str, str]) -> dict[str, str]:
    allowed = {
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "COMSPEC",
        "USERNAME",
    }
    result = {key: value for key, value in environ.items() if key.upper() in allowed}
    system = next((value for key, value in result.items() if key.upper() == "SYSTEMROOT"), None)
    require(bool(system), "Windows SystemRoot 不可用。")
    require(Path(system).is_absolute(), "Windows SystemRoot 必须是绝对路径。")
    result["PATH"] = str(Path(system) / "System32") + os.pathsep + str(system)
    result["PYTHONUTF8"] = "1"
    result["PYTHONDONTWRITEBYTECODE"] = "1"
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        require(os.name == "nt", "此入口只支持 Windows；本机不执行或模拟私有 Windows 运行时。")
        carrier = plain(Path(__file__).absolute().parent)
        require(
            re.fullmatch(r"[A-Za-z]:", carrier.drive) is not None, "此候选须位于本地 DOS 盘目录。"
        )
        state, lock = state_paths(carrier, args.manifest_sha256, os.environ.get("LOCALAPPDATA"))
        check_location(carrier, state, args.manifest_sha256)
        environment = restricted_environment(dict(os.environ))
        os.environ.clear()
        os.environ.update(environment)
        with held_launch_lock(lock):
            print("正在核对完整离线材料。请保留当前固定目录，等待管理界面打开。", flush=True)
            manifest, payload = verify_carrier(carrier, args.manifest_sha256, state=state)
            with manager_modules(carrier / APP, payload) as modules:
                checked = modules["preview_common"].verify_bundle(carrier / APP)
                require(
                    canonical(checked) == canonical(json_object(payload["manifest.json"])),
                    "完整应用核验结果改变。",
                )
                open_manager(carrier, state, manifest, modules, args.manifest_sha256)
                print("管理界面已正常关闭，正在复核保留的离线材料。", flush=True)
                verify_carrier(carrier, args.manifest_sha256, state=state)
        return 0
    except Exception as error:
        startup_error(error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
