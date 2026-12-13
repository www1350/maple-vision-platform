"""Double-click checkout launcher, isolated from the installed version manager."""

from __future__ import annotations

import http.client
import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "scripts/start_source.py"
spec = importlib.util.spec_from_file_location("maple_source_start", ENTRY)
assert spec is not None and spec.loader is not None
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


def test_missing_env_decline_preserves_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected setup"))
    assert launcher.prepare(tmp_path) == 0
    assert not list(tmp_path.iterdir())


def test_incomplete_directory_is_not_recreated(tmp_path):
    marker = tmp_path / ".venv/keep.txt"
    marker.parent.mkdir()
    marker.write_bytes(b"existing")
    with pytest.raises(RuntimeError, match="保留"):
        launcher.prepare(tmp_path)
    assert marker.read_bytes() == b"existing"


def test_setup_requires_current_project_environment(tmp_path, monkeypatch):
    executable = tmp_path / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("system pip"))
    with pytest.raises(RuntimeError, match="Start-Maple"):
        launcher.prepare(tmp_path)


def test_foreign_port_never_opens_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "open_page", lambda *_: pytest.fail("foreign browser"))
    with socket.socket() as listener:
        listener.bind((launcher.HOST, 0))
        listener.listen()
        workspace = tmp_path / "unused"
        with pytest.raises(RuntimeError, match="无法确认"):
            launcher.run(ROOT, workspace, listener.getsockname()[1])
        assert not workspace.exists()


def _checkout(tmp_path):
    root = tmp_path / "Maple 练习 & 测试"
    root.mkdir()
    (root / "scripts").mkdir()
    shutil.copyfile(ENTRY, root / "scripts/start_source.py")
    shutil.copyfile(ROOT / "Start-Maple.cmd", root / "Start-Maple.cmd")
    for name in ("requirements-player", "requirements-workbench", "requirements-runtime"):
        shutil.copyfile(ROOT / f"{name}.txt", root / f"{name}.txt")
    shutil.copytree(
        ROOT / "src/maple_vision",
        root / "src/maple_vision",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    return root


def _get(port, path):
    conn = http.client.HTTPConnection(launcher.HOST, port, timeout=4)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        assert response.status == 200
        return response.read()
    finally:
        conn.close()


def test_identified_source_reopens_then_releases_workspace(tmp_path):
    root = _checkout(tmp_path)
    workspace = tmp_path / "本地 工作台"
    with socket.socket() as free:
        free.bind((launcher.HOST, 0))
        port = free.getsockname()[1]
    env = dict(
        os.environ,
        MAPLE_SOURCE_NO_BROWSER="1",
        MAPLE_SOURCE_WORKSPACE=str(workspace),
        MAPLE_SOURCE_PORT=str(port),
        PIP_NO_INDEX="1",
    )
    install = os.environ.get("MAPLE_SOURCE_WINDOWS_SMOKE") == "1"
    if install:
        assert sys.platform == "win32" and not (root / ".venv").exists()
        # This runner opts into using pip to prepare a fresh disposable checkout.
        del env["PIP_NO_INDEX"]
        command = ["cmd.exe", "/d", "/c", "Start-Maple.cmd"]
    else:
        # Use the test interpreter's installed dependencies with the copied checkout.
        command = [
            sys.executable,
            "-I",
            "-X",
            "utf8",
            "-c",
            "import runpy,os,pathlib\n"
            "entry=runpy.run_path('scripts/start_source.py')\n"
            "entry['run'](entry['ROOT'], pathlib.Path(os.environ['MAPLE_SOURCE_WORKSPACE']),"
            "int(os.environ['MAPLE_SOURCE_PORT']))",
        ]
    receipt = root / "artifacts" / f"source-{port}.key"
    binding = launcher.identity(root, workspace)
    for attempt in range(2):
        log = tmp_path / f"launch-{attempt}.log"
        # Reopening or restarting the prepared environment must work offline.
        if attempt:
            env["PIP_NO_INDEX"] = "1"
        with log.open("wb") as output:
            process = subprocess.Popen(
                command,
                cwd=root,
                env=env,
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
            try:
                if install and not attempt:
                    process.stdin.write(b"Y\n")
                    process.stdin.flush()
                deadline = time.monotonic() + (240 if install and not attempt else 25)
                while not launcher.same_server(port, receipt, binding):
                    if process.poll() is not None or time.monotonic() >= deadline:
                        pytest.fail(log.read_text("utf-8", errors="replace")[-2400:])
                    time.sleep(0.1)
                assert b"Maple" in _get(port, "/")
                assert b'"sessions"' in _get(port, "/api/owned-desktop-practice")
                assert (workspace / "sessions.sqlite").is_file()
                assert log.read_text("utf-8", errors="replace").count("工作台已就绪") == 1
                assert f"Python {sys.version.split()[0]}" in log.read_text(
                    "utf-8", errors="replace"
                )
                marker = workspace / "keep.txt"
                if attempt:
                    assert marker.read_bytes() == b"retain"
                    break
                marker.write_bytes(b"retain")
                offline = dict(env, PIP_NO_INDEX="1")
                duplicate = subprocess.run(
                    command, cwd=root, env=offline, input=b"", capture_output=True, timeout=20
                )
                assert duplicate.returncode == 0, duplicate
                assert "重新打开" in duplicate.stdout.decode("utf-8")
                different = tmp_path / "wrong"
                foreign = subprocess.run(
                    command,
                    cwd=root,
                    input=b"",
                    capture_output=True,
                    env=dict(offline, MAPLE_SOURCE_WORKSPACE=str(different)),
                    timeout=20,
                )
                assert foreign.returncode != 0 and not different.exists()
                assert "工作台已就绪" not in foreign.stdout.decode("utf-8")
                module = root / "src/maple_vision/resources/workbench/index.html"
                original = module.read_bytes()
                module.write_bytes(original + b"\n")
                assert not launcher.same_server(port, receipt, launcher.identity(root, workspace))
                module.write_bytes(original)
                assert launcher.same_server(port, receipt, binding)
                assert process.poll() is None
            finally:
                if process.poll() is None:
                    process.stdin.write(b"\n")
                    process.stdin.flush()
                process.stdin.close()
                assert process.wait(timeout=20) == 0, log.read_text("utf-8", errors="replace")
                assert not receipt.exists()
