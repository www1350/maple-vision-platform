"""Authored manager protocol checks; these are not native installation receipts."""

import asyncio
import importlib
import io
import json
import queue
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

HELPERS = Path(__file__).parents[1] / "scripts/player_preview"
sys.path.insert(0, str(HELPERS))
runtime = importlib.import_module("manager_runtime")
managed = importlib.import_module("managed_server")


def test_fixed_dependency_files_are_parsed_without_installing_or_running_bundle_code(tmp_path):
    for name in (
        "requirements-player.txt",
        "requirements-runtime.txt",
        "requirements-workbench.txt",
    ):
        (tmp_path / name).write_bytes((HELPERS.parents[1] / name).read_bytes())
    values = runtime.pinned_dependencies(tmp_path)
    assert any(value.startswith("pillow==") for value in values)
    assert any(value.startswith("uvicorn==") for value in values)
    assert len(values) == len(set(values))
    (tmp_path / "requirements-player.txt").write_text(
        "--extra-index-url https://untrusted.invalid\n"
    )
    with pytest.raises(ValueError, match="exact"):
        runtime.pinned_dependencies(tmp_path)


def bundle_fixture(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    wheel = bundle / "package.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("maple_vision/__init__.py", b"# authored package inventory fixture\n")
    release = {
        "package": {"version": "0.13.0", "wheel": "package.whl"},
        "source_checkout": {"commit": "a" * 40},
    }
    monkeypatch.setattr(runtime, "verify_bundle", lambda root: release)
    return bundle, release


def test_linked_venv_is_rejected_before_any_interpreter_execution(tmp_path, monkeypatch):
    bundle, release = bundle_fixture(tmp_path, monkeypatch)
    unrelated = tmp_path / "unrelated-environment"
    unrelated.mkdir()
    try:
        (bundle / ".venv").symlink_to(unrelated, target_is_directory=True)
    except OSError:
        pytest.skip("OS cannot create authored symlinks")
    monkeypatch.setattr(
        runtime.subprocess, "Popen", lambda *a, **k: pytest.fail("must not execute")
    )
    with pytest.raises(ValueError, match="link|environment"):
        runtime.expected_identity(bundle, release)


def fake_application(tmp_path):
    database = tmp_path / "jobs.sqlite"
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE jobs(id TEXT,state TEXT)")
        db.commit()

    @contextmanager
    def connection():
        with closing(sqlite3.connect(database)) as db:
            yield db

    app = SimpleNamespace(state=SimpleNamespace(manager=SimpleNamespace(db=connection)))
    return app, database


@pytest.mark.parametrize("state", ["queued", "running"])
def test_real_saved_busy_states_refuse_graceful_shutdown_without_cancel_or_kill(tmp_path, state):
    app, database = fake_application(tmp_path)
    with closing(sqlite3.connect(database)) as db:
        db.execute("INSERT INTO jobs VALUES ('owned-job',?)", (state,))
        db.commit()
    gate = managed.AdmissionGate(app)
    gate.active = True
    server = SimpleNamespace(should_exit=False)
    answer = asyncio.run(gate.control("shutdown", server))
    assert answer["state"] == "busy" and answer["shutdown_requested"] is False
    assert gate.active is True and server.should_exit is False
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT state FROM jobs").fetchone()[0] == state


def test_idle_shutdown_closes_admission_before_new_http_can_enter(tmp_path):
    app, _ = fake_application(tmp_path)
    gate = managed.AdmissionGate(app)
    gate.active = True
    server = SimpleNamespace(should_exit=False)
    sent = []

    async def scenario():
        result = await gate.control("shutdown", server)
        assert result["shutdown_requested"] is True

        async def send(value):
            sent.append(value)

        async def receive():
            pytest.fail("a closed gate must not dispatch into the application")

        await gate({"type": "http"}, receive, send)

    asyncio.run(scenario())
    assert sent[0]["status"] == 503
    assert server.should_exit is True and gate.inflight == 0


def test_parent_pipe_loss_closes_new_admission_but_waits_for_existing_job(tmp_path):
    app, database = fake_application(tmp_path)
    with closing(sqlite3.connect(database)) as db:
        db.execute("INSERT INTO jobs VALUES ('owned-job','running')")
        db.commit()
    gate = managed.AdmissionGate(app)
    gate.active = True
    server = SimpleNamespace(should_exit=False)

    async def scenario():
        waiting = asyncio.create_task(gate.parent_disconnected(server))
        await asyncio.sleep(0.01)
        assert gate.active is False and gate.draining is True
        assert server.should_exit is False
        with closing(sqlite3.connect(database)) as db:
            db.execute("UPDATE jobs SET state='finished'")
            db.commit()
        await asyncio.wait_for(waiting, timeout=1)

    asyncio.run(scenario())
    assert server.should_exit is True


def test_constructor_send_failure_cleans_the_actual_created_handle(tmp_path, monkeypatch):
    runner = tmp_path / "authored_child.py"
    runner.write_text("import sys\nsys.stdin.read()\n")
    children = []
    original = subprocess.Popen

    def create(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        return child

    def fail_send(self, value):
        raise OSError("authored configuration pipe failure after Popen")

    monkeypatch.setattr(runtime.subprocess, "Popen", create)
    monkeypatch.setattr(runtime.OwnedProcess, "_send", fail_send)
    try:
        with pytest.raises(Exception):
            runtime.OwnedProcess(Path(sys.executable), runner, {}, tmp_path, timeout=2)
        assert len(children) == 1
        assert children[0].poll() is not None, (
            "created child must not be abandoned by failed constructor"
        )
    finally:
        # Test-only cleanup of the exact Popen fixture if this regression fails.
        for child in children:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=3)
            for stream in (child.stdin, child.stdout):
                if stream is not None:
                    stream.close()


def test_terminal_event_arriving_before_shutdown_response_is_preserved():
    owner = runtime.OwnedProcess.__new__(runtime.OwnedProcess)
    owner.timeout = 1
    owner.pending = []
    owner.events = []
    owner.messages = queue.Queue()
    owner.messages.put({"event": "stopped", "graceful": True})
    owner.messages.put({"event": "response", "request_id": "a" * 32, "shutdown_requested": True})
    assert owner.wait_event("response", "a" * 32)["shutdown_requested"] is True
    assert owner.wait_event("stopped")["graceful"] is True


@pytest.mark.parametrize(
    "change", ["version", "prefix", "python", "package_tree_sha256", "runner_sha256"]
)
def test_handshake_cannot_substitute_version_environment_or_package_bytes(tmp_path, change):
    expected = {
        "version": "0.13.0",
        "prefix": str(tmp_path / "owned"),
        "python": str(tmp_path / "owned/bin/python"),
        "package_tree_sha256": "a" * 64,
        "runner_sha256": "b" * 64,
    }
    actual = {**expected, "module": str(tmp_path / "owned/site-packages/maple_vision/__init__.py")}
    runtime.check_identity(actual, expected)
    actual[change] = "unrelated"
    with pytest.raises(runtime.ManagerConflict, match="identity"):
        runtime.check_identity(actual, expected)


def test_wrong_private_token_is_rejected_without_adopting_response():
    owner = runtime.OwnedProcess.__new__(runtime.OwnedProcess)
    owner.token = "a" * 64
    owner.process = SimpleNamespace(
        stdout=io.StringIO(json.dumps({"token": "b" * 64, "event": "ready"}) + "\n")
    )
    owner.messages = queue.Queue()
    owner.pending = []
    owner.events = []
    owner.timeout = 1
    owner._read()
    with pytest.raises(runtime.ManagerConflict, match="private"):
        owner.wait_event("ready")


def test_absent_old_process_lock_does_not_prove_a_recorded_launch_exited(tmp_path):
    directory = tmp_path / ("c" * 32)
    directory.mkdir()
    runtime.write_new(
        directory / "launch.json", {"instance_id": directory.name, "launch_nonce": "d" * 32}
    )
    assert runtime.RuntimeController.orphan_pending(directory) is False
    assert runtime.RuntimeController.recovered_exit(directory) is None


def test_post_construction_cleanup_failure_retains_still_alive_owned_handle(tmp_path, monkeypatch):
    controller = runtime.RuntimeController(tmp_path / "runtime")
    directory = controller.root / "instances" / ("e" * 32)
    directory.mkdir(parents=True)

    class AuthoredStillAlive:
        def __init__(self, *args, **kwargs):
            self.process = SimpleNamespace(poll=lambda: None)

        def wait_event(self, event):
            raise runtime.ManagerFailure("authored startup handshake failure")

        def abort_failed_start(self):
            raise PermissionError("authored failed cleanup of own handle")

    monkeypatch.setattr(runtime, "expected_identity", lambda *a: {"version": "0.13.0"})
    monkeypatch.setattr(runtime, "checked_environment", lambda *a, **k: Path(sys.executable))
    monkeypatch.setattr(runtime, "OwnedProcess", AuthoredStillAlive)
    with pytest.raises(Exception):
        controller.start(tmp_path, {}, tmp_path, directory)
    assert isinstance(controller.child, AuthoredStillAlive), (
        "still alive own handle must remain owned"
    )
    assert controller.status()["state"] == "failed"
    receipt = json.loads((directory / "failed-start.json").read_bytes())
    assert receipt["owned_process_exited"] is False and receipt["was_started"] is True
    assert receipt["graceful"] is False


def test_recovered_exit_never_follows_an_instance_ancestor_link(tmp_path):
    outside = tmp_path / "outside"
    instance = outside / ("d" * 32)
    instance.mkdir(parents=True)
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("OS cannot create authored symlinks")
    with pytest.raises(ValueError, match="link|reparse"):
        runtime.RuntimeController.recovered_exit(alias / instance.name)
