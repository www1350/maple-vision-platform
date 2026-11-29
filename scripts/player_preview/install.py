"""Install this verified preview in a new local environment, preserving failures."""

import json
import os
import platform
import struct
import subprocess
import sys
import traceback
import venv
from datetime import UTC, datetime
from pathlib import Path

from preview_common import clean_environment, verify_bundle


def install(root: Path) -> dict:
    manifest = verify_bundle(root)
    if os.name != "nt" or sys.version_info[:2] != (3, 12) or struct.calcsize("P") != 8:
        raise ValueError("This preview requires Windows and 64-bit Python 3.12 with Tcl/Tk")
    environment = root / ".venv"
    if environment.exists() or environment.is_symlink():
        raise FileExistsError(
            "This directory already has an environment. Extract a new copy to install another "
            "build; existing data is preserved."
        )
    if any(
        (root / name).exists()
        for name in ("installation.json", "install-failure.txt", "install.log")
    ):
        raise FileExistsError(
            "This directory contains an earlier installation attempt. "
            "Extract the preview into a new directory."
        )
    import tkinter as tk

    try:
        window = tk.Tk()
    except tk.TclError as exc:
        raise ValueError("Python 3.12 needs a working Tcl/Tk desktop runtime") from exc
    try:
        window.withdraw()
        window.update_idletasks()
        tk_version = str(window.tk.call("info", "patchlevel"))
    finally:
        window.destroy()
    environment.mkdir()
    try:
        with (root / "install.log").open("x", encoding="utf-8") as log:
            log.write("Creating a new local environment with the verified Python 3.12 runtime.\n")
            log.flush()
            venv.EnvBuilder(with_pip=True).create(environment)
            python = environment / "Scripts" / "python.exe"
            env = clean_environment()

            def run(*arguments):
                command = [str(python), *arguments]
                heading = "Running: " + repr(command) + "\n"
                print(heading, end="", flush=True)
                log.write(heading)
                log.flush()
                with subprocess.Popen(
                    command,
                    cwd=root,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                ) as process:
                    assert process.stdout is not None
                    for line in process.stdout:
                        log.write(line)
                        log.flush()
                        print(line, end="", flush=True)
                    code = process.wait()
                if code:
                    raise subprocess.CalledProcessError(code, command)

            run(
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--only-binary=:all:",
                "-r",
                str(root / "requirements-player.txt"),
            )
            run(
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-index",
                "--no-deps",
                str(root / manifest["package"]["wheel"]),
            )
            run("-m", "pip", "check")
            run("-m", "maple_vision", "workbench", "--help")
        if verify_bundle(root) != manifest:
            raise ValueError("Preview contents changed during installation")
        report = {
            "schema_version": 1,
            "installed": True,
            "scope": manifest["scope"],
            "package": manifest["package"],
            "source_checkout": manifest["source_checkout"],
            "python": platform.python_version(),
            "tk_patchlevel": tk_version,
            "created_at": datetime.now(UTC).isoformat(),
            "user_data_modified": False,
        }
        with (root / "installation.json").open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        return report
    except BaseException:
        failure = root / "install-failure.txt"
        with failure.open("x", encoding="utf-8") as stream:
            stream.write(traceback.format_exc())
            stream.write(
                "\nThe incomplete environment has been preserved. "
                "See install.log for command output. Extract a new preview directory to retry.\n"
            )
        raise


def main() -> int:
    try:
        report = install(Path(__file__).absolute().parent)
    except (ValueError, OSError, ImportError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Installation failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"Installed Maple Vision {report['package']['version']}. "
        "Open Start-Workbench.cmd or Start-Practice.cmd."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
