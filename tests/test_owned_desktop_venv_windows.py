"""A real Windows venv must preserve both the held child PID and its environment."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from maple_vision import owned_desktop_loop as loop

# This runs inside the new venv. The probe uses only the standard library and
# cannot obtain the expected PID from its parent or import the app via PYTHONPATH.
_PROBE = """
import json, os, subprocess, sys
from maple_vision.owned_desktop_loop import _child_interpreter

env = os.environ.copy()
env.pop("PYTHONPATH", None)
code_pid = "import os; print(os.getpid())"
with subprocess.Popen([sys.executable, "-c", code_pid], env=env, stdout=subprocess.PIPE) as old:
    try:
        raw, _ = old.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        old.kill()
        raise
    if old.returncode:
        raise RuntimeError("venv launcher comparison failed")
    direct_pid_matches = (int(raw) == old.pid)
executable = _child_interpreter(env)
code = "import json,os,sys; print(json.dumps([os.getpid(), sys.prefix, sys.executable]))"
with subprocess.Popen([executable, "-u", "-c", code], env=env, stdout=subprocess.PIPE) as child:
    try:
        output, _ = child.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        child.kill()
        raise
    if child.returncode:
        raise RuntimeError(f"identity probe exited with {child.returncode}")
    print(json.dumps([direct_pid_matches, os.getpid(), child.pid, *json.loads(output)]))
"""


@pytest.mark.skipif(sys.platform != "win32", reason="requires a real Windows CPython venv")
def test_owned_desktop_venv_preserves_exact_pid_and_interpreter(tmp_path):
    env = dict(os.environ)
    for key in ("__PYVENV_LAUNCHER__", "PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
        env.pop(key, None)
    prefix = tmp_path / "练习 环境" / ".venv"
    subprocess.run(
        [sys._base_executable, "-I", "-m", "venv", "--copies", "--without-pip", str(prefix)],
        env=env,
        check=True,
        timeout=30,
    )
    python = prefix / "Scripts" / "python.exe"
    # Only the driver reuses the checkout and installed dependencies. No pip,
    # network or extra files in the venv are needed for the child identity test.
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p and Path(p).is_absolute())
    result = subprocess.run(
        [str(python), "-X", "utf8", "-c", _PROBE],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        check=True,
        timeout=40,
    )
    direct, parent_pid, held_pid, actual_pid, child_prefix, child_python = json.loads(result.stdout)
    print(f"Direct launcher PID match: {direct}. Owned child PID match: {held_pid == actual_pid}.")
    assert held_pid == actual_pid != parent_pid
    assert Path(child_prefix).samefile(prefix)
    assert Path(child_python).samefile(python)


def test_plain_windows_interpreter_drops_stale_launcher(monkeypatch):
    runtime = SimpleNamespace(
        platform="win32", prefix="base", base_prefix="base", executable="host"
    )
    monkeypatch.setattr(loop, "sys", runtime)
    env = {"__PYVENV_LAUNCHER__": "stale"}
    assert loop._child_interpreter(env) == runtime.executable
    assert "__PYVENV_LAUNCHER__" not in env


def test_windows_venv_requires_its_own_base_and_configuration(tmp_path, monkeypatch):
    base = tmp_path / "base"
    prefix = tmp_path / "练习 环境"
    launcher = prefix / "Scripts" / "python.exe"
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    base.mkdir()
    host = base / "python.exe"
    host.touch()
    runtime = SimpleNamespace(
        platform="win32", prefix=str(prefix), base_prefix=str(base), executable=str(launcher)
    )
    monkeypatch.setattr(loop, "sys", runtime)
    env = {"__PYVENV_LAUNCHER__": "stale"}
    for candidate in (None, "python.exe", str(launcher), str(host)):
        runtime._base_executable = candidate
        with pytest.raises(ValueError, match="cannot verify"):
            loop._child_interpreter(env)
        assert "__PYVENV_LAUNCHER__" not in env
    (prefix / "pyvenv.cfg").touch()
    runtime._base_executable = str(launcher)
    with pytest.raises(ValueError, match="cannot verify"):
        loop._child_interpreter(env)
    runtime._base_executable = str(host)
    assert loop._child_interpreter(env) == str(host)
    assert env == {"__PYVENV_LAUNCHER__": str(launcher)}
