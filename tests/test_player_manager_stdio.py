"""Real private pipes with authored endpoints; no installed-app qualification."""

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

HELPERS = Path(__file__).parents[1] / "scripts/player_preview"
sys.path.insert(0, str(HELPERS))
runtime = importlib.import_module("manager_runtime")

UNICODE_VALUE = "受管版本 维护演练 / café / Δ / 🧭"


def authored_runner(tmp_path, mode):
    """Force real cp1252 streams before calling the actual child's entry point."""
    runner = tmp_path / "authored_stdio_runner.py"
    runner.write_text(
        "import importlib.util, sys\n"
        "for stream in (sys.stdin, sys.stdout, sys.stderr):\n"
        "    stream.reconfigure(encoding='cp1252', errors='strict')\n"
        f"spec = importlib.util.spec_from_file_location('actual_managed_server', "
        f"{str(HELPERS / 'managed_server.py')!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        f"value = {UNICODE_VALUE!r}\n"
        f"mode = {mode!r}\n"
        "def identity():\n"
        "    if mode == 'failure':\n"
        "        raise ValueError('authored failure: ' + value)\n"
        "    return {'scope': 'authored_pipe_endpoint', 'unicode_value': value}\n"
        "def migrate(configuration, identity):\n"
        "    print('authored diagnostic: ' + value, flush=True)\n"
        "    return {'identity': identity, 'received_workspace': configuration['workspace']}\n"
        "module.package_identity = identity\n"
        "module.migrate = migrate\n"
        "raise SystemExit(module.main())\n",
        encoding="utf-8",
    )
    return runner


@pytest.mark.parametrize("mode", ["probe", "migrate"])
def test_real_private_pipes_preserve_unicode_under_cp1252_defaults(tmp_path, mode):
    runner = authored_runner(tmp_path, mode)
    configuration = {"mode": mode}
    if mode == "migrate":
        configuration["workspace"] = UNICODE_VALUE
    child = runtime.OwnedProcess(Path(sys.executable), runner, configuration, tmp_path, timeout=5)
    try:
        response = child.wait_event("probe" if mode == "probe" else "migration")
        assert child.process.wait(timeout=5) == 0
        assert response["identity"] == {
            "scope": "authored_pipe_endpoint",
            "unicode_value": UNICODE_VALUE,
        }
        if mode == "migrate":
            assert response["received_workspace"] == UNICODE_VALUE
        assert "token" not in response
    finally:
        if child.process.poll() is None:
            child.abort_failed_start()
        else:
            child.finish()
    log = (tmp_path / "child.log").read_bytes().decode("utf-8", errors="strict")
    assert child.token not in log
    if mode == "migrate":
        assert log.splitlines() == ["authored diagnostic: " + UNICODE_VALUE]
    else:
        assert log == ""


def test_real_private_failure_keeps_original_error_and_unicode_diagnostic(tmp_path):
    runner = authored_runner(tmp_path, "failure")
    child = runtime.OwnedProcess(
        Path(sys.executable), runner, {"mode": "probe"}, tmp_path, timeout=5
    )
    try:
        with pytest.raises(runtime.ManagerFailure, match="owned child failed: ValueError"):
            child.wait_event("probe")
        assert child.process.wait(timeout=5) == 1
        assert child.events == [{"event": "failed", "error_code": "ValueError"}]
    finally:
        if child.process.poll() is None:
            child.abort_failed_start()
        else:
            child.finish()
    log = (tmp_path / "child.log").read_bytes().decode("utf-8", errors="strict")
    assert log.splitlines() == [
        "Managed child failed: ValueError: authored failure: " + UNICODE_VALUE
    ]
    assert child.token not in log
    assert "UnicodeEncodeError" not in log


def test_real_private_input_rejects_invalid_utf8_without_replacement(tmp_path):
    runner = authored_runner(tmp_path, "probe")
    command, environment = runtime.owned_python_launch(Path(sys.executable), runner)
    packet = json.dumps({"token": "a" * 64, "mode": "probe", "workspace": "INVALID"}).encode()
    packet = packet.replace(b"INVALID", b"\xff") + b"\n"
    result = subprocess.run(
        command,
        input=packet,
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode != 0
    assert result.stdout == b""
    assert "UnicodeDecodeError" in result.stderr.decode("utf-8", errors="strict")
    assert b"a" * 64 not in result.stderr
