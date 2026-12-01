"""Strict owned-PID regressions and an actual Windows venv launch check."""

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HELPERS = Path(__file__).parents[1] / "scripts/player_preview"
sys.path.insert(0, str(HELPERS))
runtime = importlib.import_module("manager_runtime")


@pytest.fixture
def launch_layout(tmp_path, monkeypatch):
    base = tmp_path / "trusted base" / "python.exe"
    base.parent.mkdir()
    base.write_bytes(b"authored trusted-base file identity; never executed")
    python = tmp_path / "bundle" / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"authored redirector file identity; never executed")
    values = {
        "home": str(base.parent),
        "include-system-site-packages": "false",
        "version": ".".join(map(str, sys.version_info[:3])),
        "executable": str(base),
    }
    configuration = python.parent.parent / "pyvenv.cfg"
    configuration.write_text("\n".join(key + " = " + value for key, value in values.items()) + "\n")
    monkeypatch.setattr(runtime.sys, "_base_executable", str(base))
    return SimpleNamespace(base=base, python=python, configuration=configuration, values=values)


def test_windows_launch_selects_verified_base_and_exact_venv_identity(launch_layout):
    environment = {"kept": "value", "__PYVENV_LAUNCHER__": "unrelated environment"}
    executable = runtime._windows_python_launch(launch_layout.python, environment)
    assert executable == launch_layout.base
    assert environment == {"kept": "value", "__PYVENV_LAUNCHER__": str(launch_layout.python)}


@pytest.mark.parametrize("change", ["home", "executable", "version", "system_site", "duplicate"])
def test_windows_launch_rejects_unverified_base_configuration(launch_layout, change, tmp_path):
    values = dict(launch_layout.values)
    if change in {"home", "executable"}:
        other = tmp_path / "unrelated-python" / "python.exe"
        other.parent.mkdir()
        other.write_bytes(b"unrelated executable must not be selected")
        values[change] = str(other.parent if change == "home" else other)
    elif change == "version":
        values["version"] = "3.13.0"
    elif change == "system_site":
        values["include-system-site-packages"] = "true"
    raw = "\n".join(key + " = " + value for key, value in values.items()) + "\n"
    if change == "duplicate":
        raw += "home = " + str(launch_layout.base.parent) + "\n"
    launch_layout.configuration.write_text(raw)
    with pytest.raises((ValueError, OSError)):
        runtime._windows_python_launch(launch_layout.python, {})


def test_windows_launch_rejects_a_linked_configuration(launch_layout, tmp_path):
    copied = tmp_path / "unrelated configuration"
    copied.write_bytes(launch_layout.configuration.read_bytes())
    launch_layout.configuration.unlink()
    try:
        launch_layout.configuration.symlink_to(copied)
    except OSError:
        pytest.skip("OS does not permit this link fixture")
    with pytest.raises(ValueError, match="link|reparse"):
        runtime._windows_python_launch(launch_layout.python, {})


def test_windows_launch_binds_the_open_configuration_descriptor(
    launch_layout, tmp_path, monkeypatch
):
    # Same-sized valid bytes at another inode must not authorize a config whose
    # own isolation policy is invalid, even when its pathname stats stay fixed.
    valid = launch_layout.configuration.read_bytes()
    other = tmp_path / "unrelated-valid.cfg"
    other.write_bytes(valid)
    launch_layout.configuration.write_bytes(valid.replace(b"false", b"true "))
    original_open = Path.open

    def substituted_open(path, *args, **kwargs):
        target = other if path == launch_layout.configuration else path
        return original_open(target, *args, **kwargs)

    monkeypatch.setattr(Path, "open", substituted_open)
    with pytest.raises(runtime.ManagerConflict, match="configuration"):
        runtime._windows_python_launch(launch_layout.python, {})


def test_owned_launch_keeps_isolation_bytecode_flag_and_removes_ambient_venv(tmp_path, monkeypatch):
    monkeypatch.setenv("__PYVENV_LAUNCHER__", str(tmp_path / "unrelated-venv"))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "unrelated-package"))
    monkeypatch.setenv("PYTHONHOME", str(tmp_path / "unrelated-home"))
    command, environment = runtime.owned_python_launch(Path(sys.executable), tmp_path / "runner.py")
    assert command[1:] == ["-I", "-B", str(tmp_path / "runner.py")]
    assert "PYTHONPATH" not in environment and "PYTHONHOME" not in environment
    assert environment.get("__PYVENV_LAUNCHER__") != str(tmp_path / "unrelated-venv")


def fixture_identity(prefix):
    return {
        "version": "0.13.0",
        "prefix": str(prefix),
        "python": str(prefix / "Scripts" / "python.exe"),
        "package_tree_sha256": "a" * 64,
        "package_files": 1,
        "runner_sha256": "b" * 64,
    }


@pytest.mark.parametrize(
    "field",
    ["pid", "pid_type", "instance_id", "workspace", "bundle", "admission_open", "url", "identity"],
)
def test_startup_still_rejects_each_wrong_identity_and_saves_no_secrets(
    tmp_path, monkeypatch, field
):
    controller = runtime.RuntimeController(tmp_path / "runtime")
    instance = controller.root / "instances" / ("a" * 32)
    instance.mkdir(parents=True)
    workspace, bundle = tmp_path / "workspace", tmp_path / "bundle"
    expected = fixture_identity(bundle / ".venv")
    ready = {
        "pid": 123,
        "instance_id": instance.name,
        "workspace": str(workspace),
        "bundle": str(bundle),
        "admission_open": False,
        "url": "http://127.0.0.1:8765/",
        "identity": {**expected, "module": str(bundle / ".venv/lib/maple_vision/__init__.py")},
        "token": "private-pipe-token-must-not-be-persisted",
        "launch_nonce": "launch-nonce-must-not-be-persisted",
    }
    if field == "pid_type":
        ready["pid"] = True
    elif field == "identity":
        ready["identity"]["package_tree_sha256"] = "f" * 64
        ready["identity"]["token"] = "nested-secret-must-not-be-persisted"
    else:
        ready[field] = {
            "pid": 456,
            "instance_id": "c" * 32,
            "workspace": str(tmp_path / "unrelated-data"),
            "bundle": str(tmp_path / "unrelated-program"),
            "admission_open": True,
            "url": "http://unowned.invalid:8765/",
        }[field]

    class AuthoredChild:
        def __init__(self, *args, **kwargs):
            self.ended = False
            self.process = SimpleNamespace(pid=123, poll=lambda: 0 if self.ended else None)

        def wait_event(self, event):
            return ready

        def abort_failed_start(self):
            self.ended = True

    monkeypatch.setattr(runtime, "expected_identity", lambda *args: expected)
    # This authored case isolates the response boundary. Program ownership is
    # exercised separately by the maintenance file-inventory regressions.
    monkeypatch.setattr(runtime, "checked_program_ownership", lambda *args: None)
    monkeypatch.setattr(
        runtime, "checked_environment", lambda *args, **kwargs: Path(sys.executable)
    )
    monkeypatch.setattr(runtime, "OwnedProcess", AuthoredChild)
    with pytest.raises(runtime.ManagerConflict):
        controller.start(bundle, {}, workspace, instance)
    raw = (instance / "startup-check.json").read_text()
    receipt = json.loads(raw)
    assert (
        receipt["checks"]["identity" if field == "identity" else field.removesuffix("_type")]
        is False
    )
    assert all(
        secret not in raw
        for secret in (
            "private-pipe-token",
            "launch-nonce",
            "nested-secret",
            "launch_nonce",
            '"token"',
        )
    )
    assert controller.child is None
    assert json.loads((instance / "failed-start.json").read_text())["owned_process_exited"] is True


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX authored redirector reproduction; real Windows below"
)
def test_real_extra_process_layer_is_rejected_and_identified_as_pid_only(tmp_path, monkeypatch):
    # A real owned wrapper creates one child and waits, reproducing the Windows
    # CPython redirector topology without pretending this is a Windows run.
    wrapper = tmp_path / "authored_redirector.py"
    wrapper.write_text(
        "import subprocess,sys\nfrom pathlib import Path\n"
        "child=subprocess.Popen([sys.executable,'-I','-B',str(Path(__file__).with_name('service.py'))])\n"
        "raise SystemExit(child.wait())\n"
    )
    (tmp_path / "service.py").write_text(
        "import json,os,sys\nfrom pathlib import Path\n"
        "configuration=json.loads(sys.stdin.readline())\n"
        "launch=json.loads((Path(configuration['instance_directory'])/'launch.json').read_text())\n"
        "identity=launch['expected_identity']\n"
        "identity['module']=str(Path(identity['prefix'])/'lib/maple_vision/__init__.py')\n"
        "print(json.dumps({'event':'ready','token':configuration['token'],'pid':os.getpid(),"
        "'identity':identity,'workspace':configuration['workspace'],'bundle':configuration['bundle'],"
        "'instance_id':configuration['instance_id'],'url':'http://127.0.0.1:8765/',"
        "'admission_open':False}),flush=True)\n"
        "sys.stdin.read()\n"
    )
    controller = runtime.RuntimeController(tmp_path / "runtime", timeout=5)
    instance = controller.root / "instances" / ("b" * 32)
    instance.mkdir(parents=True)
    expected = fixture_identity(tmp_path / "bundle" / ".venv")
    real_owned = runtime.OwnedProcess
    children = []

    def redirected(python, runner, configuration, directory, *, timeout):
        child = real_owned(python, wrapper, configuration, directory, timeout=timeout)
        children.append(child)
        return child

    monkeypatch.setattr(runtime, "expected_identity", lambda *args: expected)
    # The real two-process fixture intentionally has no installed application.
    monkeypatch.setattr(runtime, "checked_program_ownership", lambda *args: None)
    monkeypatch.setattr(
        runtime, "checked_environment", lambda *args, **kwargs: Path(sys.executable)
    )
    monkeypatch.setattr(runtime, "OwnedProcess", redirected)
    with pytest.raises(runtime.ManagerConflict, match="another instance"):
        controller.start(tmp_path / "bundle", {}, tmp_path / "workspace", instance)
    assert children[0].process.poll() is not None
    receipt = json.loads((instance / "startup-check.json").read_text())
    assert receipt["expected"]["pid"] != receipt["observed"]["pid"]
    assert [key for key, value in receipt["checks"].items() if value is False] == ["pid"]


@pytest.mark.skipif(os.name != "nt", reason="actual Windows CPython venv redirector gate")
def test_actual_windows_venv_service_is_the_exact_owned_process(tmp_path, monkeypatch):
    environment = runtime.clean_environment()
    environment.pop("__PYVENV_LAUNCHER__", None)
    prefix = tmp_path / "独立 环境" / ".venv"
    subprocess.run(
        [sys.executable, "-I", "-m", "venv", "--copies", "--without-pip", str(prefix)],
        env=environment,
        check=True,
        timeout=30,
    )
    python = prefix / "Scripts" / "python.exe"
    runner = tmp_path / "identity_runner.py"
    runner.write_text(
        "import json,os,sys\nfrom pathlib import Path\n"
        "configuration=json.loads(sys.stdin.readline())\n"
        "print(json.dumps({'event':'ready','token':configuration['token'],'pid':os.getpid(),"
        "'python':str(Path(sys.executable).absolute()),'prefix':str(Path(sys.prefix).resolve()),"
        "'isolated':sys.flags.isolated,'no_bytecode':sys.flags.dont_write_bytecode}),flush=True)\n"
        "sys.stdin.read()\n"
    )
    instance = tmp_path / "instance"
    instance.mkdir()
    monkeypatch.setenv("__PYVENV_LAUNCHER__", str(tmp_path / "unrelated environment"))
    owner = runtime.OwnedProcess(python, runner, {}, instance, timeout=10)
    try:
        ready = owner.wait_event("ready")
        assert ready["pid"] == owner.process.pid
        assert ready["python"] == str(python.absolute())
        assert ready["prefix"] == str(prefix.resolve())
        assert ready["isolated"] == ready["no_bytecode"] == 1
    finally:
        owner.abort_failed_start()
    assert owner.process.returncode == 0
