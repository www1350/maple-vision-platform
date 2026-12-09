"""Qualify the live hosted private-Tk first-use screenshot without changing the player package."""

from __future__ import annotations

import ctypes
import hashlib
import json
import struct
import time
import zlib
from pathlib import Path

REFERENCE = Path(__file__).with_name("manager-text-reference.json")


def ink_rows(png, threshold):
    """Decode the RGB8, single unfiltered IDAT produced by the shared desktop observer."""
    if png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        raise ValueError("invalid desktop PNG header")
    width, height, *format_fields = struct.unpack_from(">IIBBBBB", png, 16)
    length, kind = struct.unpack_from(">I4s", png, 33)
    if not (
        0 < width <= 4096
        and 0 < height <= 4096
        and format_fields == [8, 2, 0, 0, 0]
        and kind == b"IDAT"
        and png[49 + length : 53 + length] == b"IEND"
    ):
        raise ValueError("unexpected desktop PNG format or dimensions")
    stride = width * 3 + 1
    decoder = zlib.decompressobj()
    data = decoder.decompress(png[41 : 41 + length], height * stride + 1)
    if len(data) != height * stride or not decoder.eof or any(data[::stride]):
        raise ValueError("unexpected desktop RGB scanlines")
    rows = []
    for offset in range(0, len(data), stride):
        rgb = data[offset + 1 : offset + stride]
        rows.append(
            bytes(
                max(r, g, b) < threshold
                for r, g, b in zip(rgb[::3], rgb[1::3], rgb[2::3], strict=True)
            )
        )
    return rows


def find_label(rows, label):
    left, top, right, bottom = label["source_rect"]
    width, height = right - left, bottom - top
    seed_number = int(label["seed_bits_hex"], 16)
    seed = bytes((seed_number >> bit) & 1 for bit in reversed(range(width)))
    results = []
    for y in range(len(rows) - height + 1):
        scanline = rows[y + label["seed_row"]]
        x = scanline.find(seed)
        while x >= 0:
            mask = b"".join(row[x : x + width] for row in rows[y : y + height])
            if hashlib.sha256(mask).hexdigest() == label["mask_sha256"]:
                results.append([x, y, x + width, y + height])
                if len(results) > 1:
                    return results
            x = scanline.find(seed, x + 1)
    return results


def locate_text(rows, reference):
    return {name: find_label(rows, label) for name, label in reference["labels"].items()}


def complete_layout(matches, *, activated=False):
    if set(matches) != {
        "title",
        "new_state",
        "primary",
        "refresh",
        "versions",
        "remove",
        "reinstall",
        "details",
    }:
        return False
    if any(
        len(results) != (0 if activated and name == "new_state" else 1)
        for name, results in matches.items()
    ):
        return False
    box = {key: values[0] for key, values in matches.items() if values}
    state_order = (
        box["title"][3] <= box["primary"][1]
        if activated
        else box["title"][3] <= box["new_state"][1] and box["new_state"][3] <= box["primary"][1]
    )
    return (
        state_order
        and abs(box["primary"][1] - box["refresh"][1]) <= 2
        and box["primary"][2] < box["refresh"][0]
        and max(box["primary"][3], box["refresh"][3]) < box["versions"][1]
        and abs(box["remove"][1] - box["reinstall"][1]) <= 2
        and box["remove"][2] < box["reinstall"][0]
        and box["versions"][3] < min(box["remove"][1], box["reinstall"][1])
        and max(box["remove"][3], box["reinstall"][3]) < box["details"][1]
        and box["versions"][0] < box["reinstall"][0] < box["details"][0]
    )


def intersection(a, b):
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[2], b[2]), min(a[3], b[3])
    return [left, top, right, bottom] if left < right and top < bottom else None


class OwnedWindow:
    def __init__(self, native, child, window, gate):
        self.native, self.child, self.original, self.gate = native, child, window, gate
        self.user, w = native.user, native.w

        class MonitorInfo(ctypes.Structure):
            _fields_ = [
                ("size", w.DWORD),
                ("monitor", w.RECT),
                ("work", w.RECT),
                ("flags", w.DWORD),
            ]

        self.monitor_info = MonitorInfo
        self.dwm = ctypes.WinDLL("dwmapi", use_last_error=True).DwmGetWindowAttribute
        self.dwm.argtypes, self.dwm.restype = [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD], w.LONG
        signatures = {
            "GetTopWindow": ([w.HWND], w.HWND),
            "GetWindow": ([w.HWND, w.UINT], w.HWND),
            "MonitorFromWindow": ([w.HWND, w.DWORD], w.HANDLE),
            "GetMonitorInfoW": ([w.HANDLE, ctypes.POINTER(MonitorInfo)], w.BOOL),
            "SetWindowPos": (
                [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT],
                w.BOOL,
            ),
            "IsIconic": ([w.HWND], w.BOOL),
            "GetDpiForWindow": ([w.HWND], w.UINT),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.user, name)
            function.argtypes, function.restype = arguments, result

    def current(self):
        matches = [
            w
            for w in self.native.windows(self.child)
            if w["hwnd"] == self.original["hwnd"]
            and w["title"] == self.gate.TITLE
            and w["class"] == "TkTopLevel"
        ]
        self.gate.require(
            len(matches) == 1, "held manager no longer owns the same visible Tk window"
        )
        return matches[0]

    def work_area(self):
        window = self.current()
        monitor = self.user.MonitorFromWindow(window["hwnd"], 2)
        self.native.check(monitor, "identify manager monitor")
        info = self.monitor_info()
        info.size = ctypes.sizeof(info)
        self.native.check(
            self.user.GetMonitorInfoW(monitor, ctypes.byref(info)), "read monitor working area"
        )
        rect = info.work
        return [rect.left, rect.top, rect.right, rect.bottom]

    def position_for_capture(self, work):
        window = self.current()
        x, y, right, bottom = window["rect"]
        width, height = right - x, bottom - y
        self.gate.require(
            width <= work[2] - work[0] and height <= work[3] - work[1],
            "manager cannot fit fully inside the available monitor working area",
        )
        x = max(work[0], min(x, work[2] - width))
        y = max(work[1], min(y, work[3] - height))
        # Raise and, if needed, reposition only this held manager. Keep its size
        # and leave the user's taskbar and all other windows as they are.
        self.native.check(
            self.user.SetWindowPos(window["hwnd"], 0, x, y, 0, 0, 0x11),
            "position owned manager above normal windows",
        )
        return [x, y, x + width, y + height]

    def visibility(self, window, work):
        n, w = self.native, self.native.w
        if self.current() != window:
            return {"visible": False, "reason": "owned_geometry_changed"}
        if intersection(window["rect"], work) != window["rect"]:
            return {"visible": False, "reason": "outside_monitor_work_area"}
        seen, overlap = set(), []
        handle = self.user.GetTopWindow(None)
        while handle and handle != window["hwnd"]:
            if handle in seen or len(seen) >= 512:
                return {"visible": False, "reason": "unstable_desktop_window_order"}
            seen.add(handle)
            if self.user.IsWindowVisible(handle) and not self.user.IsIconic(handle):
                cloaked, rect = w.DWORD(), w.RECT()
                # DWM cloaked windows cannot cover desktop pixels. With missing
                # compositor data fall back to the full ordinary window bounds.
                status = self.dwm(handle, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
                if status != 0 or not cloaked.value:
                    status = self.dwm(handle, 9, ctypes.byref(rect), ctypes.sizeof(rect))
                    if status != 0 and not n.user.GetWindowRect(handle, ctypes.byref(rect)):
                        return {"visible": False, "reason": "unreadable_higher_window"}
                    covered = intersection(
                        [rect.left, rect.top, rect.right, rect.bottom], window["rect"]
                    )
                    if covered:
                        overlap.append(covered)
            handle = self.user.GetWindow(handle, 2)  # GW_HWNDNEXT in desktop z-order.
        return {
            "visible": handle == window["hwnd"] and not overlap,
            "overlapping_rects": overlap,
            "target_found": handle == window["hwnd"],
        }


def capture(gate, native, child, initial, output, report, *, activated=False):
    view = OwnedWindow(native, child, initial, gate)
    initial = view.current()
    ref_raw = gate.read(REFERENCE, 64 * 1024)
    reference = json.loads(ref_raw)
    evidence = report["manager_paint"] = {
        "scope": "shared_static_controls_with_uninstalled_label_absent"
        if activated
        else "initial_uninstalled_manager_labels",
        "activated_status_text_verified": False,
        "labels_expected_absent": ["new_state"] if activated else [],
        "reference_sha256": gate.digest(ref_raw),
        "source_png_sha256": reference["png_sha256"],
        "reference_artifact": reference["artifact"],
        "labels": {k: v["text"] for k, v in reference["labels"].items()},
        "dpi": view.user.GetDpiForWindow(initial["hwnd"]),
        "observations": [],
    }
    early_path = output / "manager-early.png"
    try:
        evidence["early_frame"] = native.screenshot(child, initial, early_path)
    except AssertionError:
        if view.current() == initial:
            raise
        evidence["early_geometry_changed"] = True
        if early_path.exists():
            evidence["early_frame"] = {"path": early_path.name, **gate.descriptor(early_path)}
    work = evidence["monitor_work_area"] = view.work_area()
    evidence["requested_rect"] = view.position_for_capture(work)
    previous = None
    deadline = time.monotonic() + 18
    for sequence in range(1, 17):
        if time.monotonic() > deadline:
            break
        window = view.current()
        seen = {"window": window, "before": view.visibility(window, work)}
        evidence["observations"].append(seen)
        if seen["before"]["visible"]:
            path = output / f"manager-paint-{sequence:02}.png"
            try:
                shot = seen["screenshot"] = native.screenshot(child, window, path)
            except AssertionError:
                if view.current() == window:
                    raise
                seen["geometry_changed_during_crop"] = True
                if path.exists():
                    seen["partial_frame"] = {"path": path.name, **gate.descriptor(path)}
                previous = None
                time.sleep(0.25)
                continue
            seen["after"] = view.visibility(window, work)
            raw = gate.read(path, 16 * 1024 * 1024)
            gate.require(
                gate.digest(raw) == shot["sha256"], "actual desktop screenshot changed on disk"
            )
            found = seen["matches_in_crop"] = locate_text(
                ink_rows(raw, reference["threshold"]), reference
            )
            if seen["after"]["visible"] and complete_layout(found, activated=activated):
                current = (window["rect"], found)
                if previous == current and view.current() == window:
                    # Keep the established filename and its original, unaltered desktop bytes.
                    with (output / "manager.png").open("xb") as stream:
                        stream.write(raw)
                    gate.require(
                        gate.descriptor(output / "manager.png")["sha256"] == shot["sha256"],
                        "retained manager frame differs",
                    )
                    report["screenshot"] = dict(shot, path="manager.png")
                    evidence["qualified_sequence"] = sequence
                    return window
                previous = current
            else:
                previous = None
        else:
            previous = None
        time.sleep(0.25)
    raise AssertionError(
        "fully painted, unobscured hosted manager could not be independently observed"
    )
