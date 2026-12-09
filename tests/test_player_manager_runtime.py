"""Authored manager protocol checks; these are not native installation receipts."""

import asyncio
import importlib
import io
import json
import queue
import sqlite3
import subprocess
import sys
import threading
import time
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


@contextmanager
def blocked_observation(root):
    from PIL import Image

    from maple_vision.desktop_observation_series import ObservationSeriesConfig
    from maple_vision.desktop_observation_workbench import DesktopObservationWorkbench
    from maple_vision.desktop_window import WindowIdentity

    now = [1_000_000_000]
    captures = [0]
    entered, release = threading.Event(), threading.Event()
    identity = WindowIdentity(51, 52, 53, 54, "Authored", "Lifecycle fixture", (0, 0, 64, 48), 96)

    def wait(seconds):
        now[0] += round(seconds * 1_000_000_000)
        time.sleep(0)

    def capture(selected):
        assert selected == identity
        captures[0] += 1
        if captures[0] > 1:
            entered.set()
            assert release.wait(5), "test did not release its bounded capture stand-in"
        wait(0.001)
        return Image.new("RGB", (64, 48), "#123456")

    backend = SimpleNamespace(
        list_windows=lambda: (identity,),
        describe=lambda handle: identity if handle == identity.handle else None,
        foreground_handle=lambda: identity.handle,
        capture=capture,
    )
    service = DesktopObservationWorkbench(
        root,
        backend_factory=lambda: backend,
        clock=lambda: now[0],
        wait=wait,
        config=ObservationSeriesConfig(
            max_frames=1, max_duration_ms=1000, interval_ms=10, max_bytes=5 * 1024 * 1024
        ),
    )
    try:
        token = service.list_windows()["windows"][0]["selection_token"]
        pending = service.preview(token)
        service._worker.join(5)
        approved = service.preview_detail(pending["id"])
        assert approved["state"] == "ready" and captures == [1]
        job = service.start(
            approved["id"], confirmation_token=approved["confirmation_token"], confirmed=True
        )
        assert entered.wait(2)
        yield service, job["id"], release
    finally:
        release.set()
        service.close()
        service._worker.join(5)
        assert not service._worker.is_alive()
        if service._reaper is not None:
            service._reaper.join(5)


def test_actual_observation_worker_blocks_managed_shutdown_and_early_graceful_receipt(tmp_path):
    app, _ = fake_application(tmp_path)
    with blocked_observation(tmp_path / "observation") as (service, identity, release):
        app.state.desktop_observations = service
        gate = managed.AdmissionGate(app)
        gate.active = True
        server = SimpleNamespace(should_exit=False)
        status = asyncio.run(gate.control("status", server))
        assert status["busy_jobs"] == [{"id": identity, "state": "running"}]
        answer = asyncio.run(gate.control("shutdown", server))
        assert answer["state"] == "busy" and answer["shutdown_requested"] is False
        assert gate.active is True and not server.should_exit
        assert service.detail(identity)["terminal"] is False
        # Even if HTTP serving ended after admission closed, the original held
        # worker must prevent a normal-exit receipt while capture is unresolved.
        gate.draining = True
        incomplete_exit = gate.exit_status(parent_disconnected=False)
        assert incomplete_exit["graceful"] is False
        assert incomplete_exit["observation_service_close"]["closed"] is False
        assert incomplete_exit["observation_service_close"]["worker_alive"] is True
        release.set()
        service._worker.join(5)
        assert not service._worker.is_alive()
        if service._reaper is not None:
            service._reaper.join(5)
        assert gate.busy_jobs() == []
        complete_exit = gate.exit_status(parent_disconnected=False)
        assert complete_exit["graceful"] is True
        assert complete_exit["observation_service_close"]["closed"] is True
        assert complete_exit["observation_service_close"]["worker_alive"] is False


def test_parent_pipe_loss_waits_for_actual_observation_worker_without_replaying_it(tmp_path):
    app, _ = fake_application(tmp_path)
    with blocked_observation(tmp_path / "observation") as (service, _identity, release):
        app.state.desktop_observations = service
        gate = managed.AdmissionGate(app)
        gate.active = True
        server = SimpleNamespace(should_exit=False)

        async def scenario():
            waiting = asyncio.create_task(gate.parent_disconnected(server))
            await asyncio.sleep(0.02)
            assert not gate.active and gate.draining and not server.should_exit
            release.set()
            await asyncio.wait_for(waiting, timeout=2)

        asyncio.run(scenario())
        assert server.should_exit and not service._worker.is_alive()
        assert gate.exit_status(parent_disconnected=True)["graceful"] is False


def test_unknown_observation_close_cannot_qualify_a_graceful_exit(tmp_path):
    app, _ = fake_application(tmp_path)
    app.state.desktop_observations = SimpleNamespace(
        busy_jobs=lambda: [], close=lambda: {"closed": "yes", "worker_alive": False}
    )
    gate = managed.AdmissionGate(app)
    gate.draining = True
    result = gate.exit_status(parent_disconnected=False)
    assert result["graceful"] is False
    assert result["observation_service_close"]["closed"] is False
    assert result["observation_service_close"]["worker_alive"] is None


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
    monkeypatch.setattr(runtime, "checked_program_ownership", lambda *a: None)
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


def test_actual_isolated_owned_child_cannot_create_uninventoried_import_bytecode(tmp_path):
    """Exercise Python's real -I/-B behavior, not an argv-only assertion."""
    module = tmp_path / "authored_late_import.py"
    module.write_text("value = 'authored import completed'\n", encoding="utf-8")
    runner = tmp_path / "authored_probe.py"
    runner.write_text(
        "import json, pathlib, sys\n"
        "configuration = json.loads(sys.stdin.readline())\n"
        "sys.path.insert(0, str(pathlib.Path(__file__).parent))\n"
        "import authored_late_import\n"
        "print(json.dumps({'event': 'probe', 'token': configuration['token'], "
        "'value': authored_late_import.value, 'isolated': sys.flags.isolated, "
        "'dont_write_bytecode': sys.dont_write_bytecode}), flush=True)\n",
        encoding="utf-8",
    )
    child = runtime.OwnedProcess(Path(sys.executable), runner, {}, tmp_path, timeout=5)
    try:
        result = child.wait_event("probe")
        assert child.process.wait(timeout=5) == 0
        assert result["value"] == "authored import completed"
        assert result["isolated"] == 1
        assert result["dont_write_bytecode"] is True
        assert not (tmp_path / "__pycache__").exists()
    finally:
        if child.process.poll() is None:
            child.abort_failed_start()
        else:
            child.finish()


@pytest.mark.parametrize("failure", [None, "pip", "ownership_seal"])
def test_installation_ownership_is_claimed_before_creation_and_sealed_after_probe(
    tmp_path, monkeypatch, failure
):
    bundle, release = bundle_fixture(tmp_path, monkeypatch)
    release["scope"] = "authored_manager_fixture"
    controller = runtime.RuntimeController(tmp_path / "runtime")
    operation = controller.root / "operations" / ("a" * 32) / "install"
    operation.mkdir(parents=True)
    calls = []
    identity = {"version": "0.13.0", "authored_not_executed": True}

    def claim(location, registered, *, operation_id):
        assert location == bundle and registered is release
        assert not (bundle / ".venv").exists()
        assert not (bundle / "installation.json").exists()
        assert operation_id == "a" * 32
        calls.append("claim")
        return {"authored_claim": True}

    def command(argv, **kwargs):
        calls.append("command")
        python = runtime.environment_python(bundle)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_bytes(b"authored non-executable interpreter")
        if failure == "pip" and "pip" in argv:
            raise subprocess.CalledProcessError(1, argv)

    def probe(*args, **kwargs):
        assert calls[0] == "claim"
        calls.append("probe")
        return {"identity": identity}

    def seal(location, registered, saved_claim, actual_identity):
        assert calls[-1] == "probe"
        assert saved_claim == {"authored_claim": True}
        assert actual_identity is identity
        receipt = json.loads((bundle / "installation.json").read_bytes())
        assert receipt["installed_identity"] == identity and receipt["installed"] is True
        calls.append("seal")
        if failure == "ownership_seal":
            raise OSError("authored ownership publication failure")
        return {"authored_inventory": True}

    monkeypatch.setattr(runtime, "pinned_dependencies", lambda *a: ["pillow==1.0"])
    monkeypatch.setattr(runtime, "begin_installation_ownership", claim)
    monkeypatch.setattr(runtime, "complete_installation_ownership", seal)
    monkeypatch.setattr(runtime.subprocess, "run", command)
    monkeypatch.setattr(controller, "_once", probe)
    if failure is None:
        result = controller.install(bundle, release, operation)
        assert result["installed_identity"] == identity
        assert calls[0] == "claim" and calls[-2:] == ["probe", "seal"]
        assert runtime.installation_state(bundle, release) == "installed"
    else:
        with pytest.raises((OSError, subprocess.CalledProcessError)):
            controller.install(bundle, release, operation)
        assert runtime.installation_state(bundle, release) == "failed"
        if failure == "pip":
            assert "probe" not in calls and "seal" not in calls
        previous = list(calls)
        with pytest.raises(runtime.ManagerConflict, match="previous environment"):
            controller.install(bundle, release, operation)
        assert calls == previous
        assert (bundle / "manager-install-failure.json").is_file()


def test_existing_legacy_installation_is_not_given_a_fresh_deletion_claim(tmp_path, monkeypatch):
    bundle, release = bundle_fixture(tmp_path, monkeypatch)
    python = runtime.environment_python(bundle)
    python.parent.mkdir(parents=True)
    python.write_bytes(b"authored legacy interpreter; never executed")
    (bundle / "installation.json").write_bytes(runtime.canonical({"installed": True, **release}))
    controller = runtime.RuntimeController(tmp_path / "runtime")
    operation = controller.root / "operations" / ("b" * 32) / "install"
    operation.mkdir(parents=True)
    monkeypatch.setattr(controller, "_once", lambda *a, **k: {"identity": {"legacy": True}})
    monkeypatch.setattr(runtime, "program_status", lambda *a: {"state": "unsupported"})
    monkeypatch.setattr(
        runtime, "begin_installation_ownership", lambda *a, **k: pytest.fail("no new claim")
    )
    monkeypatch.setattr(
        runtime, "complete_installation_ownership", lambda *a, **k: pytest.fail("no new inventory")
    )
    assert controller.install(bundle, release, operation) == {"identity": {"legacy": True}}
    assert not (bundle / "program-installation-claim.json").exists()


@pytest.mark.parametrize("state", ["removed", "partial", "unknown", "invalid"])
def test_maintenance_blocked_environment_cannot_execute_even_with_interpreter_remaining(
    tmp_path, monkeypatch, state
):
    bundle, release = bundle_fixture(tmp_path, monkeypatch)
    python = runtime.environment_python(bundle)
    python.parent.mkdir(parents=True)
    python.write_bytes(b"authored remaining interpreter; must never execute")
    (bundle / "installation.json").write_bytes(runtime.canonical({"installed": True, **release}))
    controller = runtime.RuntimeController(tmp_path / "runtime")
    operation = controller.root / "operations" / ("b" * 32) / "install"
    operation.mkdir(parents=True)
    monkeypatch.setattr(runtime, "program_status", lambda *a: {"state": state})
    monkeypatch.setattr(runtime, "OwnedProcess", lambda *a, **k: pytest.fail("must not spawn"))
    for action in (
        lambda: controller.install(bundle, release, operation),
        lambda: controller.migrate(bundle, release, tmp_path, operation),
        lambda: controller.start(bundle, release, tmp_path, operation),
    ):
        with pytest.raises(runtime.ManagerConflict, match="不能执行"):
            action()


@pytest.mark.parametrize(
    "marker",
    [
        "program-installation-claim.json",
        "program-ownership.json",
        "program-maintenance.sqlite",
        "program-maintenance.lock",
        "program-removals",
    ],
)
def test_incomplete_maintenance_marker_cannot_use_the_legacy_execution_exception(
    tmp_path, monkeypatch, marker
):
    path = tmp_path / marker
    if marker == "program-removals":
        path.mkdir()
    else:
        path.write_bytes(b"{}")
    monkeypatch.setattr(runtime, "program_status", lambda *a: {"state": "unsupported"})
    with pytest.raises(runtime.ManagerConflict, match="不能执行"):
        runtime.checked_program_ownership(tmp_path, {})
