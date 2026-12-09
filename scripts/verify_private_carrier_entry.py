"""Exercise the owned carrier's actual CMD entry on a Windows desktop.

This driver never imports the carrier or application. It observes only children
of CMD processes it started, retaining real process handles through actual exit.
Hosted first-open/reopen checks do not qualify a clean machine or an installer.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import stat
import struct
import subprocess
import sys
import time
import traceback
import zlib
from contextlib import closing, contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath

ENTRY = "打开 Maple Vision.cmd"
TITLE = "Maple Vision · 离线工程预览"
ERROR_TITLE = "Maple Vision · 启动失败"
LOCATION = "carrier-location.json"
MANIFEST = "carrier-manifest.json"
MAX_FILE = 256 * 1024 * 1024
MAX_TOTAL = 768 * 1024 * 1024
MAX_FILES = 18000
WINDOW_SECONDS = 300
EXIT_SECONDS = 120
WINDOW_STABLE_SECONDS = 0.3
WINDOW_STABLE_SAMPLES = 3


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate JSON key")
            result[key] = value
        return result

    def constant(value):
        raise ValueError("nonfinite JSON value: " + value)

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def plain(path, *, missing=False):
    path = Path(path).absolute()
    require(".." not in path.parts, "path contains traversal")
    for item in reversed((path, *path.parents)):
        try:
            info = item.lstat()
        except FileNotFoundError:
            require(missing, "required input is missing")
            continue
        require(
            not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
            "path crosses a link/reparse point",
        )
        require(
            stat.S_ISDIR(info.st_mode)
            if item != path
            else stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
            "path is not a private regular file or directory",
        )
    return path


def file_identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns)


def file_stamp(info):
    return (
        *file_identity(info),
        info.st_ctime_ns,
        getattr(info, "st_birthtime_ns", None),
        getattr(info, "st_birthtime", None),
    )


def same_opened_file(path, before, held):
    # Windows path-stat and descriptor-stat need not use the same ctime meaning.
    # Keep complete per-API stamps, and normalize only its known executable bits.
    identity = file_identity(before)
    if (
        os.name == "nt"
        and path.suffix.lower() in {".exe", ".cmd", ".bat", ".com"}
        and stat.S_ISREG(before.st_mode)
        and stat.S_ISREG(held.st_mode)
        and before.st_mode & 0o111 == 0o111
        and held.st_mode & 0o111 == 0
    ):
        identity = (*identity[:2], before.st_mode & ~0o111, *identity[3:])
    return identity == file_identity(held) and all(
        not hasattr(before, key)
        or not hasattr(held, key)
        or getattr(before, key) == getattr(held, key)
        for key in ("st_birthtime_ns", "st_birthtime")
    )


def read(path, maximum=MAX_FILE):
    path = plain(path)
    before = path.lstat()
    require(
        stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and 0 <= before.st_size <= maximum,
        "input is not a bounded private file",
    )
    with path.open("rb") as held:
        held_before = os.fstat(held.fileno())
        require(same_opened_file(path, before, held_before), "opened input changed")
        raw = held.read(before.st_size + 1)
        require(
            file_stamp(held_before) == file_stamp(os.fstat(held.fileno())), "held input changed"
        )
    require(
        len(raw) == before.st_size and file_stamp(before) == file_stamp(plain(path).lstat()),
        "input changed during read",
    )
    return raw


def descriptor(path, maximum=MAX_FILE):
    raw = read(path, maximum)
    return {"bytes": len(raw), "sha256": digest(raw)}


def inventory(root, *, omit=frozenset()):
    root = plain(root)
    rows, directories, total = {}, [], 0
    for parent, child_dirs, files in os.walk(root, followlinks=False):
        plain(parent)
        for name in sorted(child_dirs):
            path = plain(Path(parent) / name)
            require(path.is_dir(), "inventory directory changed")
            directories.append(path.relative_to(root).as_posix())
        for name in sorted(files):
            path = Path(parent) / name
            relative = path.relative_to(root).as_posix()
            if relative in omit:
                continue
            require(len(rows) < MAX_FILES, "inventory file budget exceeded")
            rows[relative] = descriptor(path)
            total += rows[relative]["bytes"]
            require(total <= MAX_TOTAL, "inventory byte budget exceeded")
    return {
        "files": dict(sorted(rows.items())),
        "directories": sorted(directories),
        "file_count": len(rows),
        "total_bytes": total,
    }


def write(path, value):
    raw = (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode()
    require(len(raw) <= 8 * 1024 * 1024, "report exceeds its budget")
    with Path(path).open("xb") as held:
        held.write(raw)


def command_line(command, entry):
    # These are owned test paths; fail instead of interpreting CMD metacharacters.
    for path in (command, entry):
        require(not any(char in str(path) for char in '"%\r\n!'), "unsafe CMD test path")
        require(Path(path).is_absolute(), "CMD inputs must be absolute")
    return f'"{command}" /d /v:off /s /c ""{entry}""'


def expected_entry(manifest_sha256):
    """Independent exact entry contract, checked before CMD executes any byte."""
    require(re.fullmatch(r"[0-9a-f]{64}", manifest_sha256), "invalid entry manifest identity")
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


def restricted_environment(profile, temporary):
    allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "USERPROFILE", "APPDATA", "USERNAME"}
    result = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    system = next((v for k, v in result.items() if k.upper() == "SYSTEMROOT"), None)
    require(system is not None and Path(system).is_absolute(), "SystemRoot is unavailable")
    result.update(
        PATH=str(Path(system) / "System32") + os.pathsep + system,
        LOCALAPPDATA=str(profile),
        TEMP=str(temporary),
        TMP=str(temporary),
        COMSPEC=str(Path(system) / "System32/cmd.exe"),
    )
    return result


def system_directory_path(value):
    """Accept only an ordinary, explicit DOS path, without resolving aliases."""
    require(type(value) is str and value, "system path is unavailable")
    require(
        not any(ord(char) < 32 or char in '"<>|?*' for char in value),
        "system path contains an invalid character",
    )
    path = PureWindowsPath(value)
    require(
        path.is_absolute()
        and re.fullmatch(r"[A-Za-z]:", path.drive)
        and str(path) == value
        and all(
            part not in {".", ".."} and not part.endswith((".", " ")) and ":" not in part
            for part in path.parts[1:]
        ),
        "system path is not a literal absolute DOS path",
    )
    return path


def system_command_path(system_directory, environment):
    directory = system_directory_path(system_directory)

    def value(name):
        matches = [item for key, item in environment.items() if key.upper() == name]
        require(len(matches) == 1, "restricted environment has ambiguous " + name)
        return system_directory_path(matches[0])

    require(
        value("SYSTEMROOT") / "System32" == directory,
        "restricted SystemRoot differs from the Windows system directory",
    )
    command = directory / "cmd.exe"
    require(value("COMSPEC") == command, "restricted COMSPEC differs from system cmd.exe")
    return command


def system_command_file_info(command):
    # This file layer is used only after system_command_path binds the API result.
    # It is deliberately separate from the single-link private-material reader.
    require(
        command.is_absolute() and ".." not in command.parts and command.name == "cmd.exe",
        "system command must be the fixed absolute cmd.exe",
    )
    for item in reversed((command, *command.parents)):
        info = item.lstat()
        require(
            not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
            "system command crosses a link/reparse point",
        )
        require(
            stat.S_ISDIR(info.st_mode)
            if item != command
            else stat.S_ISREG(info.st_mode) and info.st_nlink >= 1 and info.st_size > 0,
            "system command is not a nonempty regular file with directory ancestors",
        )
    return info


def system_command_file_record(info):
    return {
        "device": info.st_dev,
        "inode": info.st_ino,
        "mode": info.st_mode,
        "nlink": info.st_nlink,
        "bytes": info.st_size,
        "mtime_ns": info.st_mtime_ns,
        "ctime_ns": info.st_ctime_ns,
        "birthtime_ns": getattr(info, "st_birthtime_ns", None),
        "birthtime": getattr(info, "st_birthtime", None),
        "file_attributes": getattr(info, "st_file_attributes", None),
        "reparse_tag": getattr(info, "st_reparse_tag", None),
    }


@contextmanager
def held_system_command(command, record):
    """Keep the API-bound CMD file open across Popen without reading its bytes."""
    before = system_command_file_info(command)
    record.update(before=system_command_file_record(before), unchanged=False)
    held = command.open("rb")
    active_error = None
    try:
        held_before = os.fstat(held.fileno())
        record["held_before"] = system_command_file_record(held_before)
        require(same_opened_file(command, before, held_before), "opened system command changed")
        original_error = None
        try:
            yield
        except BaseException as error:
            original_error = error
            raise
        finally:
            try:
                record["held_after"] = system_command_file_record(os.fstat(held.fileno()))
                record["after"] = system_command_file_record(system_command_file_info(command))
                require(
                    record["held_before"] == record["held_after"]
                    and record["before"] == record["after"],
                    "system command changed during process creation",
                )
                record["unchanged"] = True
            except BaseException as error:
                detail = type(error).__name__ + ": " + str(error)
                record["verification_error"] = detail
                if original_error is None:
                    raise
                original_error.add_note("system command post-launch verification: " + detail)
    except BaseException as error:
        active_error = error
        raise
    finally:
        try:
            held.close()
        except BaseException as error:
            detail = type(error).__name__ + ": " + str(error)
            record["close_error"] = detail
            if active_error is None:
                raise
            active_error.add_note("system command file close: " + detail)


class Windows:
    """Small Win32 observer; no global input, process-name kill or foreign window action.

    API contracts: Microsoft Learn PROCESSENTRY32W, Process32FirstW,
    QueryFullProcessImageNameW, GetProcessTimes and WaitForSingleObject.
    """

    def __init__(self):
        require(os.name == "nt", "actual Windows is required")
        from ctypes import wintypes as w

        self.w = w
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user = ctypes.WinDLL("user32", use_last_error=True)

        class ProcessEntry(ctypes.Structure):
            _fields_ = [
                ("dwSize", w.DWORD),
                ("cntUsage", w.DWORD),
                ("th32ProcessID", w.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", w.DWORD),
                ("cntThreads", w.DWORD),
                ("th32ParentProcessID", w.DWORD),
                ("pcPriClassBase", w.LONG),
                ("dwFlags", w.DWORD),
                ("szExeFile", w.WCHAR * 260),
            ]

        self.entry_type = ProcessEntry

        class MonitorInfo(ctypes.Structure):
            _fields_ = [
                ("size", w.DWORD),
                ("monitor", w.RECT),
                ("work", w.RECT),
                ("flags", w.DWORD),
            ]

        self.monitor_type = MonitorInfo
        self.callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        signatures = {
            "CreateToolhelp32Snapshot": ([w.DWORD, w.DWORD], w.HANDLE),
            "Process32FirstW": ([w.HANDLE, ctypes.POINTER(ProcessEntry)], w.BOOL),
            "Process32NextW": ([w.HANDLE, ctypes.POINTER(ProcessEntry)], w.BOOL),
            "CloseHandle": ([w.HANDLE], w.BOOL),
            "OpenProcess": ([w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
            "GetProcessId": ([w.HANDLE], w.DWORD),
            "GetSystemDirectoryW": ([w.LPWSTR, w.UINT], w.UINT),
            "GetProcessTimes": ([w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4, w.BOOL),
            "QueryFullProcessImageNameW": (
                [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)],
                w.BOOL,
            ),
            "WaitForSingleObject": ([w.HANDLE, w.DWORD], w.DWORD),
            "GetExitCodeProcess": ([w.HANDLE, ctypes.POINTER(w.DWORD)], w.BOOL),
            "TerminateProcess": ([w.HANDLE, w.UINT], w.BOOL),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.kernel, name)
            function.argtypes, function.restype = arguments, result
        signatures = {
            "EnumWindows": ([self.callback, w.LPARAM], w.BOOL),
            "IsWindowVisible": ([w.HWND], w.BOOL),
            "GetWindowThreadProcessId": ([w.HWND, ctypes.POINTER(w.DWORD)], w.DWORD),
            "GetWindowTextW": ([w.HWND, w.LPWSTR, ctypes.c_int], ctypes.c_int),
            "GetClassNameW": ([w.HWND, w.LPWSTR, ctypes.c_int], ctypes.c_int),
            "GetWindowRect": ([w.HWND, ctypes.POINTER(w.RECT)], w.BOOL),
            "GetClientRect": ([w.HWND, ctypes.POINTER(w.RECT)], w.BOOL),
            "ClientToScreen": ([w.HWND, ctypes.POINTER(w.POINT)], w.BOOL),
            "MonitorFromWindow": ([w.HWND, w.DWORD], w.HANDLE),
            "GetMonitorInfoW": ([w.HANDLE, ctypes.POINTER(MonitorInfo)], w.BOOL),
            "GetDpiForWindow": ([w.HWND], w.UINT),
            "GetUpdateRect": ([w.HWND, ctypes.POINTER(w.RECT), w.BOOL], w.BOOL),
            "SendMessageTimeoutW": (
                [
                    w.HWND,
                    w.UINT,
                    w.WPARAM,
                    w.LPARAM,
                    w.UINT,
                    w.UINT,
                    ctypes.POINTER(ctypes.c_size_t),
                ],
                ctypes.c_ssize_t,
            ),
            "PostMessageW": ([w.HWND, w.UINT, w.WPARAM, w.LPARAM], w.BOOL),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.user, name)
            function.argtypes, function.restype = arguments, result

    def check(self, success, label):
        if not success:
            raise ctypes.WinError(ctypes.get_last_error(), label)

    def system_directory(self):
        buffer = ctypes.create_unicode_buffer(32768)
        length = self.kernel.GetSystemDirectoryW(buffer, len(buffer))
        self.check(length, "read Windows system directory")
        require(0 < length < len(buffer), "Windows system directory exceeds its buffer")
        value = buffer.value
        require(
            buffer[length] == "\0" and len(value.encode("utf-16-le")) // 2 == length,
            "Windows system directory length differs from its result",
        )
        system_directory_path(value)
        return value

    def children(self, parent_pid):
        snapshot = self.kernel.CreateToolhelp32Snapshot(2, 0)
        require(snapshot != ctypes.c_void_p(-1).value, "cannot obtain process snapshot")
        result = []
        try:
            entry = self.entry_type()
            entry.dwSize = ctypes.sizeof(entry)
            success = self.kernel.Process32FirstW(snapshot, ctypes.byref(entry))
            count = 0
            while success:
                count += 1
                require(count <= 131072, "process snapshot count exceeded")
                if (
                    entry.th32ParentProcessID == parent_pid
                    and entry.szExeFile.lower() == "python.exe"
                ):
                    result.append(int(entry.th32ProcessID))
                success = self.kernel.Process32NextW(snapshot, ctypes.byref(entry))
            require(ctypes.get_last_error() == 18, "process snapshot did not end normally")
        finally:
            self.check(self.kernel.CloseHandle(snapshot), "close process snapshot")
        return result

    def identity(self, handle):
        times = [self.w.FILETIME() for _ in range(4)]
        self.check(
            self.kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)),
            "read process times",
        )
        buffer, length = ctypes.create_unicode_buffer(32768), self.w.DWORD(32768)
        self.check(
            self.kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)),
            "read process executable",
        )
        pid = self.kernel.GetProcessId(handle)
        self.check(pid, "read held process PID")
        return {
            "pid": int(pid),
            "created_filetime": (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime,
            "executable": buffer.value,
        }

    def exited(self, handle):
        status = self.kernel.WaitForSingleObject(handle, 0)
        require(status in (0, 258), "held process wait failed")
        return status == 0

    def exit_code(self, handle):
        require(self.exited(handle), "process has not actually exited")
        code = self.w.DWORD()
        self.check(
            self.kernel.GetExitCodeProcess(handle, ctypes.byref(code)), "read actual process exit"
        )
        return int(code.value)

    def windows(self, child):
        require(not self.exited(child["handle"]), "owned child exited before window observation")
        result, callback_errors = [], []

        @self.callback
        def visit(hwnd, _):
            try:
                pid = self.w.DWORD()
                self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == child["identity"]["pid"] and self.user.IsWindowVisible(hwnd):
                    title, kind, rect = (
                        ctypes.create_unicode_buffer(4096),
                        ctypes.create_unicode_buffer(256),
                        self.w.RECT(),
                    )
                    self.user.GetWindowTextW(hwnd, title, len(title))
                    self.user.GetClassNameW(hwnd, kind, len(kind))
                    self.check(
                        self.user.GetWindowRect(hwnd, ctypes.byref(rect)),
                        "read owned window rectangle",
                    )
                    result.append(
                        {
                            "hwnd": int(hwnd),
                            "title": title.value,
                            "class": kind.value,
                            "rect": [rect.left, rect.top, rect.right, rect.bottom],
                        }
                    )
                return True
            except BaseException as error:
                callback_errors.append(error)
                return False

        success = self.user.EnumWindows(visit, 0)
        if callback_errors:
            raise callback_errors[0]
        self.check(success, "enumerate owned windows")
        require(not self.exited(child["handle"]), "owned child exited during window observation")
        return result

    def geometry(self, child, window):
        """Observe one owned frame/client/work area in this driver's DPI context."""
        require(not self.exited(child["handle"]), "owned child exited before geometry observation")
        hwnd, pid = window["hwnd"], self.w.DWORD()
        thread = self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        require(thread and pid.value == child["identity"]["pid"], "geometry window owner changed")
        frame, client, origin = self.w.RECT(), self.w.RECT(), self.w.POINT()
        monitor, info = self.user.MonitorFromWindow(hwnd, 2), self.monitor_type()
        info.size = ctypes.sizeof(info)
        self.check(
            self.user.GetWindowRect(hwnd, ctypes.byref(frame))
            and self.user.GetClientRect(hwnd, ctypes.byref(client))
            and self.user.ClientToScreen(hwnd, ctypes.byref(origin))
            and monitor
            and self.user.GetMonitorInfoW(monitor, ctypes.byref(info)),
            "read actual owned window geometry",
        )

        def rect(value):
            return [value.left, value.top, value.right, value.bottom]

        def contains(outer, inner):
            return (
                outer[0] <= inner[0] < inner[2] <= outer[2]
                and outer[1] <= inner[1] < inner[3] <= outer[3]
            )

        outer, work = rect(frame), rect(info.work)
        inner = [origin.x, origin.y, origin.x + client.right, origin.y + client.bottom]
        return {
            "coordinate_space": "current_driver_DPI_context_screen_coordinates",
            "window_handle": hwnd,
            "owner_pid": int(pid.value),
            "owner_thread_id": int(thread),
            "window_dpi": int(self.user.GetDpiForWindow(hwnd)),
            "frame": outer,
            "native_client": inner,
            "monitor": rect(info.monitor),
            "work_area": work,
            "frame_inside_work_area": contains(work, outer),
            "client_inside_work_area": contains(work, inner),
            "window_moved_by_capture": False,
        }

    def readiness(self, child, window, *, timeout_ms):
        # WM_NULL checks only this held child's message loop. It performs no
        # product action; unlike a repaint request, it does not create pixels.
        geometry = self.geometry(child, window)
        require(type(timeout_ms) is int and 1 <= timeout_ms <= 100, "invalid readiness wait bound")
        reply = ctypes.c_size_t()
        responsive = bool(
            self.user.SendMessageTimeoutW(
                window["hwnd"], 0, 0, 0, 0x0002 | 0x0020, timeout_ms, ctypes.byref(reply)
            )
        )
        pending_paint = bool(self.user.GetUpdateRect(window["hwnd"], None, False))
        observed = self.windows(child)
        return {
            "window": window,
            "geometry": geometry,
            "message_loop_responsive": responsive,
            "pending_frame_paint": pending_paint,
            "same_window_after_observation": window in observed
            and window["rect"] == geometry["frame"],
        }

    def close_window(self, child, window):
        observed = self.windows(child)
        require(
            window in observed and window["title"] in {TITLE, ERROR_TITLE},
            "window identity changed before close",
        )
        self.check(self.user.PostMessageW(window["hwnd"], 0x0010, 0, 0), "close exact owned window")

    def capture_receipt(self, child, window, output, geometry_before, png):
        """Preserve the already-written original even if its window just disappeared."""
        sidecar = output.with_suffix(".geometry.json")
        record = {
            "schema_version": 1,
            "scope": "actual_carrier_desktop_capture_geometry",
            "png": {"path": output.name, "bytes": len(png), "sha256": digest(png)},
            "before": geometry_before,
            "after": None,
            "windows_after": None,
            "geometry_stable_during_capture": None,
            "same_window_after_capture": None,
            "after_capture_error": None,
        }
        original_error = None
        try:
            record["windows_after"] = self.windows(child)
            record["same_window_after_capture"] = window in record["windows_after"]
            record["after"] = self.geometry(child, window)
            record["geometry_stable_during_capture"] = geometry_before == record["after"]
        except BaseException as error:
            original_error = error
            record["after_capture_error"] = {
                "type": type(error).__name__,
                "detail": str(error)[:2048],
            }
        try:
            write(sidecar, record)
        except BaseException as error:
            if original_error is None:
                raise
            original_error.add_note("capture sidecar write failed: " + str(error)[:2048])
        if original_error is not None:
            raise original_error
        require(record["same_window_after_capture"], "owned window changed during screenshot")
        require(
            record["geometry_stable_during_capture"], "owned geometry changed during screenshot"
        )
        return descriptor(sidecar)

    def screenshot(self, child, window, output):
        """Retain the actual desktop crop; do not synthesize a UI screenshot."""
        require(window in self.windows(child), "owned screenshot window identity changed")
        geometry_before = self.geometry(child, window)
        require(geometry_before["frame"] == window["rect"], "capture frame moved before screenshot")
        left, top, right, bottom = window["rect"]
        width, height = right - left, bottom - top
        require(0 < width <= 4096 and 0 < height <= 4096, "screenshot dimensions exceed budget")
        w = self.w
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        self.user.GetDC.argtypes, self.user.GetDC.restype = [w.HWND], w.HDC
        self.user.ReleaseDC.argtypes, self.user.ReleaseDC.restype = [w.HWND, w.HDC], ctypes.c_int
        signatures = {
            "CreateCompatibleDC": ([w.HDC], w.HDC),
            "CreateCompatibleBitmap": ([w.HDC, ctypes.c_int, ctypes.c_int], w.HBITMAP),
            "SelectObject": ([w.HDC, w.HANDLE], w.HANDLE),
            "BitBlt": (
                [w.HDC] + [ctypes.c_int] * 4 + [w.HDC] + [ctypes.c_int] * 2 + [w.DWORD],
                w.BOOL,
            ),
            "GetDIBits": (
                [w.HDC, w.HBITMAP, w.UINT, w.UINT, ctypes.c_void_p, ctypes.c_void_p, w.UINT],
                ctypes.c_int,
            ),
            "DeleteObject": ([w.HANDLE], w.BOOL),
            "DeleteDC": ([w.HDC], w.BOOL),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(gdi, name)
            function.argtypes, function.restype = arguments, result
        desktop = memory = bitmap = previous = None
        try:
            desktop = self.user.GetDC(None)
            self.check(desktop, "obtain screenshot desktop DC")
            memory = gdi.CreateCompatibleDC(desktop)
            self.check(memory, "allocate screenshot memory DC")
            bitmap = gdi.CreateCompatibleBitmap(desktop, width, height)
            self.check(bitmap, "allocate screenshot bitmap")
            previous = gdi.SelectObject(memory, bitmap)
            require(
                previous and previous != ctypes.c_void_p(-1).value,
                "cannot select screenshot bitmap",
            )
            self.check(
                gdi.BitBlt(memory, 0, 0, width, height, desktop, left, top, 0x00CC0020),
                "capture actual desktop pixels",
            )
            self.check(gdi.SelectObject(memory, previous), "restore screenshot bitmap selection")
            previous = None
            header = ctypes.create_string_buffer(
                struct.pack(
                    "<IiiHHIIiiII", 40, width, -height, 1, 32, 0, width * height * 4, 0, 0, 0, 0
                )
            )
            pixels = ctypes.create_string_buffer(width * height * 4)
            require(
                gdi.GetDIBits(memory, bitmap, 0, height, pixels, header, 0) == height,
                "cannot read complete screenshot pixels",
            )
            raw, scanlines = pixels.raw, bytearray()
            for row in range(height):
                scanlines.append(0)
                start = row * width * 4
                for offset in range(start, start + width * 4, 4):
                    scanlines.extend((raw[offset + 2], raw[offset + 1], raw[offset]))

            def chunk(kind, content):
                return (
                    struct.pack(">I", len(content))
                    + kind
                    + content
                    + struct.pack(">I", zlib.crc32(kind + content))
                )

            png = (
                b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(scanlines, 6))
                + chunk(b"IEND", b"")
            )
            require(len(png) <= 16 * 1024 * 1024, "screenshot PNG exceeds budget")
            with output.open("xb") as held:
                held.write(png)
            geometry_receipt = self.capture_receipt(child, window, output, geometry_before, png)
            return {
                "path": output.name,
                "bytes": len(png),
                "sha256": digest(png),
                "width": width,
                "height": height,
                "window": window,
                "geometry_receipt": geometry_receipt,
                "method": "actual_desktop_crop_at_verified_owned_window_bounds",
            }
        finally:
            if previous and memory:
                gdi.SelectObject(memory, previous)
            if bitmap:
                gdi.DeleteObject(bitmap)
            if memory:
                gdi.DeleteDC(memory)
            if desktop:
                self.user.ReleaseDC(None, desktop)


class EntryProcess:
    def __init__(self, native, carrier, output, label):
        self.native, self.child = native, None
        self.carrier, self.output, self.label = carrier, output, label
        self.record = {
            "label": label,
            "passed": False,
            "terminate_used": False,
            "kill_used": False,
            "windows": [],
        }
        self.stdout = (output / (label + ".stdout.txt")).open("xb")
        try:
            self.stderr = (output / (label + ".stderr.txt")).open("xb")
        except BaseException:
            self.stdout.close()
            raise
        self.process = None
        self.cleaned = False

    def start(self, environment):
        system_directory = self.native.system_directory()
        command = Path(str(system_command_path(system_directory, environment)))
        actual = command_line(command, self.carrier / ENTRY)
        system_file = {
            "source": "GetSystemDirectoryW",
            "system_directory": system_directory,
            "command": str(command),
        }
        self.record["system_command_file"] = system_file
        with held_system_command(command, system_file):
            self.process = subprocess.Popen(
                actual,
                executable=str(command),
                cwd=self.output,
                env=environment,
                stdin=subprocess.PIPE,
                stdout=self.stdout,
                stderr=self.stderr,
                shell=False,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            )
            self.record.update(
                command_line=actual,
                started_monotonic=time.monotonic(),
                cmd_identity=self.native.identity(int(self.process._handle)),
            )
            require(
                self.record["cmd_identity"]["pid"] == self.process.pid
                and Path(self.record["cmd_identity"]["executable"]) == command,
                "held CMD process identity differs",
            )
        # Only the entry's documented error pause consumes this. The product
        # receives no automated command, install action or acceptance result.
        self.process.stdin.write(b"\r\n")
        self.process.stdin.flush()

    def attach_child(self, deadline):
        while time.monotonic() < deadline:
            require(
                self.process.poll() is None, "CMD exited before its private Python was observed"
            )
            children = self.native.children(self.process.pid)
            require(len(children) <= 1, "CMD has multiple private Python candidates")
            if children:
                handle = self.native.kernel.OpenProcess(
                    0x1000 | 0x100000 | 0x0001, False, children[0]
                )
                self.native.check(handle, "retain owned private Python handle")
                try:
                    identity = self.native.identity(handle)
                    require(
                        not self.native.exited(handle)
                        and self.process.poll() is None
                        and children[0] in self.native.children(self.process.pid)
                        and identity["pid"] == children[0]
                        and identity["created_filetime"]
                        >= self.record["cmd_identity"]["created_filetime"]
                        and Path(identity["executable"]) == self.carrier / "runtime/python.exe",
                        "private Python parent, creation time or executable differs",
                    )
                    self.child = {"handle": handle, "identity": identity}
                    self.record["private_python_identity"] = identity
                    self.record["parent_pid_verified_while_CMD_held_alive"] = self.process.pid
                    return
                except BaseException:
                    self.native.kernel.CloseHandle(handle)
                    raise
            time.sleep(0.05)
        raise TimeoutError("private Python child was not observed before the deadline")

    def window(self, expected_title):
        deadline = self.record["started_monotonic"] + WINDOW_SECONDS
        if self.child is None:
            self.attach_child(deadline)
        stable, stable_since, stable_samples = None, None, 0
        readiness = self.record.setdefault(
            "window_readiness",
            {
                "samples": 0,
                "first": None,
                "last": None,
                "required_stable_seconds": WINDOW_STABLE_SECONDS,
                "required_stable_samples": WINDOW_STABLE_SAMPLES,
            },
        )
        while time.monotonic() < deadline:
            require(
                not self.native.exited(self.child["handle"]),
                "private Python exited before its window",
            )
            windows = self.native.windows(self.child)
            candidates = [w for w in windows if w["title"] == expected_title]
            wrong = [w for w in windows if w["title"] in {TITLE, ERROR_TITLE} - {expected_title}]
            if wrong:
                self.record["unexpected_windows"] = wrong
                raise AssertionError("entry showed the wrong owned window")
            require(len(candidates) <= 1, "entry window is ambiguous")
            if candidates:
                window = candidates[0]
                require(
                    window["rect"][2] > window["rect"][0] and window["rect"][3] > window["rect"][1],
                    "owned window is empty",
                )
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                if remaining_ms <= 0:
                    break
                observed = self.native.readiness(
                    self.child, window, timeout_ms=min(100, remaining_ms)
                )
                now = time.monotonic()
                readiness["samples"] += 1
                if readiness["first"] is None:
                    readiness["first"] = observed
                readiness["last"] = observed
                eligible = (
                    observed["message_loop_responsive"]
                    and not observed["pending_frame_paint"]
                    and observed["same_window_after_observation"]
                    and (
                        expected_title != TITLE
                        or (
                            observed["geometry"]["frame_inside_work_area"]
                            and observed["geometry"]["client_inside_work_area"]
                        )
                    )
                )
                if not eligible:
                    stable, stable_since, stable_samples = None, None, 0
                elif stable != observed:
                    stable, stable_since, stable_samples = observed, now, 1
                else:
                    stable_samples += 1
                readiness["stable_samples"] = stable_samples
                readiness["stable_for_seconds"] = 0 if stable_since is None else now - stable_since
                if (
                    eligible
                    and now < deadline
                    and stable_samples >= WINDOW_STABLE_SAMPLES
                    and readiness["stable_for_seconds"] >= WINDOW_STABLE_SECONDS
                ):
                    self.record["windows"].append(window)
                    self.record["window_observed_monotonic"] = now
                    return window
            else:
                stable, stable_since, stable_samples = None, None, 0
            time.sleep(0.05)
        raise TimeoutError("owned visible window was not ready before the deadline")

    def normal_close(self, window, expected_exit):
        self.native.close_window(self.child, window)
        self.record["close_requested_monotonic"] = time.monotonic()
        deadline = time.monotonic() + EXIT_SECONDS
        while time.monotonic() < deadline:
            if self.native.exited(self.child["handle"]) and self.process.poll() is not None:
                code = self.native.exit_code(self.child["handle"])
                self.record.update(
                    private_python_exit_code=code,
                    cmd_exit_code=self.process.returncode,
                    actual_exit_monotonic=time.monotonic(),
                    normal_exit=True,
                )
                require(
                    code == expected_exit == self.process.returncode,
                    "private Python/CMD actual exits differ from the expected result",
                )
                self.record["passed"] = True
                return
            time.sleep(0.05)
        self.record["normal_exit"] = False
        raise TimeoutError("entry failed to exit normally after the owned window close")

    def cleanup(self):
        if self.cleaned:
            require(not self.record.get("cleanup_errors"), "previous entry cleanup failed")
            return
        errors = []
        try:
            if self.child is None and self.process is not None and self.process.poll() is None:
                # A failure between Popen and ordinary child attachment still
                # requires exact ancestry/executable proof before any child action.
                self.attach_child(time.monotonic() + 2)
        except BaseException as error:
            errors.append(
                "child attachment during cleanup: " + type(error).__name__ + ": " + str(error)
            )
        try:
            if self.child is not None and not self.native.exited(self.child["handle"]):
                for window in self.native.windows(self.child):
                    if window["title"] in {TITLE, ERROR_TITLE}:
                        self.native.close_window(self.child, window)
                deadline = time.monotonic() + 15
                while not self.native.exited(self.child["handle"]) and time.monotonic() < deadline:
                    time.sleep(0.05)
                if not self.native.exited(self.child["handle"]):
                    self.record.update(terminate_used=True, passed=False, normal_exit=False)
                    self.native.check(
                        self.native.kernel.TerminateProcess(self.child["handle"], 1),
                        "terminate only retained owned child after failed cleanup",
                    )
                    require(
                        self.native.kernel.WaitForSingleObject(self.child["handle"], 10000) == 0,
                        "owned child still running after failed cleanup",
                    )
        except BaseException as error:
            errors.append("owned child cleanup: " + type(error).__name__ + ": " + str(error))
        try:
            if self.process is not None and self.process.poll() is None:
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.record.update(terminate_used=True, passed=False, normal_exit=False)
                    self.process.terminate()
                    self.process.wait(timeout=10)
        except BaseException as error:
            errors.append("owned CMD cleanup: " + type(error).__name__ + ": " + str(error))
        finally:
            if self.child is not None:
                if not self.native.kernel.CloseHandle(self.child["handle"]):
                    errors.append("CloseHandle failed for owned child")
                self.child = None
            if self.process is not None and self.process.stdin is not None:
                self.process.stdin.close()
            self.stdout.close()
            self.stderr.close()
            self.cleaned = True
            self.record["cleanup_errors"] = errors
            self.record["raw_logs"] = {
                name: descriptor(self.output / (self.label + "." + name + ".txt"), 4 * 1024 * 1024)
                for name in ("stdout", "stderr")
            }
            write(self.output / (self.label + ".process.json"), self.record)
        require(not errors, "owned entry cleanup failed: " + repr(errors))


def verify_location(carrier, state, expected_sha):
    raw = read(carrier / LOCATION, 64 * 1024)
    require(raw == read(state / LOCATION, 64 * 1024), "carrier/state location receipts differ")
    value = strict_json(raw)
    require(
        value["carrier_manifest_sha256"] == expected_sha
        and Path(value["carrier_path"]) == carrier
        and Path(value["runtime_path"]) == carrier / "runtime"
        and Path(value["state_path"]) == state
        and Path(value["manager_path"]) == state / "manager",
        "first-use receipt did not bind the actual selected paths",
    )
    for path, field in ((carrier, "carrier_identity"), (carrier / "runtime", "runtime_identity")):
        actual = plain(path).stat()
        require(
            value[field] == {"device": actual.st_dev, "inode": actual.st_ino},
            "location receipt directory identity differs",
        )
    return {"bytes": len(raw), "sha256": digest(raw), "value": value}


def locked_file_identity(path):
    info = plain(path).lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == 1,
        "held launch lock path is not a single private byte",
    )
    return {
        "device": info.st_dev,
        "inode": info.st_ino,
        "mode": info.st_mode,
        "links": info.st_nlink,
        "bytes": info.st_size,
        "birthtime_ns": getattr(info, "st_birthtime_ns", None),
    }


def check_materials(carrier, expected_sha):
    raw = read(carrier / MANIFEST, 8 * 1024 * 1024)
    require(digest(raw) == expected_sha, "carrier manifest is not the caller-approved identity")
    manifest = strict_json(raw)
    require(
        manifest["schema_version"] == 1
        and manifest["scope"] == "fixed_location_offline_private_player_carrier_v1"
        and all(
            manifest.get(key) is False
            for key in ("product_qualified", "ready_for_user_acceptance", "clean_machine_verified")
        ),
        "carrier scope is incorrect",
    )
    files = manifest["files"]
    require(
        isinstance(files, dict) and len(files) == manifest["file_count"] <= MAX_FILES,
        "carrier manifest file inventory is invalid",
    )
    for name, row in files.items():
        path = PurePosixPath(name)
        require(
            not path.is_absolute()
            and str(path) == name
            and ".." not in path.parts
            and "\\" not in name
            and ":" not in name
            and type(row["bytes"]) is int
            and 0 <= row["bytes"] <= MAX_FILE
            and re.fullmatch(r"[0-9a-f]{64}", row["sha256"]),
            "carrier file row is invalid",
        )
    actual = inventory(carrier)
    expected = {name: {key: row[key] for key in ("bytes", "sha256")} for name, row in files.items()}
    expected[MANIFEST] = {"bytes": len(raw), "sha256": digest(raw)}
    entry = read(carrier / ENTRY, 16384)
    require(entry == expected_entry(expected_sha), "CMD entry changed before execution")
    expected[ENTRY] = {"bytes": len(entry), "sha256": digest(entry)}
    require(
        actual["files"] == expected and actual["directories"] == manifest["directories"],
        "initial carrier bytes/inventory differ from the approved manifest",
    )
    return manifest, actual


def closed_initial_state(state):
    """Read only the two closed, locally created databases; never import product code."""
    manager = plain(state / "manager")
    result = {}

    def no_sidecars(path):
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(path) + suffix)
            require(
                not sidecar.exists() and not sidecar.is_symlink(),
                "closed initial database has a sidecar; preserve it without checkpointing",
            )

    for name, table in (("manager-runtime.sqlite", "events"), ("manager.sqlite", "entries")):
        path = plain(manager / name)
        no_sidecars(path)
        original = read(path, 4 * 1024 * 1024)
        no_sidecars(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as database:
            database.execute("PRAGMA query_only=ON")
            database.execute("PRAGMA trusted_schema=OFF")
            require(
                database.execute("PRAGMA user_version").fetchone() == (1,),
                "initial manager database schema differs",
            )
            objects = {
                (kind, name)
                for kind, name in database.execute("SELECT type,name FROM sqlite_master").fetchall()
                if not name.startswith("sqlite_")
            }
            expected = (
                {("table", "events")}
                if table == "events"
                else {("table", "entries"), ("table", "active")}
            )
            require(objects == expected, "initial manager database object schema differs")
            count = database.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
            require(count == 0, "opening the manager implicitly prepared or performed an operation")
            result[table + "_count"] = count
            if table == "entries":
                rows = database.execute("SELECT id,raw,sha256 FROM active").fetchall()
                require(len(rows) == 1 and rows[0][0] == 1, "initial active state is ambiguous")
                raw = rows[0][1].encode()
                active = strict_json(raw)
                require(
                    digest(raw) == rows[0][2]
                    and isinstance(active, dict)
                    and set(active)
                    == {"schema_version", "revision", "release_id", "workspace_id", "nonce"}
                    and type(active["schema_version"]) is int
                    and active["schema_version"] == 1
                    and type(active["revision"]) is int
                    and active["revision"] == 0
                    and isinstance(active["nonce"], str)
                    and re.fullmatch(r"[0-9a-f]{32}", active["nonce"])
                    and active["release_id"] is None
                    and active["workspace_id"] is None,
                    "an application was implicitly selected",
                )
                result["active"] = active
        no_sidecars(path)
        require(
            read(path, 4 * 1024 * 1024) == original, "closed manager database changed during read"
        )
        no_sidecars(path)
        result[name] = {"bytes": len(original), "sha256": digest(original)}
    for name in ("releases", "workspaces", "snapshots"):
        require(
            not list(plain(manager / name).iterdir()), "first-use manager created business content"
        )
    return result


def exercise_damaged_profile_copy(profile, state, output, baseline, attempt):
    """Keep the healthy, closed profile intact. Exercise only a new copy at its bound path."""
    manager = state.relative_to(profile) / "manager"
    retained = output / "profile-files"
    require(not retained.exists() and not retained.is_symlink(), "healthy profile already exists")
    require(inventory(profile) == baseline, "healthy profile changed before preservation")
    profile.rename(retained)
    profile.mkdir()
    for name in sorted(baseline["directories"]):
        (profile / name).mkdir()
    for name, row in baseline["files"].items():
        raw = read(retained / name, 4 * 1024 * 1024)
        require({"bytes": len(raw), "sha256": digest(raw)} == row, "healthy file changed")
        with (profile / name).open("xb") as held:
            held.write(raw)
    require(inventory(profile) == baseline, "disposable profile copy differs")

    for name in ("manager.sqlite", "manager-runtime.sqlite"):
        path = plain(profile / manager / name)
        for damage in ("missing", "empty"):
            label = f"{damage}-{name}"
            saved = output / (label + ".original")
            require(not saved.exists() and not saved.is_symlink(), "backup already exists")
            path.rename(saved)
            if damage == "empty":
                with path.open("xb"):
                    pass
            before = inventory(profile)
            write(output / (label + ".before.json"), before)
            attempt(label, name)
            after = inventory(profile)
            write(output / (label + ".after.json"), after)
            require(after == before, "rejected entry modified the damaged profile: " + label)
            if damage == "empty":
                require(read(path, 0) == b"", "empty database was replaced")
                empty = output / (label + ".empty")
                require(not empty.exists() and not empty.is_symlink(), "damage evidence exists")
                path.rename(empty)
            require(not path.exists() and not path.is_symlink(), "restore would overwrite a file")
            with path.open("xb") as held:
                held.write(read(saved, 4 * 1024 * 1024))
            require(
                inventory(profile) == baseline, "database restoration changed profile: " + label
            )
    attempt("restored-profile", None)
    require(inventory(profile) == baseline, "healthy profile changed after restored entry")
    require(inventory(retained) == baseline, "original healthy profile changed")


def verify(args, output, report):
    require(
        os.name == "nt", "this gate requires actual Windows; no platform substitution is permitted"
    )
    carrier, forbidden = plain(args.carrier), plain(args.forbid_checkout)
    require(
        not carrier.is_relative_to(forbidden)
        and not output.is_relative_to(forbidden)
        and not Path(__file__).absolute().is_relative_to(forbidden),
        "carrier, driver and output must be outside the checkout",
    )
    require(
        not carrier.is_relative_to(output) and not output.is_relative_to(carrier),
        "gate output must be separate from all carrier inputs",
    )
    manifest, baseline = check_materials(carrier, args.manifest_sha256)
    write(output / "carrier-before.json", baseline)
    report.update(
        actual_windows=True,
        carrier_manifest_sha256=args.manifest_sha256,
        carrier_path=str(carrier),
        component_bindings=manifest["components"],
    )
    temporary = output / "temporary"
    temporary.mkdir()
    profile, scratch = temporary / "独立 用户数据", temporary / "scratch"
    profile.mkdir()
    scratch.mkdir()
    environment = restricted_environment(profile, scratch)
    state = profile / "MapleVision/private-carrier-v1" / args.manifest_sha256
    lock_name = "MapleVision/private-carrier-v1/" + args.manifest_sha256 + ".lock"
    native, processes = Windows(), []
    report["cases"] = []

    def launch(label):
        process = EntryProcess(native, carrier, output, label)
        processes.append(process)
        report["cases"].append(process.record)
        process.start(environment)
        return process

    try:
        report["phase"] = "first_actual_CMD_launch"
        first = launch("first-open")
        window = first.window(TITLE)
        first.record["screenshot"] = native.screenshot(
            first.child, window, output / "first-open.png"
        )
        binding = verify_location(carrier, state, args.manifest_sha256)
        write(output / "location-binding.json", binding)
        # The first process holds a real Windows byte lock. Observe the other
        # bytes without trying to read through that mandatory lock.
        before_duplicate = inventory(profile, omit=frozenset({lock_name}))
        lock_before = locked_file_identity(profile / lock_name)
        write(output / "profile-before-duplicate.json", before_duplicate)
        report["phase"] = "second_actual_CMD_rejected_while_first_held"
        duplicate = launch("duplicate-open")
        error_window = duplicate.window(ERROR_TITLE)
        duplicate.record["screenshot"] = native.screenshot(
            duplicate.child, error_window, output / "duplicate-open.png"
        )
        require(not native.exited(first.child["handle"]), "first launcher was displaced")
        duplicate.normal_close(error_window, 1)
        duplicate.cleanup()
        processes.remove(duplicate)
        require(
            inventory(profile, omit=frozenset({lock_name})) == before_duplicate,
            "duplicate entry altered the first state",
        )
        require(
            locked_file_identity(profile / lock_name) == lock_before,
            "duplicate entry replaced the held launch lock path",
        )
        report["held_launch_lock_identity"] = lock_before
        require(
            verify_location(carrier, state, args.manifest_sha256) == binding,
            "duplicate entry changed location bindings",
        )
        first.normal_close(window, 0)
        first.cleanup()
        processes.remove(first)
        require(read(profile / lock_name, 1) == b"1", "closed launch lock bytes changed")
        after_first = inventory(profile)
        write(output / "profile-after-first-close.json", after_first)
        initial_state = closed_initial_state(state)
        write(output / "initial-manager-state.json", initial_state)
        report["phase"] = "reopen_same_CMD_and_close_normally"
        reopened = launch("reopen")
        window = reopened.window(TITLE)
        reopened.record["screenshot"] = native.screenshot(
            reopened.child, window, output / "reopen.png"
        )
        require(
            verify_location(carrier, state, args.manifest_sha256) == binding,
            "reopen changed the fixed-location receipt",
        )
        reopened.normal_close(window, 0)
        reopened.cleanup()
        processes.remove(reopened)
        require(inventory(profile) == after_first, "reopen silently changed retained state")
        require(
            closed_initial_state(state) == initial_state,
            "reopen changed empty initial manager state",
        )
        current = inventory(carrier, omit=frozenset({LOCATION}))
        require(current == baseline, "entry lifecycle changed approved carrier material")
        write(output / "carrier-after.json", current)
        closed_profile = inventory(profile)
        write(output / "profile-after-reopen.json", closed_profile)
        require(
            closed_profile["file_count"] <= 512
            and closed_profile["total_bytes"] <= 16 * 1024 * 1024
            and all(row["bytes"] <= 4 * 1024 * 1024 for row in closed_profile["files"].values()),
            "closed first-use profile exceeds its evidence budget",
        )

        def attempt(label, damaged_name):
            report["phase"] = label
            process = launch(label)
            window = process.window(ERROR_TITLE if damaged_name else TITLE)
            process.record["screenshot"] = native.screenshot(
                process.child, window, output / (label + ".png")
            )
            process.normal_close(window, 1 if damaged_name else 0)
            process.cleanup()
            processes.remove(process)
            if damaged_name:
                stderr = read(output / (label + ".stderr.txt"), 4 * 1024 * 1024).decode("utf-8")
                require(
                    f"原管理数据库 {damaged_name} 缺失或为空。" in stderr,
                    "actual failure did not identify the damaged database",
                )

        exercise_damaged_profile_copy(profile, state, output, closed_profile, attempt)
        require(
            closed_initial_state(state) == initial_state
            and verify_location(carrier, state, args.manifest_sha256) == binding,
            "restored profile differs from the original closed databases or binding",
        )
        require(inventory(carrier, omit=frozenset({LOCATION})) == baseline, "carrier changed")
        report.update(
            phase="restored_profile_reopened_after_four_database_rejections",
            retained_profile_restored_and_reopened=True,
            carrier_materials_unchanged=True,
            location_binding=binding,
            real_user_acceptance_cases="not_run",
            no_implicit_installation_or_business_operation=True,
        )
    finally:
        errors = []
        for process in reversed(processes):
            try:
                process.cleanup()
            except BaseException as error:
                errors.append(type(error).__name__ + ": " + str(error))
        report["driver_cleanup"] = {"completed": not errors, "errors": errors}
        if errors:
            original = sys.exception()
            if original is not None:
                original.add_note("Driver cleanup also failed: " + repr(errors))
            else:
                raise AssertionError("driver cleanup did not complete: " + repr(errors))
    require(
        len(report["cases"]) == 8
        and all(
            row["passed"]
            and row["normal_exit"]
            and not row["terminate_used"]
            and not row["kill_used"]
            and not row["cleanup_errors"]
            for row in report["cases"]
        ),
        "a real entry case did not finish normally",
    )
    report["passed"] = True


def main(argv=None):
    driver = Path(__file__).absolute()
    observer_path = driver.parent / "observe_native_driver.py"
    spec = importlib.util.spec_from_file_location("private_carrier_entry_observer", observer_path)
    observer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(observer)
    lifecycle = observer.Lifecycle.from_environment(driver)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--carrier", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--forbid-checkout", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    require(
        re.fullmatch(r"[0-9a-f]{64}", args.manifest_sha256), "invalid approved manifest identity"
    )
    output = plain(args.output, missing=True)
    require(not output.exists(), "gate output must be a fresh directory")
    for source in (args.carrier, args.forbid_checkout, driver.parent):
        path = plain(source)
        require(
            not output.is_relative_to(path) and not path.is_relative_to(output),
            "output overlaps input",
        )
    output.mkdir(parents=True)
    report = {
        "schema_version": 1,
        "scope": "private_carrier_actual_CMD_entry_engineering_candidate",
        "phase": "preflight",
        "passed": False,
        "actual_windows": False,
        "clean_machine_verified": False,
        "outer_installer_verified": False,
        "application_installation_verified_by_this_gate": False,
        "full_a_b_matrix_verified": False,
        "ready_for_user_acceptance": False,
        "driver": descriptor(driver),
        "observer": descriptor(observer_path),
    }
    try:
        verify(args, output, report)
    except BaseException as error:
        report.update(passed=False, error={"type": type(error).__name__, "detail": str(error)})
        (output / "traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
    observer.mark(
        lifecycle,
        "post_verify",
        facts={"verify_returned": report["passed"], "cleanup": report.get("driver_cleanup")},
    )
    path = output / "private-carrier-entry-report.json"
    write(path, report)
    code = 0 if report["passed"] else 1
    observer.mark(
        lifecycle,
        "main_returning",
        exit_code=code,
        report=path,
        facts={"cleanup": report.get("driver_cleanup")},
    )
    print(json.dumps({"passed": report["passed"], "phase": report["phase"], "report": str(path)}))
    return code


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if getattr(stream, "reconfigure", None) is not None:
            stream.reconfigure(encoding="utf-8", errors="strict", line_buffering=True)
    raise SystemExit(main())
