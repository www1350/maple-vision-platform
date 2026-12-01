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
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from contextlib import closing
from email import policy
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

PREVIOUS_VERSION = "0.13.0"
CANDIDATE_VERSION = "0.14.0"
PREVIOUS_SHA256 = "6b7ffbc59af9410f1207221fa6493f5a8ae3444182ddce2b063cf6bc1c0e4ea4"
HELPERS = (
    "preview_common",
    "manager_storage",
    "manager_runtime",
    "managed_server",
    "version_manager",
    "manager_ui",
    "manage",
)
EVIDENCE_FILE_BYTES = 64 * 1024 * 1024
EVIDENCE_TOTAL_BYTES = 256 * 1024 * 1024
EVIDENCE_MAX_FILES = 4096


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
    for name in HELPERS:
        require(
            name not in sys.modules, "management helper was imported before bundle verification"
        )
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


def dialog_select_zip(path: Path, errors: list[str], evidence: list[dict[str, Any]]) -> None:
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
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    dialog = None
    controls = []
    try:
        deadline = time.monotonic() + 20
        while dialog is None and time.monotonic() < deadline:
            found = []

            @callback_type
            def collect(hwnd, _parameter):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title, len(title))
                if pid.value == os.getpid() and title.value == "选择 Maple Vision 安装包":
                    found.append(hwnd)
                return True

            user32.EnumWindows(collect, 0)
            if found:
                require(len(found) == 1, "multiple same-process ZIP dialogs are ambiguous")
                dialog = found[0]
                break
            time.sleep(0.05)
        require(dialog is not None, "the real Windows ZIP picker did not appear")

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
        # filename Edit in a ComboBox; the search box is a different parent.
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
            "Windows ZIP picker did not expose one unambiguous filename control: " + repr(controls),
        )
        filename = filename_controls[0]["handle"]
        value = ctypes.create_unicode_buffer(str(path))
        require(
            user32.SendMessageW(filename, 0x000C, 0, ctypes.cast(value, ctypes.c_void_p).value),
            "the ZIP picker did not accept the filename",
        )
        user32.PostMessageW(dialog, 0x0111, 1, 0)
        deadline = time.monotonic() + 15
        while user32.IsWindow(dialog) and time.monotonic() < deadline:
            time.sleep(0.05)
        require(not user32.IsWindow(dialog), "the ZIP picker did not complete selection")
        evidence.append(
            {
                "native_dialog": True,
                "same_process_only": True,
                "selected_zip": path.name,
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
                "selection_completed": False,
                "controls": controls,
            }
        )
        errors.append(type(error).__name__ + ": " + str(error))
        if dialog is not None and user32.IsWindow(dialog):
            user32.PostMessageW(dialog, 0x0010, 0, 0)


class NativeManager:
    def __init__(self, modules: dict[str, Any], root: Path, output: Path, forbidden: Path) -> None:
        import tkinter as tk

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
        deadline = time.monotonic() + timeout
        while self.controller.busy and time.monotonic() < deadline:
            self.pump()
        require(not self.controller.busy, "native cleanup still has an unfinished operation")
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
        require(not self.controller.busy, "manager operation exceeded its deadline")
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

    def screenshot(self, name: str) -> None:
        from PIL import ImageGrab

        self.root.lift()
        self.pump()
        box = (
            self.root.winfo_rootx(),
            self.root.winfo_rooty(),
            self.root.winfo_rootx() + self.root.winfo_width(),
            self.root.winfo_rooty() + self.root.winfo_height(),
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

    def add(name: str, *, mandatory: bool = False) -> None:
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
        candidates.setdefault(name, "original_bytes")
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
            if method == "sqlite_consistent_backup":
                backup(source, target)
                raw = target.read_bytes()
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
                with target.open("xb") as stream:
                    stream.write(raw)
            if total + len(raw) > EVIDENCE_TOTAL_BYTES:
                raise ValueError("manager evidence exceeds its total byte budget")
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
            # Do not leave a partial backup looking like a verified artifact.
            try:
                target.unlink(missing_ok=True)
                for suffix in ("-wal", "-shm", "-journal"):
                    Path(str(target) + suffix).unlink(missing_ok=True)
            except OSError as cleanup_error:
                artifact_error(name, "remove_partial_copy", cleanup_error)

    for name in ("manager.sqlite", "manager-runtime.sqlite"):
        retain(name, candidates[name])

    # Registry-backed receipts are required even if their source directory was
    # accidentally removed. Discovering only present files would miss that loss.
    saved_registry = capture / "manager.sqlite"
    if saved_registry.is_file():
        try:
            with closing(
                sqlite3.connect(saved_registry.as_uri() + "?mode=ro", uri=True)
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
        except Exception as error:
            artifact_error("manager.sqlite", "read_receipt_inventory", error)

    for directory in (manager_root / "runtime/operations", manager_root / "runtime/instances"):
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
                        "runtime evidence inventory exceeds its budget",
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
                artifact_error(name, "inventory_runtime_records", error)
    for name in required_paths:
        try:
            add(name, mandatory=True)
        except Exception as error:
            artifact_error(name, "validate_required_path", error)
    for name, method in sorted(candidates.items()):
        if method != "sqlite_consistent_backup":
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
    index_path.write_bytes(raw)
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
        manager_root = area / "managed-versions"
        native = None
        failure_error: BaseException | None = None
        failure_record: dict[str, Any] | None = None
        required_evidence: tuple[str, ...] = ()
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
                "helpers_loaded_from_verified_extracted_bundle": True,
                "actual_native_zip_dialogs": native.dialog_evidence,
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
                required_paths=required_evidence,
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
            if native is not None:
                try:
                    native.cleanup_after_failure()
                except Exception as error:
                    if failure_record is not None:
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
                    required_paths=required_evidence,
                )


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
        return 1
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "versions": report["versions"],
                "ready_for_user_acceptance": False,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
