"""Qualify a relocated private Windows runtime; never claim clean-machine D01.

Invoke with that runtime's absolute python.exe and -I -B. The frozen application
helpers are used only for their real owned-process protocol, not as an installed
application qualification. Reports and disposable negative inputs stay outside
the candidate. No original runtime file may change, including bytecode caches.
"""

from __future__ import annotations

import _imp
import argparse
import ctypes
import hashlib
import importlib
import importlib.machinery
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any
from uuid import uuid4

EXPECTED_VERSION = "3.12.16"
MAX_FILES = 100_000
MAX_BYTES = 4 * 1024**3
MAX_MESSAGE = 128 * 1024
MODULES = (
    "encodings",
    "ssl",
    "_ssl",
    "sqlite3",
    "_sqlite3",
    "ctypes",
    "_ctypes",
    "bz2",
    "_bz2",
    "lzma",
    "_lzma",
    "zlib",
    "ensurepip",
    "venv",
    "pip",
    "tkinter",
    "_tkinter",
)
FILE_MODULES = tuple(name for name in MODULES if name != "zlib")
CPYTHON_SOURCE = {
    "repository": "python/cpython",
    "commit": "2c2462afc5d978d31f3d073001fc202d269917ff",
    "tree": "651657f50f69ae28523382065aeee39e4cf465eb",
    "version": EXPECTED_VERSION,
}
ZLIB_SOURCE = {
    "directory": "zlib-1.3.1",
    "repository": "python/cpython-source-deps",
    "commit": "4dc98e1909830e2bdc2a9cc2236e3c5d5037335b",
    "tree": "7a0132f74b8152a3c8cab5cdaaac42234181d5b5",
}
BUILD_MATERIAL_HASHES = {
    "upstream_materials_sha256",
    "toolchain_materials_sha256",
    "compiled_source_report_sha256",
    "input_files_sha256",
    "compiled_files_sha256",
}
HELPERS = ("manager_runtime.py", "manager_programs.py", "manager_storage.py", "preview_common.py")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def write_json(path: Path, value: Any) -> None:
    with path.open("xb") as stream:
        stream.write(canonical(value) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        while raw := stream.read(1024 * 1024):
            value.update(raw)
    return value.hexdigest()


def absolute(path: Path) -> Path:
    require(".." not in path.parts, "Parent traversal is not a supported probe path")
    return path.absolute()


def plain(path: Path, *, directory: bool) -> os.stat_result:
    info = path.lstat()
    require(
        not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
        "Probe paths cannot cross links or reparse points: " + str(path),
    )
    require(
        stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode),
        "Probe path has the wrong kind: " + str(path),
    )
    if not directory:
        require(info.st_nlink == 1, "Probe files cannot be hard linked: " + str(path))
    return info


def directory(path: Path) -> Path:
    path = absolute(path)
    for parent in (*reversed(path.parents), path):
        plain(parent, directory=True)
    return path


def within(path: Path, roots: list[Path]) -> bool:
    return any(path == root or path.is_relative_to(root) for root in roots)


def checked_location(value: object, roots: list[Path], forbidden: list[Path]) -> Path:
    require(isinstance(value, str) and bool(value), "Missing runtime provenance path")
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts, "Non-absolute runtime provenance")
    require(within(path, roots), "Runtime borrowed a path outside its private roots: " + str(path))
    require(not within(path, forbidden), "Runtime used a forbidden build/stage path: " + str(path))
    return path


def inventory(root: Path) -> dict[str, Any]:
    root = directory(root)
    files, directories, names, total = [], [], set(), 0
    pending = [root]
    while pending:
        parent = pending.pop()
        plain(parent, directory=True)
        for path in sorted(parent.iterdir()):
            name = path.relative_to(root).as_posix()
            require(name.casefold() not in names, "Case-colliding runtime paths")
            names.add(name.casefold())
            require(len(names) <= MAX_FILES, "Runtime inventory file budget exceeded")
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                plain(path, directory=True)
                directories.append(name)
                pending.append(path)
                continue
            before = plain(path, directory=False)
            total += before.st_size
            require(total <= MAX_BYTES, "Runtime inventory byte budget exceeded")
            sha256 = digest(path)
            after = plain(path, directory=False)
            require(
                (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns),
                "Runtime file changed while hashing: " + name,
            )
            files.append(
                {
                    "path": name,
                    "bytes": before.st_size,
                    "mtime_ns": before.st_mtime_ns,
                    "sha256": sha256,
                }
            )
    value = {
        "files": sorted(files, key=lambda row: row["path"]),
        "directories": sorted(directories),
        "total_bytes": total,
    }
    return {**value, "inventory_sha256": hashlib.sha256(canonical(value)).hexdigest()}


def inventory_changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    old, new = ({row["path"]: row for row in item["files"]} for item in (before, after))
    return {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "changed": sorted(name for name in old.keys() & new.keys() if old[name] != new[name]),
        "directories_changed": before["directories"] != after["directories"],
    }


def material_json(path: Path, *, limit: int) -> tuple[dict[str, Any], str]:
    """Read bounded external evidence without accepting duplicate fields or links."""
    path = absolute(path)
    directory(path.parent)
    before = plain(path, directory=False)
    require(before.st_size <= limit, "Runtime material evidence exceeds its budget")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            require(key not in result, "Duplicate runtime material field")
            result[key] = value
        return result

    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        raw = stream.read(limit + 1)
        after_open = os.fstat(stream.fileno())
    after = plain(path, directory=False)
    require(
        len(raw) == before.st_size <= limit
        and len(
            {
                (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns)
                for item in (before, opened, after_open, after)
            }
        )
        == 1,
        "Runtime material evidence changed during its read",
    )
    value = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(value, dict), "Runtime material evidence must be an object")
    return value, hashlib.sha256(raw).hexdigest()


def bind_runtime_materials(
    runtime: Path,
    baseline: dict[str, Any],
    *,
    manifest_path: Path,
    lock_path: Path,
) -> dict[str, Any]:
    require(
        not within(absolute(manifest_path), [runtime])
        and not within(absolute(lock_path), [runtime]),
        "Runtime material evidence must remain outside the candidate",
    )
    manifest, manifest_sha256 = material_json(manifest_path, limit=16 * 1024**2)
    lock, lock_sha256 = material_json(lock_path, limit=128 * 1024)
    require(
        type(manifest.get("schema_version")) is int
        and manifest["schema_version"] == 1
        and manifest.get("scope") == "engineering_runtime_candidate_only"
        and manifest.get("candidate_id") == "private-cpython-3.12.16-windows-amd64-v1"
        and manifest.get("ready_for_user_acceptance") is False
        and manifest.get("qualification_report_is_external") is True,
        "Unexpected frozen runtime manifest",
    )
    require(
        manifest.get("materials_lock_sha256") == lock_sha256,
        "Frozen runtime manifest does not bind the actual material-lock bytes",
    )
    source = lock.get("source")
    require(
        isinstance(source, dict)
        and all(source.get(key) == val for key, val in CPYTHON_SOURCE.items()),
        "Built-in zlib requires the exact qualified CPython source",
    )
    dependencies = lock.get("externals")
    require(isinstance(dependencies, list), "Missing locked runtime dependencies")
    zlib = [
        item
        for item in dependencies
        if isinstance(item, dict) and item.get("directory") == ZLIB_SOURCE["directory"]
    ]
    require(zlib == [ZLIB_SOURCE], "Built-in zlib requires its exact locked source dependency")
    materials = manifest.get("build_materials")
    require(
        isinstance(materials, dict)
        and set(materials) == BUILD_MATERIAL_HASHES
        and all(
            isinstance(val, str) and re.fullmatch(r"[0-9a-f]{64}", val)
            for val in materials.values()
        ),
        "Frozen runtime omitted its actual build-material bindings",
    )
    declared = manifest.get("runtime")
    require(isinstance(declared, dict), "Missing frozen runtime inventory")
    files = declared.get("files")
    require(isinstance(files, dict), "Missing frozen runtime files")
    actual = {row["path"]: row for row in baseline["files"]}
    require(set(files) == set(actual), "Runtime paths differ from the frozen manifest")
    require(
        declared.get("files_sha256") == hashlib.sha256(canonical(files)).hexdigest(),
        "Frozen runtime file-index digest differs",
    )
    for name, row in files.items():
        require(
            isinstance(row, dict)
            and type(row.get("size")) is int
            and row["size"] == actual[name]["bytes"]
            and row.get("sha256") == actual[name]["sha256"],
            "Actual runtime bytes differ from the frozen manifest: " + name,
        )
    require("python312.dll" in actual, "Frozen runtime lacks its required Python core DLL")
    core = actual["python312.dll"]
    return {
        "runtime_manifest_sha256": manifest_sha256,
        "materials_lock_sha256": lock_sha256,
        "cpython_source": source,
        "zlib_source": zlib[0],
        "build_materials": materials,
        "runtime_files_sha256": declared["files_sha256"],
        "runtime_inventory_sha256": baseline["inventory_sha256"],
        "python_core": {
            "name": "python312.dll",
            "path": str(runtime / "python312.dll"),
            "bytes": core["bytes"],
            "sha256": core["sha256"],
        },
    }


def restricted_environment() -> dict[str, str]:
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
    result = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    system = next((value for key, value in result.items() if key.upper() == "SYSTEMROOT"), None)
    require(bool(system), "Windows SystemRoot is unavailable")
    result["PATH"] = str(Path(system) / "System32") + os.pathsep + str(system)
    result["PYTHONUTF8"] = "1"
    result["PYTHONDONTWRITEBYTECODE"] = "1"
    return result


def identity() -> dict[str, Any]:
    return {
        "pid": os.getpid(),
        "python": str(Path(sys.executable).absolute()),
        "base_executable": str(Path(sys._base_executable).absolute()),
        "prefix": str(Path(sys.prefix).absolute()),
        "base_prefix": str(Path(sys.base_prefix).absolute()),
        "version": ".".join(map(str, sys.version_info[:3])),
        "pointer_bits": struct.calcsize("P") * 8,
        "os_name": os.name,
        "isolated": sys.flags.isolated,
        "no_bytecode": sys.flags.dont_write_bytecode,
        "sys_path": list(sys.path),
    }


def validate_identity(
    value: dict[str, Any],
    *,
    pid: int,
    python: Path,
    prefix: Path,
    runtime: Path,
    version: str,
    forbidden: list[Path],
) -> None:
    require(
        type(value.get("pid")) is int and value["pid"] == pid, "Worker is not the held Popen PID"
    )
    for field, expected in (
        ("python", python),
        ("prefix", prefix),
        ("base_prefix", runtime),
        ("base_executable", runtime / "python.exe"),
    ):
        require(
            isinstance(value.get(field), str) and Path(value[field]) == expected,
            "Worker runtime identity differs: " + field,
        )
    require(
        value.get("version") == version and value.get("os_name") == "nt", "Wrong Windows runtime"
    )
    for field, expected in (("pointer_bits", 64), ("isolated", 1), ("no_bytecode", 1)):
        require(
            type(value.get(field)) is int and value[field] == expected,
            "Wrong runtime flag: " + field,
        )
    paths = value.get("sys_path")
    require(isinstance(paths, list) and bool(paths), "Worker omitted its import search path")
    for path in paths:
        checked_location(path, [runtime, prefix], forbidden)


def loaded_modules() -> list[dict[str, str]]:
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.K32EnumProcessModules.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HMODULE),
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel.K32EnumProcessModules.restype = wintypes.BOOL
    kernel.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    kernel.GetModuleFileNameW.restype = wintypes.DWORD
    modules = (wintypes.HMODULE * 2048)()
    needed = wintypes.DWORD()
    require(
        bool(
            kernel.K32EnumProcessModules(
                kernel.GetCurrentProcess(), modules, ctypes.sizeof(modules), ctypes.byref(needed)
            )
        ),
        "Cannot enumerate actual loaded runtime DLLs",
    )
    require(needed.value <= ctypes.sizeof(modules), "Loaded module enumeration exceeded its budget")
    result = []
    for handle in modules[: needed.value // ctypes.sizeof(wintypes.HMODULE)]:
        buffer = ctypes.create_unicode_buffer(32768)
        count = kernel.GetModuleFileNameW(handle, buffer, len(buffer))
        require(0 < count < len(buffer), "Cannot obtain an actual loaded DLL path")
        result.append({"name": Path(buffer.value).name, "path": buffer.value})
    return sorted(result, key=lambda row: row["path"].casefold())


def provenance(root: Any, runtime: Path) -> dict[str, Any]:
    modules = {
        name: str(Path(importlib.import_module(name).__file__).absolute()) for name in FILE_MODULES
    }
    zlib = importlib.import_module("zlib")
    spec = zlib.__spec__
    # Exercise the supplied stable ABI DLL explicitly, as ordinary stdlib imports
    # need not load this optional-but-required layout component.
    stable = ctypes.WinDLL(str(runtime / "python3.dll"))
    require(bool(stable._handle), "Stable ABI DLL did not load")
    loaded = loaded_modules()
    cores = [row for row in loaded if row["name"].lower() == "python312.dll"]
    require(len(cores) == 1, "Expected exactly one actually loaded Python core DLL")
    core = checked_location(cores[0]["path"], [runtime], [])
    directory(core.parent)
    info = plain(core, directory=False)
    # PC/config.c and pythoncore.vcxproj in the locked source build this one
    # module into python312.dll. Do not invent a __file__ for it or grant the
    # same exception to other modules with missing file provenance.
    built_in = {
        "name": zlib.__name__,
        "imp_is_builtin": _imp.is_builtin("zlib"),
        "loader_is_builtin_importer": zlib.__loader__ is importlib.machinery.BuiltinImporter,
        "spec_name": getattr(spec, "name", None),
        "origin": getattr(spec, "origin", None),
        "spec_loader_is_builtin_importer": getattr(spec, "loader", None)
        is importlib.machinery.BuiltinImporter,
        "has_location": getattr(spec, "has_location", None),
        "has_file": hasattr(zlib, "__file__"),
        "file": getattr(zlib, "__file__", None),
        "compile_version": zlib.ZLIB_VERSION,
        "runtime_version": zlib.ZLIB_RUNTIME_VERSION,
        "container": {
            "name": "python312.dll",
            "path": str(core),
            "bytes": info.st_size,
            "sha256": digest(core),
        },
    }
    return {
        "modules": modules,
        "actual_builtin_names": list(sys.builtin_module_names),
        "builtins": {"zlib": built_in},
        "loaded_modules": loaded,
        "system_root": str(Path(os.environ["SystemRoot"]).absolute()),
        "tcl_library": str(root.tk.eval("info library")),
        "tk_library": str(root.tk.eval("set tk_library")),
        "tcl_patchlevel": str(root.tk.call("info", "patchlevel")),
        "tk_patchlevel": str(root.tk.call("package", "require", "Tk")),
        "ensurepip_version": importlib.import_module("ensurepip").version(),
        "pip_version": importlib.import_module("pip").__version__,
        "ssl_version": importlib.import_module("ssl").OPENSSL_VERSION,
        "sqlite_version": importlib.import_module("sqlite3").sqlite_version,
    }


def validate_provenance(
    value: dict[str, Any],
    *,
    runtime: Path,
    prefix: Path,
    forbidden: list[Path],
    system_root: Path,
    material_binding: dict[str, Any],
) -> None:
    system_root = directory(system_root)
    require(value.get("system_root") == str(system_root), "Worker changed its Windows SystemRoot")
    modules = value.get("modules")
    require(
        isinstance(modules, dict) and set(modules) == set(FILE_MODULES),
        "Incomplete module provenance",
    )
    for name, path in modules.items():
        checked_location(path, [prefix] if name == "pip" else [runtime], forbidden)
    for field in ("tcl_library", "tk_library"):
        checked_location(value.get(field), [runtime / "tcl"], forbidden)
    require(
        value.get("tcl_patchlevel") == value.get("tk_patchlevel") == "8.6.15",
        "Unexpected Tcl/Tk patch level",
    )
    require(
        value.get("ensurepip_version") == value.get("pip_version") == "25.0.1",
        "Pip did not come from the fixed CPython bundled wheel",
    )
    loaded = value.get("loaded_modules")
    require(isinstance(loaded, list), "Missing actual DLL provenance")
    required = {
        "python312.dll",
        "python3.dll",
        "vcruntime140.dll",
        "_tkinter.pyd",
        "tcl86t.dll",
        "tk86t.dll",
    }
    names = set()
    for row in loaded:
        require(
            isinstance(row, dict) and isinstance(row.get("name"), str), "Malformed loaded module"
        )
        name = row["name"].lower()
        names.add(name)
        private_dependency = (
            name in required
            or name.endswith(".pyd")
            or name.startswith(
                (
                    "python",
                    "tcl",
                    "tk",
                    "vcruntime",
                    "msvcp140",
                    "libffi",
                    "libcrypto",
                    "libssl",
                    "zlib",
                )
            )
        )
        if name in {"msvcp_win.dll", "msvcrt.dll", "ucrtbase.dll"}:
            roots = [system_root]
        else:
            roots = [runtime] if private_dependency else [runtime, prefix, system_root]
        path = checked_location(row.get("path"), roots, forbidden)
        require(path.name.lower() == name, "Loaded module name differs from its actual path")
        directory(path.parent)
        info = path.lstat()
        # Windows system files can legitimately be hard linked into WinSxS.
        # Candidate files were separately verified by the complete inventory.
        require(
            stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
            "Loaded module is not an actual ordinary file: " + str(path),
        )
    require(required <= names, "Required private runtime DLL was not actually loaded")
    require(
        all(
            any(name.startswith(prefix) for name in names)
            for prefix in ("libcrypto", "libssl", "libffi")
        ),
        "Native dependency DLL provenance is incomplete",
    )
    builtin_names = value.get("actual_builtin_names")
    require(
        isinstance(builtin_names, list)
        and all(isinstance(name, str) and name for name in builtin_names)
        and len(builtin_names) == len(set(builtin_names))
        and "zlib" in builtin_names,
        "zlib is absent from the actual unique built-in module list",
    )
    builtins = value.get("builtins")
    require(
        isinstance(builtins, dict) and set(builtins) == {"zlib"}, "Unexpected built-in provenance"
    )
    zlib = builtins["zlib"]
    require(
        isinstance(zlib, dict)
        and zlib.get("name") == zlib.get("spec_name") == "zlib"
        and type(zlib.get("imp_is_builtin")) is int
        and zlib["imp_is_builtin"] == 1
        and zlib.get("loader_is_builtin_importer") is True
        and zlib.get("spec_loader_is_builtin_importer") is True
        and zlib.get("origin") == "built-in"
        and zlib.get("has_location") is False
        and zlib.get("has_file") is False
        and "file" in zlib
        and zlib["file"] is None,
        "zlib did not report the required actual BuiltinImporter identity",
    )
    require(
        zlib.get("compile_version") == zlib.get("runtime_version") == "1.3.1",
        "Built-in zlib compile/runtime versions differ from the fixed dependency",
    )
    core = zlib.get("container")
    require(
        isinstance(core, dict)
        and type(core.get("bytes")) is int
        and core == material_binding["python_core"],
        "Built-in zlib container differs from the frozen runtime core DLL",
    )
    cores = [row for row in loaded if row["name"].lower() == "python312.dll"]
    require(
        len(cores) == 1
        and Path(cores[0]["path"]) == Path(core["path"]) == runtime / "python312.dll",
        "Built-in zlib container is not the actual loaded candidate core DLL",
    )


def emit(configuration: dict[str, Any], event: str, **value: Any) -> None:
    raw = canonical({"token": configuration["token"], "event": event, **value})
    require(len(raw) < MAX_MESSAGE, "Worker event exceeds its private pipe budget")
    sys.stdout.write(raw.decode("utf-8") + "\n")
    sys.stdout.flush()


def worker() -> int:
    configuration = json.loads(sys.stdin.readline(MAX_MESSAGE))
    root = None
    try:
        require(os.name == "nt", "Native runtime worker requires Windows")
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.title("Maple Vision · 私有运行时验证")
        root.geometry("420x140+80+80")
        tk.Label(root, text="私有 Python / Tk 开发验证", padx=20, pady=35).pack()
        root.update()
        facts = provenance(root, Path(configuration["runtime"]))
        emit(
            configuration,
            "ready",
            identity=identity(),
            provenance=facts,
            window_visible=bool(root.winfo_viewable()),
        )
        if configuration["dialog"]:
            emit(configuration, "dialog_opening", title=configuration["dialog_title"])
            selected = filedialog.askopenfilename(parent=root, title=configuration["dialog_title"])
            root.update()
            emit(
                configuration,
                "dialog_cancelled",
                selected=selected,
                window_alive=bool(root.winfo_exists()),
                provenance=provenance(root, Path(configuration["runtime"])),
            )
        raw = sys.stdin.readline(MAX_MESSAGE)
        require(bool(raw), "Parent disconnected before an explicit stop")
        command = json.loads(raw)
        require(
            command.get("token") == configuration["token"] and command.get("action") == "stop",
            "Unexpected private lifecycle command",
        )
        emit(configuration, "response", request_id=command["request_id"], stopped=True)
        root.destroy()
        root = None
        emit(
            configuration,
            "exit",
            pid=os.getpid(),
            normal_stop_requested=True,
            parent_disconnected=False,
        )
        return 0
    except BaseException as error:
        traceback.print_exc(file=sys.stderr)
        emit(configuration, "failed", error_code=type(error).__name__, detail=str(error))
        return 1
    finally:
        if root is not None:
            root.destroy()


def cancel_owned_dialog(pid: int, title: str, timeout: float = 30) -> dict[str, Any]:
    from ctypes import wintypes

    user = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user.EnumWindows.restype = wintypes.BOOL
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.IsWindowVisible.restype = wintypes.BOOL
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user.PostMessageW.restype = wintypes.BOOL
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        matches = []

        @callback_type
        def visit(hwnd: Any, _parameter: int) -> bool:
            actual = wintypes.DWORD()
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(actual))
            if actual.value != pid or not user.IsWindowVisible(hwnd):
                return True
            text, kind = ctypes.create_unicode_buffer(1024), ctypes.create_unicode_buffer(256)
            user.GetWindowTextW(hwnd, text, len(text))
            user.GetClassNameW(hwnd, kind, len(kind))
            if text.value == title and kind.value == "#32770":
                matches.append(hwnd)
            return True

        require(bool(user.EnumWindows(visit, 0)), "Cannot enumerate the owned native file dialog")
        require(len(matches) <= 1, "Native file dialog identity is ambiguous")
        if matches:
            hwnd = matches[0]
            actual = wintypes.DWORD()
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(actual))
            require(
                actual.value == pid and user.IsWindowVisible(hwnd), "Native dialog owner changed"
            )
            require(
                bool(user.PostMessageW(hwnd, 0x0010, 0, 0)), "Cannot cancel the owned native dialog"
            )
            return {
                "pid": pid,
                "hwnd": int(hwnd),
                "class": "#32770",
                "title": title,
                "method": "WM_CLOSE_to_exact_owned_visible_native_dialog",
            }
        time.sleep(0.05)
    raise TimeoutError("The actual owned Windows native file dialog did not appear")


def run_owned(
    helper: Any,
    *,
    python: Path,
    prefix: Path,
    runtime: Path,
    output: Path,
    version: str,
    forbidden: list[Path],
    dialog: bool,
    material_binding: dict[str, Any],
) -> dict[str, Any]:
    output.mkdir()
    configuration = {
        "runtime": str(runtime),
        "dialog": dialog,
        "dialog_title": "Maple Runtime 文件选择 " + uuid4().hex,
    }
    owner = helper.OwnedProcess(
        python, Path(__file__).absolute(), configuration, output, timeout=45
    )
    completed = False
    try:
        ready = owner.wait_event("ready")
        write_json(output / "ready.json", ready)
        validate_identity(
            ready["identity"],
            pid=owner.process.pid,
            python=python,
            prefix=prefix,
            runtime=runtime,
            version=version,
            forbidden=forbidden,
        )
        validate_provenance(
            ready["provenance"],
            runtime=runtime,
            prefix=prefix,
            forbidden=forbidden,
            system_root=Path(os.environ["SystemRoot"]).absolute(),
            material_binding=material_binding,
        )
        require(ready.get("window_visible") is True, "The actual Tk window was not visible")
        dialog_result = None
        if dialog:
            opening = owner.wait_event("dialog_opening")
            require(
                opening.get("title") == configuration["dialog_title"], "Wrong native dialog title"
            )
            dialog_result = cancel_owned_dialog(owner.process.pid, configuration["dialog_title"])
            cancelled = owner.wait_event("dialog_cancelled")
            require(
                cancelled.get("selected") == "" and cancelled.get("window_alive") is True,
                "Native file dialog did not cancel without selecting a file",
            )
            dialog_result["cancelled"] = cancelled
            write_json(output / "native-dialog.json", dialog_result)
            validate_provenance(
                cancelled["provenance"],
                runtime=runtime,
                prefix=prefix,
                forbidden=forbidden,
                system_root=Path(os.environ["SystemRoot"]).absolute(),
                material_binding=material_binding,
            )
        response = owner.command("stop")
        require(response.get("stopped") is True, "Owned worker did not accept normal stop")
        exited = owner.wait_event("exit")
        require(
            type(exited.get("pid")) is int
            and exited["pid"] == owner.process.pid
            and exited.get("normal_stop_requested") is True
            and exited.get("parent_disconnected") is False,
            "Wrong owned normal-exit receipt",
        )
        code = owner.process.wait(timeout=15)
        require(code == 0, "Owned private-runtime worker did not exit successfully")
        write_json(output / "exit.json", {**exited, "exit_code": code, "held_Popen_observed": True})
        completed = True
        return {
            "identity": ready["identity"],
            "provenance": ready["provenance"],
            "held_Popen_observed": True,
            "normal_exit": True,
            "native_dialog": dialog_result,
        }
    finally:
        if completed:
            owner.finish()
        else:
            try:
                write_json(
                    output / "failure-events.json",
                    {"events": owner.events, "exit_code_before_cleanup": owner.process.poll()},
                )
            finally:
                owner.abort_failed_start()


def negative_worker() -> int:
    result = {"identity": identity(), "tk_started": False, "failure": None}
    root = None
    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        root.update()
        result.update(
            tk_started=True,
            tcl_library=str(root.tk.eval("info library")),
            tk_library=str(root.tk.eval("set tk_library")),
        )
    except (ImportError, OSError, RuntimeError) as error:
        result["failure"] = {"type": type(error).__name__, "detail": str(error)}
    finally:
        if root is not None:
            root.destroy()
    # TclError inherits Exception, not RuntimeError; handle it separately in the
    # entry wrapper below so unexpected non-Tk failures never qualify a negative.
    sys.stdout.write(canonical(result).decode("utf-8") + "\n")
    return 0


def negative_entry() -> int:
    try:
        return negative_worker()
    except Exception as error:
        if type(error).__name__ != "TclError":
            raise
        sys.stdout.write(
            canonical(
                {
                    "identity": identity(),
                    "tk_started": False,
                    "failure": {"type": "TclError", "detail": str(error)},
                }
            ).decode("utf-8")
            + "\n"
        )
        return 0


def validate_negative(value: dict[str, Any], kind: str) -> None:
    require(
        value.get("tk_started") is False and isinstance(value.get("failure"), dict),
        "Incomplete runtime unexpectedly found working Tk, possibly through a host fallback",
    )
    allowed = {"ImportError", "OSError"} if kind == "missing_tk_dll" else {"TclError"}
    require(kind in {"missing_tk_dll", "missing_tcl_library"}, "Unknown native negative case")
    require(value["failure"].get("type") in allowed, "Negative failed for an unrelated reason")
    require(
        isinstance(value["failure"].get("detail"), str) and bool(value["failure"]["detail"]),
        "Negative case omitted its actual failure",
    )


def run_negative(
    runtime: Path,
    output: Path,
    relative: str,
    *,
    kind: str,
    version: str,
    forbidden: list[Path],
    baseline: dict[str, Any],
    temporary: Path,
) -> dict[str, Any]:
    output.mkdir()
    copied = temporary / (kind + " 私有 runtime")
    shutil.copytree(runtime, copied, copy_function=shutil.copy2)
    before = inventory(copied)
    require(before == baseline, "Negative copy does not match the frozen runtime bytes")
    write_json(
        output / "copy-input.json",
        {"runtime": str(copied), "inventory_sha256": before["inventory_sha256"]},
    )
    missing = copied / relative
    plain(missing, directory=False)
    removed = {"path": relative, "sha256": digest(missing), "bytes": missing.stat().st_size}
    missing.unlink()
    write_json(output / "removed-input.json", removed)
    with (output / "child.log").open("xb") as log:
        child = subprocess.Popen(
            [
                str(copied / "python.exe"),
                "-I",
                "-B",
                str(Path(__file__).absolute()),
                "--negative-worker",
            ],
            cwd=output,
            env=restricted_environment(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=log,
        )
        try:
            raw, _ = child.communicate(timeout=45)
        except BaseException:
            child.kill()
            child.wait(timeout=15)
            raise
    require(
        child.returncode == 0 and len(raw) <= MAX_MESSAGE,
        "Negative runtime probe did not return a bounded receipt",
    )
    result = json.loads(raw)
    write_json(output / "observed.json", result)
    validate_identity(
        result["identity"],
        pid=child.pid,
        python=copied / "python.exe",
        prefix=copied,
        runtime=copied,
        version=version,
        forbidden=forbidden,
    )
    validate_negative(result, kind)
    after = inventory(copied)
    changes = inventory_changes(before, after)
    write_json(output / "copy-changes.json", changes)
    require(
        changes
        == {"added": [], "removed": [relative], "changed": [], "directories_changed": False},
        "Negative input acquired unexpected writes",
    )
    return {
        "kind": kind,
        "removed": removed,
        "observed": result,
        "expected_failure_observed": True,
        "copy_changes": changes,
        "copy_inventory_after": after["inventory_sha256"],
        "actual_windows": True,
    }


def run_command(command: list[str], log: Path) -> dict[str, Any]:
    with log.open("xb") as stream:
        result = subprocess.run(
            command,
            cwd=log.parent,
            env=restricted_environment(),
            stdout=stream,
            stderr=subprocess.STDOUT,
            timeout=120,
            check=False,
        )
    require(result.returncode == 0, "Runtime command failed; see " + str(log))
    return {"command": command, "exit_code": result.returncode, "log": str(log)}


def qualify(args: argparse.Namespace, output: Path, report: dict[str, Any]) -> None:
    runtime = directory(args.runtime)
    forbidden = [absolute(path) for path in args.forbid_path]
    require(
        not within(runtime, forbidden) and not within(output, [runtime]),
        "Probe/source paths overlap",
    )
    require(
        args.expected_version == EXPECTED_VERSION, "This qualification is fixed to CPython 3.12.16"
    )
    require(os.name == "nt", "Actual Windows is required; skipping cannot qualify this candidate")
    report["actual_windows"] = True
    require(
        re.search(r"[\u4e00-\u9fff]", str(runtime)) is not None and " " in str(runtime),
        "Relocation path must include Chinese characters and spaces",
    )
    validate_identity(
        identity(),
        pid=os.getpid(),
        python=runtime / "python.exe",
        prefix=runtime,
        runtime=runtime,
        version=args.expected_version,
        forbidden=forbidden,
    )
    before = inventory(runtime)
    write_json(output / "runtime-before.json", before)
    report["runtime"] = str(runtime)
    report["runtime_inventory_before"] = before["inventory_sha256"]
    try:
        report["phase"] = "runtime_material_binding"
        require(
            args.runtime_manifest is not None and args.materials_lock is not None,
            "The frozen runtime manifest and actual material-lock paths are required",
        )
        material_binding = bind_runtime_materials(
            runtime,
            before,
            manifest_path=args.runtime_manifest,
            lock_path=args.materials_lock,
        )
        write_json(output / "runtime-materials-binding.json", material_binding)
        report["runtime_materials"] = material_binding
        report["phase"] = "helper_validation"
        helpers = directory(args.manager_helpers)
        require(not within(helpers, forbidden), "Application helpers are in a forbidden build tree")
        inputs = []
        for name in HELPERS:
            path = helpers / name
            plain(path, directory=False)
            inputs.append({"path": str(path), "sha256": digest(path)})
        write_json(output / "application-helper-inputs.json", inputs)
        sys.path.insert(0, str(helpers))
        helper = importlib.import_module("manager_runtime")
        require(
            Path(helper.__file__).absolute() == helpers / "manager_runtime.py",
            "Wrong owned-process helper imported",
        )
        report["application_semantics_modified"] = False
        # The existing helper derives __PYVENV_LAUNCHER__ itself. Restrict the
        # inherited host environment before using it, without monkeypatching it.
        environment = restricted_environment()
        os.environ.clear()
        os.environ.update(environment)
        report["phase"] = "base_native_window_and_dialog"
        report["base"] = run_owned(
            helper,
            python=runtime / "python.exe",
            prefix=runtime,
            runtime=runtime,
            output=output / "base",
            version=args.expected_version,
            forbidden=forbidden,
            dialog=True,
            material_binding=material_binding,
        )
        report["phase"] = "fresh_venv_and_offline_ensurepip"
        temporary = output / "temporary"
        temporary.mkdir()
        target = temporary / "全新 独立 venv"
        report["venv_create"] = run_command(
            [
                str(runtime / "python.exe"),
                "-I",
                "-B",
                "-m",
                "venv",
                "--copies",
                "--without-pip",
                str(target),
            ],
            output / "venv-create.log",
        )
        python = target / "Scripts" / "python.exe"
        report["ensurepip"] = run_command(
            [str(python), "-I", "-B", "-m", "ensurepip", "--upgrade", "--default-pip"],
            output / "ensurepip.log",
        )
        report["ensurepip"]["method"] = "CPython_bundled_wheel_with_ensurepip_no_index"
        report["phase"] = "venv_owned_process_and_provenance"
        report["venv"] = run_owned(
            helper,
            python=python,
            prefix=target,
            runtime=runtime,
            output=output / "venv",
            version=args.expected_version,
            forbidden=forbidden,
            dialog=False,
            material_binding=material_binding,
        )
        report["phase"] = "missing_private_dependency_negatives"
        tcl = Path(report["base"]["provenance"]["tcl_library"]) / "init.tcl"
        report["negative_cases"] = [
            run_negative(
                runtime,
                output / "missing-tk-dll",
                "DLLs/tcl86t.dll",
                kind="missing_tk_dll",
                version=args.expected_version,
                forbidden=forbidden,
                baseline=before,
                temporary=temporary,
            ),
            run_negative(
                runtime,
                output / "missing-tcl-library",
                tcl.relative_to(runtime).as_posix(),
                kind="missing_tcl_library",
                version=args.expected_version,
                forbidden=forbidden,
                baseline=before,
                temporary=temporary,
            ),
        ]
    finally:
        after = inventory(runtime)
        write_json(output / "runtime-after.json", after)
        changes = inventory_changes(before, after)
        report["runtime_changes"] = changes
        report["runtime_inventory_after"] = after["inventory_sha256"]
        require(
            before == after,
            "Candidate runtime changed, including possible ensurepip bytecode writes",
        )
    report.update(phase="completed", passed=True, actual_windows=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--forbid-path", type=Path, action="append", required=True)
    parser.add_argument("--expected-version", default=EXPECTED_VERSION)
    parser.add_argument("--runtime-manifest", type=Path)
    parser.add_argument("--materials-lock", type=Path)
    parser.add_argument(
        "--manager-helpers", type=Path, default=Path(__file__).parent / "player_preview"
    )
    args = parser.parse_args(argv)
    output = absolute(args.output)
    runtime = absolute(args.runtime)
    require(
        not within(output, [runtime]) and not within(runtime, [output]),
        "Evidence and candidate runtime paths cannot overlap",
    )
    directory(output.parent)
    require(not output.exists() and not output.is_symlink(), "Evidence directory must be new")
    output.mkdir()
    report: dict[str, Any] = {
        "schema_version": 1,
        "scope": "private_windows_runtime_candidate",
        "passed": False,
        "phase": "preflight",
        "actual_windows": False,
        "clean_machine_qualified": False,
        "host_python_absence_proved": False,
        "ready_for_user_acceptance": False,
        "final_D01_installer": False,
        "probe_sha256": digest(Path(__file__)),
        "forbidden_paths": [str(absolute(path)) for path in args.forbid_path],
    }
    try:
        qualify(args, output, report)
    except BaseException as error:
        report["error"] = {"type": type(error).__name__, "detail": str(error)}
        with (output / "failure.txt").open("x", encoding="utf-8") as stream:
            traceback.print_exc(file=stream)
    finally:
        write_json(output / "probe-report.json", report)
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "phase": report["phase"],
                "report": str(output / "probe-report.json"),
            }
        ),
        flush=True,
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="strict")
    if sys.argv[1:] == ["--negative-worker"]:
        raise SystemExit(negative_entry())
    if len(sys.argv) == 1:
        raise SystemExit(worker())
    raise SystemExit(main())
