"""Explicit private-base binding for an offline managed application install.

The runtime must already occupy its final path. This module never unpacks or
moves it, edits pyvenv.cfg, adopts a system-base environment, or infers a native
qualification from a manifest. The caller supplies the approved manifest hash.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import stat
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

from manager_dependencies import (
    PIP_FILENAME,
    PIP_SHA256,
    VerifiedDependencySource,
    WindowsCP312Target,
    _canonical,
    _json,
    _no_links,
    _path_name,
    _read,
    _sha,
    _write_new,
    absolute_path,
)

_VERSION = "3.12.16"
_CANDIDATE = "private-cpython-3.12.16-windows-amd64-v1"
_MAX_BYTES = 512 * 1024 * 1024
_MAX_FILES = 16_384
_MARKER = "private-runtime-binding.json"
_REQUIRED = {
    "python.exe",
    "pythonw.exe",
    "python312.dll",
    "python3.dll",
    "LICENSE.txt",
    "Lib/os.py",
    "Lib/encodings/__init__.py",
    "Lib/venv/scripts/nt/python.exe",
    "Lib/venv/scripts/nt/pythonw.exe",
    "Lib/ensurepip/__init__.py",
    "Lib/ensurepip/_bundled/" + PIP_FILENAME,
    "Lib/site-packages/pip/__init__.py",
    "DLLs/_tkinter.pyd",
    "DLLs/_ssl.pyd",
    "DLLs/_ctypes.pyd",
    "DLLs/_sqlite3.pyd",
    "tcl/tcl8.6/init.tcl",
    "tcl/tk8.6/tk.tcl",
}


def _digest_field(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(c not in "0123456789abcdef" for c in value)
    ):
        raise ValueError("private runtime requires an exact SHA-256 identity")
    return value


def _loaded_python_core() -> str | None:
    if os.name != "nt":
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    kernel.GetModuleHandleW.restype = ctypes.c_void_p
    kernel.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32]
    kernel.GetModuleFileNameW.restype = ctypes.c_uint32
    handle = kernel.GetModuleHandleW("python312.dll")
    buffer = ctypes.create_unicode_buffer(32768)
    length = kernel.GetModuleFileNameW(handle, buffer, len(buffer)) if handle else 0
    if not length or length >= len(buffer):
        raise ValueError("the actually loaded Python core DLL cannot be identified")
    return buffer.value


def _actual_host_identity() -> dict:
    return {
        "pid": os.getpid(),
        "os_name": os.name,
        "implementation": sys.implementation.name,
        "version": ".".join(map(str, sys.version_info[:3])),
        "pointer_bits": struct.calcsize("P") * 8,
        "python": str(Path(sys.executable).absolute()),
        "base_executable": str(Path(sys._base_executable).absolute()),
        "prefix": str(Path(sys.prefix).absolute()),
        "base_prefix": str(Path(sys.base_prefix).absolute()),
        "isolated": sys.flags.isolated,
        "no_bytecode": sys.flags.dont_write_bytecode,
        "utf8": sys.flags.utf8_mode,
        "python_core": _loaded_python_core(),
    }


def _check_host(runtime: Path) -> dict:
    actual = _actual_host_identity()
    required = {
        "os_name": "nt",
        "implementation": "cpython",
        "version": _VERSION,
        "pointer_bits": 64,
        "isolated": 1,
        "no_bytecode": 1,
        "utf8": 1,
    }
    for field, expected in required.items():
        if type(actual.get(field)) is not type(expected) or actual[field] != expected:
            raise ValueError("current manager is not the required private runtime: " + field)
    for field, expected in (
        ("python", runtime / "python.exe"),
        ("base_executable", runtime / "python.exe"),
        ("prefix", runtime),
        ("base_prefix", runtime),
        ("python_core", runtime / "python312.dll"),
    ):
        value = actual.get(field)
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ValueError("current manager omitted its actual private path: " + field)
        path = absolute_path(Path(value))
        _no_links(path)
        if not path.samefile(expected):
            raise ValueError("current manager belongs to another base runtime: " + field)
    return actual


def _runtime_inventory(root: Path) -> tuple[dict, list[str]]:
    _no_links(root)
    if not root.is_dir():
        raise ValueError("private runtime final root is not a directory")
    files, directories, names = {}, [], set()
    pending = [root]
    total = 0
    while pending:
        parent = pending.pop()
        _no_links(parent)
        for path in sorted(parent.iterdir()):
            _no_links(path)
            name = _path_name(path.relative_to(root).as_posix())
            if name.casefold() in names or len(names) >= _MAX_FILES:
                raise ValueError("private runtime paths collide or exceed their budget")
            names.add(name.casefold())
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                directories.append(name)
                pending.append(path)
            else:
                raw = _read(path, 128 * 1024 * 1024)
                total += len(raw)
                if total > _MAX_BYTES:
                    raise ValueError("private runtime exceeds its byte budget")
                files[name] = {
                    "size": len(raw),
                    "sha256": _sha(raw),
                    "git_blob": hashlib.sha1(
                        b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw
                    ).hexdigest(),
                }
    return files, sorted(directories)


@dataclass(frozen=True)
class VerifiedPrivateRuntime:
    root: Path
    manifest_path: Path
    manifest_sha256: str
    files_sha256: str
    root_identity: tuple[int, int]
    _directories: tuple[str, ...]

    @property
    def target(self) -> WindowsCP312Target:
        return WindowsCP312Target(_VERSION)

    @property
    def python(self) -> Path:
        return self.root / "python.exe"

    @property
    def binding(self) -> dict:
        return {
            "schema_version": 1,
            "mode": "private_runtime_offline",
            "runtime_path": str(self.root),
            "runtime_directory_identity": [str(value) for value in self.root_identity],
            "runtime_manifest_sha256": self.manifest_sha256,
            "runtime_files_sha256": self.files_sha256,
            "target": self.target.as_dict(),
            "native_qualification_inferred": False,
            "ready_for_user_acceptance": False,
        }

    def revalidate(self) -> None:
        current = bind_private_runtime(
            self.root,
            manifest_path=self.manifest_path,
            expected_manifest_sha256=self.manifest_sha256,
        )
        if current.binding != self.binding or current._directories != self._directories:
            raise ValueError("private runtime was replaced, moved or changed after binding")

    def current_identity(self) -> dict:
        self.revalidate()
        return _check_host(self.root)


def bind_private_runtime(
    runtime_root: Path, *, manifest_path: Path, expected_manifest_sha256: str
) -> VerifiedPrivateRuntime:
    runtime = absolute_path(runtime_root)
    manifest_path = absolute_path(manifest_path)
    if manifest_path.is_relative_to(runtime):
        raise ValueError("private runtime manifest must remain outside the runtime tree")
    expected_manifest_sha256 = _digest_field(expected_manifest_sha256)
    raw = _read(manifest_path, 16 * 1024 * 1024)
    if _sha(raw) != expected_manifest_sha256:
        raise ValueError("private runtime manifest differs from its approved identity")

    # Runtime indexes may exceed the dependency module's smaller JSON budget.
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate private runtime manifest field")
            value[key] = item
        return value

    def invalid(value):
        raise ValueError("nonfinite private runtime manifest value: " + value)

    manifest = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    if (
        not isinstance(manifest, dict)
        or type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != 1
        or manifest.get("candidate_id") != _CANDIDATE
        or manifest.get("scope") != "engineering_runtime_candidate_only"
        or manifest.get("qualification_report_is_external") is not True
        or manifest.get("ready_for_user_acceptance") is not False
    ):
        raise ValueError("unsupported private runtime candidate manifest")
    declared = manifest.get("runtime")
    if not isinstance(declared, dict) or set(declared) != {
        "files",
        "count",
        "bytes",
        "files_sha256",
    }:
        raise ValueError("private runtime omitted its exact file inventory")
    files = declared["files"]
    if not isinstance(files, dict) or not _REQUIRED <= files.keys() or len(files) > _MAX_FILES:
        raise ValueError("private runtime inventory omits required components")
    total = 0
    for name, row in files.items():
        _path_name(name)
        if (
            not isinstance(row, dict)
            or set(row) != {"size", "sha256", "git_blob"}
            or type(row["size"]) is not int
            or not 0 <= row["size"] <= 128 * 1024 * 1024
            or not isinstance(row["git_blob"], str)
            or len(row["git_blob"]) != 40
            or any(char not in "0123456789abcdef" for char in row["git_blob"])
        ):
            raise ValueError("invalid private runtime file identity")
        _digest_field(row["sha256"])
        total += row["size"]
    files_sha = _sha(
        json.dumps(
            files, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    )
    if (
        type(declared["count"]) is not int
        or declared["count"] != len(files)
        or type(declared["bytes"]) is not int
        or declared["bytes"] != total
        or total > _MAX_BYTES
        or declared["files_sha256"] != files_sha
        or files["Lib/ensurepip/_bundled/" + PIP_FILENAME]["sha256"] != PIP_SHA256
    ):
        raise ValueError("private runtime file-index or bundled pip identity differs")
    actual, directories = _runtime_inventory(runtime)
    if _canonical(actual) != _canonical(files):
        raise ValueError("private runtime actual files differ from the approved manifest")
    expected_directories = {
        str(parent).replace("\\", "/")
        for name in files
        for parent in Path(name).parents
        if str(parent) != "."
    }
    if set(directories) != expected_directories:
        raise ValueError("private runtime contains unregistered or missing directories")
    _check_host(runtime)
    if _read(manifest_path, 16 * 1024 * 1024) != raw:
        raise ValueError("private runtime manifest changed during binding")
    info = runtime.lstat()
    return VerifiedPrivateRuntime(
        runtime,
        manifest_path,
        expected_manifest_sha256,
        files_sha,
        (info.st_dev, info.st_ino),
        tuple(directories),
    )


@dataclass(frozen=True)
class PrivateInstallation:
    runtime: VerifiedPrivateRuntime
    dependency_sources: tuple[VerifiedDependencySource, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.runtime, VerifiedPrivateRuntime):
            raise ValueError("private installation requires a verified runtime binding")
        if (
            not isinstance(self.dependency_sources, tuple)
            or not 1 <= len(self.dependency_sources) <= 8
        ):
            raise ValueError(
                "private installation requires a bounded immutable dependency catalogue"
            )
        identities = set()
        for source in self.dependency_sources:
            if (
                not isinstance(source, VerifiedDependencySource)
                or source.target != self.runtime.target
            ):
                raise ValueError("offline dependency target differs from the private runtime")
            identity = source.summary["bundle"]["manifest"]["sha256"]
            if identity in identities:
                raise ValueError("private installation has ambiguous dependency sources")
            identities.add(identity)
        self.runtime.revalidate()

    def source_for(self, bundle: Path, *, verify: bool = True) -> VerifiedDependencySource:
        digest = _sha(_read(absolute_path(bundle) / "manifest.json", 8 * 1024 * 1024))
        selected = [
            source
            for source in self.dependency_sources
            if source.summary["bundle"]["manifest"]["sha256"] == digest
        ]
        if len(selected) != 1:
            raise ValueError("no approved offline dependency source matches this exact bundle")
        return selected[0].revalidate(bundle=bundle) if verify else selected[0]

    def plan_binding(self, bundle: Path, *, verify: bool = True) -> dict:
        self.runtime.revalidate()
        source = self.source_for(bundle, verify=verify)
        return {
            "runtime": self.runtime.binding,
            "dependency_source_path": str(source.root),
            "dependency_manifest_sha256": source.manifest_sha256,
            "bundle_manifest_sha256": source.summary["bundle"]["manifest"]["sha256"],
        }

    def _separate_root(self, root: Path) -> Path:
        root = absolute_path(root)
        for source in (self.runtime.root, *(item.root for item in self.dependency_sources)):
            source = absolute_path(source)
            if root.is_relative_to(source) or source.is_relative_to(root):
                raise ValueError(
                    "private manager data must be separate from runtime and wheelhouses"
                )
        for parent in (root, *root.parents):
            if parent.exists() or parent.is_symlink():
                _no_links(parent)
                if not parent.is_dir():
                    raise ValueError("private manager parent is not a directory")
        return root

    def preflight_manager_root(self, root: Path) -> bool:
        """Validate the root before any writes and report whether it is already bound."""
        self.runtime.revalidate()
        root = self._separate_root(root)
        marker = root / "runtime" / _MARKER
        if marker.exists() or marker.is_symlink():
            if _canonical(_json(_read(marker, 64 * 1024))) != _canonical(self.runtime.binding):
                raise ValueError("manager root belongs to another private runtime binding")
            for name in ("manager.sqlite", "manager-runtime.sqlite"):
                path = root / name
                try:
                    _no_links(path)
                    info = path.lstat()
                except FileNotFoundError as exc:
                    raise ValueError(f"原管理数据库 {name} 缺失，请从备份恢复。") from exc
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size == 0:
                    raise ValueError(f"原管理数据库 {name} 不完整，请从备份恢复。")
            return True
        if root.exists() and any(root.iterdir()):
            raise ValueError(
                "private mode requires a fresh manager root; legacy roots are not adopted"
            )
        return False

    def preflight_controller_root(self, root: Path) -> None:
        """Reject source overlap before the controller creates its directory."""
        self.runtime.revalidate()
        root = self._separate_root(root)
        marker = root / _MARKER
        if marker.exists() or marker.is_symlink():
            if _canonical(_json(_read(marker, 64 * 1024))) != _canonical(self.runtime.binding):
                raise ValueError("controller root belongs to another private runtime binding")
        elif root.exists() and any(root.iterdir()):
            raise ValueError("private mode cannot adopt an existing controller root")

    def bind_controller_root(self, root: Path) -> None:
        self.preflight_controller_root(root)
        marker = absolute_path(root) / _MARKER
        if not marker.exists():
            _write_new(marker, _canonical(self.runtime.binding) + b"\n")
