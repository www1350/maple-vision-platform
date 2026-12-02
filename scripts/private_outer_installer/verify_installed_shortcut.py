"""Hosted Windows developer check: open the real installed link and close its owned manager."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import sys
import time
from pathlib import Path


def verify(link: Path, target: Path, manifest: str, output: Path, reopen_from: Path | None) -> None:
    # -I keeps the working directory and user-site code out of execution. The
    # engineering checkout is the explicit source of both independent observers.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import private_player_carrier as package
    import verify_private_carrier_entry as gate
    from private_outer_installer import manager_frame
    from private_outer_installer.read_shortcut import read_link, same_bound_path

    output.mkdir()
    report = {
        "scope": "actual_installed_shortcut_reopen"
        if reopen_from
        else "actual_installed_shortcut_first_open",
        "passed": False,
        "clean_machine_verified": False,
        "ready_for_user_acceptance": False,
        "terminate_used": False,
        "windows": [],
    }
    native = gate.Windows()
    shell_handle, owned_cmd = None, False

    class ShellProcess:
        def poll(self):
            self.returncode = (
                native.exit_code(shell_handle) if native.exited(shell_handle) else None
            )
            return self.returncode

    class Observer:
        # The native carrier gate already requires a live held CMD parent, exact
        # process ancestry/start time/image and the window owner's held Python.
        attach_child = gate.EntryProcess.attach_child
        window = gate.EntryProcess.window
        normal_close = gate.EntryProcess.normal_close

    entry = Observer()
    entry.native, entry.child, entry.carrier, entry.record = native, None, target, report
    try:
        state = Path(os.environ["LOCALAPPDATA"]) / "MapleVision/private-carrier-v1" / manifest
        previous = None
        if reopen_from is None:
            package.verify_carrier(target, manifest)
            gate.require(not state.exists(), "hosted shortcut launch requires fresh carrier state")
        else:
            previous = gate.strict_json(gate.read(reopen_from, 4 * 1024 * 1024))
            gate.require(
                previous["passed"] is True
                and previous["scope"] == "actual_installed_shortcut_first_open"
                and previous["location"] == gate.verify_location(target, state, manifest)
                and previous["closed_profile"] == gate.inventory(state)
                and previous["closed_databases"] == gate.closed_initial_state(state),
                "reopen did not retain the original, normally closed profile",
            )
            package.verify_carrier(target, manifest, state=state)
        raw = gate.read(link)
        fields = read_link(link)
        gate.require(
            same_bound_path(fields["target"], target / gate.ENTRY)
            and same_bound_path(fields["working_directory"], target)
            and fields["arguments"] == "",
            "saved link does not bind approved target",
        )
        report.update(source_link_sha256=hashlib.sha256(raw).hexdigest(), link_fields=fields)
        w = native.w

        class ShellExecuteInfo(ctypes.Structure):
            _fields_ = [
                ("cbSize", w.DWORD),
                ("fMask", w.ULONG),
                ("hwnd", w.HWND),
                ("lpVerb", w.LPCWSTR),
                ("lpFile", w.LPCWSTR),
                ("lpParameters", w.LPCWSTR),
                ("lpDirectory", w.LPCWSTR),
                ("nShow", ctypes.c_int),
                ("hInstApp", w.HINSTANCE),
                ("lpIDList", ctypes.c_void_p),
                ("lpClass", w.LPCWSTR),
                ("hkeyClass", w.HKEY),
                ("dwHotKey", w.DWORD),
                ("hIcon", w.HANDLE),
                ("hProcess", w.HANDLE),
            ]

        launch = ctypes.WinDLL("shell32", use_last_error=True).ShellExecuteExW
        launch.argtypes, launch.restype = [ctypes.POINTER(ShellExecuteInfo)], w.BOOL
        value = ShellExecuteInfo()
        value.cbSize = ctypes.sizeof(value)
        value.fMask = 0x40 | 0x100 | 0x400  # NOCLOSEPROCESS, NOASYNC, FLAG_NO_UI
        value.lpVerb, value.lpFile, value.nShow = "open", str(link), 1
        report["started_monotonic"] = time.monotonic()
        ole = ctypes.OleDLL("ole32")
        ole.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        ole.CoInitializeEx(None, 2)
        try:
            native.check(launch(ctypes.byref(value)), "ShellExecuteExW on installed shortcut")
        finally:
            ole.CoUninitialize()
        shell_handle = value.hProcess
        gate.require(shell_handle, "Shell returned no attributable process handle")
        identity = native.identity(shell_handle)
        gate.require(
            Path(identity["executable"]) == Path(native.system_directory()) / "cmd.exe",
            "shortcut activated an unexpected process",
        )
        owned_cmd = True
        entry.process = ShellProcess()
        entry.process.pid = identity["pid"]
        entry.record["cmd_identity"] = identity
        window = entry.window(gate.TITLE)
        try:
            window = manager_frame.capture(gate, native, entry.child, window, output, report)
        except Exception:
            # The visual gate can fail while the manager is healthy. Still ask its
            # originally held window to close normally, using its current geometry.
            try:
                owned = [
                    seen
                    for seen in native.windows(entry.child)
                    if (seen["hwnd"], seen["title"], seen["class"])
                    == (window["hwnd"], gate.TITLE, "TkTopLevel")
                ]
                if len(owned) == 1:
                    entry.normal_close(owned[0], 0)
            except Exception as close_error:
                report["close_after_visual_failure"] = str(close_error)
            raise
        entry.normal_close(window, 0)
        report["passed"] = False  # Location and persistent entry binding are independent checks.
        report["location"] = gate.verify_location(target, state, manifest)
        gate.require(gate.read(link) == raw, "saved shortcut changed across actual launch")
        report["closed_profile"] = gate.inventory(state)
        report["closed_databases"] = gate.closed_initial_state(state)
        if previous is not None:
            for key in ("source_link_sha256", "location", "closed_profile", "closed_databases"):
                gate.require(previous[key] == report[key], f"reopen changed retained {key}")
        report["passed"] = True
    except BaseException as error:
        report.update(passed=False, error=type(error).__name__ + ": " + str(error))
        raise
    finally:
        try:
            handles = []
            if entry.child is not None:
                handles.append(entry.child["handle"])
            if owned_cmd:
                handles.append(shell_handle)
            for handle in handles:
                if not native.exited(handle):
                    report["terminate_used"], report["passed"] = True, False
                    native.check(
                        native.kernel.TerminateProcess(handle, 1),
                        "release only verified owned process after failure",
                    )
                    gate.require(
                        native.kernel.WaitForSingleObject(handle, 10000) == 0,
                        "owned failure cleanup timed out",
                    )
        finally:
            if entry.child is not None:
                native.kernel.CloseHandle(entry.child["handle"])
            if shell_handle:
                native.kernel.CloseHandle(shell_handle)
            (output / "shell-launch.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("link", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("manifest")
    parser.add_argument("output", type=Path)
    parser.add_argument("--reopen-from", type=Path)
    args = parser.parse_args()
    verify(args.link, args.target, args.manifest, args.output, args.reopen_from)
