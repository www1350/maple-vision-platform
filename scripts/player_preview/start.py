"""Launch the installed synthetic practice UI without borrowing another server."""

import argparse
import os
import socket
import subprocess
import sys
from pathlib import Path

from preview_common import clean_environment, read_json, regular_file, verify_bundle


def command(root: Path, mode: str, workspace: Path | None, port: int) -> list[str]:
    manifest = verify_bundle(root)
    root = root.resolve()
    installation = read_json(regular_file(root, "installation.json"))
    if (
        installation.get("installed") is not True
        or installation.get("package") != manifest["package"]
        or installation.get("source_checkout") != manifest["source_checkout"]
    ):
        raise ValueError("This preview has not completed installation")
    python = regular_file(root, ".venv/Scripts/python.exe")
    if mode == "practice":
        return [str(python), "-m", "maple_vision.owned_window"]
    if mode != "workbench" or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid preview mode or local port")
    if workspace is None:
        local_data = os.environ.get("LOCALAPPDATA")
        if not local_data:
            raise ValueError("LOCALAPPDATA is unavailable; provide --workspace explicitly")
        workspace = Path(local_data) / "MapleVision" / "preview"
    workspace = workspace.resolve()
    if workspace == root or workspace.is_relative_to(root):
        raise ValueError("Keep the workspace outside the application directory")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if os.name == "nt":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        probe.bind(("127.0.0.1", port))
    return [
        str(python),
        "-m",
        "maple_vision",
        "workbench",
        "--workspace",
        str(workspace),
        "--port",
        str(port),
        "--installed-bundle",
        str(root),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("workbench", "practice"))
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    root = Path(__file__).absolute().parent
    try:
        arguments = command(root, args.mode, args.workspace, args.port)
        print(
            "Maple Vision preview: project-owned synthetic practice. No official-client execution.",
            flush=True,
        )
        if args.mode == "workbench":
            print(
                "After the server reports startup complete, open "
                f"http://127.0.0.1:{args.port} in your browser. "
                "Keep this console open; Ctrl+C stops this server.",
                flush=True,
            )
        return subprocess.call(arguments, cwd=root, env=clean_environment())
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"Preview did not start: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
