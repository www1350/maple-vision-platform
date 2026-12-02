"""Observe the two actual Simplified Chinese setup pages on a fresh hosted profile."""

from __future__ import annotations

import argparse
import ctypes
import os
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

if __package__:
    from .. import verify_private_carrier_entry as gate
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import verify_private_carrier_entry as gate

CAPTION = "Maple Vision 离线预览安装"
NAME = "Maple Vision 离线预览"


class Wizard:
    def __init__(self, native, child):
        self.native, self.child = native, child
        user, w = native.user, native.w
        signatures = {
            "EnumChildWindows": ([w.HWND, native.callback, w.LPARAM], w.BOOL),
            "GetDlgItem": ([w.HWND, ctypes.c_int], w.HWND),
            "IsWindowEnabled": ([w.HWND], w.BOOL),
            "GetParent": ([w.HWND], w.HWND),
            "WindowFromPoint": ([w.POINT], w.HWND),
            "GetAncestor": ([w.HWND, w.UINT], w.HWND),
            "GetWindowLongW": ([w.HWND, ctypes.c_int], w.LONG),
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
                w.LPARAM,
            ),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(user, name)
            function.argtypes, function.restype = arguments, result

    def control(self, hwnd):
        native, user = self.native, self.native.user
        pid = native.w.DWORD()
        native.check(
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)), "read observed control owner"
        )
        gate.require(pid.value == self.child["identity"]["pid"], "control owner differs")
        kind = ctypes.create_unicode_buffer(128)
        native.check(user.GetClassNameW(hwnd, kind, len(kind)), "read control class")
        if kind.value.casefold() not in {"button", "static"} or not user.IsWindowVisible(hwnd):
            return None
        if kind.value.casefold() == "static":
            # A bitmap/icon STATIC can return a native handle from WM_GETTEXT.
            style = user.GetWindowLongW(hwnd, -16) & 0x1F
            if style not in {0, 1, 2, 0x0B, 0x0C}:
                return None
        value = ctypes.create_unicode_buffer(4096)
        copied = ctypes.c_size_t()
        # WM_GETTEXT is marshaled by the OS between processes. GetWindowTextW
        # cannot read arbitrary child-control text in another process.
        native.check(
            user.SendMessageTimeoutW(
                hwnd, 0x000D, len(value), ctypes.addressof(value), 0x22, 1500, ctypes.byref(copied)
            ),
            "read bounded Unicode control text",
        )
        gate.require(copied.value < len(value), "control text was truncated")
        return {"hwnd": int(hwnd), "class": kind.value, "text": value.value}

    def read(self, window):
        native, user = self.native, self.native.user
        hwnd = window["hwnd"]
        gate.require(window in native.windows(self.child), "held wizard window changed")
        labels, errors = [], []

        @native.callback
        def collect(child, _):
            try:
                item = self.control(child)
                if item and item["text"]:
                    labels.append(item)
                gate.require(len(labels) <= 128, "unexpected wizard control count")
                return True
            except Exception as error:
                errors.append(error)
                return False

        user.EnumChildWindows(hwnd, collect, 0)
        if errors:
            raise errors[0]
        button = user.GetDlgItem(hwnd, 1)  # NSIS IDOK is the primary action on both pages.
        primary = self.control(button) if button and user.GetParent(button) == hwnd else None
        if primary and (
            primary["class"].casefold() != "button" or not user.IsWindowEnabled(button)
        ):
            primary = None
        return {"window": window, "visible_labels": labels, "primary": primary}

    def page(self, stage, report):
        deadline = time.monotonic() + (60 if stage == "welcome" else 300)
        while time.monotonic() < deadline:
            windows = self.native.windows(self.child)
            report["last_owned_windows"] = windows
            candidates = [
                item
                for item in windows
                if item["class"] == "#32770" and item["title"].strip() == CAPTION
            ]
            gate.require(len(candidates) <= 1, "owned wizard main window is ambiguous")
            if candidates:
                try:
                    current = self.read(candidates[0])
                except OSError as error:
                    # NSIS replaces inner-page HWNDs while moving to the finish page.
                    if error.winerror != 1400:
                        raise
                    time.sleep(0.2)
                    continue
                report["last_page"] = current
                if matches(stage, current):
                    return current
            time.sleep(0.2)
        raise TimeoutError("expected Simplified Chinese wizard page was not observed: " + stage)

    def visible_crop(self, window):
        # BitBlt captures the real desktop. Check that the visible crop belongs
        # to this wizard before and after, including its child controls.
        user, w = self.native.user, self.native.w
        left, top, right, bottom = window["rect"]
        gate.require(
            right - left > 40 and bottom - top > 40, "wizard window has no visible interior"
        )
        for x, y in (
            (left + 16, top + 16),
            (right - 16, top + 16),
            (left + 16, bottom - 16),
            (right - 16, bottom - 16),
            ((left + right) // 2, (top + bottom) // 2),
        ):
            at_point = user.WindowFromPoint(w.POINT(x, y))
            gate.require(
                at_point and user.GetAncestor(at_point, 2) == window["hwnd"], "wizard is obscured"
            )

    def text_rectangles(self, stage, observed):
        labels = [
            item for item in observed["visible_labels"] if item["class"].casefold() == "static"
        ]
        expected = (
            ("欢迎使用 " + NAME + " 安装程序", "此程序将引导你完成 " + NAME + " 的安装。")
            if stage == "welcome"
            else (NAME + " 安装程序结束", NAME + " 已经成功安装到本机。")
        )
        rectangles = {}
        for role, prefix in zip(("title", "body"), expected, strict=True):
            found = [item for item in labels if item["text"].startswith(prefix)]
            gate.require(len(found) == 1, "page text does not identify a unique " + role)
            rect = self.native.w.RECT()
            self.native.check(
                self.native.user.GetWindowRect(found[0]["hwnd"], ctypes.byref(rect)),
                "read actual text control bounds",
            )
            rectangles[role] = [rect.left, rect.top, rect.right, rect.bottom]
        return rectangles

    def click(self, stage, report, output):
        observed = self.page(stage, report)
        window = observed["window"]
        rectangles = self.text_rectangles(stage, observed)
        attempts = report.setdefault("paint_observations", {}).setdefault(stage, [])
        for sequence in range(1, 13):
            self.visible_crop(window)
            path = output / f"{stage}-{sequence:02}.png"
            screenshot = self.native.screenshot(self.child, window, path)
            self.visible_crop(window)
            raw = gate.read(path, 16 * 1024 * 1024)
            gate.require(gate.digest(raw) == screenshot["sha256"], "saved screenshot changed")
            ink = text_pixels(raw, window["rect"], rectangles)
            attempts.append(
                {"screenshot": screenshot, "text_rectangles": rectangles, "dark_pixels": ink}
            )
            if min(ink.values()) >= 24:
                break
            time.sleep(0.25)
        else:
            raise AssertionError(
                "named wizard text controls did not paint in the actual screenshot"
            )
        # Re-bind after the screenshot; never send a global mouse or keyboard event.
        current = self.read(window)
        gate.require(
            matches(stage, current)
            and current["primary"] == observed["primary"]
            and self.text_rectangles(stage, current) == rectangles,
            "page changed during capture",
        )
        report["pages"].append({"stage": stage, **current, "screenshot": screenshot})
        self.native.check(
            self.native.user.PostMessageW(current["primary"]["hwnd"], 0x00F5, 0, 0),  # BM_CLICK
            "activate owned wizard button",
        )


def text_pixels(png, window, rectangles):
    """Count real ink in the named label rectangles of our observer's RGB8 PNG."""
    left, top, right, bottom = window
    width, height = right - left, bottom - top
    gate.require(png[:8] == b"\x89PNG\r\n\x1a\n" and png[12:16] == b"IHDR", "invalid screenshot")
    header = struct.unpack_from(">IIBBBBB", png, 16)
    gate.require(header == (width, height, 8, 2, 0, 0, 0), "unexpected screenshot format")
    # The shared Windows screenshot routine writes unfiltered RGB rows and a
    # single IDAT. Reject other formats rather than interpreting their pixels.
    length, kind = struct.unpack_from(">I4s", png, 33)
    gate.require(
        kind == b"IDAT" and png[49 + length : 53 + length] == b"IEND", "unexpected PNG chunks"
    )
    rows = zlib.decompress(png[41 : 41 + length])
    stride = 3 * width + 1
    gate.require(
        len(rows) == height * stride and not any(rows[::stride]),
        "invalid screenshot scanlines",
    )
    counts = {}
    for role, (x0, y0, x1, y1) in rectangles.items():
        gate.require(left <= x0 < x1 <= right and top <= y0 < y1 <= bottom, "clipped label")
        count = 0
        for y in range(y0 - top, y1 - top):
            start = y * stride + 1 + 3 * (x0 - left)
            end = y * stride + 1 + 3 * (x1 - left)
            count += sum(
                max(r, g, b) < 160
                for r, g, b in zip(
                    rows[start:end:3],
                    rows[start + 1 : end : 3],
                    rows[start + 2 : end : 3],
                    strict=True,
                )
            )
        counts[role] = count
    return counts


def matches(stage, observed):
    primary = observed["primary"]
    if primary is None:
        return False
    text = {
        item["text"] for item in observed["visible_labels"] if item["class"].casefold() == "static"
    }
    if stage == "welcome":
        return "欢迎使用 " + NAME + " 安装程序" in text and primary["text"] in {
            "安装(&I)",
            "下一步(&N) >",
        }
    if stage == "finish":
        return NAME + " 安装程序结束" in text and primary["text"] == "完成(&F)"
    return False


def verify(setup, expected_sha, output):
    output.mkdir()
    report = {
        "scope": "actual_hosted_windows_normal_installer_wizard",
        "passed": False,
        "pages": [],
        "clean_machine_verified": False,
        "ready_for_user_acceptance": False,
        "real_user_acceptance_cases": "not_run",
    }
    process = handle = None
    native = gate.Windows()
    started = time.monotonic()
    try:
        report["installer"] = gate.descriptor(setup)
        gate.require(report["installer"]["sha256"] == expected_sha, "approved EXE identity differs")
        env = gate.restricted_environment(
            Path(os.environ["LOCALAPPDATA"]), Path(os.environ["TEMP"])
        )
        process = subprocess.Popen([str(setup)], cwd=setup.parent, env=env, shell=False)
        handle = native.kernel.OpenProcess(
            0x00101000, False, process.pid
        )  # synchronize, query limited
        native.check(handle, "open launched installer for identity and exit observation")
        identity = native.identity(handle)
        gate.require(
            process.poll() is None
            and identity["pid"] == process.pid
            and os.path.samefile(identity["executable"], setup),
            "wizard process does not match the approved file",
        )
        report["installer_process"] = identity
        wizard = Wizard(native, {"handle": handle, "identity": identity})
        wizard.click("welcome", report, output)
        wizard.click("finish", report, output)
        report["exit_code"] = process.wait(30)
        gate.require(
            report["exit_code"] == 0 and native.exit_code(handle) == 0, "installer exit differs"
        )
        gate.require(
            gate.descriptor(setup) == report["installer"], "installer changed during observation"
        )
        report["passed"] = True
    except BaseException as error:
        report["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        try:
            if process is not None and process.poll() is None:
                # Popen owns this original process handle. A forced exit can only
                # appear in a failed diagnostic; never count it as a wizard finish.
                report["forced_cleanup"] = True
                process.terminate()
                report["cleanup_exit"] = process.wait(15)
        finally:
            if handle:
                native.kernel.CloseHandle(handle)
            report["elapsed_seconds"] = round(time.monotonic() - started, 3)
            gate.write(output / "wizard.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("setup", type=Path)
    parser.add_argument("expected_sha")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    verify(args.setup, args.expected_sha, args.output)
