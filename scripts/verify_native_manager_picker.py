"""Exercise the manager driver's real Tk file and directory dialogs on Windows."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import tempfile
import threading
import traceback
import zipfile
from pathlib import Path
from typing import Any

from verify_player_version_manager_native import dialog_select_zip


def verify(output: Path) -> None:
    from ctypes import wintypes
    from tkinter import Tk, filedialog

    if os.name != "nt":
        raise RuntimeError("This test requires the Windows shell and native Tk dialogs")
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    report: dict[str, Any] = {"scope": "authored_windows_manager_picker", "attempts": []}
    root = Tk()
    root.title("Maple Vision 目录选择验证")
    root.update()
    ancestor = ctypes.WinDLL("user32", use_last_error=True).GetAncestor
    ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
    ancestor.restype = wintypes.HWND
    owner = ancestor(root.winfo_id(), 2)  # GA_ROOT
    try:
        if not owner:
            raise RuntimeError("Could not identify the Tk owner window")
        with tempfile.TemporaryDirectory(prefix="maple-picker-") as temporary:
            data = Path(temporary).resolve()
            first = data / "保留数据 A" / "旧版预览"
            second = data / "保留数据 B" / "旧版预览"
            first.mkdir(parents=True)
            second.mkdir(parents=True)
            bundle = data / "原安装包.zip"
            with zipfile.ZipFile(bundle, "x") as archive:
                archive.writestr("owned.txt", b"native manager dialog test")
            for target in (first, second, bundle):
                directory = target.is_dir()
                title = "选择旧工作台数据目录" if directory else "选择 Maple Vision 安装包"
                failures: list[str] = []
                evidence: list[dict[str, Any]] = []
                row = {"requested": str(target), "kind": "directory" if directory else "zip"}
                report["attempts"].append(row)
                chooser = threading.Thread(
                    target=dialog_select_zip,
                    args=(target, failures, evidence),
                    kwargs={"dialog_title": title, "directory": directory, "owner_hwnd": owner},
                    daemon=True,
                )
                chooser.start()
                if directory:
                    value = filedialog.askdirectory(parent=root, title=title, mustexist=True)
                else:
                    value = filedialog.askopenfilename(
                        parent=root, title=title, filetypes=[("ZIP", "*.zip")]
                    )
                chooser.join(timeout=2)
                row.update(returned=value, driver=evidence, failures=failures)
                if (
                    chooser.is_alive()
                    or failures
                    or not value
                    or not os.path.samefile(value, target)
                ):
                    raise AssertionError(
                        f"The native {row['kind']} dialog returned a different selection"
                    )
                row["same_existing_object"] = True
        report["passed"] = True
    except BaseException:
        report["passed"] = False
        report["error"] = traceback.format_exc()
        raise
    finally:
        try:
            root.destroy()
        finally:
            with output.open("x", encoding="utf-8") as stream:
                json.dump(report, stream, ensure_ascii=False, indent=2)
                stream.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    verify(parser.parse_args().output)
