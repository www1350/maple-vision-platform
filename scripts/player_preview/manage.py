"""Open the independent Windows version manager with the base Python/Tk runtime."""

from __future__ import annotations

import argparse
import os
import struct
import sys
from pathlib import Path


def startup_error(message: str) -> None:
    text = "无法打开 Maple Vision 版本管理器。\n\n" + message
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, "Maple Vision · 启动失败", 0x10)
            return
        except (AttributeError, OSError):
            pass
    print(text, file=sys.stderr)


def runtime_supported() -> bool:
    return os.name == "nt" and sys.version_info[:2] == (3, 12) and struct.calcsize("P") == 8


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-root", type=Path, help="Engineering override for an isolated manager"
    )
    args = parser.parse_args(argv)
    if not runtime_supported():
        startup_error(
            "请使用 Windows 上带 Tcl/Tk 的 64 位 Python 3.12；管理器不依赖应用版本的虚拟环境。"
        )
        return 1
    try:
        from preview_common import VERSION_MANAGER_CONTRACT, verify_bundle

        manifest = verify_bundle(Path(__file__).resolve().parent)
        if manifest.get("version_manager") != VERSION_MANAGER_CONTRACT:
            raise ValueError("此完整安装包没有独立版本管理器合同；不能使用旧包或零散脚本启动。")

        import tkinter as tk

        from manager_ui import VersionManagerWindow
        from version_manager import VersionManager, default_manager_root

        root = tk.Tk()
        root.withdraw()
        service = VersionManager(args.data_root or default_manager_root())
        VersionManagerWindow(root, service)
        root.deiconify()
        root.mainloop()
        return 0
    except Exception as error:
        startup_error(str(error))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
