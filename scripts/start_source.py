"""Start this checkout's localhost workbench. No bundle, account or automatic task."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import webbrowser
from http.client import HTTPConnection, HTTPException
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
DEFAULT_WORKSPACE = Path(r"C:\MapleVisionData\workbench")


def consent(message: str) -> bool:
    print(message, flush=True)
    return input("输入 Y 后按回车同意，直接按回车取消。 ").strip().lower() == "y"


def prepare(root: Path) -> int | None:
    """Offer setup only when missing. Never install into the base interpreter."""
    if sys.version_info[:2] not in ((3, 12), (3, 13)) or sys.maxsize < 2**32:
        raise RuntimeError("请使用 64 位 Python 3.12 或 3.13。")
    env = root / ".venv"
    if env.is_symlink() or env.is_junction():
        raise RuntimeError("项目的 .venv 指向其他目录，已停止自动准备。")
    executable = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not executable.is_file():
        if env.exists() or env.is_symlink():
            raise RuntimeError("已有 .venv 目录缺少解释器。请先检查该目录，原文件已保留。")
        if not consent("首次运行将创建本项目的 .venv 并联网安装工作台依赖，不安装训练工具。"):
            return 0
        subprocess.run([sys.executable, "-I", "-m", "venv", str(env)], check=True)
        return subprocess.call([str(executable), "-I", "-X", "utf8", __file__, "--first-run"])
    if sys.prefix == sys.base_prefix or not env.samefile(sys.prefix):
        raise RuntimeError("请从本项目的 Start-Maple.cmd 启动。")
    probe = [sys.executable, "-I", "-c", "import numpy, PIL.Image, fastapi, uvicorn"]
    if subprocess.run(probe, stderr=subprocess.DEVNULL).returncode:
        if sys.argv[1:] != ["--first-run"] and not consent(
            "当前 .venv 缺少可用依赖。是否联网安装 requirements-player.txt 中的工作台依赖？"
        ):
            return 0
        print("正在准备工作台依赖，请保持网络连接…", flush=True)
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "pip",
                "install",
                "--require-virtualenv",
                "--disable-pip-version-check",
                "--only-binary=:all:",
                "-r",
                str(root / "requirements-player.txt"),
            ],
            check=True,
            cwd=root,
            env={
                k: v
                for k, v in os.environ.items()
                if k.upper() not in {"PIP_PREFIX", "PIP_TARGET", "PIP_USER"}
            },
        )
        subprocess.run(probe, check=True)
    return None


def identity(root: Path, workspace: Path) -> bytes:
    """A changed checkout must be restarted even if the folder is still the same."""
    digest = hashlib.sha256()
    for path in (root, workspace):
        digest.update(os.fsencode(os.path.normcase(path.resolve())) + b"\0")
    package = root / "src/maple_vision"
    for file in [
        root / "scripts/start_source.py",
        *sorted(package.rglob("*.py")),
        *sorted((package / "resources").rglob("*")),
    ]:
        if file.is_file() and "__pycache__" not in file.parts:
            digest.update(file.relative_to(root).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.digest()


def same_server(port: int, key_path: Path, binding: bytes) -> bool:
    """Never send the local key, workspace name or a control request to a port owner."""
    connection = HTTPConnection(HOST, port, timeout=2)
    try:
        if key_path.is_symlink() or not key_path.is_file():
            return False
        with key_path.open("rb") as stream:
            key = stream.read(33)
        if len(key) != 32:
            return False
        nonce = secrets.token_hex(32)
        expected = hmac.digest(key, binding + nonce.encode(), "sha256").hex().encode()
        connection.request("GET", "/api/source-instance/" + nonce)
        response = connection.getresponse()
        return response.status == 200 and hmac.compare_digest(response.read(65), expected)
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def open_page(port: int) -> None:
    url = f"http://{HOST}:{port}/"
    print(f"工作台已就绪。如果浏览器没有自动打开，请访问 {url}", flush=True)
    if os.environ.get("MAPLE_SOURCE_NO_BROWSER") != "1":
        try:
            if os.name == "nt":
                os.startfile(url)
            else:
                webbrowser.open(url)
        except OSError:
            print("浏览器未能启动，请手动打开以上网址。", flush=True)


def run(root: Path, workspace: Path, port: int) -> None:
    if not 1 <= port <= 65535:
        raise ValueError("端口号应在 1 到 65535 之间。")
    workspace = workspace.resolve()
    binding = identity(root, workspace)
    receipt = root / "artifacts" / f"source-{port}.key"
    print(f"数据目录  {workspace}", flush=True)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, port))
        except OSError as exc:
            if not same_server(port, receipt, binding):
                raise RuntimeError(
                    f"本机端口 {port} 已占用，无法确认运行的是同一版本和数据目录。"
                    "如果之前已打开 Maple，请先在原窗口按 Ctrl+C 停止，再双击启动。"
                ) from exc
            print("已找到同一工作台，正在重新打开。")
            open_page(port)
            return
        sys.path.insert(0, str(root / "src"))
        import uvicorn
        from fastapi.responses import PlainTextResponse

        import maple_vision
        from maple_vision.workbench_api import create_app

        package = root / "src/maple_vision"
        if not (package / "__init__.py").samefile(maple_vision.__file__):
            raise RuntimeError("加载的代码不属于本项目，请检查 .venv。")
        app = create_app(workspace, package / "resources/practice")
        key = secrets.token_bytes(32)

        @app.get("/api/source-instance/{nonce}", include_in_schema=False)
        def proof(nonce: str):
            if (
                len(nonce) != 64
                or not nonce.isascii()
                or server.should_exit
                or not server.verified
                or not app.state.manager.guard.in_transaction
            ):
                return PlainTextResponse("", status_code=404)
            result = hmac.digest(key, binding + nonce.encode(), "sha256").hex()
            return PlainTextResponse(result, headers={"Cache-Control": "no-store"})

        def stop_on_enter():
            # Do not retain a buffered stdin lock across interpreter shutdown.
            try:
                if os.read(0, 1) in (b"\n", b"\r"):
                    server.should_exit = True
            except OSError:
                pass

        class SourceServer(uvicorn.Server):
            verified = False

            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if not self.started or self.should_exit:
                    return
                manager = app.state.manager
                if not manager.root.samefile(workspace) or not manager.guard.in_transaction:
                    self.should_exit = True
                    return
                self.verified = True
                print(f"Maple Vision · Python {sys.version.split()[0]}", flush=True)
                open_page(port)
                print("请保留此窗口。回到这里按回车或 Ctrl+C 可停止工作台。", flush=True)
                threading.Thread(target=stop_on_enter, daemon=True).start()

        server = SourceServer(
            uvicorn.Config(
                app,
                host=HOST,
                port=port,
                proxy_headers=False,
                lifespan="on",
                access_log=False,
                log_level="warning",
            )
        )
        receipt.parent.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=receipt.parent, delete=False) as temporary:
            temporary.write(key)
        Path(temporary.name).replace(receipt)
        try:
            listener.listen(128)
            listener.setblocking(False)
            server.run(sockets=[listener])
            if not server.verified:
                raise RuntimeError("未确认当前工作台的数据目录和使用权限。")
        finally:
            if receipt.is_file() and receipt.read_bytes() == key:
                receipt.unlink()


def main() -> int:
    try:
        result = prepare(ROOT)
        if result is not None:
            return result
        workspace = Path(os.environ.get("MAPLE_SOURCE_WORKSPACE", DEFAULT_WORKSPACE))
        run(ROOT, workspace, int(os.environ.get("MAPLE_SOURCE_PORT", "8765")))
        return 0
    except KeyboardInterrupt:
        return 0
    except subprocess.CalledProcessError:
        print("环境准备失败。请检查上方提示和网络连接，恢复后再双击启动。")
    except SystemExit:
        print("工作台启动失败。请检查数据目录是否可写或仍由其他工作台使用。")
    except (OSError, ValueError, RuntimeError, ImportError, EOFError) as exc:
        print(f"无法启动工作台。{exc}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
