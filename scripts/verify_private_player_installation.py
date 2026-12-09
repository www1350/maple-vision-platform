"""Exercise an actual offline application installation on the fixed private base.

This Windows engineering gate uses the unchanged packaged manager UI and its
owned processes. It covers one exact B package, retained-data removal/reinstall,
native dependency provenance and reopening. It does not qualify clean-machine
setup, a final outer installer, every A/B pair or actual user acceptance.
"""

from __future__ import annotations

import argparse
import copy
import ctypes
import hashlib
import importlib
import importlib.metadata
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
import traceback
import zlib
from ctypes import wintypes
from pathlib import Path

DRIVERS = Path(__file__).resolve().parent
_original_import_path = list(sys.path)
sys.path.insert(0, str(DRIVERS))
try:
    import observe_native_driver as exit_observer
    import prepare_private_player_runtime as runtime_preparation
    import verify_player_version_manager_native as manager_native
    import verify_private_python_runtime as runtime_native
finally:
    sys.path[:] = _original_import_path
del _original_import_path

require = manager_native.require
canonical = manager_native.canonical


def write(path: Path, value: object) -> None:
    runtime_native.write_json(path, value)


def configure_streams() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="strict")


def prepared_material_paths(preparation: dict, preparation_report: Path) -> tuple[Path, ...]:
    """Resolve only the fixed prepared layout, before any runtime inventory read."""
    prepared = runtime_preparation.plain_path(preparation_report.parent)
    material_root = prepared / "component-materials"
    manifest_path = material_root / "runtime-manifest.json"
    source_path = material_root / "runtime-source-lock.json"
    canonical_path = material_root / "material-lock.json"
    for field, expected in (
        ("runtime", prepared / "Maple 私有 Python"),
        ("manifest_path", manifest_path),
        ("runtime_source_lock_path", source_path),
    ):
        supplied = preparation.get(field)
        runtime_preparation.require(
            isinstance(supplied, str)
            and Path(supplied).is_absolute()
            and ".." not in Path(supplied).parts
            and Path(supplied) == expected,
            "preparation report redirected the fixed runtime material layout",
        )
    return prepared / "Maple 私有 Python", manifest_path, source_path, canonical_path


def bind_prepared_runtime_materials(
    *,
    preparation: dict,
    lock: dict,
    preparation_report: Path,
    runtime: Path,
    baseline: dict,
) -> dict:
    """Bind the approved raw source copy, retaining the original artifact member."""
    expected_runtime, manifest_path, source_path, canonical_path = prepared_material_paths(
        preparation, preparation_report
    )
    runtime_preparation.require(runtime == expected_runtime, "runtime differs from prepared layout")
    expected_component = {key: lock[key] for key in ("repository", "run_id", "head", "tree")}
    runtime_preparation.require(
        canonical(preparation.get("original_component")) == canonical(expected_component),
        "preparation component provenance differs from the approved original identity",
    )
    expected_source = runtime_preparation.runtime_source_record(lock)
    source_receipt = preparation.get("runtime_source_lock")
    runtime_preparation.require(
        isinstance(source_receipt, dict)
        and all(
            type(source_receipt.get(key)) is type(expected_source[key])
            and source_receipt.get(key) == expected_source[key]
            for key in expected_source
        )
        and source_receipt.get("origin")
        == "explicit_checkout_input_matching_original_producer_bytes"
        and source_receipt.get("producer_raw_artifact_recovered") is False,
        "preparation source-lock receipt differs from the approved original identity",
    )
    approved = {}
    originals = {}
    for path in (manifest_path, canonical_path):
        records = [row for row in lock["members"] if row.get("path") == path.name]
        runtime_preparation.require(
            len(records) == 1, "component omitted an exact material identity"
        )
        record = records[0]
        raw = runtime_preparation.read(path, 16 * 1024 * 1024)
        runtime_preparation.require(
            type(record.get("bytes")) is int
            and len(raw) == record["bytes"]
            and manager_native.sha(raw) == record.get("sha256"),
            "prepared material differs from its original artifact member",
        )
        approved[path.name] = record
        originals[path] = raw
    source_raw = runtime_preparation.read(source_path, 128 * 1024)
    source_blob = hashlib.sha1(
        b"blob " + str(len(source_raw)).encode("ascii") + b"\0" + source_raw
    ).hexdigest()
    runtime_preparation.require(
        len(source_raw) == expected_source["bytes"]
        and manager_native.sha(source_raw) == expected_source["sha256"]
        and source_blob == expected_source["git_blob"],
        "prepared source-lock bytes differ from the approved original identity",
    )
    originals[source_path] = source_raw
    runtime_preparation.require(
        canonical(runtime_preparation.strict_json(source_raw))
        == canonical(runtime_preparation.strict_json(originals[canonical_path])),
        "original source-lock and artifact material-lock have different JSON content",
    )
    runtime_preparation.require(
        preparation.get("manifest_sha256") == approved[manifest_path.name]["sha256"],
        "preparation changed the approved runtime manifest identity",
    )
    binding = runtime_native.bind_runtime_materials(
        runtime, baseline, manifest_path=manifest_path, lock_path=source_path
    )
    runtime_preparation.require(
        binding["runtime_manifest_sha256"] == approved[manifest_path.name]["sha256"]
        and binding["materials_lock_sha256"] == expected_source["sha256"],
        "runtime binder consumed materials outside the approved original identities",
    )
    runtime_preparation.require(
        all(runtime_preparation.read(path, len(raw)) == raw for path, raw in originals.items()),
        "prepared materials changed during binding",
    )
    return binding


def dependency_worker() -> int:
    """An actual venv process; only its held parent's private pipe is accepted."""
    configuration = json.loads(sys.stdin.readline(128 * 1024))
    root = None
    try:
        require(os.name == "nt", "dependency provenance needs actual Windows")
        import tkinter as tk

        root = tk.Tk()
        root.title("Maple Vision · 私有应用依赖验证")
        root.geometry("430x140+100+100")
        tk.Label(root, text="离线应用 / 原生依赖开发验证", padx=20, pady=35).pack()
        root.update()
        baseline = runtime_native.provenance(root, Path(configuration["runtime"]))
        import numpy as np
        import numpy._core._multiarray_umath as numpy_native
        import PIL._imaging
        import PIL.Image
        import pydantic
        import pydantic_core._pydantic_core as pydantic_native

        import maple_vision

        matrix = (np.arange(9, dtype=np.float64).reshape(3, 3) @ np.eye(3)).tolist()
        pixels = PIL.Image.new("RGB", (2, 2), (17, 31, 47)).resize((4, 4)).tobytes()
        validated = pydantic.TypeAdapter(list[int]).validate_python(["3", "7"])
        require(
            matrix == [[0.0, 1.0, 2.0], [3.0, 4.0, 5.0], [6.0, 7.0, 8.0]]
            and pixels == bytes((17, 31, 47)) * 16
            and validated == [3, 7],
            "real native dependency operations returned unexpected results",
        )
        modules = {
            "numpy": str(Path(numpy_native.__file__).absolute()),
            "pillow": str(Path(PIL._imaging.__file__).absolute()),
            "pydantic-core": str(Path(pydantic_native.__file__).absolute()),
            "maple-vision-platform": str(Path(maple_vision.__file__).absolute()),
        }
        distributions = []
        for distribution in importlib.metadata.distributions():
            name = re.sub(r"[-_.]+", "-", distribution.metadata["Name"]).lower()
            distributions.append(
                {
                    "name": name,
                    "version": distribution.version,
                    "location": str(Path(distribution.locate_file("")).absolute()),
                }
            )
        runtime_native.emit(
            configuration,
            "dependencies_ready",
            identity=runtime_native.identity(),
            baseline=baseline,
            loaded_modules=runtime_native.loaded_modules(),
            modules=modules,
            distributions=sorted(distributions, key=lambda row: row["name"]),
            window_visible=bool(root.winfo_viewable()),
            operations={
                "numpy_matrix": matrix,
                "pillow_pixel_bytes": len(pixels),
                "pydantic_validation": validated,
            },
        )
        command = json.loads(sys.stdin.readline(128 * 1024))
        require(
            command.get("token") == configuration["token"] and command.get("action") == "stop",
            "unexpected private dependency command",
        )
        runtime_native.emit(
            configuration, "response", request_id=command["request_id"], stopped=True
        )
        root.destroy()
        root = None
        runtime_native.emit(
            configuration,
            "exit",
            pid=os.getpid(),
            normal_stop_requested=True,
            parent_disconnected=False,
        )
        return 0
    except BaseException as error:
        traceback.print_exc(file=sys.stderr)
        runtime_native.emit(configuration, "failed", error_code=type(error).__name__)
        return 1
    finally:
        if root is not None:
            root.destroy()


def validate_dependency_modules(
    value: dict,
    *,
    prefix: Path,
    runtime: Path,
    system_root: Path,
    expected: dict[str, str],
    forbidden: Path,
) -> None:
    rows = value.get("distributions")
    require(
        isinstance(rows, list) and all(isinstance(row, dict) for row in rows),
        "actual installed distribution inventory is missing",
    )
    require(
        len({row["name"] for row in rows}) == len(rows)
        and {row["name"]: row["version"] for row in rows} == expected,
        "actual installed packages differ from the exact material closure",
    )
    for row in rows:
        runtime_native.checked_location(row["location"], [prefix], [forbidden])
    baseline = {row["name"].lower(): row["path"] for row in value["baseline"]["loaded_modules"]}
    after = value.get("loaded_modules")
    require(
        isinstance(after, list) and len({row["name"].lower() for row in after}) == len(after),
        "actual loaded DLL inventory is ambiguous",
    )
    actual = {row["name"].lower(): row["path"] for row in after}
    require(
        all(actual.get(name) == path for name, path in baseline.items()),
        "a loaded runtime DLL changed after importing application dependencies",
    )
    for row in after:
        name = row["name"].lower()
        roots = [runtime, prefix, system_root]
        if name.startswith(("python", "tcl", "tk", "libffi", "libcrypto", "libssl")):
            roots = [runtime]
        path = runtime_native.checked_location(row["path"], roots, [forbidden])
        require(path.name.lower() == name, "actual loaded DLL name/path differ")
    modules = value.get("modules")
    require(
        isinstance(modules, dict)
        and set(modules) == {"numpy", "pillow", "pydantic-core", "maple-vision-platform"},
        "actual native/application module sources are incomplete",
    )
    for name, location in modules.items():
        path = runtime_native.checked_location(location, [prefix], [forbidden])
        if name != "maple-vision-platform":
            require(
                path.suffix.lower() == ".pyd" and actual.get(path.name.lower()) == str(path),
                "imported dependency extension is absent from the actual DLL inventory",
            )


def verify_dependencies(
    helper,
    *,
    python: Path,
    runtime: Path,
    output: Path,
    expected: dict[str, str],
    forbidden: Path,
    material_binding: dict,
) -> dict:
    output.mkdir()
    owner = helper.OwnedProcess(
        python, Path(__file__).absolute(), {"runtime": str(runtime)}, output, timeout=60
    )
    complete = False
    try:
        ready = owner.wait_event("dependencies_ready")
        write(output / "ready.json", ready)
        prefix = python.parent.parent
        runtime_native.validate_identity(
            ready["identity"],
            pid=owner.process.pid,
            python=python,
            prefix=prefix,
            runtime=runtime,
            version="3.12.16",
            forbidden=[forbidden],
        )
        runtime_native.validate_provenance(
            ready["baseline"],
            runtime=runtime,
            prefix=prefix,
            forbidden=[forbidden],
            system_root=Path(os.environ["SystemRoot"]).absolute(),
            material_binding=material_binding,
        )
        validate_dependency_modules(
            ready,
            prefix=prefix,
            runtime=runtime,
            system_root=Path(os.environ["SystemRoot"]).absolute(),
            expected=expected,
            forbidden=forbidden,
        )
        require(
            ready.get("window_visible") is True, "private venv native Tk window was not visible"
        )
        require(
            owner.command("stop").get("stopped") is True,
            "dependency worker did not accept normal stop",
        )
        ended = owner.wait_event("exit")
        code = owner.process.wait(timeout=30)
        require(
            ended.get("pid") == owner.process.pid
            and ended.get("normal_stop_requested") is True
            and ended.get("parent_disconnected") is False
            and code == 0,
            "dependency worker lacks an observed normal exit",
        )
        result = {
            "pid": owner.process.pid,
            "normal_exit": True,
            "exit_code": code,
            "held_Popen_observed": True,
            "identity": ready["identity"],
            "modules": ready["modules"],
            "distributions": ready["distributions"],
            "operations": ready["operations"],
        }
        write(output / "exit.json", {**ended, "exit_code": code, "held_Popen_observed": True})
        complete = True
        return result
    finally:
        if complete:
            owner.finish()
        else:
            try:
                write(
                    output / "failure-events.json",
                    {"events": owner.events, "exit_code_before_cleanup": owner.process.poll()},
                )
            finally:
                owner.abort_failed_start()


def capture_window_geometry(window) -> dict:
    """Read our actual frame/client/work area without moving or resizing it."""
    user = ctypes.WinDLL("user32", use_last_error=True)

    class MonitorInfo(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("monitor", wintypes.RECT),
            ("work", wintypes.RECT),
            ("flags", wintypes.DWORD),
        ]

    user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user.GetAncestor.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.GetWindowRect.restype = wintypes.BOOL
    user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.GetClientRect.restype = wintypes.BOOL
    user.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user.ClientToScreen.restype = wintypes.BOOL
    user.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user.MonitorFromWindow.restype = wintypes.HANDLE
    user.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
    user.GetMonitorInfoW.restype = wintypes.BOOL
    user.GetDpiForWindow.argtypes = [wintypes.HWND]
    user.GetDpiForWindow.restype = wintypes.UINT
    hwnd = user.GetAncestor(window.winfo_id(), 2)  # GA_ROOT: the actual decorated frame.
    pid = wintypes.DWORD()
    require(
        hwnd
        and user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        and pid.value == os.getpid(),
        "capture frame does not belong to this native driver",
    )
    frame, client = wintypes.RECT(), wintypes.RECT()
    origin = wintypes.POINT()
    info = MonitorInfo()
    info.size = ctypes.sizeof(info)
    monitor = user.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST.
    require(
        user.GetWindowRect(hwnd, ctypes.byref(frame))
        and user.GetClientRect(hwnd, ctypes.byref(client))
        and user.ClientToScreen(hwnd, ctypes.byref(origin))
        and monitor
        and user.GetMonitorInfoW(monitor, ctypes.byref(info)),
        "actual capture window geometry is unavailable",
    )

    def rectangle(value):
        return [value.left, value.top, value.right, value.bottom]

    def contains(outer, inner):
        return (
            outer[0] <= inner[0] < inner[2] <= outer[2]
            and outer[1] <= inner[1] < inner[3] <= outer[3]
        )

    x, y = window.winfo_rootx(), window.winfo_rooty()
    tk_client = [x, y, x + window.winfo_width(), y + window.winfo_height()]
    native_client = [origin.x, origin.y, origin.x + client.right, origin.y + client.bottom]
    work, outer = rectangle(info.work), rectangle(frame)
    return {
        "coordinate_space": "current_driver_DPI_context_screen_coordinates",
        "window_handle": int(hwnd),
        "owner_pid": pid.value,
        "window_dpi": user.GetDpiForWindow(hwnd),
        "monitor": rectangle(info.monitor),
        "work_area": work,
        "frame": outer,
        "native_client": native_client,
        "tk_client": tk_client,
        "tk_client_matches_native": tk_client == native_client,
        "frame_inside_work_area": contains(work, outer),
        "client_inside_work_area": contains(work, tk_client),
        "window_moved_by_capture": False,
    }


class PrivateNativeManager(manager_native.NativeManager):
    """Keep the existing UI driver, injecting only the explicit product mode."""

    def __init__(
        self, modules, root, output, forbidden, *, private_installation=None, builtin_package=None
    ):
        import tkinter as tk

        if private_installation is not None:
            self._private_installation = private_installation
        require(hasattr(self, "_private_installation"), "private installation mode is required")
        # NativeManager.reopen_without_start reconstructs this same instance.
        # Keep its explicit carrier entry without sending a new keyword to the
        # unchanged generic manager API in historical application packages.
        if builtin_package is not None:
            self._builtin_package = builtin_package
        self.modules, self.manager_root = modules, root
        self.ui_thread = threading.get_ident()
        self.root = tk.Tk()
        self.service = modules["version_manager"].VersionManager(
            root, private_installation=self._private_installation
        )
        self.open_requests = []
        window_options = {"open_browser": self.open_requests.append}
        if getattr(self, "_builtin_package", None) is not None:
            window_options["builtin_package"] = self._builtin_package
        self.window = modules["manager_ui"].VersionManagerWindow(
            self.root, self.service, **window_options
        )
        self._controller = self.window.controller
        self.output, self.forbidden = output, forbidden
        self.dialog_evidence, self.identities = [], []
        self.last_confirmed_plan = None
        self.beats = 0
        self._last_progress = time.monotonic()
        self._beat_after = self.root.after(25, self._beat)
        self.root.bind("<Destroy>", self._root_destroyed, add="+")
        self.wait()

    def screenshot(self, name: str, *, window=None) -> None:
        """Capture the actual desktop with Windows GDI and the stdlib only.

        Application Pillow belongs to its release venv. The independent manager
        must remain usable before installation and after that venv is removed.
        """
        window = self.root if window is None else window
        window.lift()
        self.pump()
        geometry_before = capture_window_geometry(window)
        x, y = window.winfo_rootx(), window.winfo_rooty()
        width, height = window.winfo_width(), window.winfo_height()
        require(0 < width <= 4096 and 0 < height <= 4096, "native screenshot bounds are invalid")
        user, gdi = (
            ctypes.WinDLL("user32", use_last_error=True),
            ctypes.WinDLL("gdi32", use_last_error=True),
        )
        user.GetDC.argtypes, user.GetDC.restype = [wintypes.HWND], wintypes.HDC
        user.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        gdi.CreateCompatibleDC.argtypes, gdi.CreateCompatibleDC.restype = (
            [wintypes.HDC],
            wintypes.HDC,
        )
        gdi.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi.SelectObject.argtypes, gdi.SelectObject.restype = (
            [wintypes.HDC, wintypes.HANDLE],
            wintypes.HANDLE,
        )
        gdi.BitBlt.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        gdi.GetDIBits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.UINT,
        ]
        gdi.DeleteObject.argtypes, gdi.DeleteDC.argtypes = [wintypes.HANDLE], [wintypes.HDC]
        desktop = memory = bitmap = previous = None
        try:
            desktop = user.GetDC(None)
            memory = gdi.CreateCompatibleDC(desktop)
            bitmap = gdi.CreateCompatibleBitmap(desktop, width, height)
            require(desktop and memory and bitmap, "native screenshot allocation failed")
            previous = gdi.SelectObject(memory, bitmap)
            require(
                previous and previous != ctypes.c_void_p(-1).value,
                "native screenshot bitmap could not be selected",
            )
            require(
                gdi.BitBlt(memory, 0, 0, width, height, desktop, x, y, 0x00CC0020),
                "native desktop copy failed",
            )
            gdi.SelectObject(memory, previous)
            previous = None
            header = ctypes.create_string_buffer(
                struct.pack(
                    "<IiiHHIIiiII", 40, width, -height, 1, 32, 0, width * height * 4, 0, 0, 0, 0
                )
            )
            pixels = ctypes.create_string_buffer(width * height * 4)
            require(
                gdi.GetDIBits(memory, bitmap, 0, height, pixels, header, 0) == height,
                "native screenshot pixels could not be read",
            )
            raw = pixels.raw
            scanlines = bytearray()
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
            with (self.output / (name + ".png")).open("xb") as stream:
                stream.write(png)
            geometry_after = capture_window_geometry(window)
            write(
                self.output / (name + "-geometry.json"),
                {
                    "schema_version": 1,
                    "scope": "actual_native_manager_desktop_capture_geometry",
                    "image": {
                        "filename": name + ".png",
                        "bytes": len(png),
                        "sha256": hashlib.sha256(png).hexdigest(),
                    },
                    "before": geometry_before,
                    "after": geometry_after,
                    "geometry_stable_during_capture": geometry_before == geometry_after,
                    "ready_for_user_acceptance": False,
                },
            )
        finally:
            if previous and memory:
                gdi.SelectObject(memory, previous)
            if bitmap:
                gdi.DeleteObject(bitmap)
            if memory:
                gdi.DeleteDC(memory)
            if desktop:
                user.ReleaseDC(None, desktop)


def seed_facts(origin: str, native: PrivateNativeManager) -> dict:
    ledger = manager_native.api(origin, "/api/acceptance/ledgers", {}, expected=201)["ledger"]
    require(
        ledger["revision"] == 0 and ledger["history"] == [],
        "authored engineering draft must begin unexecuted",
    )
    config = {
        "kind": "run",
        "job": "assassin",
        "map_id": "builtin",
        "model": "pixel",
        "mission": "standard",
        "seed": 17,
        "max_steps": 1500,
        "fault": "none",
    }
    identity = manager_native.api(origin, "/api/jobs", config, expected=202)["id"]
    deadline = time.monotonic() + 180
    while True:
        job = manager_native.api(origin, "/api/jobs/" + identity)
        if job["state"] == "finished":
            break
        require(
            job["state"] in {"queued", "running"} and time.monotonic() < deadline,
            "private installed synthetic task did not complete",
        )
        native.pump()
    require(
        job["outcome"] == job["result"]["status"] == "completed" and job["result"]["steps"] > 0,
        "private installed application did not produce a completed synthetic result",
    )
    return {
        "ledger_id": ledger["ledger_id"],
        "ledger": ledger,
        "job_id": identity,
        "job_config": job["config"],
        "job_result": job["result"],
        "job_ids": sorted(row["id"] for row in manager_native.api(origin, "/api/jobs")),
        "source": "actual_private_base_application_http_project_owned_synthetic_task",
    }


def verify(args, output: Path, report: dict) -> None:
    require(os.name == "nt", "this application gate requires actual Windows")
    forbidden = args.forbid_checkout.absolute()
    require(
        not Path(__file__).absolute().is_relative_to(forbidden)
        and not output.is_relative_to(forbidden),
        "copy engineering drivers outside checkout",
    )
    inherited = runtime_native.restricted_environment()
    os.environ.clear()
    os.environ.update(inherited)
    driver_names = (
        "observe_native_driver.py",
        "verify_private_player_installation.py",
        "prepare_private_player_runtime.py",
        "verify_private_python_runtime.py",
        "verify_player_version_manager_native.py",
        "collect_player_wheelhouse.py",
    )
    driver_inputs = {
        name: {
            "bytes": (DRIVERS / name).stat().st_size,
            "sha256": manager_native.sha((DRIVERS / name).read_bytes()),
        }
        for name in driver_names
    }
    write(output / "driver-inputs.json", driver_inputs)
    lock_raw = runtime_preparation.read(args.component_lock, 64 * 1024)
    lock = runtime_preparation.strict_json(lock_raw)
    runtime_preparation.validate_lock(lock)
    preparation_raw = runtime_preparation.read(args.preparation_report, 128 * 1024)
    preparation = runtime_preparation.strict_json(preparation_raw)
    require(
        preparation.get("passed") is True
        and preparation.get("source_lock_sha256") == hashlib.sha256(lock_raw).hexdigest(),
        "runtime preparation is not bound to the explicit component lock",
    )
    expected_manifest = next(
        row["sha256"] for row in lock["members"] if row["path"] == "runtime-manifest.json"
    )
    runtime, _, _, _ = prepared_material_paths(preparation, args.preparation_report)
    require(
        preparation["manifest_sha256"] == expected_manifest,
        "preparation changed the approved runtime manifest",
    )
    candidates = list(args.candidate_dir.absolute().glob("*.zip"))
    require(len(candidates) == 1, "select exactly one actual packaged B ZIP")
    candidate = candidates[0]
    original_zip_sha = manager_native.sha(candidate.read_bytes())
    manifest, payload = manager_native.bundle_payload(candidate)
    bootstrap = DRIVERS / "player_preview"
    modules = manager_native.extract_bootstrap(payload, bootstrap, forbidden)
    private = importlib.import_module("manager_private_installation")
    dependencies = importlib.import_module("manager_dependencies")
    for module in (private, dependencies):
        require(
            Path(module.__file__).absolute().parent == bootstrap
            and Path(module.__file__).read_bytes() == payload[Path(module.__file__).name],
            "private installation helper differs from the verified actual B package",
        )
    bound = private.bind_private_runtime(
        runtime,
        manifest_path=Path(preparation["manifest_path"]),
        expected_manifest_sha256=expected_manifest,
    )
    before = runtime_native.inventory(runtime)
    write(output / "runtime-before.json", before)
    binding = bind_prepared_runtime_materials(
        runtime=runtime,
        baseline=before,
        preparation=preparation,
        lock=lock,
        preparation_report=args.preparation_report,
    )
    write(output / "runtime-material-binding.json", binding)
    report.update(
        actual_windows=True,
        runtime_component={key: lock[key] for key in ("repository", "run_id", "head", "tree")},
        runtime_source_lock=preparation["runtime_source_lock"],
        candidate={
            "zip_sha256": original_zip_sha,
            "package": manifest["package"],
            "source_checkout": manifest["source_checkout"],
            "manifest_sha256": manager_native.sha(payload["manifest.json"]),
        },
    )
    report["phase"] = "explicit_networked_material_acquisition_before_installation"
    collection = output / "collection"
    try:
        with (output / "collection.log").open("xb") as log:
            subprocess.run(
                [
                    str(runtime / "python.exe"),
                    "-I",
                    "-B",
                    "-X",
                    "utf8",
                    str(DRIVERS / "collect_player_wheelhouse.py"),
                    "--bundle",
                    str(bootstrap),
                    "--runtime",
                    str(runtime),
                    "--output",
                    str(collection),
                ],
                cwd=output,
                env=dependencies.offline_environment(),
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=1200,
                check=True,
            )
    finally:
        after_collection = runtime_native.inventory(runtime)
        write(output / "runtime-after-collection.json", after_collection)
        report["runtime_unchanged_during_collection"] = before == after_collection
        require(
            before == after_collection, "networked material acquisition changed the private runtime"
        )
    collection_report = manager_native.strict_json(
        (collection / "collection-report.json").read_bytes()
    )
    require(collection_report.get("passed") is True, "actual dependency acquisition failed")
    source = dependencies.verify_dependency_source(
        collection / "verified-source",
        bundle=bootstrap,
        target=dependencies.WindowsCP312Target("3.12.16"),
        expected_manifest_sha256=collection_report["dependency_source"]["manifest_sha256"],
    )
    wheel_manifest = manager_native.strict_json((source.root / "wheelhouse.json").read_bytes())
    expected = {row["name"]: row["version"] for row in wheel_manifest["closure"]["packages"]}
    expected.update({"pip": "25.0.1", "maple-vision-platform": manifest["package"]["version"]})
    mode = private.PrivateInstallation(runtime=bound, dependency_sources=(source,))
    report["dependency_source"] = source.summary
    native = None
    manager_root = output / "temporary" / "全新 离线管理安装"
    manager_root.parent.mkdir()
    try:
        report["phase"] = "actual_native_offline_installation"
        native = PrivateNativeManager(
            modules, manager_root, output, forbidden, private_installation=mode
        )
        native.choose(candidate, manifest["package"]["version"])
        native.screenshot("private-offline-install-review")
        state = native.confirm("install_and_switch")
        require(state["runtime"]["state"] == "stopped", "installation implicitly started a task")
        first_release = state["active_release"]["release_id"]
        bundle = native.service.storage.release_path(first_release)
        report["phase"] = "actual_installed_native_dependency_provenance"
        report["native_dependencies"] = verify_dependencies(
            modules["manager_runtime"],
            python=bundle / ".venv/Scripts/python.exe",
            runtime=runtime,
            output=output / "native-dependencies",
            expected=expected,
            forbidden=forbidden,
            material_binding=binding,
        )
        report["phase"] = "actual_http_and_normal_owned_exit"
        origin, _ = native.start(manifest["package"]["version"])
        facts = seed_facts(origin, native)
        write(output / "actual-http-facts.json", facts)
        native.stop()
        report["first_normal_exit"] = copy.deepcopy(native.service.runtime.last_exit)
        report["phase"] = "reopen_without_start"
        native.reopen_without_start()
        origin, _ = native.start(manifest["package"]["version"])
        manager_native.assert_previous_facts(origin, facts)
        native.stop()
        report["phase"] = "remove_owned_application_preserve_private_base_and_data"
        native.review_removal(first_release)
        native.screenshot("private-application-removal-review")
        removed = native.confirm("remove_program")
        require(
            removed["active_release"] is None and not (bundle / ".venv").exists(),
            "owned application removal did not remove exactly its environment",
        )
        require(
            runtime_native.inventory(runtime) == before,
            "application removal changed shared runtime",
        )
        native.reopen_without_start()
        report["phase"] = "reinstall_original_package_with_retained_data"
        native.review_reinstall(first_release, candidate)
        reinstalled = native.confirm("reinstall")
        require(
            reinstalled["active_release"]["release_id"] != first_release
            and reinstalled["runtime"]["state"] == "stopped",
            "reinstall did not create a distinct stopped installation",
        )
        second_bundle = native.service.storage.release_path(
            reinstalled["active_release"]["release_id"]
        )
        report["reinstalled_dependencies"] = verify_dependencies(
            modules["manager_runtime"],
            python=second_bundle / ".venv/Scripts/python.exe",
            runtime=runtime,
            output=output / "reinstalled-native-dependencies",
            expected=expected,
            forbidden=forbidden,
            material_binding=binding,
        )
        origin, _ = native.start(manifest["package"]["version"])
        manager_native.assert_previous_facts(origin, facts)
        native.stop()
        report["last_normal_exit"] = copy.deepcopy(native.service.runtime.last_exit)
        native.reopen_without_start()
        report["final_status"] = copy.deepcopy(native.controller.status)
        report["owned_instances"] = copy.deepcopy(native.identities)
        report["native_dialogs"] = copy.deepcopy(native.dialog_evidence)
        native.screenshot("private-reinstalled-data-retained")
        report["driver_cleanup"] = manager_native.cleanup_native_with_evidence(native, output)
        native = None
        report["phase"] = "final_material_and_runtime_reverification"
        source.revalidate(bundle=bootstrap)
        after = runtime_native.inventory(runtime)
        write(output / "runtime-after.json", after)
        require(before == after, "private runtime changed during application operations")
        require(
            runtime_preparation.read(args.component_lock, 64 * 1024) == lock_raw
            and runtime_preparation.read(args.preparation_report, 128 * 1024) == preparation_raw,
            "original component lock or preparation report changed during application operations",
        )
        final_binding = bind_prepared_runtime_materials(
            runtime=runtime,
            baseline=after,
            preparation=preparation,
            lock=lock,
            preparation_report=args.preparation_report,
        )
        write(output / "runtime-material-binding-after.json", final_binding)
        require(
            final_binding == binding,
            "runtime material bindings changed during application operations",
        )
        require(
            manager_native.sha(candidate.read_bytes()) == original_zip_sha,
            "original B ZIP changed during installation/removal/reinstallation",
        )
        require(
            all(
                manager_native.sha((DRIVERS / name).read_bytes()) == record["sha256"]
                for name, record in driver_inputs.items()
            ),
            "engineering driver inputs changed",
        )
        report.update(
            passed=True,
            phase="completed",
            actual_offline_application_installed=True,
            original_package_unchanged=True,
            private_base_unchanged=True,
            retained_data_reopened=True,
        )
    finally:
        if native is not None:
            report["failure_state"] = manager_native.capture_failure(
                native, RuntimeError(report["phase"])
            )
            try:
                report["driver_cleanup"] = manager_native.cleanup_native_with_evidence(
                    native, output
                )
            except BaseException as error:
                report["passed"] = False
                report["cleanup_error"] = {"type": type(error).__name__, "detail": str(error)}
        captured = manager_native.preserve_manager_evidence(
            manager_root, output, capture_state="completed" if report.get("passed") else "failed"
        )
        report["manager_evidence"] = captured
        if report.get("passed"):
            require(
                captured.get("complete") is True and not captured.get("artifact_errors"),
                "complete manager evidence capture failed",
            )


def main() -> int:
    lifecycle = exit_observer.Lifecycle.from_environment(Path(__file__))
    manager_native.set_timeout_diagnostics(lifecycle)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-dir", type=Path, required=True)
    parser.add_argument("--preparation-report", type=Path, required=True)
    parser.add_argument("--component-lock", type=Path, required=True)
    parser.add_argument("--forbid-checkout", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = runtime_preparation.plain_path(args.output, missing=True)
    require(not output.exists(), "gate output must be a fresh path")
    require(
        all(
            not output.is_relative_to(runtime_preparation.plain_path(root))
            for root in (
                args.forbid_checkout,
                args.preparation_report.parent,
                args.candidate_dir,
                DRIVERS,
            )
        ),
        "gate output overlaps its original inputs or prepared runtime",
    )
    output.mkdir(parents=True)
    report = {
        "schema_version": 1,
        "scope": "private_offline_application_engineering_candidate",
        "passed": False,
        "phase": "preflight",
        "actual_windows": False,
        "clean_machine_verified": False,
        "full_a_b_matrix_verified": False,
        "outer_installer_verified": False,
        "ready_for_user_acceptance": False,
        "driver_sha256": manager_native.sha(Path(__file__).read_bytes()),
    }
    try:
        verify(args, output, report)
    except BaseException as error:
        report["passed"] = False
        report["error"] = {"type": type(error).__name__, "detail": str(error)}
        (output / "traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
    if lifecycle is not None and report["passed"]:
        require(
            isinstance(report.get("driver_cleanup"), dict)
            and report["driver_cleanup"].get("completed") is True,
            "observed successful driver omitted its completed cleanup receipt",
        )
    exit_observer.mark(
        lifecycle,
        "post_verify",
        facts={
            "verify_returned": report["passed"],
            "cleanup": report.get("driver_cleanup"),
            "cleanup_error": report.get("cleanup_error"),
        },
    )
    write(output / "private-installation-report.json", report)
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "phase": report["phase"],
                "report": str(output / "private-installation-report.json"),
            },
            ensure_ascii=True,
        )
    )
    code = 0 if report["passed"] else 1
    exit_observer.mark(
        lifecycle,
        "main_returning",
        exit_code=code,
        report=output / "private-installation-report.json",
        facts={
            "cleanup": report.get("driver_cleanup"),
            "cleanup_error": report.get("cleanup_error"),
        },
    )
    return code


if __name__ == "__main__":
    configure_streams()
    raise SystemExit(dependency_worker() if len(sys.argv) == 1 else main())
