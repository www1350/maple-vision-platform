"""Managed shutdown with held authored Futures, not native installation evidence."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from test_player_manager_runtime import fake_application, managed
from test_player_version_manager import (
    AuthoredRuntime,
    authored_release,
    confirm,
    install,
    manager_module,
    runtime_module,
)


@contextmanager
def held_practice(*, state="running"):
    """Keep a real worker alive after stop; the work is an explicit stand-in."""
    entered, release, stop = threading.Event(), threading.Event(), threading.Event()

    def work():
        entered.set()
        assert release.wait(5), "test did not release the held authored job"

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(work)
        assert entered.wait(2)

        class Practice:
            close_calls = 0

            def busy_jobs(self):
                if future.done():
                    return []
                return [
                    {
                        "id": "authored-practice",
                        "state": "stop_requested" if stop.is_set() else state,
                    }
                ]

            def close(self):
                self.close_calls += 1
                stop.set()
                return {"closed": future.done(), "job_running": not future.done()}

        service = Practice()
        try:
            yield service, future, release, stop
        finally:
            release.set()
            future.result(timeout=2)


@pytest.mark.parametrize("state", ["running", "finalizing"])
def test_held_practice_prevents_shutdown_and_early_graceful_receipt(tmp_path, state):
    app, _ = fake_application(tmp_path)
    with held_practice(state=state) as (practice, future, release, stop):
        app.state.owned_desktop_practice = practice
        gate = managed.AdmissionGate(app)
        gate.active = True
        server = SimpleNamespace(should_exit=False)
        status = asyncio.run(gate.control("status", server))
        assert status["busy_jobs"] == [{"id": "authored-practice", "state": state}]
        answer = asyncio.run(gate.control("shutdown", server))
        assert answer["state"] == "busy" and answer["shutdown_requested"] is False
        assert gate.active and not server.should_exit and practice.close_calls == 0

        # A stop request must not substitute for the actual Future returning.
        gate.draining = True
        ending = gate.exit_status(parent_disconnected=False)
        assert stop.is_set() and not future.done()
        assert ending["graceful"] is False
        assert ending["owned_desktop_practice_close"] == {
            "present": True,
            "closed": False,
            "job_running": True,
        }
        assert gate.busy_jobs() == [{"id": "authored-practice", "state": "stop_requested"}]
        release.set()
        future.result(timeout=2)
        assert gate.busy_jobs() == []
        ended = gate.exit_status(parent_disconnected=False)
        assert ended["graceful"] is True
        assert ended["owned_desktop_practice_close"] == {
            "present": True,
            "closed": True,
            "job_running": False,
        }


def test_parent_disconnect_requests_practice_stop_then_waits_for_real_job_return(tmp_path):
    app, _ = fake_application(tmp_path)
    with held_practice() as (practice, future, release, stop):
        app.state.owned_desktop_practice = practice
        gate = managed.AdmissionGate(app)
        gate.active = True
        server = SimpleNamespace(should_exit=False)

        async def scenario():
            waiting = asyncio.create_task(gate.parent_disconnected(server))
            try:
                await asyncio.sleep(0.02)
                assert stop.is_set() and practice.close_calls == 1
                assert not gate.active and gate.draining and not server.should_exit
                assert not future.done() and not waiting.done()
                release.set()
                await asyncio.wait_for(waiting, timeout=2)
            finally:
                release.set()
                await asyncio.wait_for(waiting, timeout=2)

        asyncio.run(scenario())
        assert future.done() and server.should_exit
        assert gate.exit_status(parent_disconnected=True)["graceful"] is False


@pytest.mark.parametrize(
    "result",
    [None, {}, {"closed": "yes", "job_running": False}, {"closed": True, "job_running": 0}],
)
def test_unknown_practice_close_cannot_qualify_a_graceful_exit(tmp_path, result):
    app, _ = fake_application(tmp_path)
    app.state.owned_desktop_practice = SimpleNamespace(busy_jobs=lambda: [], close=lambda: result)
    gate = managed.AdmissionGate(app)
    gate.draining = True
    ended = gate.exit_status(parent_disconnected=False)
    assert ended["graceful"] is False
    assert ended["owned_desktop_practice_close"] == {
        "present": True,
        "closed": False,
        "job_running": None,
        "error_type": "ValueError",
    }


def test_practice_close_error_is_retained_without_a_graceful_exit(tmp_path):
    def fail():
        raise OSError("authored stop path failure")

    app, _ = fake_application(tmp_path)
    app.state.owned_desktop_practice = SimpleNamespace(busy_jobs=lambda: [], close=fail)
    gate = managed.AdmissionGate(app)
    gate.draining = True
    ended = gate.exit_status(parent_disconnected=False)
    assert ended["graceful"] is False
    assert ended["owned_desktop_practice_close"]["error_type"] == "OSError"


@pytest.mark.parametrize(
    "inventory",
    [None, {}, [{"id": "x", "state": "running"}] * 2, [{"id": "x"}], [{"id": "x", "state": False}]],
)
def test_invalid_practice_inventory_refuses_shutdown(tmp_path, inventory):
    app, _ = fake_application(tmp_path)
    app.state.owned_desktop_practice = SimpleNamespace(busy_jobs=lambda: inventory)
    gate = managed.AdmissionGate(app)
    gate.active = True
    server = SimpleNamespace(should_exit=False)
    with pytest.raises(ValueError, match="practice.*inventory"):
        asyncio.run(gate.control("shutdown", server))
    assert gate.active and not gate.draining and not server.should_exit


def test_old_a_without_practice_service_still_has_normal_idle_exit(tmp_path):
    app, _ = fake_application(tmp_path)
    gate = managed.AdmissionGate(app)
    gate.active = True
    server = SimpleNamespace(should_exit=False)
    assert asyncio.run(gate.control("shutdown", server))["shutdown_requested"] is True
    ended = gate.exit_status(parent_disconnected=False)
    assert ended["graceful"] is True
    assert ended["owned_desktop_practice_close"] == {
        "present": False,
        "closed": True,
        "job_running": False,
    }


def test_practice_busy_gate_prevents_version_snapshot_and_restart(tmp_path, monkeypatch):
    """Actual manager/storage orchestration; release process effects are authored."""

    class GateRuntime(AuthoredRuntime):
        gate = None

        def stop(self):
            if self.gate is not None:
                answer = asyncio.run(
                    self.gate.control("shutdown", SimpleNamespace(should_exit=False))
                )
                if answer["state"] == "busy":
                    raise runtime_module.ManagerBusy("authored bridge retained actual busy job")
                if not self.gate.exit_status(parent_disconnected=False)["graceful"]:
                    raise runtime_module.ManagerFailure("actual gate did not prove idle shutdown")
            return super().stop()

    monkeypatch.setattr(manager_module, "RuntimeController", GateRuntime)
    service = manager_module.VersionManager(tmp_path / "manager")
    try:
        install(service, authored_release(tmp_path, "a", "0.13.0"))
        confirm(service, "start")
        active = service.storage.state()
        app, _ = fake_application(tmp_path)
        with held_practice() as (practice, _future, _release, _stop):
            app.state.owned_desktop_practice = practice
            gate = managed.AdmissionGate(app)
            gate.active = True
            service.runtime.gate = gate
            calls = list(service.runtime.calls)
            plan = service.plan_import(authored_release(tmp_path, "b", "0.14.0"))
            with pytest.raises(runtime_module.ManagerBusy):
                confirm(service, "install_and_switch", plan)
            assert service.storage.state() == active
            assert service.storage.list_snapshots() == []
            # Preparing a candidate installation is permitted before stopping
            # A. No stop, migration or new process may follow the busy gate.
            assert service.runtime.calls == [*calls, ("install", "0.14.0")]
            assert service.runtime.child is not None and gate.active
    finally:
        service.runtime.gate = None
        if service.runtime.child is not None:
            confirm(service, "stop")
        service.close()
