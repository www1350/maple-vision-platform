"""Windows-only checks of the actual packaged Tk manager and distinct A/B releases.

The source checkout orchestrates the test only.  Every management helper is imported
from the completely verified candidate ZIP in a separate temporary directory.
"""

from __future__ import annotations

import argparse
import base64
import copy
import ctypes
import hashlib
import importlib
import io
import json
import os
import re
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from contextlib import closing, contextmanager
from email import policy
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

PREVIOUS_VERSION = "0.13.0"
CANDIDATE_VERSION = "0.16.0"
PREVIOUS_SHA256 = "6b7ffbc59af9410f1207221fa6493f5a8ae3444182ddce2b063cf6bc1c0e4ea4"
HELPERS = (
    "preview_common",
    "manager_storage",
    "manager_legacy",
    "manager_programs",
    "manager_runtime",
    "managed_server",
    "version_manager",
    "manager_ui",
    "manage",
)
EVIDENCE_FILE_BYTES = 128 * 1024 * 1024
EVIDENCE_TOTAL_BYTES = 512 * 1024 * 1024
# A complete owned environment can produce 40,000 per-entry removal receipts.
# Keep the partial first attempt and the explicitly confirmed remaining attempt.
EVIDENCE_MAX_FILES = 85_000
_timeout_lifecycle = None


def set_timeout_diagnostics(lifecycle: Any) -> None:
    """Register before work/environment restriction; the old entry stays optional."""
    global _timeout_lifecycle
    _timeout_lifecycle = lifecycle


def _raise_operation_timeout(
    message: str,
    *,
    label: str,
    elapsed_seconds: float,
    timeout_seconds: float,
    controller: Any,
) -> None:
    error = AssertionError(message)
    if _timeout_lifecycle is not None:
        try:
            _timeout_lifecycle.capture_operation_timeout(
                label,
                elapsed_seconds=elapsed_seconds,
                timeout_seconds=timeout_seconds,
                busy_kind=controller.busy_kind,
            )
        except Exception as diagnostic_error:
            error.add_note(
                "Deadline diagnostic could not be saved: "
                + type(diagnostic_error).__name__
                + ": "
                + str(diagnostic_error)[:1000]
            )
    # Busy was observed at the deadline. A late worker completion while writing
    # diagnostics cannot change this existing failure into a successful wait.
    raise error


def configure_output_streams() -> None:
    """Only this driver controls its own captured stdout/stderr encoding."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="strict", line_buffering=True)


def require(condition: object, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def wheel_metadata_version(raw: bytes) -> str:
    """Read the single RFC-style wheel version without assuming a line ending."""
    metadata = BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)
    require(not metadata.defects, "wheel metadata has malformed headers")
    versions = metadata.get_all("Version", [])
    require(
        len(versions) == 1 and isinstance(versions[0], str),
        "wheel metadata has an ambiguous distribution version",
    )
    return versions[0]


def strict_json(raw: bytes) -> dict[str, Any]:
    def pairs(items):
        value = {}
        for key, item in items:
            require(key not in value, "duplicate JSON key in candidate manifest")
            value[key] = item
        return value

    def invalid(value):
        raise ValueError("non-finite manifest value: " + value)

    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    require(isinstance(value, dict), "bundle manifest is not an object")
    return value


def bundle_payload(path: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Verify all ZIP members before importing even its integrity helper."""
    require(path.is_file() and not path.is_symlink(), "bundle is not a regular ZIP file")
    payload: dict[str, bytes] = {}
    folded = set()
    total = 0
    with zipfile.ZipFile(path) as archive:
        require(1 <= len(archive.infolist()) <= 129, "bundle member count outside fixed bounds")
        for member in archive.infolist():
            name = member.filename
            relative = PurePosixPath(name)
            require(
                not member.is_dir()
                and name
                and "\\" not in name
                and ":" not in name
                and not relative.is_absolute()
                and str(relative) == name
                and all(
                    part not in {".", ".."} and not part.endswith((".", " "))
                    for part in relative.parts
                )
                and name.casefold() not in folded
                and not stat.S_ISLNK(member.external_attr >> 16),
                "bundle contains an unsafe, duplicate or linked member",
            )
            folded.add(name.casefold())
            total += member.file_size
            require(
                0 <= member.file_size <= 256 * 1024 * 1024 and total <= 256 * 1024 * 1024,
                "bundle payload exceeds its fixed byte bound",
            )
            payload[name] = archive.read(member)
    manifest = strict_json(payload["manifest.json"])
    records = manifest["files"]
    require(isinstance(records, list), "bundle inventory is not a list")
    require(len(records) == len(payload) - 1, "bundle has unlisted or missing members")
    require(
        {row["path"] for row in records} == set(payload) - {"manifest.json"},
        "bundle inventory differs from actual files",
    )
    for row in records:
        raw = payload[row["path"]]
        require(
            len(raw) == row["bytes"] and sha(raw) == row["sha256"],
            "actual bundle member differs from its manifest: " + row["path"],
        )
    wheel = payload[manifest["package"]["wheel"]]
    require(sha(wheel) == manifest["package"]["wheel_sha256"], "actual wheel identity changed")
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        names = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        require(len(names) == 1, "wheel has an ambiguous distribution identity")
        metadata_version = wheel_metadata_version(archive.read(names[0]))
        require(
            metadata_version == manifest["package"]["version"],
            "manifest version is not the actual wheel version",
        )
    return manifest, payload


def extract_bootstrap(payload: dict[str, bytes], root: Path, forbidden: Path) -> dict[str, Any]:
    require(
        not root.exists() and not root.resolve().is_relative_to(forbidden),
        "manager bootstrap must be fresh and outside the checkout",
    )
    root.mkdir(parents=True)
    for name, raw in payload.items():
        destination = root.joinpath(*PurePosixPath(name).parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as stream:
            stream.write(raw)
    sys.path.insert(0, str(root))
    modules = {}
    require(
        all(name not in sys.modules for name in HELPERS),
        "management helper was imported before bundle verification",
    )
    for name in HELPERS:
        module = importlib.import_module(name)
        source = Path(module.__file__).resolve()
        require(
            source.parent == root.resolve() and not source.is_relative_to(forbidden),
            "manager imported a checkout or another release helper: " + name,
        )
        require(
            source.read_bytes() == payload[name + ".py"],
            "loaded manager helper bytes differ from verified candidate",
        )
        modules[name] = module
    manifest = modules["preview_common"].verify_bundle(root)
    require(
        manifest.get("version_manager") == modules["preview_common"].VERSION_MANAGER_CONTRACT,
        "candidate does not carry the independent manager contract",
    )
    require(
        manifest.get("version_maintenance")
        == modules["preview_common"].VERSION_MAINTENANCE_CONTRACT,
        "candidate does not carry the verified program maintenance contract",
    )
    require(
        manifest.get("legacy_preview_import")
        == modules["preview_common"].LEGACY_PREVIEW_IMPORT_CONTRACT,
        "candidate does not carry the explicit legacy import contract",
    )
    return modules


def request(origin: str, path: str, body: object | None = None, *, expected: int = 200) -> bytes:
    target = origin.rstrip("/") + path
    value = None if body is None else canonical(body)
    operation = Request(
        target, data=value, headers={} if value is None else {"Content-Type": "application/json"}
    )
    try:
        with urlopen(operation, timeout=30) as response:
            status, raw = response.status, response.read()
    except HTTPError as error:
        status, raw = error.code, error.read()
    require(
        status == expected,
        f"actual HTTP {path}: expected {expected}, received {status}: "
        + raw[:500].decode(errors="replace"),
    )
    return raw


def api(origin: str, path: str, body: object | None = None, *, expected: int = 200) -> Any:
    return json.loads(request(origin, path, body, expected=expected))


def dialog_select_zip(
    path: Path,
    errors: list[str],
    evidence: list[dict[str, Any]],
    *,
    dialog_title: str = "选择 Maple Vision 安装包",
    directory: bool = False,
    owner_hwnd: int | None = None,
) -> None:
    """Fill only this process's real Windows file dialog; never type into another app."""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, callback_type, wintypes.LPARAM]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetDlgItem.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetDlgItem.restype = wintypes.HWND
    user32.GetDlgCtrlID.argtypes = [wintypes.HWND]
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.IsChild.argtypes = [wintypes.HWND, wintypes.HWND]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    dialog = None
    controls = []
    folder_steps: dict[str, Any] = {"button_clicks": 0}

    def window_class(hwnd):
        name = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, name, len(name))
        return name.value

    def belongs(hwnd):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()

    def expected_dialog(hwnd):
        if not belongs(hwnd):
            return False
        title = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, title, len(title))
        return (
            title.value == dialog_title
            and window_class(hwnd) == "#32770"
            and (owner_hwnd is None or user32.GetWindow(hwnd, 4) == owner_hwnd)
        )

    def click_folder_button():
        require(expected_dialog(dialog), "folder dialog ownership changed before confirmation")
        button = user32.GetDlgItem(dialog, 1)
        require(
            button
            and belongs(button)
            and user32.GetParent(button) == dialog
            and window_class(button) == "Button"
            and user32.IsWindowVisible(button)
            and user32.IsWindowEnabled(button),
            "folder picker has no owned enabled confirmation button",
        )
        # Queue BM_CLICK on the button's GUI thread, which emits its own BN_CLICKED.
        require(user32.PostMessageW(button, 0x00F5, 0, 0), "folder button click was not posted")
        folder_steps["button_clicks"] += 1

    def current_folder_is_target():
        # Ask the shell for its current folder. Modern IFileDialog hosts can
        # leave CDM_GETFOLDERPATH unsupported; its breadcrumb toolbar is scoped
        # independently of the editable target field and of the search box.
        if not expected_dialog(dialog):
            require(
                not user32.IsWindow(dialog), "folder dialog ownership changed during navigation"
            )
            return None
        output = ctypes.create_unicode_buffer(32768)
        pointer = ctypes.cast(output, ctypes.c_void_p).value
        length = user32.SendMessageW(dialog, 0x0466, len(output), pointer)  # CDM_GETFOLDERPATH
        folder_steps["last_shell_folder_query_result"] = length
        if 0 < length < len(output) and Path(output.value) == path:
            return "CDM_GETFOLDERPATH"
        for row in controls:
            if row["class"] != "ToolbarWindow32" or row["parent_class"] != "Breadcrumb Parent":
                continue
            toolbar = row["handle"]
            parent = user32.GetParent(toolbar)
            if not (
                user32.IsChild(dialog, toolbar)
                and belongs(toolbar)
                and window_class(parent) == "Breadcrumb Parent"
                and user32.IsWindowVisible(toolbar)
            ):
                continue
            output.value = ""
            user32.GetWindowTextW(toolbar, output, len(output))
            folder_steps["last_shell_breadcrumb"] = output.value[:512]
            # Accept a complete filesystem path, optionally preceded by the
            # localized "Address:" label. A last-component match is ambiguous.
            address = re.fullmatch(
                r"(?:[^/\\:：]{1,40}[:：]\s*)?([A-Za-z]:[\\/].*|\\\\.+)", output.value
            )
            if address and Path(address[1]) == path:
                return "shell_breadcrumb_absolute_path"
        return None

    def set_edit(value):
        require(
            expected_dialog(dialog)
            and user32.IsChild(dialog, filename)
            and belongs(filename)
            and window_class(filename) == "Edit",
            "picker path control ownership changed",
        )
        buffer = ctypes.create_unicode_buffer(value)
        require(
            user32.SendMessageW(filename, 0x000C, 0, ctypes.cast(buffer, ctypes.c_void_p).value),
            "the Windows picker did not accept the selected path",
        )
        copied = ctypes.create_unicode_buffer(len(buffer) + 1)
        user32.GetWindowTextW(filename, copied, len(copied))
        require(copied.value == value, "the Windows picker path differs from the requested value")

    try:
        if directory:
            require(
                path.is_absolute() and path.is_dir(),
                "folder picker requires an existing absolute directory",
            )
        if owner_hwnd is not None:
            require(
                user32.IsWindow(owner_hwnd) and belongs(owner_hwnd), "invalid picker owner HWND"
            )
        deadline = time.monotonic() + 20
        while dialog is None and time.monotonic() < deadline:
            found = []

            @callback_type
            def collect(hwnd, _parameter):
                if expected_dialog(hwnd):
                    found.append(hwnd)
                return True

            user32.EnumWindows(collect, 0)
            if found:
                require(len(found) == 1, "multiple same-process selection dialogs are ambiguous")
                dialog = found[0]
                break
            time.sleep(0.05)
        require(dialog is not None, "the real Windows picker did not appear: " + dialog_title)

        @callback_type
        def child_control(hwnd, _parameter):
            name, parent_name = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
            parent = user32.GetParent(hwnd)
            user32.GetClassNameW(hwnd, name, len(name))
            user32.GetClassNameW(parent, parent_name, len(parent_name))
            controls.append(
                {
                    "handle": hwnd,
                    "class": name.value,
                    "id": user32.GetDlgCtrlID(hwnd),
                    "parent_class": parent_name.value,
                    "parent_id": user32.GetDlgCtrlID(parent),
                    "visible": bool(user32.IsWindowVisible(hwnd)),
                    "enabled": bool(user32.IsWindowEnabled(hwnd)),
                }
            )
            return True

        user32.EnumChildWindows(dialog, child_control, 0)
        # Legacy common dialogs expose edt1. Modern dialogs nest the visible
        # filename/folder Edit in a ComboBox; the search box is a different parent.
        # Current Tk chooseDirectory uses the native IFileDialog folder picker.
        # Do not send legacy SHBrowseForFolder messages to that modern dialog.
        filename_controls = [
            row
            for row in controls
            if row["class"] == "Edit"
            and row["visible"]
            and row["enabled"]
            and (
                row["id"] == 0x480
                or row["parent_id"] == 0x47C
                or row["parent_class"] in {"ComboBox", "ComboBoxEx32"}
            )
        ]
        require(
            len(filename_controls) == 1,
            "Windows picker did not expose one unambiguous path control: " + repr(controls),
        )
        filename = filename_controls[0]["handle"]
        if directory:
            set_edit(str(path))
            folder_steps["absolute_path_read_back"] = True
            click_folder_button()
        else:
            value = ctypes.create_unicode_buffer(str(path))
            require(
                user32.SendMessageW(filename, 0x000C, 0, ctypes.cast(value, ctypes.c_void_p).value),
                "the Windows picker did not accept the selected path",
            )
            user32.PostMessageW(dialog, 0x0111, 1, 0)
        deadline = time.monotonic() + 15
        while user32.IsWindow(dialog) and time.monotonic() < deadline:
            time.sleep(0.05)
            if directory and folder_steps["button_clicks"] == 1 and user32.IsWindow(dialog):
                proof = current_folder_is_target()
                if proof:
                    folder_steps["current_folder_proof"] = proof
                    set_edit("")
                    click_folder_button()
        require(not user32.IsWindow(dialog), "the Windows picker did not complete selection")
        evidence.append(
            {
                "native_dialog": True,
                "same_process_only": True,
                **(
                    {"owner_hwnd_matched": owner_hwnd is not None, **folder_steps}
                    if directory
                    else {}
                ),
                "dialog_title": dialog_title,
                "selection_kind": "directory" if directory else "zip",
                ("selected_directory" if directory else "selected_zip"): (
                    str(path) if directory else path.name
                ),
                "filename_control": {
                    key: value for key, value in filename_controls[0].items() if key != "handle"
                },
            }
        )
    except BaseException as error:
        evidence.append(
            {
                "native_dialog": dialog is not None,
                "same_process_only": True,
                "dialog_title": dialog_title,
                "selection_kind": "directory" if directory else "zip",
                "selection_completed": False,
                **(
                    {
                        "owner_hwnd_matched": owner_hwnd is not None and dialog is not None,
                        **folder_steps,
                    }
                    if directory
                    else {}
                ),
                "controls": controls,
            }
        )
        errors.append(type(error).__name__ + ": " + str(error))
        if dialog is not None and user32.IsWindow(dialog) and expected_dialog(dialog):
            user32.PostMessageW(dialog, 0x0010, 0, 0)


class NativeManager:
    def __init__(self, modules: dict[str, Any], root: Path, output: Path, forbidden: Path) -> None:
        import tkinter as tk

        self.modules, self.manager_root = modules, root
        self.ui_thread = threading.get_ident()
        self.root = tk.Tk()
        self.service = modules["version_manager"].VersionManager(root)
        self.open_requests: list[str] = []
        self.window = modules["manager_ui"].VersionManagerWindow(
            self.root, self.service, open_browser=self.open_requests.append
        )
        self._controller = self.window.controller
        self.output, self.forbidden = output, forbidden
        self.dialog_evidence: list[dict[str, Any]] = []
        self.identities: list[dict[str, Any]] = []
        self.last_confirmed_plan: dict[str, Any] | None = None
        self.beats = 0
        self._last_progress = time.monotonic()
        self._beat_after: str | None = self.root.after(25, self._beat)
        self.root.bind("<Destroy>", self._root_destroyed, add="+")
        self.wait()

    @property
    def controller(self):
        return self._controller

    def _cancel_beat(self) -> None:
        if self._beat_after is not None:
            self.root.after_cancel(self._beat_after)
            self._beat_after = None

    def _root_destroyed(self, event: Any) -> None:
        # Root bindings also receive descendant destruction events. Only this
        # actual root owns our heartbeat; product code does not know this timer.
        if event.widget is self.root:
            self._cancel_beat()

    def _beat(self) -> None:
        self._beat_after = None
        self.beats += 1
        if not self.controller.closed:
            self._beat_after = self.root.after(25, self._beat)

    def release_closed_ui(self) -> None:
        if threading.get_ident() != self.ui_thread:
            raise RuntimeError("native UI disposal must run on its creating thread")
        require(
            self.controller.closed and not self.controller.busy and self.controller.tasks.closed,
            "native UI cannot be released before completed business/worker close",
        )
        self._cancel_beat()
        if self.window is not None:
            self.window.dispose()
            self.window = None
        self.root = None

    def pump(self) -> None:
        if self.controller.closed:
            return
        self.root.update_idletasks()
        self.root.update()
        if self.controller.closed:
            self.release_closed_ui()
        time.sleep(0.02)

    def cleanup_after_failure(self, *, timeout: float = 60) -> None:
        """Finish only already-requested work, then close our owned service.

        A timeout or failed service stop/close remains an error. Never destroy a
        window while its worker may still be running, or force a business close
        merely to make Tk teardown convenient.
        """
        if threading.get_ident() != self.ui_thread:
            raise RuntimeError("native failure cleanup must run on its creating thread")
        started = time.monotonic()
        deadline = started + timeout
        while self.controller.busy and time.monotonic() < deadline:
            self.pump()
        if self.controller.busy:
            _raise_operation_timeout(
                "native cleanup still has an unfinished operation",
                label="native_cleanup_deadline",
                elapsed_seconds=time.monotonic() - started,
                timeout_seconds=timeout,
                controller=self.controller,
            )
        if not self.controller.closed:
            state = self.service.status()
            if state["runtime"].get("can_stop"):
                plan = self.service.plan_stop()
                self.service.stop(plan["token"], plan["expected_revision"])
            self.service.close()
            self.controller.tasks.close()
            self.controller.closed = True
        self.release_closed_ui()

    def wait(self, *, error: bool = False, timeout: float = 900) -> dict[str, Any]:
        started, initial_beats = time.monotonic(), self.beats
        deadline = started + timeout
        while self.controller.busy and time.monotonic() < deadline:
            self.pump()
            if time.monotonic() - self._last_progress >= 20:
                print(self.controller.notice, flush=True)
                self._last_progress = time.monotonic()
        if self.controller.busy:
            _raise_operation_timeout(
                "manager operation exceeded its deadline",
                label="native_wait_deadline",
                elapsed_seconds=time.monotonic() - started,
                timeout_seconds=timeout,
                controller=self.controller,
            )
        self.pump()
        if time.monotonic() - started > 0.5:
            require(
                self.beats > initial_beats, "Tk event processing stopped during background work"
            )
        require(
            bool(self.controller.error) is error,
            "unexpected manager result: " + self.controller.error_detail,
        )
        require(
            self.controller.status_current and self.controller.status is not None,
            "manager did not expose a current usable status",
        )
        return copy.deepcopy(self.controller.status)

    def screenshot(self, name: str, *, window: Any = None) -> None:
        from PIL import ImageGrab

        window = self.root if window is None else window
        window.lift()
        self.pump()
        box = (
            window.winfo_rootx(),
            window.winfo_rooty(),
            window.winfo_rootx() + window.winfo_width(),
            window.winfo_rooty() + window.winfo_height(),
        )
        ImageGrab.grab(bbox=box).save(self.output / (name + ".png"))

    def choose(
        self, path: Path, version: str | None, *, error: bool = False
    ) -> dict[str, Any] | None:
        require(str(self.window.choose_button.cget("state")) == "normal", "ZIP choice is disabled")
        failures: list[str] = []
        chooser = threading.Thread(
            target=dialog_select_zip, args=(path, failures, self.dialog_evidence), daemon=True
        )
        chooser.start()
        self.window.choose_button.invoke()
        chooser.join(timeout=1)
        require(
            not chooser.is_alive() and not failures, "native ZIP chooser failed: " + repr(failures)
        )
        self.wait(error=error)
        require(
            self.controller.selected_zip == path,
            "UI did not select the exact ZIP entered in its dialog",
        )
        if error:
            require(self.controller.plan is None, "failed import left a confirmable plan")
            return None
        plan = copy.deepcopy(self.controller.plan)
        require(
            plan is not None and plan["target_release"]["package"]["version"] == version,
            "native UI displayed the wrong actual candidate version",
        )
        require(
            version in self.window.plan_text.get("1.0", "end"),
            "actual candidate version was not visible before confirmation",
        )
        return plan

    def confirm(self, action: str, *, error: bool = False) -> dict[str, Any]:
        plan = self.controller.plan
        require(
            plan is not None and plan["action"] == action, "no exact reviewed action to confirm"
        )
        require(
            str(self.window.confirm_button.cget("state")) == "normal",
            "actual confirm control is disabled",
        )
        initial_beats, started = self.beats, time.monotonic()
        self.last_confirmed_plan = copy.deepcopy(plan)
        self.window.confirm_button.invoke()
        result = self.wait(error=error)
        if time.monotonic() - started > 0.5:
            require(
                self.beats - initial_beats >= 3, "native Tk UI did not stay responsive during work"
            )
        require(
            self.controller.plan is None, "completed or failed action retained old confirmation"
        )
        return result

    def start(self, version: str) -> tuple[str, dict[str, Any]]:
        self.window.start_button.invoke()
        self.wait()
        state = self.confirm("start")
        require(
            state["runtime"]["state"] == "running" and state["runtime"]["version"] == version,
            "the requested installed release did not actually start",
        )
        ready = copy.deepcopy(self.service.runtime.ready)
        require(
            ready and ready["identity"]["version"] == version, "private installed identity missing"
        )
        identity = ready["identity"]
        prefix, module = Path(identity["prefix"]).resolve(), Path(identity["module"]).resolve()
        bundle = self.service.storage.release_path(state["active_release"]["release_id"]).resolve()
        require(
            prefix == (bundle / ".venv").resolve() and Path(ready["bundle"]).resolve() == bundle,
            "actual child used another release's installation environment",
        )
        require(
            module.is_relative_to(prefix) and not module.is_relative_to(self.forbidden),
            "managed app imported checkout or another version",
        )
        require(
            Path(identity["python"]).resolve().is_relative_to(prefix),
            "managed interpreter is not the release's independent environment",
        )
        require(
            Path(ready["workspace"]).resolve()
            == Path(state["active_workspace"]["data_path"]).resolve(),
            "owned child used another data generation",
        )
        require(
            ready["instance_id"] == state["runtime"]["instance_id"],
            "runtime identity differs from private owned handshake",
        )
        require(
            self.open_requests[-1] == state["runtime"]["url"],
            "UI did not request the verified instance URL",
        )
        self.identities.append(
            {
                key: ready[key]
                for key in ("identity", "pid", "workspace", "bundle", "instance_id", "url")
            }
        )
        return state["runtime"]["url"].rstrip("/"), state

    def stop(self) -> dict[str, Any]:
        self.window.stop_button.invoke()
        self.wait()
        state = self.confirm("stop")
        require(
            state["runtime"]["state"] == "stopped", "normal stop left the managed child running"
        )
        receipt = self.service.runtime.last_exit
        require(
            receipt
            and receipt["graceful"] is True
            and receipt["parent_disconnected"] is False
            and receipt["exit_code"] == 0,
            "stop did not have a real normal-shutdown receipt",
        )
        return state

    def switch(self, identity: str, version: str, *, recovery: bool = False) -> dict[str, Any]:
        self.window.version_table.selection_set(identity)
        self.window.version_table.event_generate("<<TreeviewSelect>>")
        self.pump()
        require(
            self.controller.selected_release_id == identity,
            "actual native version selection was not applied",
        )
        self.window.switch_button.invoke()
        self.wait()
        plan = self.controller.plan
        require(
            plan
            and plan["target_release"]["release_id"] == identity
            and plan["restore_snapshot_id"],
            "switch did not show the exact selected release and preserved snapshot",
        )
        require(
            (plan.get("recovery_mode", "none") != "none") is recovery,
            "normal switching and explicit fault recovery were confused",
        )
        if recovery:
            text = self.window.plan_text.get("1.0", "end")
            require(
                plan["source_generation_verified_for_copy"] is False
                and plan["return_to_failed_version_ready"] is False
                and "不为其生成正常快照" in text
                and "返回故障版本尚未就绪" in str(self.window.plan_text.get("1.0", "end"))
                and "故障恢复" in str(self.window.confirm_button.cget("text")),
                "fault recovery did not disclose the unverified retained generation",
            )
        self.screenshot(("review-recovery-" if recovery else "review-return-") + version)
        state = self.confirm("switch_release")
        require(
            state["active_release"]["release_id"] == identity
            and state["runtime"]["state"] == "stopped",
            "switch selected another version or restarted an old task automatically",
        )
        return state

    def select_release(self, identity: str) -> dict[str, Any]:
        require(identity in self.window.version_table.get_children(), "selected release is missing")
        self.window.version_table.selection_set(identity)
        self.window.version_table.event_generate("<<TreeviewSelect>>")
        self.pump()
        require(self.controller.selected_release_id == identity, "native release selection failed")
        return next(
            row for row in self.controller.status["releases"] if row["release_id"] == identity
        )

    def review_removal(self, identity: str, *, error: bool = False) -> dict[str, Any] | None:
        self.select_release(identity)
        require(
            str(self.window.remove_button.cget("state")) == "normal",
            "selected owned program has no explicit removal review control",
        )
        self.window.remove_button.invoke()
        self.wait(error=error)
        if error:
            require(self.controller.plan is None, "failed removal review retained consent")
            return None
        plan = copy.deepcopy(self.controller.plan)
        text = self.window.plan_text.get("1.0", "end")
        require(
            plan
            and plan["action"] == "remove_program"
            and plan["target_release"]["release_id"] == identity
            and plan["program_removal"]["program_root"] in text
            and "保留安装材料和数据" in text
            and all(
                (
                    row["data_path"] in text
                    if row["data_directory_available"]
                    else "原数据目录当前无法核验" in text
                )
                for row in plan["retained_data"]
            )
            and all(path in text for path in plan["retained_materials"]),
            "native removal review omitted exact program, data or retained materials",
        )
        return plan

    def review_reinstall(self, identity: str, path: Path) -> dict[str, Any]:
        selected = self.select_release(identity)
        require(
            str(self.window.reinstall_button.cget("state")) == "normal",
            "data recovery does not expose its explicit original-ZIP picker",
        )
        failures: list[str] = []
        chooser = threading.Thread(
            target=dialog_select_zip, args=(path, failures, self.dialog_evidence), daemon=True
        )
        chooser.start()
        self.window.reinstall_button.invoke()
        chooser.join(timeout=1)
        require(
            not chooser.is_alive() and not failures,
            "native data-recovery ZIP picker failed: " + repr(failures),
        )
        self.wait()
        plan = copy.deepcopy(self.controller.plan)
        require(
            plan
            and plan["action"] == "reinstall"
            and plan["reinstall_of_release_id"] == identity
            and plan["target_release"]["release_id"] != identity
            and plan["target_release"]["code_id"] == selected["code_id"]
            and plan["target_release"]["bundle_sha256"] == sha(path.read_bytes())
            and plan["restore_snapshot_id"]
            and plan["data_restore_required"] is True
            and "同一代码的已验证正常快照" in self.window.plan_text.get("1.0", "end"),
            "native recovery review did not bind original ZIP and same-code snapshot",
        )
        return plan

    def review_import_legacy(
        self, identity: str, path: Path, *, error: bool = False
    ) -> dict[str, Any] | None:
        selected = self.select_release(identity)
        require(
            selected["can_import_legacy_data"] is True
            and str(self.window.import_legacy_button.cget("state")) == "normal",
            "healthy installed target has no explicit legacy-directory import control",
        )
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        owner = user32.GetAncestor(self.root.winfo_id(), 2)  # GA_ROOT
        require(owner, "Tk manager has no top-level picker owner")
        failures: list[str] = []
        chooser = threading.Thread(
            target=dialog_select_zip,
            args=(path, failures, self.dialog_evidence),
            kwargs={"dialog_title": "选择旧工作台数据目录", "directory": True, "owner_hwnd": owner},
            daemon=True,
        )
        # Observe Tcl's actual native return on the Tk owner thread. The original
        # packaged chooser and controller still receive that result untouched.
        native_returns: list[tuple[str, str]] = []

        def observe_return(command: str, code: str, result: str, operation: str) -> str:
            native_returns.append((code, result))
            return ""

        trace = self.root.register(observe_return)
        try:
            self.root.tk.call("trace", "add", "execution", "tk_chooseDirectory", "leave", trace)
            try:
                chooser.start()
                self.window.import_legacy_button.invoke()
            finally:
                self.root.tk.call(
                    "trace", "remove", "execution", "tk_chooseDirectory", "leave", trace
                )
        finally:
            self.root.deletecommand(trace)
        chooser.join(timeout=1)
        require(
            not chooser.is_alive() and not failures,
            "native legacy-directory picker failed: " + repr(failures),
        )
        require(
            len(native_returns) == 1
            and native_returns[0][0] == "0"
            and Path(native_returns[0][1]) == path
            and path.samefile(native_returns[0][1]),
            "Tk did not return the exact selected legacy source directory",
        )
        self.dialog_evidence[-1]["tk_returned_exact_directory"] = True
        self.wait(error=error)
        if error:
            require(self.controller.plan is None, "refused legacy source retained confirmation")
            return None
        plan = copy.deepcopy(self.controller.plan)
        text = self.window.plan_text.get("1.0", "end")
        require(
            plan
            and plan["action"] == "import_legacy_data"
            and plan["target_release"]["release_id"] == identity
            and Path(plan["legacy_import"]["source_path"]) == path
            and plan["legacy_import"]["producer_version"] is None
            and plan["legacy_import"]["normal_stop_snapshot"] is False
            and plan["legacy_import"]["external_paths_followed"] is False
            and re.fullmatch(r"[0-9a-f]{64}", plan["legacy_import"]["source_sha256"])
            and all(
                phrase in text
                for phrase in (
                    str(path),
                    "来源程序版本尚未证明",
                    "不是原版正常快照",
                    "不跟随外部素材路径",
                    "旧任务不会自动继续",
                )
            ),
            "native import review misrepresented the source, target or evidence limits",
        )
        return plan

    def reopen_without_start(self) -> dict[str, Any]:
        self.window.request_close()
        deadline = time.monotonic() + 10
        while not self.controller.closed and time.monotonic() < deadline:
            self.pump()
        require(self.controller.closed, "maintenance manager did not close normally")
        dialogs, identities = self.dialog_evidence, self.identities
        modules, root, output, forbidden = (
            self.modules,
            self.manager_root,
            self.output,
            self.forbidden,
        )
        self.__init__(modules, root, output, forbidden)
        self.dialog_evidence[:0], self.identities[:0] = dialogs, identities
        require(
            self.controller.plan is None
            and self.controller.status["runtime"]["state"] == "stopped"
            and self.controller.status["runtime"]["url"] is None
            and self.service.runtime.child is None,
            "reopening a maintenance result resumed an old plan or process",
        )
        return copy.deepcopy(self.controller.status)

    def review_retained_locations(self, release_id: str, workspace: Path, snapshot: Path) -> None:
        retained = next(
            row
            for row in self.controller.status["retained_versions"]
            if row["release_id"] == release_id
        )
        require(
            retained["data_directory_available"] is True
            and retained["snapshot_verified"] is True
            and Path(retained["data_path"]) == workspace
            and Path(retained["snapshot_path"]) == snapshot,
            "reopened manager did not report verified actual retained locations",
        )
        self.window.details_button.invoke()
        self.pump()
        dialogs = [
            child for child in self.root.winfo_children() if child.winfo_class() == "Toplevel"
        ]
        require(len(dialogs) == 1, "native retained-data details did not open unambiguously")
        dialog = dialogs[0]
        texts = [child for child in dialog.winfo_children() if child.winfo_class() == "Text"]
        require(len(texts) == 1, "retained-data details have no readable content")
        body = texts[0].get("1.0", "end")
        require(
            str(workspace) in body
            and str(snapshot) in body
            and retained["workspace_id"] in body
            and retained["snapshot_id"] in body,
            "native details omitted exact saved data and snapshot paths",
        )
        self.screenshot("maintenance-reopened-retained-data-locations", window=dialog)
        dialog.destroy()
        self.pump()


def assert_actual_busy_stop(native: NativeManager) -> dict[str, Any]:
    """Keep one real, bounded request in flight in this owned HTTP instance."""
    origin = native.controller.status["runtime"]["url"].rstrip("/")
    address = urlsplit(origin)
    require(
        address.hostname == "127.0.0.1" and address.port is not None,
        "busy oracle needs the owned loopback URL",
    )
    before = api(origin, "/api/jobs")
    instance_id = native.controller.status["runtime"]["instance_id"]
    connection = socket.create_connection(("127.0.0.1", address.port), timeout=3)
    try:
        connection.sendall(
            (
                "POST /api/jobs HTTP/1.1\r\nHost: 127.0.0.1:"
                + str(address.port)
                + "\r\nContent-Type: application/json"
                + "\r\nContent-Length: 64"
                + "\r\nConnection: close\r\n\r\n{"
            ).encode("ascii")
        )
        deadline = time.monotonic() + 5
        while True:
            busy = native.service.runtime.status()
            if busy["inflight_requests"] > 0:
                break
            require(
                time.monotonic() < deadline, "actual incomplete request did not enter admission"
            )
            native.pump()
        native.window.stop_button.invoke()
        native.wait()
        state = native.confirm("stop", error=True)
        require(
            native.controller.error_detail.startswith("ManagerBusy:")
            and state["runtime"]["state"] == "running"
            and state["runtime"]["instance_id"] == instance_id
            and state["runtime"]["inflight_requests"] > 0
            and state["runtime"]["admission_open"] is True,
            "native stop bypassed a real in-flight request or falsely marked shutdown",
        )
        native.screenshot("actual-inflight-request-normal-stop-rejected")
    finally:
        connection.close()
    deadline = time.monotonic() + 5
    while native.service.runtime.status()["inflight_requests"]:
        require(
            time.monotonic() < deadline, "closing the test's own request did not release admission"
        )
        native.pump()
    require(
        canonical(api(origin, "/api/jobs")) == canonical(before),
        "the deliberately incomplete request unexpectedly created or changed a task",
    )
    return {
        "scope": "actual_owned_http_inflight_request",
        "instance_id": instance_id,
        "observed_inflight_requests": busy["inflight_requests"],
        "normal_stop_rejected": True,
        "admission_remained_open": True,
        "request_socket_closed_by_test": True,
        "tasks_unchanged": True,
    }


def seed_actual_previous(origin: str, native: NativeManager) -> dict[str, Any]:
    """Create facts through actual A HTTP, not a constructed v1-shaped database."""
    draft = api(origin, "/api/acceptance/ledgers", {}, expected=201)["ledger"]
    require(
        draft["revision"] == 0 and draft["history"] == [], "old A draft did not begin unexecuted"
    )
    configuration = {
        "kind": "run",
        "job": "assassin",
        "map_id": "builtin",
        "model": "pixel",
        "mission": "standard",
        "seed": 17,
        "max_steps": 1500,
        "fault": "none",
    }
    identity = api(origin, "/api/jobs", configuration, expected=202)["id"]
    deadline = time.monotonic() + 180
    while True:
        job = api(origin, "/api/jobs/" + identity)
        if job["state"] == "finished":
            break
        require(
            job["state"] in {"queued", "running"} and time.monotonic() < deadline,
            "actual old A synthetic task did not complete: " + repr(job),
        )
        native.pump()
        time.sleep(0.05)
    require(
        job["outcome"] == job["result"]["status"] == "completed" and job["result"]["steps"] > 0,
        "actual A did not produce a completed synthetic task fact",
    )
    require(job["config"]["model"] == "pixel", "previous-version task invoked another model")
    return {
        "ledger_id": draft["ledger_id"],
        "ledger": draft,
        "job_id": identity,
        "job_config": job["config"],
        "job_result": job["result"],
        "job_ids": sorted(row["id"] for row in api(origin, "/api/jobs")),
        "source": "actual_0.13.0_http_project_owned_synthetic_task",
    }


def assert_previous_facts(origin: str, previous: dict[str, Any]) -> None:
    ledger = api(origin, "/api/acceptance/ledgers/" + previous["ledger_id"])["ledger"]
    require(
        ledger["ledger_id"] == previous["ledger_id"]
        and ledger["history"] == previous["ledger"]["history"],
        "old actual ledger history was rewritten or replaced",
    )
    job = api(origin, "/api/jobs/" + previous["job_id"])
    require(
        job["state"] == "finished"
        and job["outcome"] == "completed"
        and canonical(job["config"]) == canonical(previous["job_config"])
        and canonical(job["result"]) == canonical(previous["job_result"]),
        "old actual task/configuration changed or restarted",
    )
    jobs = api(origin, "/api/jobs")
    require(
        sorted(row["id"] for row in jobs) == previous["job_ids"]
        and all(row["state"] not in {"queued", "running"} for row in jobs),
        "version switch resumed or manufactured a task",
    )


def scalar_values(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        return {
            pointer: item
            for key in sorted(value)
            for pointer, item in scalar_values(
                value[key], prefix + "/" + key.replace("~", "~0").replace("/", "~1")
            ).items()
        }
    if isinstance(value, list):
        return {
            pointer: item
            for index, entry in enumerate(value)
            for pointer, item in scalar_values(entry, prefix + "/" + str(index)).items()
        }
    return {prefix: value}


def seed_actual_candidate(origin: str, payload: dict[str, bytes], output: Path) -> dict[str, Any]:
    """Exercise B's real new observation API and saved public-example ZIP."""
    from PIL import Image

    created = api(origin, "/api/acceptance/ledgers", {}, expected=201)
    require(
        created["submission"]["storage_schema_version"] == 2
        and created["submission"]["can_record_observation"] is True,
        "actual B lacks its v2 observation capability",
    )
    ledger_id = created["ledger"]["ledger_id"]
    observed = api(
        origin,
        "/api/acceptance/ledgers/" + ledger_id + "/user-observations",
        {
            "schema_version": 2,
            "case_id": "UA01",
            "choice": "无法判断",
            "user_confirmed": True,
            "expected_revision": 0,
            "note": "",
            "case_session_id": None,
            "expected_case_revision": None,
        },
    )["ledger"]
    require(
        observed["history"][-1]["kind"] == "user_observation"
        and observed["history"][-1]["status"] == "reported_unknown"
        and observed["history"][-1]["note"] == ""
        and observed["ready_for_user_acceptance"] is False,
        "B's actual authored empty-note observation became a verdict or disappeared",
    )
    manifest = strict_json(payload["manifest.json"])
    with zipfile.ZipFile(io.BytesIO(payload[manifest["package"]["wheel"]])) as archive:
        resource = json.loads(
            archive.read("maple_vision/resources/feedback-practice/target-wait-v1.json")
        )
    fixed = {asset["asset_id"]: asset for asset in resource["assets"]}
    require(
        set(fixed) == {"start-frame", "wait-frame", "events", "diagnostic"},
        "B packaged sample is incomplete",
    )
    inventory = api(
        origin,
        "/api/feedback-practice/sessions",
        {"example_id": "target-wait-v1", "confirmed": True},
        expected=201,
    )
    sources = {source["source_id"]: source for source in inventory["sources"]}
    assets = {asset["source_id"]: asset for asset in inventory["example"]["assets"]}
    require(
        len(sources) == len(inventory["sources"]) == len(assets) == 4
        and {asset["asset_id"] for asset in assets.values()} == set(fixed),
        "B sample inventory dropped or duplicated an expected source",
    )
    selections = copy.deepcopy(inventory["default_selections"])
    require(
        [item["source_id"] for item in selections]
        == [item["source_id"] for item in inventory["sources"]],
        "B did not prepare all four explicitly selected sample sources",
    )
    masks = [
        {"x": 80, "y": 132, "width": 137, "height": 20},
        {"x": 14, "y": 234, "width": 453, "height": 33},
    ]
    references = {}
    for selection in selections:
        source, asset = sources[selection["source_id"]], assets[selection["source_id"]]
        reference = fixed[asset["asset_id"]]
        raw = base64.b64decode(reference["data_base64"], validate=True)
        require(
            source["sha256"] == asset["sha256"] == reference["sha256"] == sha(raw)
            and selection["expected_sha256"] == sha(raw)
            and source["kind"] == reference["kind"],
            "B's actual source differs from the exact packaged asset",
        )
        references[source["source_id"]] = raw
        if source["kind"] == "png":
            selection["rectangles"] = masks
        else:
            values = scalar_values(json.loads(raw))
            require(
                selection["json_fields"] == [{"line": 1, "pointer": pointer} for pointer in values]
                and len(values) == {"events": 18, "diagnostic": 13}[asset["asset_id"]],
                "B did not select all expected public JSON fields",
            )
    base = "/api/feedback-practice/sessions/" + inventory["practice_id"]
    preview = api(origin, base + "/previews", {"selections": selections}, expected=201)
    files = preview["files"]
    require(
        [file["source_id"] for file in files] == [row["source_id"] for row in selections]
        and canonical(files) == canonical(preview["manifest"]["files"]),
        "B preview omitted or reordered one of the four requested outputs",
    )
    context = preview["manifest"]["context"]
    require(
        context["context_scope"] == "feedback_practice_only"
        and context["practice_id"] == inventory["practice_id"]
        and len(context["practice"]["selected_assets"]) == 4
        and {row["source_id"] for row in context["practice"]["selected_assets"]} == set(sources)
        and context["practice"]["omitted_asset_ids"] == []
        and context["ready_for_user_acceptance"] is False,
        "B sample context changed or falsely qualified acceptance",
    )
    inspected = {}
    for selection, file in zip(selections, files, strict=True):
        source = sources[selection["source_id"]]
        require(
            file["source_sha256"] == source["sha256"] and file["kind"] == source["kind"],
            "B output changed source identity or media type",
        )
        raw = request(
            origin, base + "/previews/" + preview["preview_id"] + "/files/" + file["file_id"]
        )
        require(
            sha(raw) == file["sha256"] and len(raw) == file["bytes"],
            "B preview bytes differ from their descriptor",
        )
        inspected[file["archive_path"]] = raw
        if source["kind"] == "png":
            with Image.open(io.BytesIO(references[source["source_id"]])) as image:
                expected = image.convert("RGB")
            for mask in masks:
                x, y, width, height = (mask[key] for key in ("x", "y", "width", "height"))
                expected.paste((0, 0, 0), (x, y, x + width, y + height))
            with Image.open(io.BytesIO(raw)) as image:
                require(
                    not image.info
                    and image.mode == "RGB"
                    and image.size == expected.size
                    and image.tobytes() == expected.tobytes(),
                    "B's actual PNG masking/source pixels differ",
                )
        else:
            actual = json.loads(raw)
            values = scalar_values(json.loads(references[source["source_id"]]))
            require(
                len(actual["fields"]) == len(values)
                and canonical([field["value"] for field in actual["fields"]])
                == canonical([values[field["pointer"]] for field in selection["json_fields"]]),
                "B's actual JSON output dropped or changed selected values",
            )
    exported = api(
        origin,
        base + "/exports",
        {
            "preview_id": preview["preview_id"],
            "expected_preview_sha256": preview["preview_sha256"],
            "confirmed": True,
        },
        expected=201,
    )
    require(
        exported["download_url"] == base + "/exports/" + exported["export_id"],
        "B export URL escaped its practice session",
    )
    zipped = request(origin, exported["download_url"])
    with zipfile.ZipFile(io.BytesIO(zipped)) as archive:
        require(
            len(archive.namelist()) == 5
            and set(archive.namelist()) == {"manifest.json", *inspected},
            "B ZIP did not include both images and both text projections",
        )
        require(
            archive.read("manifest.json") == canonical(preview["manifest"]) + b"\n",
            "B ZIP manifest differs from actual preview",
        )
        for name, raw in inspected.items():
            require(archive.read(name) == raw, "B ZIP changed a preview's actual bytes")
    (output / "candidate-public-feedback.zip").write_bytes(zipped)
    return {
        "ledger_id": ledger_id,
        "ledger": observed,
        "practice_id": inventory["practice_id"],
        "source_ids": list(sources),
        "download_url": exported["download_url"],
        "zip_sha256": sha(zipped),
        "scope": "authored_engineering_observation_and_public_practice_not_user_acceptance",
    }


def acceptance_schema(state: dict[str, Any]) -> int:
    path = Path(state["active_workspace"]["data_path"]) / "acceptance" / "acceptance.sqlite"
    require(path.is_file(), "actual release did not create its acceptance database")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as database:
        return database.execute("PRAGMA user_version").fetchone()[0]


def assert_candidate_facts(origin: str, facts: dict[str, Any]) -> None:
    observed = api(origin, "/api/acceptance/ledgers/" + facts["ledger_id"])["ledger"]
    require(
        canonical(observed["history"]) == canonical(facts["ledger"]["history"])
        and observed["revision"] == facts["ledger"]["revision"],
        "return to B lost or rewrote its actual newly added observation",
    )
    require(
        sha(request(origin, facts["download_url"])) == facts["zip_sha256"],
        "return to B lost or changed its actual feedback ZIP",
    )
    practice = api(origin, "/api/feedback-practice/sessions/" + facts["practice_id"])
    require(
        [source["source_id"] for source in practice["sources"]] == facts["source_ids"],
        "return to B replaced its preserved public practice sources",
    )


def assert_damaged_managed_copy_recovery(
    native: NativeManager,
    candidate: Path,
    release_a: str,
    release_b: str,
    previous_facts: dict[str, Any],
    candidate_facts: dict[str, Any],
) -> dict[str, Any]:
    """Damage only an already managed B copy, then exercise explicit recovery."""
    before = copy.deepcopy(native.controller.status)
    require(
        before["active_release"]["release_id"] == release_b
        and before["runtime"]["state"] == "stopped",
        "fault oracle needs the stopped actual B",
    )
    normal_snapshot = next(
        row["snapshot_id"] for row in before["retained_versions"] if row["release_id"] == release_b
    )
    snapshot_path = native.service.storage.snapshot_path(normal_snapshot)
    snapshot_identity = tree_identity(snapshot_path)
    snapshot_ids = {row["snapshot_id"] for row in native.service.storage.list_snapshots()}
    generation = before["active_workspace"]["workspace_id"]
    data_path = Path(before["active_workspace"]["data_path"])
    data_identity = workspace_identity(data_path)
    copied_bundle = native.service.storage.release_path(release_b)
    require(
        not copied_bundle.resolve().is_relative_to(native.forbidden),
        "fault injection attempted to change checkout content",
    )
    readme = copied_bundle / "README.txt"
    original = readme.read_bytes()
    changed = original + b"\nAuthored native check: changed managed copy, not input ZIP.\n"
    readme.write_bytes(changed)
    (native.output / "damaged-managed-copy-README.txt").write_bytes(changed)
    native.window.refresh_button.invoke()
    invalid = native.wait()
    require(
        invalid["active_release"]["integrity_state"] == "invalid"
        and invalid["active_release"]["identity_scope"] == "registered_bundle_identity"
        and str(native.window.start_button.cget("state")) == "disabled",
        "damaged B was still presented as a runnable verified installation",
    )
    native.screenshot("damaged-managed-b-manager-still-available")
    restored_a = native.switch(release_a, PREVIOUS_VERSION, recovery=True)
    recovery_plan = copy.deepcopy(native.last_confirmed_plan)
    require(
        recovery_plan["preserved_failed_workspace_id"] == generation,
        "fault recovery retained another generation",
    )
    retained = next(
        row
        for row in restored_a["preserved_failed_generations"]
        if row["release_id"] == release_b and row["workspace_id"] == generation
    )
    require(
        retained["snapshot_created"] is False
        and retained["return_ready"] is False
        and Path(retained["data_path"]).resolve() == data_path.resolve()
        and {row["snapshot_id"] for row in native.service.storage.list_snapshots()} == snapshot_ids,
        "fault recovery promoted unverified B data into a normal snapshot",
    )
    require(
        workspace_identity(data_path) == data_identity and readme.read_bytes() == changed,
        "fault recovery rewrote the retained damaged directory or B business data",
    )
    origin_a, _ = native.start(PREVIOUS_VERSION)
    assert_previous_facts(origin_a, previous_facts)
    native.stop()

    # Selection of the unchanged ZIP only prepares a review. Reinstallation is
    # a second explicit button and confirmation, with the same code identity.
    native.choose(candidate, CANDIDATE_VERSION)
    require(
        native.controller.can_retry_installation()
        and str(native.window.retry_button.cget("state")) == "normal",
        "reselecting the intact B ZIP did not expose explicit new-directory repair",
    )
    existing_ids = {row["release_id"] for row in native.controller.status["releases"]}
    lineage = {
        row["release_id"]
        for row in native.controller.status["releases"]
        if row["code_id"] == before["active_release"]["code_id"]
    }
    native.window.retry_button.invoke()
    native.wait()
    repair = copy.deepcopy(native.controller.plan)
    require(
        repair["new_installation_attempt"] is True
        and repair["target_release"]["release_id"] not in existing_ids
        and repair["target_release"]["same_code_as"] in lineage
        and repair["target_release"]["code_id"] == before["active_release"]["code_id"]
        and repair["restore_snapshot_id"] == normal_snapshot,
        "explicit repair did not use the same code and the existing verified B snapshot",
    )
    native.screenshot("review-damaged-b-repair-from-normal-snapshot")
    repaired = native.confirm("install_and_switch")
    origin_b, repaired = native.start(CANDIDATE_VERSION)
    require(acceptance_schema(repaired) == 2, "repaired B did not use its actual v2 snapshot")
    assert_previous_facts(origin_b, previous_facts)
    assert_candidate_facts(origin_b, candidate_facts)
    native.stop()
    require(
        readme.read_bytes() == changed
        and workspace_identity(data_path) == data_identity
        and tree_identity(snapshot_path) == snapshot_identity,
        "explicit repair rewrote failed B data or its earlier verified snapshot",
    )
    native.screenshot("damaged-b-repaired-old-failed-data-retained")
    return {
        "scope": "controlled_damage_to_managed_copy_after_normal_A_B_A_B",
        "damaged_release_id": release_b,
        "original_managed_readme_sha256": sha(original),
        "damaged_managed_readme_sha256": sha(changed),
        "preserved_failed_generation": retained,
        "recovery_review": recovery_plan,
        "repair_review": repair,
        "repaired_release_id": repaired["active_release"]["release_id"],
        "restored_existing_normal_b_snapshot_id": normal_snapshot,
        "failed_generation_not_promoted": True,
        "failed_data_and_damaged_copy_preserved": True,
        "old_b_observation_and_zip_readable_after_explicit_repair": True,
    }


@contextmanager
def windows_readable_delete_lock(path: Path):
    """Hold a real Windows file handle that permits reads but denies deletion."""
    from ctypes import wintypes

    require(os.name == "nt", "sharing-violation oracle needs actual Windows handles")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateFileW(str(path), 0x80000000, 0x1 | 0x2, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        if not kernel.CloseHandle(handle):
            raise ctypes.WinError(ctypes.get_last_error())


def assert_removed_interpreter_cannot_start(path: Path) -> dict[str, Any]:
    require(not path.exists(), "removed installation still has its owned interpreter")
    try:
        completed = subprocess.run(
            [str(path), "-I", "-c", "import maple_vision"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except FileNotFoundError as error:
        return {
            "interpreter": str(path),
            "execution_attempted": True,
            "outcome": "executable_not_found",
            "errno": error.errno,
            "winerror": getattr(error, "winerror", None),
        }
    raise AssertionError(
        "removed program could still create a process; exit=" + str(completed.returncode)
    )


def assert_program_maintenance(
    native: NativeManager,
    candidate: Path,
    previous_facts: dict[str, Any],
    candidate_facts: dict[str, Any],
    required_paths: list[str],
) -> dict[str, Any]:
    """Actual UI/file-system D10 flow after the complete original UA13 sequence."""
    initial = copy.deepcopy(native.controller.status)
    selected = initial["active_release"]
    release_id = selected["release_id"]
    require(
        initial["runtime"]["state"] == "stopped"
        and selected["package"]["version"] == CANDIDATE_VERSION
        and selected["can_remove_program"] is True
        and selected["program_ownership"]["state"] == "installed",
        "maintenance must start with the actually installed healthy B",
    )
    bundle = native.service.storage.release_path(release_id)
    program_root = Path(selected["program_ownership"]["program_root"])
    require(
        program_root == bundle / ".venv"
        and program_root.is_relative_to(native.manager_root)
        and " " in str(native.manager_root)
        and re.search(r"[\u4e00-\u9fff]", str(native.manager_root)),
        "actual maintenance does not exercise the declared Chinese/space path scope",
    )
    workspace_id = initial["active_workspace"]["workspace_id"]
    workspace = Path(initial["active_workspace"]["data_path"])
    before_data = workspace_identity(workspace)
    before_program = tree_identity(program_root)
    before_materials = {
        name: sha((bundle / name).read_bytes())
        for name in (
            "manifest.json",
            "installation.json",
            "README.txt",
            selected["package"]["wheel"],
        )
    }
    before_snapshots = {
        row["snapshot_id"]: tree_identity(native.service.storage.snapshot_path(row["snapshot_id"]))
        for row in native.service.storage.list_snapshots()
    }
    interpreter = Path(native.identities[-1]["identity"]["python"])
    require(interpreter.is_relative_to(program_root), "old interpreter is not this installation")
    shared_python_sha = sha(Path(sys.executable).read_bytes())
    inventory = strict_json((bundle / "program-ownership.json").read_bytes())
    required_paths.extend(
        f"releases/{release_id}/bundle/{name}"
        for name in (
            "program-installation-claim.json",
            "program-ownership.json",
            "program-maintenance.sqlite",
        )
    )
    entries = sorted(
        (row for row in inventory["entries"] if row["kind"] == "file"), key=lambda row: row["path"]
    )
    require(len(entries) >= 2, "actual installed environment has too few files for lock oracle")
    first_path, locked_path = (bundle / row["path"] for row in entries[:2])
    locked_sha = sha(locked_path.read_bytes())

    stale = native.review_removal(release_id)
    native.service.plan_remove_program(release_id)
    native.confirm("remove_program", error=True)
    require(
        native.controller.status["revision"] > stale["expected_revision"]
        and native.controller.status["active_release"]["release_id"] == release_id
        and tree_identity(program_root) == before_program,
        "stale removal confirmation deleted program files or changed the active version",
    )

    # Add only an explicit test junction, never a user path. A rejected review
    # must neither traverse it nor remove any installed file. Directory stable
    # identities survive creation/removal of this independently owned entry.
    outside = native.manager_root.parent / "外部 保护哨兵"
    outside.mkdir()
    sentinel = outside / "保留.txt"
    sentinel.write_bytes(b"Explicit native maintenance sentinel; never an owned program.\n")
    sentinel_sha = sha(sentinel.read_bytes())
    junction = program_root / "测试 外部目录联接"
    native.window.refresh_button.invoke()
    native.wait()
    native.select_release(release_id)
    linked = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
        capture_output=True,
        timeout=10,
        check=False,
    )
    require(
        linked.returncode == 0 and junction.is_junction(), "actual Windows junction creation failed"
    )
    try:
        native.review_removal(release_id, error=True)
        require(
            sha(sentinel.read_bytes()) == sentinel_sha
            and junction.is_junction()
            and native.controller.status["active_release"]["release_id"] == release_id,
            "junction rejection altered the outside sentinel or selected generation",
        )
        native.screenshot("maintenance-junction-rejected-outside-data-retained")
    finally:
        if junction.is_junction():
            os.rmdir(junction)
    require(
        tree_identity(program_root) == before_program, "junction review deleted installed files"
    )
    native.window.refresh_button.invoke()
    native.wait()

    with windows_readable_delete_lock(locked_path):
        require(
            sha(locked_path.read_bytes()) == locked_sha, "test handle unexpectedly blocks reads"
        )
        removal = native.review_removal(release_id)
        require(
            removal["program_removal_mode"] == "normal_snapshot"
            and removal["snapshot_before_removal"] is True,
            "active removal did not prepare normal exit and snapshot preservation",
        )
        native.screenshot("review-maintenance-exact-program-and-data-scope")
        partial = native.confirm("remove_program", error=True)
        required_paths.extend(
            f"releases/{release_id}/bundle/{name}"
            for name in (
                "program-maintenance.sqlite",
                f"program-removals/{removal['token']}/started.json",
                f"program-removals/{removal['token']}/result.json",
            )
        )
        partial_release = next(
            row for row in partial["releases"] if row["release_id"] == release_id
        )
        require(
            partial_release["program_ownership"]["state"] == "partial"
            and partial_release["program_ownership"]["removed_files"] >= 1
            and partial_release["program_ownership"]["remaining_files"] >= 1
            and not first_path.exists()
            and sha(locked_path.read_bytes()) == locked_sha
            and partial["active_release"] is None
            and partial["active_workspace"] is None
            and partial["runtime"]["state"] == "stopped",
            "real sharing failure did not retain exact partial removal and clear active pointer",
        )
        require(
            "仅部分移除" in native.window.maintenance_var.get()
            and "没有自动重试" in native.window.notice_var.get()
            and str(native.window.start_button.cget("state")) == "disabled",
            "partial result is hidden or incorrectly remains startable",
        )
        native.screenshot("maintenance-real-locked-file-partial-result")

    normal_snapshot = next(
        row["snapshot_id"]
        for row in partial["retained_versions"]
        if row["release_id"] == release_id
    )
    snapshot_identity = tree_identity(native.service.storage.snapshot_path(normal_snapshot))
    partial_program = tree_identity(program_root)
    partial_operations = copy.deepcopy(partial["operations"])
    reopened_partial = native.reopen_without_start()
    row = native.select_release(release_id)
    require(
        row["program_ownership"]["state"] == "partial"
        and row["program_ownership"]["remaining_files"]
        == partial_release["program_ownership"]["remaining_files"]
        and reopened_partial["active_release"] is None
        and reopened_partial["operations"] == partial_operations
        and tree_identity(program_root) == partial_program
        and workspace_identity(workspace) == before_data,
        "reopening partial maintenance silently resumed deletion or changed preserved data",
    )
    native.screenshot("maintenance-reopened-partial-no-automatic-continuation")
    native.review_retained_locations(
        release_id, workspace, native.service.storage.snapshot_path(normal_snapshot)
    )
    remaining = native.review_removal(release_id)
    require(
        remaining["token"] != removal["token"]
        and remaining["program_removal_mode"] == "inactive_preserved"
        and remaining["snapshot_before_removal"] is False
        and remaining["program_removal"]["remaining_files"]
        == row["program_ownership"]["remaining_files"],
        "remaining deletion reused old consent or fabricated another active snapshot",
    )
    removed = native.confirm("remove_program")
    required_paths.extend(
        f"releases/{release_id}/bundle/program-removals/{remaining['token']}/{name}"
        for name in ("started.json", "result.json")
    )
    removed_release = next(item for item in removed["releases"] if item["release_id"] == release_id)
    require(
        removed_release["program_ownership"]["state"] == "removed"
        and removed_release["program_ownership"]["remaining_files"] == 0
        and removed_release["installed"] is False
        and removed["active_release"] is None
        and not program_root.exists(),
        "completed removal did not actually remove only the selected installed environment",
    )
    executable_result = assert_removed_interpreter_cannot_start(interpreter)
    require(
        workspace_identity(workspace) == before_data
        and all(
            sha((bundle / name).read_bytes()) == digest for name, digest in before_materials.items()
        )
        and sha(Path(sys.executable).read_bytes()) == shared_python_sha
        and sha(sentinel.read_bytes()) == sentinel_sha
        and tree_identity(native.service.storage.snapshot_path(normal_snapshot))
        == snapshot_identity,
        "program removal changed data, installation material, shared Python or outside files",
    )
    native.screenshot("maintenance-program-removed-data-retained")
    reopened_removed = native.reopen_without_start()
    removed_row = native.select_release(release_id)
    require(
        removed_row["program_ownership"]["state"] == "removed"
        and removed_row["can_reinstall"] is True
        and reopened_removed["active_release"] is None
        and "程序已卸载" in native.window.maintenance_var.get()
        and not program_root.exists(),
        "removed state or data-recovery eligibility was lost after reopening",
    )
    # Preserve every authored byte while making only the original mutable data
    # directory unavailable. Its registration remains intact; recovery must use
    # the already verified same-code snapshot, never the relocated original.
    retained_original = workspace.parent / "原工作副本 已保留"
    require(not retained_original.exists(), "original-workspace retention target already exists")
    workspace.rename(retained_original)
    require(
        not workspace.exists() and workspace_identity(retained_original) == before_data,
        "controlled original-workspace relocation changed business content",
    )
    missing_original = native.reopen_without_start()
    missing_retained = next(
        row for row in missing_original["retained_versions"] if row["release_id"] == release_id
    )
    require(
        missing_retained["data_directory_available"] is False
        and missing_retained["data_path"] is None
        and missing_retained["snapshot_verified"] is True
        and native.select_release(release_id)["can_reinstall"] is True
        and tree_identity(native.service.storage.snapshot_path(normal_snapshot))
        == snapshot_identity,
        "missing original data prevented recovery from its intact verified snapshot",
    )
    reinstall = native.review_reinstall(release_id, candidate)
    retained_review = next(
        row for row in reinstall["retained_data"] if row["workspace_id"] == workspace_id
    )
    require(
        reinstall["restore_snapshot_id"] == normal_snapshot
        and retained_review["data_directory_available"] is False
        and retained_review["data_path"] is None
        and "原数据目录当前无法核验" in native.window.plan_text.get("1.0", "end"),
        "data recovery chose another snapshot or hid the missing original directory",
    )
    native.screenshot("review-maintenance-original-package-data-recovery")
    recovered = native.confirm("reinstall")
    required_paths.extend(
        f"releases/{recovered['active_release']['release_id']}/bundle/{name}"
        for name in (
            "program-installation-claim.json",
            "program-ownership.json",
            "program-maintenance.sqlite",
        )
    )
    require(
        recovered["active_release"]["release_id"] != release_id
        and recovered["active_release"]["code_id"] == selected["code_id"]
        and recovered["active_workspace"]["workspace_id"] != workspace_id
        and recovered["runtime"]["state"] == "stopped",
        "reinstallation did not create a distinct same-code environment and data generation",
    )
    origin, recovered = native.start(CANDIDATE_VERSION)
    assert_previous_facts(origin, previous_facts)
    assert_candidate_facts(origin, candidate_facts)
    native.stop()
    require(
        not workspace.exists()
        and workspace_identity(retained_original) == before_data
        and not program_root.exists()
        and tree_identity(native.service.storage.snapshot_path(normal_snapshot))
        == snapshot_identity
        and all(
            tree_identity(native.service.storage.snapshot_path(identity)) == before
            for identity, before in before_snapshots.items()
        ),
        "data recovery rewrote removed installation data or an immutable prior snapshot",
    )
    native.screenshot("maintenance-reinstalled-original-records-and-feedback-readable")
    return {
        "scope": "actual_windows_native_owned_program_removal_and_same_code_data_recovery",
        "removed_release_id": release_id,
        "code_id": selected["code_id"],
        "program_root": str(program_root),
        "chinese_and_space_paths": True,
        "stale_review_rejected_without_deletion": True,
        "junction_sentinel": {"path": str(sentinel), "sha256": sentinel_sha, "unchanged": True},
        "real_delete_lock": {
            "path": entries[1]["path"],
            "sha256": locked_sha,
            "read_shared": True,
            "delete_shared": False,
        },
        "partial_review": removal,
        "partial_ownership": partial_release["program_ownership"],
        "partial_reopened_without_resuming": True,
        "remaining_review": remaining,
        "removed_ownership": removed_release["program_ownership"],
        "removed_interpreter_execution": executable_result,
        "retained_workspace_id": workspace_id,
        "retained_business_content": before_data,
        "missing_original_workspace": {
            "recorded_data_path": str(workspace),
            "original_bytes_retained_at": str(retained_original),
            "registration_preserved": True,
            "directory_unavailable_shown": True,
            "same_code_snapshot_verified": True,
            "original_data_unchanged": True,
        },
        "normal_snapshot_id": normal_snapshot,
        "reinstall_review": reinstall,
        "recovered_release_id": recovered["active_release"]["release_id"],
        "recovered_workspace_id": recovered["active_workspace"]["workspace_id"],
        "actual_old_and_new_http_records_and_zip_restored": True,
        "old_tasks_not_resumed": True,
        "retained_materials_sha256": before_materials,
        "shared_python_unchanged": True,
        "required_evidence": list(required_paths),
        "ready_for_user_acceptance": False,
    }


LEGACY_SERVER_WRAPPER = r'''"""Test-owned control around the unchanged installed A application."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time

import maple_vision
from maple_vision import workbench_api
import uvicorn

bundle, workspace, ready_path, exit_path = map(Path, sys.argv[1:5])
nonce = sys.argv[5]
prefix = Path(sys.prefix).resolve()
assert prefix == (bundle / ".venv").resolve()
assert Path(workbench_api.__file__).resolve().is_relative_to(prefix)
assert importlib.metadata.version("maple-vision-platform") == "0.13.0"
app = workbench_api.create_app(
    workspace,
    Path(maple_vision.__file__).with_name("resources") / "practice",
    installed_bundle=bundle,
)
listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.bind(("127.0.0.1", 0))
listener.listen(128)
server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, log_level="info"))
control = {"normal_stop_requested": False, "parent_disconnected": False}

def commands():
    for line in sys.stdin:
        command = json.loads(line)
        if command == {"command": "stop", "nonce": nonce}:
            control["normal_stop_requested"] = True
            server.should_exit = True
            return
        raise ValueError("unknown private lifecycle command")
    control["parent_disconnected"] = True
    server.should_exit = True

def ready():
    while not server.started and not server.should_exit:
        time.sleep(0.02)
    if server.started:
        record = {
            "pid": os.getpid(), "prefix": str(prefix), "python": sys.executable,
            "module": str(Path(workbench_api.__file__).resolve()),
            "module_sha256": hashlib.sha256(Path(workbench_api.__file__).read_bytes()).hexdigest(),
            "version": importlib.metadata.version("maple-vision-platform"),
            "workspace": str(workspace), "bundle": str(bundle),
            "url": "http://127.0.0.1:" + str(listener.getsockname()[1]),
            "launch_method": "installed_A_create_app_uvicorn_private_stdin_test_wrapper",
            "old_cmd_or_old_ui_launch_tested": False,
        }
        staged = ready_path.with_suffix(".writing")
        staged.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        staged.rename(ready_path)

threading.Thread(target=commands, daemon=True).start()
threading.Thread(target=ready, daemon=True).start()
try:
    server.run(sockets=[listener])
finally:
    listener.close()
    receipt = {**control, "server_started": server.started, "pid": os.getpid()}
    exit_path.write_text(json.dumps(receipt), encoding="utf-8")
assert server.started and control["normal_stop_requested"] and not control["parent_disconnected"]
'''


LEGACY_FEEDBACK_WRAPPER = r'''"""Prepare an A ZIP only from this run's real HTTP-produced files.

The original A has no public HTTP/UI source-registration flow for these files.
This uses its installed public Python API and makes no acceptance verdict.
"""
import hashlib
import importlib.metadata
import json
from pathlib import Path
import sys

from maple_vision.feedback_bundle import FeedbackStore

workspace, facts_path, receipt_path = map(Path, sys.argv[1:4])
facts = json.loads(facts_path.read_bytes())
assert importlib.metadata.version("maple-vision-platform") == "0.13.0"
paths = [facts["job_id"] + "/result.json", "acceptance/exports/" + facts["export_id"] + ".json"]
assert json.loads((workspace / paths[0]).read_bytes()) == facts["job_result"]
assert hashlib.sha256((workspace / paths[1]).read_bytes()).hexdigest() == facts["export_sha256"]
store = FeedbackStore(workspace, workspace / "acceptance/feedback" / facts["ledger_id"], paths)
inventory = store.inventory()
selections = []
for source in inventory["sources"]:
    detail = store.source_detail(source["source_id"], source["sha256"])
    fields = [row for row in detail["fields"] if row["selectable"]]
    if source["source_path"] == paths[0]:
        fields = [row for row in fields if row["pointer"] in {"/status", "/steps"}]
        assert len(fields) == 2
    else:
        fields = fields[:2]
    assert fields
    selections.append({
        "source_id": source["source_id"], "expected_sha256": source["sha256"],
        "json_fields": [{"line": row["line"], "pointer": row["pointer"]} for row in fields],
    })
preview = store.preview(selections)
exported = store.export(preview["preview_id"], preview["preview_sha256"], True)
raw, media_type = store.read_export(exported["export_id"])
assert hashlib.sha256(raw).hexdigest() == exported["sha256"]
receipt = {
    "fixture_method": "unchanged_A_installed_FeedbackStore_public_Python_API",
    "package_version": importlib.metadata.version("maple-vision-platform"),
    "module": str(Path(sys.modules[FeedbackStore.__module__].__file__).resolve()),
    "sources": inventory["sources"], "selections": selections,
    "preview": preview, "export": exported, "media_type": media_type,
    "zip_relative_path": str(store.export_path(exported["export_id"]).relative_to(workspace)),
    "download_url": "/api/acceptance/ledgers/" + facts["ledger_id"]
        + "/feedback/exports/" + exported["export_id"],
    "old_A_http_or_ui_zip_creation_tested": False,
    "acceptance_verdict_added": False, "ready_for_user_acceptance": False,
}
receipt_path.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
'''


class StandalonePrevious:
    """Own only the Popen we created; no port/PID adoption and no package edits."""

    def __init__(self, bundle: Path, workspace: Path, output: Path, native: NativeManager):
        self.bundle, self.workspace, self.output, self.native = bundle, workspace, output, native
        self.python = bundle / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        self.child: subprocess.Popen | None = None
        self.log = None
        self.nonce = uuid4().hex
        self.identity: dict[str, Any] | None = None

    def start(self) -> str:
        self.output.mkdir()
        script = self.output / "actual-A-server.py"
        script.write_text(LEGACY_SERVER_WRAPPER, encoding="utf-8")
        ready, exited = self.output / "ready.json", self.output / "exit.json"
        self.log = (self.output / "actual-A-server.log").open("wb")
        command, environment = self.native.modules["manager_runtime"].owned_python_launch(
            self.python, script
        )
        self.child = subprocess.Popen(
            [
                *command,
                str(self.bundle),
                str(self.workspace),
                str(ready),
                str(exited),
                self.nonce,
            ],
            cwd=self.workspace.parent,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 90
        while not ready.is_file():
            require(self.child.poll() is None, "standalone original A exited before readiness")
            require(time.monotonic() < deadline, "standalone original A startup timed out")
            self.native.pump()
        self.identity = json.loads(ready.read_bytes())
        identity = self.identity
        require(
            identity["pid"] == self.child.pid
            and identity["version"] == PREVIOUS_VERSION
            and Path(identity["prefix"]) == (self.bundle / ".venv").resolve()
            and Path(identity["module"]).is_relative_to(Path(identity["prefix"]))
            and not Path(identity["module"]).is_relative_to(self.native.forbidden)
            and Path(identity["workspace"]) == self.workspace
            and Path(identity["bundle"]) == self.bundle
            and self.child.poll() is None,
            "standalone A identity did not match its actual installed environment and Popen",
        )
        require(api(identity["url"], "/api/jobs") == [], "fresh standalone A already had tasks")
        return identity["url"]

    def stop(self) -> dict[str, Any]:
        require(
            self.child is not None and self.child.poll() is None, "original A is not owned live"
        )
        require(self.child.stdin is not None, "original A private control pipe is unavailable")
        self.child.stdin.write(canonical({"command": "stop", "nonce": self.nonce}) + b"\n")
        self.child.stdin.flush()
        self.child.stdin.close()
        deadline = time.monotonic() + 60
        while self.child.poll() is None and time.monotonic() < deadline:
            self.native.pump()
        require(self.child.poll() == 0, "original A did not exit normally through its own handle")
        receipt = json.loads((self.output / "exit.json").read_bytes())
        require(
            receipt["normal_stop_requested"] is True
            and receipt["parent_disconnected"] is False
            and receipt["server_started"] is True
            and receipt["pid"] == self.child.pid,
            "original A has no matching normal-exit receipt",
        )
        return {**receipt, "exit_code": self.child.returncode, "held_Popen_observed": True}

    def close(self) -> None:
        try:
            if self.child is not None and self.child.poll() is None:
                try:
                    self.stop()
                except BaseException as error:
                    # Cleanup is limited to this exact held child and never counts as a pass.
                    self.child.terminate()
                    try:
                        self.child.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        self.child.kill()
                        self.child.wait(timeout=15)
                    (self.output / "abnormal-cleanup.json").write_bytes(
                        canonical({"error": str(error), "exit_code": self.child.returncode})
                    )
                    raise
        finally:
            if self.log is not None:
                self.log.close()


def preserve_legacy_source(source: Path, output: Path) -> dict[str, Any]:
    """Retain the stopped external input, including failed inputs, before temp cleanup."""
    target = output / "source-retained"
    target.mkdir()
    records, errors = [], []
    total = 0
    pending = [source]
    while pending:
        path = pending.pop()
        name = path.relative_to(source).as_posix()
        try:
            info = path.lstat()
            require(
                not path.is_symlink()
                and not path.is_junction()
                and not getattr(info, "st_file_attributes", 0) & 0x400,
                "legacy evidence contains a link or reparse point",
            )
            if stat.S_ISDIR(info.st_mode):
                (target / name).mkdir(exist_ok=True)
                pending.extend(sorted(path.iterdir(), reverse=True))
                continue
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "not a private regular file")
            require(info.st_size <= EVIDENCE_FILE_BYTES, "legacy evidence file exceeds budget")
            require(len(records) < EVIDENCE_MAX_FILES, "legacy evidence inventory exceeds budget")
            raw = path.read_bytes()
            total += len(raw)
            require(total <= EVIDENCE_TOTAL_BYTES, "legacy evidence exceeds total budget")
            after = path.stat()
            require(
                (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                == (
                    after.st_dev,
                    after.st_ino,
                    after.st_size,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                ),
                "legacy evidence changed during preservation",
            )
            with (target / name).open("xb") as stream:
                stream.write(raw)
            records.append({"source_path": name, "bytes": len(raw), "sha256": sha(raw)})
        except BaseException as error:
            errors.append({"source_path": name, "error": type(error).__name__ + ": " + str(error)})
    receipt = {
        "source_path": str(source),
        "artifact_path": str(target),
        "method": "original_stopped_source_bytes",
        "files": records,
        "errors": errors,
        "complete": not errors,
        "total_bytes": total,
    }
    (output / "source-preservation.json").write_bytes(canonical(receipt) + b"\n")
    return receipt


LEGACY_CHANGE_MARKER = "explicit-source-change.txt"
LEGACY_CHANGE_BYTES = b"test-owned change after native review, before confirmation\n"


def create_legacy_change_marker(source: Path, programs: Any) -> dict[str, Any]:
    marker = source / LEGACY_CHANGE_MARKER
    with marker.open("xb") as stream:
        stream.write(LEGACY_CHANGE_BYTES)
        stream.flush()
        created = os.fstat(stream.fileno())
    claim = programs._entry(marker, marker.name)
    require(
        os.path.samestat(created, marker.lstat())
        and claim["kind"] == "file"
        and claim["sha256"] == sha(LEGACY_CHANGE_BYTES),
        "authored source marker changed during creation",
    )
    return claim


def retain_legacy_change_marker(source: Path, output: Path, claim: dict, programs: Any) -> None:
    marker = source / LEGACY_CHANGE_MARKER
    require(
        claim["path"] == marker.name and programs._entry(marker, marker.name) == claim,
        "authored source marker changed before retention",
    )
    with marker.open("rb") as original:
        raw = original.read(len(LEGACY_CHANGE_BYTES) + 1)
    require(raw == LEGACY_CHANGE_BYTES, "unexpected authored source marker bytes")
    target = output / "retained-source-change-marker.txt"
    with target.open("x+b") as evidence:
        evidence.write(raw)
        evidence.flush()
        os.fsync(evidence.fileno())
        evidence.seek(0)
        require(
            evidence.read(len(raw) + 1) == raw
            and os.path.samestat(os.fstat(evidence.fileno()), target.lstat()),
            "retained marker does not match the authored bytes",
        )
        # Remove just the captured object using the same-identity delete handle (Windows)
        # or its verified same-volume quarantine (POSIX). Source and evidence may be on C:/D:.
        programs._remove_entry(source, claim, source)


def assert_legacy_preview_import(
    native: NativeManager, previous: Path, release_a: str, required_paths: list[str]
) -> dict[str, Any]:
    """Actual old A source, actual native directory review, actual installed B migration."""
    before = copy.deepcopy(native.controller.status)
    target_id = before["active_release"]["release_id"]
    old_workspace = before["active_workspace"]["workspace_id"]
    old_data = Path(before["active_workspace"]["data_path"])
    old_business = workspace_identity(old_data)
    require(
        before["runtime"]["state"] == "stopped"
        and before["active_release"]["package"]["version"] == CANDIDATE_VERSION,
        "legacy import did not begin after completed maintenance into healthy B",
    )
    source = native.manager_root.parent / "旧独立工作台 数据"
    output = native.output / "legacy-preview"
    require(not source.exists(), "standalone legacy source must be new")
    require(
        not source.is_relative_to(native.manager_root)
        and not source.is_relative_to(native.forbidden)
        and " " in str(source)
        and re.search(r"[\u4e00-\u9fff]", str(source)),
        "legacy source is not an independent Chinese/space path outside checkout and manager",
    )
    original = next(row for row in before["releases"] if row["release_id"] == release_a)
    require(
        original["installed"]
        and original["integrity_state"] == "valid"
        and original["bundle_sha256"] == PREVIOUS_SHA256,
        "standalone source must run the still-healthy unchanged A installation",
    )
    bundle = native.service.storage.release_path(release_a)
    fixture = StandalonePrevious(bundle, source, output, native)
    succeeded = False
    try:
        origin = fixture.start()
        a_manifest, a_payload = bundle_payload(previous)
        with zipfile.ZipFile(io.BytesIO(a_payload[a_manifest["package"]["wheel"]])) as wheel:
            expected_api_sha = sha(wheel.read("maple_vision/workbench_api.py"))
        require(
            fixture.identity["module_sha256"] == expected_api_sha,
            "standalone fixture did not load original A workbench API bytes",
        )
        facts = seed_actual_previous(origin, native)
        exported = api(
            origin,
            "/api/acceptance/ledgers/" + facts["ledger_id"] + "/exports",
            {"expected_revision": facts["ledger"]["revision"]},
            expected=201,
        )
        export_bytes = request(origin, exported["download_url"])
        facts.update(export_id=exported["export_id"], export_sha256=sha(export_bytes))
        (output / "actual-A-http-facts.json").write_bytes(canonical(facts) + b"\n")
        (output / "actual-A-ledger-export.json").write_bytes(export_bytes)
        registry_before = native.service.storage.state()
        workspaces_before = native.service.storage.list_workspaces()
        native.review_import_legacy(target_id, source, error=True)
        require(
            native.service.storage.state() == registry_before
            and native.service.storage.list_workspaces() == workspaces_before
            and fixture.child.poll() is None,
            "running source refusal changed managed state or stopped the unowned old workbench",
        )
        native.screenshot("legacy-running-original-A-source-refused")
        exit_receipt = fixture.stop()
        script = output / "actual-A-feedback.py"
        script.write_text(LEGACY_FEEDBACK_WRAPPER, encoding="utf-8")
        with (output / "actual-A-feedback.log").open("wb") as log:
            completed = subprocess.run(
                [
                    str(fixture.python),
                    "-I",
                    "-B",
                    str(script),
                    str(source),
                    str(output / "actual-A-http-facts.json"),
                    str(output / "actual-A-feedback.json"),
                ],
                cwd=source.parent,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=60,
                check=False,
            )
        require(completed.returncode == 0, "original A public FeedbackStore API failed")
        feedback = json.loads((output / "actual-A-feedback.json").read_bytes())
        zip_bytes = (source / feedback["zip_relative_path"]).read_bytes()
        require(sha(zip_bytes) == feedback["export"]["sha256"], "completed original A ZIP changed")
        (output / "actual-A-completed-feedback.zip").write_bytes(zip_bytes)
        source_business = workspace_identity(source)
        source_bytes = tree_identity(source)
        # Exercise the external-source capture boundary separately from the
        # installed-program removal junction checked earlier in this gate.
        outside = native.manager_root.parent / "旧数据导入 外部保护哨兵"
        outside.mkdir()
        sentinel = outside / "保留.txt"
        sentinel.write_bytes(b"Explicit legacy-import sentinel; keep external bytes untouched.\n")
        outside_bytes = tree_identity(outside)
        junction = source / "测试 外部素材联接"
        snapshots_before_junction = native.service.storage.list_snapshots()
        try:
            linked = subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
                capture_output=True,
                timeout=10,
                check=False,
            )
            require(
                linked.returncode == 0 and junction.is_junction(),
                "actual Windows source junction creation failed",
            )
            native.review_import_legacy(target_id, source, error=True)
            require(
                native.controller.plan is None
                and native.service.storage.state() == registry_before
                and native.service.storage.list_workspaces() == workspaces_before
                and native.service.storage.list_snapshots() == snapshots_before_junction
                and native.service.runtime.child is None
                and junction.is_junction()
                and tree_identity(outside) == outside_bytes,
                "source junction refusal changed confirmation, registered data or external bytes",
            )
            native.screenshot("legacy-source-junction-rejected-outside-data-retained")
        finally:
            if junction.is_junction():
                os.rmdir(junction)
        source_after_junction = tree_identity(source)
        outside_after_junction = tree_identity(outside)
        require(
            not junction.exists()
            and not junction.is_junction()
            and source_after_junction == source_bytes
            and workspace_identity(source) == source_business
            and outside_after_junction == outside_bytes,
            "source junction review or test-link cleanup changed retained source/external data",
        )
        source_junction_check = {
            "scope": "actual_windows_native_legacy_source_junction_refusal",
            "junction_path": str(junction),
            "outside_directory": str(outside),
            "sentinel_path": str(sentinel),
            "sentinel_sha256": sha(sentinel.read_bytes()),
            "source_sha256_before": source_bytes["sha256"],
            "source_sha256_after": source_after_junction["sha256"],
            "external_sha256_before": outside_bytes["sha256"],
            "external_sha256_after": outside_after_junction["sha256"],
            "native_directory_review_refused": True,
            "confirmation_cleared": True,
            "active_workspace_and_snapshot_registrations_unchanged": True,
            "test_junction_removed_only": True,
        }
        review = native.review_import_legacy(target_id, source)
        require(
            review["legacy_import"]["acceptance_schema"] == 1
            and review["legacy_import"]["record_counts"]
            == {"tasks": 1, "completed_tasks": 1, "ledgers": 1},
            "native source review did not report the actual old task and v1 ledger",
        )
        marker_claim = create_legacy_change_marker(source, native.modules["manager_programs"])
        native.confirm("import_legacy_data", error=True)
        required_paths.extend(
            f"runtime/operations/{review['token']}/legacy-source/{name}"
            for name in ("started.json", "source-review.json", "failure.json")
        )
        require(
            native.service.storage.state() == registry_before
            and native.service.storage.list_workspaces() == workspaces_before
            and native.service.runtime.child is None,
            "changed source allocated a workspace, started a task or changed activation",
        )
        native.screenshot("legacy-source-changed-after-review-refused")
        retain_legacy_change_marker(
            source, output, marker_claim, native.modules["manager_programs"]
        )
        reopened = native.reopen_without_start()
        require(
            native.service.storage.state() == registry_before
            and native.service.storage.list_workspaces() == workspaces_before
            and reopened["active_workspace"]["workspace_id"] == old_workspace
            and tree_identity(source) == source_bytes,
            "reopening retried a failed import or changed its source",
        )
        snapshots_before = native.service.storage.list_snapshots()
        review = native.review_import_legacy(target_id, source)
        native.screenshot("review-explicit-legacy-directory-import")
        imported = native.confirm("import_legacy_data")
        imported_workspace = imported["active_workspace"]["workspace_id"]
        require(
            imported["active_release"]["release_id"] == target_id
            and imported_workspace != old_workspace
            and imported["runtime"]["state"] == "stopped"
            and acceptance_schema(imported) == 2
            and tree_identity(source) == source_bytes
            and workspace_identity(old_data) == old_business,
            "legacy import did not preserve source/old generation and publish a stopped v2 copy",
        )
        added_snapshots = [
            row for row in native.service.storage.list_snapshots() if row not in snapshots_before
        ]
        require(
            len(added_snapshots) == 1
            and added_snapshots[0]["source_workspace_id"] == old_workspace
            and native.service.storage.workspace(imported_workspace)["snapshot_id"] is None,
            "external source was misregistered as a normal managed snapshot",
        )
        phases = [
            row["data"]
            for row in native.service._events()
            if row["kind"] == "operation_phase" and row["data"]["operation_id"] == review["token"]
        ]
        require(
            {
                "legacy_source_captured",
                "legacy_copy_created",
                "legacy_source_verified_unchanged",
                "copy_migration_completed",
            }
            <= {row["phase"] for row in phases},
            "actual legacy capture/migration phase evidence is incomplete",
        )
        origin, _ = native.start(CANDIDATE_VERSION)
        assert_previous_facts(origin, facts)
        require(
            request(origin, exported["download_url"]) == export_bytes
            and request(origin, feedback["download_url"]) == zip_bytes,
            "installed B HTTP changed the original completed ledger export or feedback ZIP",
        )
        native.stop()
        require(
            tree_identity(source) == source_bytes
            and workspace_identity(source) == source_business
            and workspace_identity(old_data) == old_business,
            "explicit B readback altered the old independent source or retained managed data",
        )
        native.screenshot("legacy-imported-records-and-completed-feedback-readable")
        operation = f"runtime/operations/{review['token']}"
        required_paths.extend(
            (
                f"{operation}/legacy-source/source-review.json",
                f"workspaces/{imported_workspace}/receipt.json",
            )
        )
        report = {
            "scope": "actual_windows_native_original_A_legacy_directory_into_installed_B",
            "source_path": str(source),
            "source_fixture_identity": fixture.identity,
            "source_original_A_zip_sha256": PREVIOUS_SHA256,
            "source_exit": exit_receipt,
            "source_business": source_business,
            "source_file_bytes": source_bytes,
            "actual_old_http_facts": facts,
            "feedback_fixture_preparation": feedback,
            "native_review": review,
            "actual_import_phases": phases,
            "running_original_A_refused_without_stopping_it": True,
            "source_junction_rejection": source_junction_check,
            "source_changed_after_review_refused_before_workspace_allocation": True,
            "reopened_without_retry_or_start": True,
            "source_files_unchanged": True,
            "source_registered_as_normal_snapshot": False,
            "old_active_workspace_id": old_workspace,
            "old_active_business_preserved": True,
            "imported_workspace_id": imported_workspace,
            "final_runtime_state": "stopped",
            "actual_copy_migration_v1_to_v2": True,
            "actual_B_http_original_records_and_completed_ZIP_readable": True,
            "old_tasks_automatically_restarted": False,
            "ready_for_user_acceptance": False,
        }
        (output / "legacy-import.json").write_bytes(canonical(report) + b"\n")
        succeeded = True
        return report
    finally:
        original_error = sys.exc_info()[0] is not None
        try:
            fixture.close()
        except BaseException:
            if not original_error:
                raise
        finally:
            if source.exists() and output.exists():
                try:
                    retained = preserve_legacy_source(source, output)
                    if succeeded:
                        require(
                            retained["complete"], "completed legacy input evidence is incomplete"
                        )
                except BaseException as artifact_error:
                    if not original_error:
                        raise
                    # The original failed action remains the primary error.
                    try:
                        (output / "source-preservation-error.json").write_bytes(
                            canonical(
                                {
                                    "error": type(artifact_error).__name__
                                    + ": "
                                    + str(artifact_error)
                                }
                            )
                        )
                    except OSError:
                        pass


def tree_identity(path: Path) -> dict[str, Any]:
    records = []
    for source in sorted(path.rglob("*")):
        require(
            not source.is_symlink() and not source.is_junction(), "preserved data contains a link"
        )
        if source.is_file():
            raw = source.read_bytes()
            records.append(
                {"path": source.relative_to(path).as_posix(), "bytes": len(raw), "sha256": sha(raw)}
            )
    return {"files": records, "sha256": sha(canonical(records))}


def workspace_identity(path: Path) -> dict[str, Any]:
    """Compare actual business bytes/rows, independent of SQLite coordination files.

    Only stopped retained workspaces use this oracle. Fixed snapshots still use
    tree_identity(), which requires every frozen file byte to stay identical.
    """
    files, directories, databases = [], [], []
    members = sorted(path.rglob("*"))
    sqlite_paths = set()
    for source in members:
        require(
            not source.is_symlink() and not source.is_junction(), "retained data contains a link"
        )
        if source.is_file():
            with source.open("rb") as stream:
                if stream.read(16) == b"SQLite format 3\0":
                    sqlite_paths.add(source)
    for source in members:
        name = source.relative_to(path).as_posix()
        if source.is_dir():
            directories.append(name)
            continue
        if any(
            str(source) == str(database) + suffix
            for database in sqlite_paths
            for suffix in ("-wal", "-shm", "-journal")
        ):
            continue
        if source in sqlite_paths:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as database:
                database.execute("BEGIN")
                schema = database.execute(
                    "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"
                ).fetchall()
                tables = []
                for kind, table, _owner, _sql in schema:
                    if kind != "table":
                        continue
                    quoted = '"' + table.replace('"', '""') + '"'
                    rows = database.execute(
                        "SELECT * FROM " + quoted + " ORDER BY rowid"
                    ).fetchall()
                    typed_rows = [
                        [
                            [
                                type(value).__name__,
                                value.hex() if isinstance(value, bytes) else value,
                            ]
                            for value in row
                        ]
                        for row in rows
                    ]
                    tables.append({"table": table, "rows": typed_rows})
                databases.append(
                    {
                        "path": name,
                        "user_version": database.execute("PRAGMA user_version").fetchone()[0],
                        "application_id": database.execute("PRAGMA application_id").fetchone()[0],
                        "schema_sha256": sha(canonical(schema)),
                        "raw_typed_rows_sha256": sha(canonical(tables)),
                        "rows": sum(len(table["rows"]) for table in tables),
                    }
                )
        else:
            raw = source.read_bytes()
            files.append({"path": name, "bytes": len(raw), "sha256": sha(raw)})
    body = {"files": files, "directories": directories, "sqlite": databases}
    return {**body, "sha256": sha(canonical(body))}


def preserve_manager_evidence(
    manager_root: Path,
    output: Path,
    *,
    required_paths: tuple[str, ...] = (),
    capture_state: str,
) -> dict[str, Any]:
    """Retain complete manager journals and selected phase files outside its temp tree.

    Database bytes are SQLite backups of committed snapshots, not raw copies of
    potentially live WAL databases. Workspace payloads and venvs are excluded.
    """
    capture = output / "manager-evidence" / uuid4().hex
    capture.mkdir(parents=True)
    with tempfile.TemporaryDirectory(dir=capture, prefix=".staging-") as temporary:
        return _collect_manager_evidence(
            manager_root, output, capture, Path(temporary), required_paths, capture_state
        )


def _collect_manager_evidence(
    manager_root: Path,
    output: Path,
    capture: Path,
    staging: Path,
    required_paths: tuple[str, ...],
    capture_state: str,
) -> dict[str, Any]:
    required = {"manager.sqlite", "manager-runtime.sqlite", *required_paths}
    candidates: dict[str, str] = {
        "manager.sqlite": "sqlite_consistent_backup",
        "manager-runtime.sqlite": "sqlite_consistent_backup",
    }
    files: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    missing: list[dict[str, Any]] = []
    total = 0

    def artifact_error(path: str, operation: str, error: BaseException) -> None:
        errors.append(
            {
                "source_path": path,
                "operation": operation,
                "error_type": type(error).__name__,
                "error": str(error),
            }
        )

    def checked(path: Path, *, directory: bool = False) -> os.stat_result:
        relative = path.relative_to(manager_root)
        current = manager_root
        for part in (None, *relative.parts):
            if part is not None:
                current /= part
            info = current.lstat()
            if (
                current.is_symlink()
                or current.is_junction()
                or getattr(info, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            ):
                raise ValueError("manager evidence path contains a link or reparse point")
            if current != path or directory:
                if not stat.S_ISDIR(info.st_mode):
                    raise ValueError("manager evidence ancestor is not a directory")
        if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError("manager evidence is not a single regular file")
        return info

    def add(name: str, *, mandatory: bool = False, method: str = "original_bytes") -> None:
        relative = PurePosixPath(name)
        if (
            relative.is_absolute()
            or str(relative) != name
            or "\\" in name
            or ":" in name
            or any(part in {".", ".."} for part in relative.parts)
        ):
            raise ValueError("evidence inventory contains an unsafe relative path")
        if mandatory:
            required.add(name)
        if relative.name == "program-maintenance.sqlite":
            method = "sqlite_consistent_backup"
        candidates.setdefault(name, method)
        if len(candidates) > EVIDENCE_MAX_FILES:
            raise ValueError("manager evidence file count exceeds its fixed budget")

    def backup(source: Path, target: Path) -> None:
        checked(source)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(source) + suffix)
            if sidecar.exists() or sidecar.is_symlink():
                checked(sidecar)
        deadline = time.monotonic() + 10
        with closing(
            sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)
        ) as original:
            original.execute("BEGIN")
            page_size = original.execute("PRAGMA page_size").fetchone()[0]

            def progress(_status: int, _remaining: int, pages: int) -> None:
                if pages * page_size > EVIDENCE_FILE_BYTES:
                    raise ValueError("manager evidence database exceeds its byte budget")
                if time.monotonic() > deadline:
                    raise TimeoutError("manager evidence backup exceeded its deadline")

            with closing(sqlite3.connect(target)) as copied:
                original.backup(copied, pages=128, progress=progress, sleep=0.02)
                require(
                    copied.execute("PRAGMA integrity_check").fetchone() == ("ok",),
                    "manager evidence database backup failed integrity_check",
                )
                copied.execute("PRAGMA journal_mode=DELETE")
                copied.commit()

    def retain(name: str, method: str) -> None:
        nonlocal total
        source = manager_root.joinpath(*PurePosixPath(name).parts)
        target = capture.joinpath(*PurePosixPath(name).parts)
        try:
            before = checked(source)
            if before.st_size > EVIDENCE_FILE_BYTES:
                raise ValueError("manager evidence file exceeds its byte budget")
            target.parent.mkdir(parents=True, exist_ok=True)
            staged = staging / uuid4().hex
            if method == "sqlite_consistent_backup":
                backup(source, staged)
                raw = staged.read_bytes()
            else:
                with source.open("rb") as stream:
                    raw = stream.read(EVIDENCE_FILE_BYTES + 1)
                after = checked(source)
                require(
                    (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                    == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                    and len(raw) == before.st_size,
                    "manager evidence file changed during capture",
                )
            if total + len(raw) > EVIDENCE_TOTAL_BYTES:
                raise ValueError("manager evidence exceeds its total byte budget")
            if method == "sqlite_consistent_backup":
                for suffix in ("-wal", "-shm", "-journal"):
                    sidecar = target.with_name(target.name + suffix)
                    if os.path.lexists(sidecar):
                        raise FileExistsError(
                            f"database evidence sidecar already exists: {sidecar}"
                        )
            else:
                with staged.open("xb") as stream:
                    stream.write(raw)
            # Only publish complete files. Staging is on the destination volume; both
            # operations refuse an existing target. SQLite only writes inside staging.
            if os.name == "nt":
                staged.rename(target)
            else:
                os.link(staged, target)
                staged.unlink()
            total += len(raw)
            files.append(
                {
                    "source_path": name,
                    "artifact_path": target.relative_to(output).as_posix(),
                    "bytes": len(raw),
                    "sha256": sha(raw),
                    "method": method,
                }
            )
        except FileNotFoundError:
            missing.append(
                {"source_path": name, "required": name in required, "reason": "not_found"}
            )
        except Exception as error:
            artifact_error(name, method, error)

    for name in ("manager.sqlite", "manager-runtime.sqlite"):
        retain(name, candidates[name])

    # Registry-backed receipts are required even if their source directory was
    # accidentally removed. Discovering only present files would miss that loss.
    saved_registry = capture / "manager.sqlite"
    evidence_directories = [manager_root / "runtime/operations", manager_root / "runtime/instances"]
    if any(row["source_path"] == "manager.sqlite" for row in files):
        try:
            with closing(
                sqlite3.connect(saved_registry.as_uri() + "?mode=ro&immutable=1", uri=True)
            ) as database:
                rows = database.execute(
                    "SELECT kind,id FROM entries ORDER BY kind,id LIMIT ?",
                    (EVIDENCE_MAX_FILES + 1,),
                ).fetchall()
            require(len(rows) <= EVIDENCE_MAX_FILES, "manager registry exceeds evidence budget")
            for kind, identity in rows:
                require(
                    kind in {"releases", "workspaces", "snapshots"}
                    and isinstance(identity, str)
                    and re.fullmatch(r"[0-9a-f]{32}", identity),
                    "manager registry contains an unsupported evidence identity",
                )
                add(f"{kind}/{identity}/receipt.json", mandatory=True)
                if kind == "releases":
                    add(f"releases/{identity}/bundle/manifest.json", mandatory=True)
                    add(f"releases/{identity}/bundle/installation.json")
                    add(f"releases/{identity}/bundle/manager-install-failure.json")
                    prefix = f"releases/{identity}/bundle"
                    ownership = manager_root / prefix / "program-ownership.json"
                    for name in ("program-installation-claim.json", "program-ownership.json"):
                        add(f"{prefix}/{name}", mandatory=ownership.exists())
                    add(f"{prefix}/program-maintenance.sqlite", mandatory=ownership.exists())
                    evidence_directories.append(manager_root / prefix / "program-removals")
        except Exception as error:
            artifact_error("manager.sqlite", "read_receipt_inventory", error)

    for directory in evidence_directories:
        pending = [directory]
        visited = 0
        while pending:
            current = pending.pop()
            name = current.relative_to(manager_root).as_posix()
            try:
                checked(current, directory=True)
                for child in sorted(current.iterdir()):
                    visited += 1
                    require(
                        visited <= EVIDENCE_MAX_FILES,
                        "runtime or maintenance evidence inventory exceeds its budget",
                    )
                    checked(child, directory=child.is_dir())
                    if child.is_dir():
                        pending.append(child)
                    elif child.suffix in {".json", ".log"}:
                        add(child.relative_to(manager_root).as_posix())
            except FileNotFoundError:
                missing.append(
                    {"source_path": name, "required": False, "reason": "not_created_or_removed"}
                )
            except Exception as error:
                artifact_error(name, "inventory_runtime_or_maintenance_records", error)
    for name in required_paths:
        try:
            add(name, mandatory=True)
        except Exception as error:
            artifact_error(name, "validate_required_path", error)
    for name, method in sorted(candidates.items()):
        if name not in {"manager.sqlite", "manager-runtime.sqlite"}:
            retain(name, method)

    index = {
        "schema_version": 1,
        "scope": "actual_manager_records_outside_temporary_installations",
        "capture_state": capture_state,
        "database_consistency": "per_database_committed_snapshot_no_cross_database_atomicity",
        "excluded": ["virtual_environments", "workspace_and_snapshot_payloads", "input_archives"],
        "files": sorted(files, key=lambda row: row["source_path"]),
        "missing_paths": sorted(missing, key=lambda row: row["source_path"]),
        "artifact_errors": errors,
        "complete": not errors and not any(row["required"] for row in missing),
        "ready_for_user_acceptance": False,
    }
    raw = canonical(index) + b"\n"
    index_path = capture / "index.json"
    with index_path.open("xb") as index_file:
        index_file.write(raw)
    return {
        "index_path": index_path.relative_to(output).as_posix(),
        "index_sha256": sha(raw),
        "index_bytes": len(raw),
        "file_count": len(files),
        "bytes": total,
        "complete": index["complete"],
        "missing_paths": index["missing_paths"],
        "artifact_errors": errors,
        "capture_state": capture_state,
    }


def capture_failure(native: NativeManager | None, error: BaseException) -> dict[str, Any]:
    record = {
        "passed": False,
        "scope": "native_windows_version_manager",
        "error": type(error).__name__ + ": " + str(error),
        "traceback": "".join(traceback.format_exception(error)),
        "ready_for_user_acceptance": False,
        "artifact_errors": [],
    }
    if native is not None:
        record["last_ui_status"] = native.controller.status
        record["ui_error"] = native.controller.error_detail
        record["native_dialogs"] = native.dialog_evidence
        if not native.controller.closed:
            try:
                native.screenshot("failure-manager-window")
            except Exception as artifact_error:
                record["artifact_errors"].append(
                    {"operation": "failure_screenshot", "error": str(artifact_error)}
                )
        else:
            record["failure_screenshot_status"] = "window_already_closed"
    return record


def preserve_failure(
    native: NativeManager | None,
    manager_root: Path,
    output: Path,
    error: BaseException,
    *,
    record: dict[str, Any] | None = None,
    required_paths: tuple[str, ...] = (),
) -> dict[str, Any]:
    record = capture_failure(native, error) if record is None else record
    try:
        retained = preserve_manager_evidence(
            manager_root,
            output,
            required_paths=required_paths,
            capture_state="after_failure_cleanup_attempt",
        )
        record["manager_evidence"] = retained
        record["artifact_errors"].extend(retained["artifact_errors"])
        record["artifact_errors"].extend(
            {"operation": "required_evidence_missing", **item}
            for item in retained["missing_paths"]
            if item["required"]
        )
    except BaseException as artifact_error:
        record["artifact_errors"].append(
            {
                "operation": "preserve_manager_evidence",
                "error_type": type(artifact_error).__name__,
                "error": str(artifact_error),
            }
        )
    try:
        (output / "native-version-manager-failure.json").write_bytes(canonical(record) + b"\n")
    except BaseException as artifact_error:
        record["artifact_errors"].append(
            {
                "operation": "write_failure_report",
                "error_type": type(artifact_error).__name__,
                "error": str(artifact_error),
            }
        )
        try:
            print(
                "Failure evidence could not be written: " + repr(record["artifact_errors"]),
                file=sys.stderr,
                flush=True,
            )
        except Exception:
            pass
    return record


def native_cleanup_facts(native: NativeManager) -> dict[str, Any]:
    """Observe held resources without adopting a PID or treating a flag as exit proof."""
    controller = native.controller
    child = native.service.runtime.child
    return {
        "ui_thread": native.ui_thread,
        "observed_thread": threading.get_ident(),
        "controller_closed": controller.closed,
        "controller_busy": controller.busy,
        "tasks_closed": controller.tasks.closed,
        "worker_threads": [
            {"ident": worker.ident, "name": worker.name, "alive": worker.is_alive()}
            for worker in controller.tasks._pool._threads
        ],
        "root_released": native.root is None,
        "window_released": native.window is None,
        "service_closed": native.service._closed,
        "owned_child": (
            {
                "pid": child.process.pid,
                "held_poll": child.process.poll(),
                "reader_alive": child.reader.is_alive(),
            }
            if child is not None
            else None
        ),
    }


def cleanup_native_with_evidence(native: NativeManager, output: Path) -> dict[str, Any]:
    """A cleanup or evidence error must invalidate a pending successful return."""
    record: dict[str, Any] = {"schema_version": 1, "completed": False}
    cleanup_error: BaseException | None = None
    try:
        native.cleanup_after_failure()
        record["completed"] = True
    except BaseException as error:
        cleanup_error = error
        record["error"] = {"type": type(error).__name__, "detail": str(error)}
    try:
        record["facts"] = native_cleanup_facts(native)
        with (output / "native-cleanup.json").open("xb") as stream:
            stream.write(canonical(record) + b"\n")
    except BaseException as artifact_error:
        if cleanup_error is None:
            raise
        cleanup_error.add_note(
            "Cleanup evidence also failed: "
            + type(artifact_error).__name__
            + ": "
            + str(artifact_error)
        )
    if cleanup_error is not None:
        raise cleanup_error
    return record


def _verify(args: argparse.Namespace, output: Path) -> dict[str, Any]:
    require(os.name == "nt", "this gate requires actual native Windows; it cannot pass by skipping")
    previous = args.previous_bundle.resolve()
    candidates = list(args.candidate_dir.resolve().glob("*.zip"))
    require(len(candidates) == 1, "candidate directory must contain exactly one B ZIP")
    candidate = candidates[0]
    forbidden = args.forbid_checkout.resolve()
    previous_sha256_before = sha(previous.read_bytes())
    candidate_sha256_before = sha(candidate.read_bytes())
    require(
        previous_sha256_before == PREVIOUS_SHA256,
        "previous A is not the retained actual published archive",
    )
    a_manifest, _a_payload = bundle_payload(previous)
    b_manifest, b_payload = bundle_payload(candidate)
    require(
        a_manifest["package"]["version"] == PREVIOUS_VERSION
        and b_manifest["package"]["version"] == CANDIDATE_VERSION
        and a_manifest["package"]["wheel_sha256"] != b_manifest["package"]["wheel_sha256"],
        "UA13 needs actual different wheel versions, not relabeled copies",
    )
    with tempfile.TemporaryDirectory(prefix="maple-native-version-manager-") as temporary:
        area = Path(temporary).resolve()
        require(
            not area.is_relative_to(forbidden),
            "native installed generations must be outside checkout",
        )
        modules = extract_bootstrap(b_payload, area / "independent-manager", forbidden)
        manager_root = area / "受管版本 维护演练"
        native = None
        failure_error: BaseException | None = None
        failure_record: dict[str, Any] | None = None
        report: dict[str, Any] | None = None
        required_evidence: tuple[str, ...] = ()
        maintenance_required: list[str] = []
        try:
            native = NativeManager(modules, manager_root, output, forbidden)
            native.choose(previous, PREVIOUS_VERSION)
            native.screenshot("review-actual-previous-0.13.0")
            first = native.confirm("install_and_switch")
            release_a = first["active_release"]["release_id"]
            require(
                first["runtime"]["state"] == "stopped",
                "initial installation implicitly launched a task",
            )

            # A real second plan advances the journal after the UI reviewed its
            # first plan. No storage JSON or revision is forged by the driver.
            native.window.start_button.invoke()
            native.wait()
            stale = copy.deepcopy(native.controller.plan)
            native.service.plan_import(candidate)
            native.confirm("start", error=True)
            require(
                native.controller.plan is None
                and native.controller.status["runtime"]["state"] == "stopped",
                "stale review was retried or started a server",
            )
            require(
                native.controller.status["revision"] > stale["expected_revision"],
                "stale-plan case did not actually change manager revision",
            )
            origin_a, active_a = native.start(PREVIOUS_VERSION)
            previous_facts = seed_actual_previous(origin_a, native)
            require(
                acceptance_schema(active_a) == 1, "actual retained A did not create a v1 database"
            )
            busy_receipt = assert_actual_busy_stop(native)
            native.stop()
            native.screenshot("previous-records-before-update")

            broken = area / "changed-candidate.zip"
            with zipfile.ZipFile(broken, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name, raw in b_payload.items():
                    archive.writestr(
                        name, raw + b"\nchanged-by-native-test" if name == "README.txt" else raw
                    )
            native.choose(broken, None, error=True)
            require(
                native.controller.status["active_release"]["release_id"] == release_a,
                "changed ZIP replaced the old usable release",
            )

            failed_plan = native.choose(candidate, CANDIDATE_VERSION)
            failed_release = failed_plan["target_release"]["release_id"]
            required_evidence = (
                f"releases/{failed_release}/bundle/manager-install-failure.json",
                f"runtime/operations/{failed_plan['token']}/install/install.log",
            )
            previous_no_index = os.environ.get("PIP_NO_INDEX")
            os.environ["PIP_NO_INDEX"] = "1"
            try:
                failure = native.confirm("install_and_switch", error=True)
            finally:
                if previous_no_index is None:
                    os.environ.pop("PIP_NO_INDEX", None)
                else:
                    os.environ["PIP_NO_INDEX"] = previous_no_index
            require(
                failure["active_release"]["release_id"] == release_a,
                "real dependency-install failure displaced original A",
            )
            failed_bundle = native.service.storage.release_path(failed_release)
            require(
                (failed_bundle / ".venv").is_dir()
                and (failed_bundle / "manager-install-failure.json").is_file(),
                "actual failed installation environment/failure receipt was discarded",
            )
            failure_identity = tree_identity(failed_bundle)
            native.screenshot("actual-install-failure-original-version-retained")
            origin_a, _ = native.start(PREVIOUS_VERSION)
            assert_previous_facts(origin_a, previous_facts)
            native.stop()

            require(
                str(native.window.retry_button.cget("state")) == "normal",
                "explicit same-version new-directory recovery is unavailable",
            )
            native.window.retry_button.invoke()
            native.wait()
            retry = native.controller.plan
            require(
                retry["target_release"]["release_id"] != failed_release
                and retry["target_release"]["same_code_as"] == failed_release
                and retry["target_release"]["code_id"] == failed_plan["target_release"]["code_id"]
                and retry["target_release"]["package"]["version"] == CANDIDATE_VERSION,
                "same-code reinstall was confused with a new version",
            )
            native.screenshot("review-explicit-same-code-new-directory")
            active_b = native.confirm("install_and_switch")
            release_b = active_b["active_release"]["release_id"]
            require(
                release_b != release_a
                and active_b["active_workspace"]["workspace_id"]
                != active_a["active_workspace"]["workspace_id"],
                "actual B did not use a distinct release and data generation",
            )
            require(
                tree_identity(failed_bundle) == failure_identity,
                "successful retry rewrote the failed environment",
            )
            origin_b, active_b = native.start(CANDIDATE_VERSION)
            require(acceptance_schema(active_b) == 2, "B did not migrate a copy to v2")
            assert_previous_facts(origin_b, previous_facts)
            candidate_facts = seed_actual_candidate(origin_b, b_payload, output)
            native.stop()
            retained_b_path = Path(active_b["active_workspace"]["data_path"])
            retained_b_identity = workspace_identity(retained_b_path)
            native.screenshot("candidate-v2-observation-and-feedback-preserved")

            restored_a = native.switch(release_a, PREVIOUS_VERSION)
            require(
                restored_a["active_workspace"]["workspace_id"]
                != active_a["active_workspace"]["workspace_id"],
                "rollback directly reused the frozen old data directory",
            )
            origin_a_again, restored_a = native.start(PREVIOUS_VERSION)
            require(acceptance_schema(restored_a) == 1, "rollback handed the v2 database to old A")
            assert_previous_facts(origin_a_again, previous_facts)
            request(
                origin_a_again,
                "/api/acceptance/ledgers/" + candidate_facts["ledger_id"],
                expected=404,
            )
            native.stop()
            snapshots = {
                row["snapshot_id"]: tree_identity(
                    native.service.storage.snapshot_path(row["snapshot_id"])
                )
                for row in native.service.storage.list_snapshots()
            }
            require(
                workspace_identity(retained_b_path) == retained_b_identity,
                "A rollback erased or modified B's retained observations and feedback",
            )

            restored_b = native.switch(release_b, CANDIDATE_VERSION)
            require(
                restored_b["active_workspace"]["workspace_id"]
                != active_b["active_workspace"]["workspace_id"],
                "return to B reused a frozen generation as writable",
            )
            origin_b_again, restored_b = native.start(CANDIDATE_VERSION)
            assert_previous_facts(origin_b_again, previous_facts)
            assert_candidate_facts(origin_b_again, candidate_facts)
            native.stop()
            for identity, before in snapshots.items():
                require(
                    tree_identity(native.service.storage.snapshot_path(identity)) == before,
                    "later switches changed an earlier immutable snapshot",
                )
            require(
                workspace_identity(retained_b_path) == retained_b_identity,
                "return to B mutated its preserved old generation",
            )
            native.screenshot("returned-candidate-records-retained")
            final_status = copy.deepcopy(native.controller.status)
            native.window.request_close()
            deadline = time.monotonic() + 10
            while not native.controller.closed and time.monotonic() < deadline:
                native.pump()
            require(native.controller.closed, "normal manager close failed after verified stop")
            earlier_dialogs, earlier_identities = native.dialog_evidence, native.identities
            native = NativeManager(modules, manager_root, output, forbidden)
            native.dialog_evidence[:0], native.identities[:0] = earlier_dialogs, earlier_identities
            require(
                native.controller.status["active_release"]["release_id"] == release_b
                and native.controller.status["active_workspace"]["workspace_id"]
                == final_status["active_workspace"]["workspace_id"]
                and native.controller.status["runtime"]["state"] == "stopped"
                and native.controller.status["runtime"]["url"] is None
                and native.service.runtime.child is None,
                "reopening the manager changed selection or resumed an old process",
            )
            native.screenshot("manager-reopened-without-starting-tasks")
            origin_reopened, _ = native.start(CANDIDATE_VERSION)
            assert_previous_facts(origin_reopened, previous_facts)
            assert_candidate_facts(origin_reopened, candidate_facts)
            native.stop()
            damaged_copy_recovery = assert_damaged_managed_copy_recovery(
                native, candidate, release_a, release_b, previous_facts, candidate_facts
            )
            program_maintenance = assert_program_maintenance(
                native, candidate, previous_facts, candidate_facts, maintenance_required
            )
            legacy_import = assert_legacy_preview_import(
                native, previous, release_a, maintenance_required
            )
            for identity, before in snapshots.items():
                require(
                    tree_identity(native.service.storage.snapshot_path(identity)) == before,
                    "later fault recovery changed an earlier immutable snapshot",
                )
            final_status = copy.deepcopy(native.controller.status)
            native.window.request_close()
            deadline = time.monotonic() + 10
            while not native.controller.closed and time.monotonic() < deadline:
                native.pump()
            require(native.controller.closed, "reopened manager did not close normally")
            previous_sha256_after = sha(previous.read_bytes())
            candidate_sha256_after = sha(candidate.read_bytes())
            require(
                previous_sha256_after == previous_sha256_before
                and candidate_sha256_after == candidate_sha256_before,
                "version-manager verification changed an input A or B ZIP",
            )
            report = {
                "schema_version": 1,
                "passed": True,
                "scope": "actual_windows_packaged_tk_manager_and_owned_synthetic_versions",
                "versions": [
                    PREVIOUS_VERSION,
                    CANDIDATE_VERSION,
                    PREVIOUS_VERSION,
                    CANDIDATE_VERSION,
                ],
                "previous_zip_sha256": previous_sha256_before,
                "candidate_zip_sha256": candidate_sha256_before,
                "previous_zip_sha256_after": previous_sha256_after,
                "candidate_zip_sha256_after": candidate_sha256_after,
                "candidate_zip_unchanged": True,
                "manager_contract": b_manifest["version_manager"],
                "maintenance_contract": b_manifest["version_maintenance"],
                "legacy_preview_import_contract": b_manifest["legacy_preview_import"],
                "helpers_loaded_from_verified_extracted_bundle": True,
                "actual_native_zip_dialogs": [
                    row
                    for row in native.dialog_evidence
                    if row.get("selection_kind") != "directory"
                ],
                "actual_native_directory_dialogs": [
                    row
                    for row in native.dialog_evidence
                    if row.get("selection_kind") == "directory"
                ],
                "actual_installed_owned_identities": native.identities,
                "actual_old_http_ledger_config_and_completed_task": previous_facts,
                "actual_inflight_request_stop_rejection": busy_receipt,
                "actual_new_v2_observation_and_feedback": candidate_facts,
                "actual_dependency_install_failure": {
                    "injection": "one_attempt_PIP_NO_INDEX=1",
                    "failed_release_id": failed_release,
                    "original_a_remained_usable": True,
                    "failed_environment_preserved": True,
                },
                "actual_damaged_managed_copy_recovery": damaged_copy_recovery,
                "actual_program_maintenance_and_data_recovery": program_maintenance,
                "actual_standalone_legacy_preview_import": legacy_import,
                "explicit_same_code_reinstall_not_a_new_version": True,
                "changed_zip_rejected": True,
                "stale_plan_rejected_without_retry": True,
                "old_snapshots_immutable": True,
                "new_b_data_preserved": True,
                "retained_b_business_content": retained_b_identity,
                "old_task_not_resumed": True,
                "manager_reopened_without_auto_start": True,
                "final_status": final_status,
                "web_browser_executed": False,
                "cmd_double_click_tested": False,
                "real_client_execution": False,
                "ready_for_user_acceptance": False,
            }
            retained = preserve_manager_evidence(
                manager_root,
                output,
                required_paths=(*required_evidence, *maintenance_required),
                capture_state="completed_run_after_normal_manager_close",
            )
            require(
                retained["complete"],
                "successful native run has incomplete retained evidence: "
                + repr(
                    {
                        "missing_paths": retained["missing_paths"],
                        "artifact_errors": retained["artifact_errors"],
                    }
                ),
            )
            report["manager_evidence"] = retained
            return report
        except BaseException as error:
            failure_error = error
            failure_record = capture_failure(native, error)
            raise
        finally:
            new_cleanup_error: BaseException | None = None
            if native is not None:
                try:
                    cleanup = cleanup_native_with_evidence(native, output)
                    if report is not None:
                        report["driver_cleanup"] = cleanup
                except BaseException as error:
                    if failure_error is None:
                        new_cleanup_error = failure_error = error
                        failure_record = capture_failure(native, error)
                    elif failure_record is not None:
                        failure_record["artifact_errors"].append(
                            {
                                "operation": "native_cleanup",
                                "error_type": type(error).__name__,
                                "error": str(error),
                            }
                        )
                    try:
                        (output / "cleanup-error.txt").write_text(str(error), encoding="utf-8")
                    except OSError as artifact_error:
                        if failure_record is not None:
                            failure_record["artifact_errors"].append(
                                {"operation": "write_cleanup_error", "error": str(artifact_error)}
                            )
            if failure_error is not None:
                preserve_failure(
                    None,
                    manager_root,
                    output,
                    failure_error,
                    record=failure_record,
                    required_paths=(*required_evidence, *maintenance_required),
                )
            if new_cleanup_error is not None:
                raise new_cleanup_error


def verify(args: argparse.Namespace) -> dict[str, Any]:
    output = args.output.absolute()
    require(not output.exists(), "native evidence output must be fresh")
    output.mkdir(parents=True)
    try:
        report = _verify(args, output)
        (output / "native-version-manager.json").write_bytes(canonical(report) + b"\n")
        return report
    except BaseException as error:
        failure_path = output / "native-version-manager-failure.json"
        if not failure_path.is_file():
            preserve_failure(None, output / "runtime-not-created", output, error)
        else:
            # Temporary-directory cleanup can itself fail on Windows. Keep the
            # original operation error and add the secondary cleanup failure.
            try:
                record = json.loads(failure_path.read_bytes())
                if record["error"] != type(error).__name__ + ": " + str(error):
                    record["artifact_errors"].append(
                        {
                            "operation": "outer_cleanup_or_report",
                            "error_type": type(error).__name__,
                            "error": str(error),
                        }
                    )
                    failure_path.write_bytes(canonical(record) + b"\n")
            except Exception as artifact_error:
                print(
                    "Could not append evidence cleanup error: " + str(artifact_error),
                    file=sys.stderr,
                    flush=True,
                )
        raise


def main() -> int:
    configure_output_streams()
    original_import_path = list(sys.path)
    sys.path.insert(0, str(Path(__file__).absolute().parent))
    try:
        import observe_native_driver as exit_observer
    finally:
        sys.path[:] = original_import_path
    lifecycle = exit_observer.Lifecycle.from_environment(Path(__file__))
    set_timeout_diagnostics(lifecycle)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous-bundle", type=Path, required=True)
    parser.add_argument("--candidate-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--forbid-checkout", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = verify(args)
    except Exception as error:
        print("Native version-manager verification failed: " + str(error), file=sys.stderr)
        exit_observer.mark(lifecycle, "post_verify", facts={"verify_returned": False})
        exit_observer.mark(lifecycle, "main_returning", exit_code=1)
        return 1
    cleanup = report.get("driver_cleanup")
    if lifecycle is not None:
        require(
            isinstance(cleanup, dict) and cleanup.get("completed") is True,
            "observed successful driver omitted its completed cleanup receipt",
        )
    exit_observer.mark(
        lifecycle,
        "post_verify",
        facts={"verify_returned": True, "cleanup": cleanup},
    )
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "versions": report["versions"],
                "ready_for_user_acceptance": False,
            }
        )
    )
    exit_observer.mark(
        lifecycle,
        "main_returning",
        exit_code=0,
        report=args.output / "native-version-manager.json",
        facts={"cleanup": cleanup},
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
