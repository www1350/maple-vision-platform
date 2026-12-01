"""Authored controller tests, not an installed release or native Windows UI receipt."""

from __future__ import annotations

import copy
import importlib
import sqlite3
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.player_preview.manager_ui import (
    ManagerController,
    checked_plan,
    checked_status,
    confirmation_label,
    plan_description,
    workbench_url,
)


class ManagerConflict(ValueError):
    pass


class ManagerBusy(ManagerConflict):
    pass


class ManagerFailure(RuntimeError):
    pass


def release(identity: str, version: str, *, installed: bool = True) -> dict[str, Any]:
    return {
        "release_id": identity,
        "code_id": "code-" + identity,
        "same_code_as": None,
        "package": {"version": version, "name": "authored-ui-fixture"},
        "source_checkout": {"commit": "a" * 40, "tree": "b" * 40, "tracked_dirty": False},
        "installed": installed,
        "installation_state": "installed" if installed else "not_installed",
        "ready_for_user_acceptance": False,
    }


class AuthoredService:
    """No files, venv, subprocess or network; exercises only the declared UI protocol."""

    def __init__(self) -> None:
        self.a, self.b = release("a" * 64, "0.13.0"), release("b" * 64, "0.14.0", installed=False)
        self.value: dict[str, Any] = {
            "revision": 0,
            "active_release": copy.deepcopy(self.a),
            "active_workspace": {"workspace_id": "1" * 32, "data_path": "X:/authored-only/A"},
            "releases": [copy.deepcopy(self.a)],
            "retained_versions": [],
            "runtime": {
                "state": "stopped",
                "url": None,
                "instance_id": None,
                "version": None,
                "busy_jobs": [],
            },
            "operations": [],
            "ready_for_user_acceptance": False,
        }
        self.calls: list[tuple[Any, ...]] = []
        self.plans: dict[str, dict[str, Any]] = {}
        self.failure: Exception | None = None
        self.block: threading.Event | None = None
        self.entered = threading.Event()
        self.status_failure: Exception | None = None
        self.closed = False

    def status(self) -> dict[str, Any]:
        self.calls.append(("status", threading.get_ident()))
        if self.status_failure:
            raise self.status_failure
        return copy.deepcopy(self.value)

    def _plan(self, action: str, target: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("plan", action, threading.get_ident()))
        self.entered.set()
        if self.block:
            assert self.block.wait(3), "authored test did not release its worker"
        token = f"{len(self.plans) + 1:032x}"
        plan = {
            "token": token,
            "expected_revision": self.value["revision"],
            "action": action,
            "target_release": copy.deepcopy(target),
            "source_release": copy.deepcopy(self.value["active_release"]),
            "source_workspace_id": self.value["active_workspace"]["workspace_id"],
            "restore_snapshot_id": "2" * 32 if action == "switch_release" else None,
            "retained_workspace_ids": [self.value["active_workspace"]["workspace_id"]],
            "summary": "明确自制的界面协议样例，不是实际安装或跨版本验收。",
            "scope": "managed_project_owned_preview",
            "ready_for_user_acceptance": False,
        }
        self.plans[token] = plan
        return copy.deepcopy(plan)

    def plan_import(self, path: Path, *, new_installation_attempt: bool = False) -> dict[str, Any]:
        self.calls.append(("import", path, new_installation_attempt))
        target = copy.deepcopy(self.b)
        if new_installation_attempt:
            target.update(
                release_id="c" * 64,
                same_code_as=self.b["release_id"],
                integrity_state="valid",
                installation_state="not_installed",
            )
        if target["release_id"] not in {row["release_id"] for row in self.value["releases"]}:
            self.value["releases"].append(target)
            self.value["revision"] += 1
        return self._plan("install_and_switch", target)

    def plan_switch(self, identity: str) -> dict[str, Any]:
        target = next(item for item in self.value["releases"] if item["release_id"] == identity)
        return self._plan("switch_release", target)

    def plan_start(self) -> dict[str, Any]:
        return self._plan("start", self.value["active_release"])

    def plan_stop(self) -> dict[str, Any]:
        return self._plan("stop", self.value["active_release"])

    def _commit(self, action: str, token: str, revision: int) -> dict[str, Any]:
        self.calls.append(("commit", action, token, revision, threading.get_ident()))
        if revision != self.value["revision"]:
            raise ManagerConflict("authored revision conflict")
        plan = self.plans[token]
        if self.failure:
            error, self.failure = self.failure, None
            if action == "install_and_switch":
                target = next(
                    row
                    for row in self.value["releases"]
                    if row["release_id"] == plan["target_release"]["release_id"]
                )
                target["installation_state"] = "failed"
                self.value["revision"] += 1
            raise error
        self.value["revision"] += 1
        if action in {"install_and_switch", "switch_release"}:
            self.value["active_release"] = copy.deepcopy(plan["target_release"])
            self.value["active_release"].update(installed=True, installation_state="installed")
            self.value["active_workspace"] = {
                "workspace_id": "3" * 32,
                "data_path": "X:/authored-only/B",
            }
        elif action == "start":
            self.value["runtime"] = {
                "state": "running",
                "url": "http://127.0.0.1:49201/",
                "instance_id": "4" * 32,
                "version": self.value["active_release"]["package"]["version"],
                "busy_jobs": [],
            }
        elif action == "stop":
            self.value["runtime"] = {
                "state": "stopped",
                "url": None,
                "instance_id": None,
                "version": None,
                "busy_jobs": [],
            }
        self.value["last_operation"] = {"action": action, "state": "completed"}
        return self.status()

    def install_and_switch(self, token: str, expected_revision: int) -> dict[str, Any]:
        return self._commit("install_and_switch", token, expected_revision)

    def switch_release(self, token: str, expected_revision: int) -> dict[str, Any]:
        return self._commit("switch_release", token, expected_revision)

    def start(self, token: str, expected_revision: int) -> dict[str, Any]:
        return self._commit("start", token, expected_revision)

    def stop(self, token: str, expected_revision: int) -> dict[str, Any]:
        return self._commit("stop", token, expected_revision)

    def close(self) -> None:
        self.calls.append(("close",))
        assert self.value["runtime"]["state"] != "running"
        self.closed = True


def finish(controller: ManagerController, *, timeout: float = 3) -> None:
    deadline = time.monotonic() + timeout
    while controller.busy and time.monotonic() < deadline:
        controller.poll()
        if controller.busy:
            threading.Event().wait(0.002)
    assert not controller.busy, "authored controller worker did not complete"


@pytest.fixture
def managed():
    service = AuthoredService()
    opened: list[str] = []
    thread_ids: list[int] = []
    controller = ManagerController(
        service,
        open_browser=opened.append,
        on_change=lambda: thread_ids.append(threading.get_ident()),
    )
    controller.refresh()
    finish(controller)
    yield controller, service, opened, thread_ids
    if service.block:
        service.block.set()
    finish(controller)
    if not controller.tasks.closed:
        controller.tasks.close()


def test_import_plan_uses_new_actual_revision_but_never_installs_before_confirmation(managed):
    controller, service, opened, _threads = managed
    assert controller.prepare_import(Path("authored-B.zip"))
    finish(controller)
    assert controller.plan["expected_revision"] == controller.status["revision"] == 1
    assert not [row for row in service.calls if row[0] == "commit"]
    assert not opened
    assert controller.confirm()
    finish(controller)
    assert controller.status["active_release"]["package"]["version"] == "0.14.0"
    assert controller.plan is None
    assert [row[1] for row in service.calls if row[0] == "commit"] == ["install_and_switch"]
    assert controller.status["runtime"]["state"] == "stopped"
    assert not opened


def test_worker_never_calls_ui_and_serial_pending_work_keeps_main_thread_available(managed):
    controller, service, _opened, thread_ids = managed
    service.block = threading.Event()
    controller.prepare_start()
    assert service.entered.wait(1)
    assert controller.busy and controller.plan is None
    assert controller.poll() is False
    assert controller.prepare_import(Path("ignored.zip")) is False
    assert controller.confirm() is False
    assert controller.request_close() is False
    assert controller.busy
    service.block.set()
    finish(controller)
    assert set(thread_ids) == {threading.get_ident()}
    assert all(
        row[-1] != threading.get_ident() for row in service.calls if row[0] in {"status", "plan"}
    )
    assert not [row for row in service.calls if row[0] == "import"]


def test_finish_retains_a_finite_deadline_for_a_blocked_worker(managed):
    controller, service, _opened, _thread_ids = managed
    service.block = threading.Event()
    assert controller.prepare_start()
    assert service.entered.wait(1)
    with pytest.raises(AssertionError, match="worker did not complete"):
        finish(controller, timeout=0.01)
    assert controller.busy
    service.block.set()
    finish(controller)


def test_revision_change_clears_original_confirmation_without_retry(managed):
    controller, service, _opened, _threads = managed
    controller.prepare_start()
    finish(controller)
    old_plan = copy.deepcopy(controller.plan)
    service.value["revision"] += 1
    controller.confirm()
    finish(controller)
    assert controller.plan is None and "旧确认" in controller.error
    assert controller.status["runtime"]["state"] == "stopped"
    assert controller.status["revision"] == 1
    calls = [row for row in service.calls if row[0] == "commit"]
    assert len(calls) == 1 and calls[0][2:4] == (old_plan["token"], old_plan["expected_revision"])
    assert controller.confirm() is False
    assert len([row for row in service.calls if row[0] == "plan"]) == 1


def test_plan_for_changed_data_generation_cannot_be_confirmed(managed):
    controller, service, _opened, _threads = managed
    controller.prepare_start()
    finish(controller)
    controller.status["active_workspace"]["workspace_id"] = "9" * 32
    assert controller.confirm() is False
    assert controller.plan is None and "数据代际" in controller.error
    assert not [row for row in service.calls if row[0] == "commit"]


def test_explicit_selection_refresh_and_cancel_each_clear_pending_plan(managed):
    controller, service, _opened, _threads = managed
    controller.prepare_import(Path("authored-B.zip"))
    finish(controller)
    controller.select_release(service.b["release_id"])
    assert controller.plan is None
    controller.prepare_switch()
    finish(controller)
    assert controller.plan["target_release"]["release_id"] == service.b["release_id"]
    controller.cancel_plan()
    assert controller.plan is None
    controller.prepare_start()
    finish(controller)
    controller.refresh()
    assert controller.plan is None
    finish(controller)
    assert not [row for row in service.calls if row[0] == "commit"]


def test_install_failure_retains_active_version_and_requires_explicit_new_directory_retry(managed):
    controller, service, _opened, _threads = managed
    controller.prepare_import(Path("authored-B.zip"))
    finish(controller)
    service.failure = ManagerFailure("明确自制安装失败")
    controller.confirm()
    finish(controller)
    assert controller.status["active_release"]["release_id"] == service.a["release_id"]
    assert controller.plan is None and controller.can_retry_installation()
    assert [row[2] for row in service.calls if row[0] == "import"] == [False]
    assert controller.retry_installation()
    finish(controller)
    assert [row[2] for row in service.calls if row[0] == "import"] == [False, True]
    assert controller.plan["target_release"]["code_id"] == service.b["code_id"]
    assert controller.plan["target_release"]["same_code_as"] == service.b["release_id"]
    assert "不是版本升级" in plan_description(controller.plan, controller.status)
    assert "同一版本" in confirmation_label(controller.plan)
    assert len([row for row in service.calls if row[0] == "commit"]) == 1


def test_reselected_zip_for_invalid_registered_copy_requires_new_directory_plan(managed):
    controller, service, _opened, _threads = managed
    service.b.update(integrity_state="invalid", installation_state="invalid", installed=False)
    assert controller.prepare_import(Path("authored-B.zip"))
    finish(controller)
    assert controller.plan["target_release"]["integrity_state"] == "invalid"
    assert controller.can_retry_installation()
    assert "旧目录无效" in confirmation_label(controller.plan)
    assert not controller.confirm() and controller.plan is None
    assert not [row for row in service.calls if row[0] == "commit"]
    assert controller.retry_installation()
    finish(controller)
    assert controller.plan["target_release"]["integrity_state"] == "valid"
    assert controller.plan["target_release"]["same_code_as"] == service.b["release_id"]
    assert [row[2] for row in service.calls if row[0] == "import"] == [False, True]


def test_recovery_review_does_not_promise_failed_generation_can_be_restored(managed):
    controller, service, _opened, _threads = managed
    controller.prepare_import(Path("authored-B.zip"))
    finish(controller)
    controller.confirm()
    finish(controller)
    original = service.plan_switch

    def recovery(identity):
        value = original(identity)
        value.update(
            recovery_mode="restore_saved_version_preserve_failed_generation",
            preserved_failed_workspace_id=value["source_workspace_id"],
            source_generation_verified_for_copy=False,
            return_to_failed_version_ready=False,
        )
        return value

    service.plan_switch = recovery
    controller.select_release(service.a["release_id"])
    controller.prepare_switch()
    finish(controller)
    review = plan_description(controller.plan, controller.status)
    assert "故障恢复" in review and "不为其生成正常快照" in review
    assert "返回故障版本尚未就绪" in review
    assert "返回该版本后可继续查看" not in review
    assert confirmation_label(controller.plan) == "确认故障恢复到 0.13.0"
    for key, value in (
        ("source_generation_verified_for_copy", True),
        ("return_to_failed_version_ready", True),
        ("preserved_failed_workspace_id", "9" * 32),
    ):
        with pytest.raises(ValueError, match="故障代际"):
            checked_plan({**controller.plan, key: value}, controller.status)
    assert controller.confirm()
    finish(controller)
    assert controller.status["active_release"]["package"]["version"] == "0.13.0"


def test_failed_import_can_return_to_original_version_start_without_automatic_repair(managed):
    controller, service, opened, _threads = managed
    controller.prepare_import(Path("authored-B.zip"))
    finish(controller)
    service.failure = ManagerFailure("明确自制安装失败")
    controller.confirm()
    finish(controller)
    controller.prepare_start()
    finish(controller)
    assert controller.plan["target_release"]["package"]["version"] == "0.13.0"
    assert not opened
    controller.confirm()
    finish(controller)
    assert opened == ["http://127.0.0.1:49201/"]
    assert controller.status["runtime"]["version"] == "0.13.0"


def test_open_current_rechecks_owned_runtime_in_worker_before_using_cached_url(managed):
    controller, service, opened, threads = managed
    controller.prepare_start()
    finish(controller)
    controller.confirm()
    finish(controller)
    opened.clear()
    service.value["runtime"].update(state="failed", url=None)
    assert controller.status["runtime"]["state"] == "running"
    assert controller.open_current()
    assert not opened
    finish(controller)
    assert not opened and "未打开旧地址" in controller.notice
    assert service.calls[-1][0] == "status"
    assert service.calls[-1][1] != threading.get_ident()
    assert set(threads) == {threading.get_ident()}


def test_open_current_uses_refreshed_owned_url_and_drops_previous_confirmation(managed):
    controller, service, opened, _threads = managed
    controller.prepare_start()
    finish(controller)
    controller.confirm()
    finish(controller)
    opened.clear()
    controller.prepare_stop()
    finish(controller)
    assert controller.plan is not None
    service.value["runtime"]["url"] = "http://127.0.0.1:49202/"
    assert controller.open_current() and controller.plan is None
    assert not opened
    finish(controller)
    assert opened == ["http://127.0.0.1:49202/"]


def test_close_running_manager_requires_explicit_normal_stop_and_waits_for_it(managed):
    controller, service, _opened, _threads = managed
    controller.prepare_start()
    finish(controller)
    controller.confirm()
    finish(controller)
    assert controller.request_close()
    finish(controller)
    assert controller.plan["action"] == "stop"
    assert "停止并关闭" in confirmation_label(controller.plan, closing=True)
    assert not service.closed and not controller.closed
    controller.confirm()
    finish(controller)
    assert controller.closed and service.closed
    assert service.value["runtime"]["state"] == "stopped"
    assert [row[1] for row in service.calls if row[0] == "commit"] == ["start", "stop"]


def test_failed_stop_keeps_window_and_process_state_without_force_or_retry(managed):
    controller, service, _opened, _threads = managed
    controller.prepare_start()
    finish(controller)
    controller.confirm()
    finish(controller)
    controller.request_close()
    finish(controller)
    service.failure = ManagerBusy("明确自制任务尚未结束")
    controller.confirm()
    finish(controller)
    assert not controller.closed and not service.closed
    assert controller.status["runtime"]["state"] == "running"
    assert controller.plan is None and "未结束" in controller.error
    assert [row[1] for row in service.calls if row[0] == "commit"] == ["start", "stop"]


def test_unowned_process_never_gets_closed_or_a_borrowed_browser_url(managed):
    controller, service, opened, _threads = managed
    service.value["runtime"].update(state="unowned_pending", url="http://127.0.0.1:8765/")
    controller.refresh()
    finish(controller)
    assert controller.request_close() is False
    assert controller.open_current() is False
    assert not opened and not service.closed
    assert "不会强制关闭" in controller.notice


@pytest.mark.parametrize(
    "address",
    [
        "https://127.0.0.1:49201/",
        "http://example.com/",
        "http://127.0.0.1:49201/private",
        "http://127.0.0.1:49201/?token=x",
        "http://user@127.0.0.1:49201/",
        "http://127.0.0.1:invalid/",
    ],
)
def test_runtime_url_requires_exact_local_owned_endpoint(address):
    service = AuthoredService()
    value = service.status()
    value["runtime"].update(state="running", version="0.13.0", url=address)
    with pytest.raises(ValueError):
        checked_status(value)


def test_runtime_version_mismatch_is_not_presented_as_verified_running():
    value = AuthoredService().status()
    value["runtime"].update(state="running", version="0.14.0", url="http://127.0.0.1:49201/")
    with pytest.raises(ValueError, match="版本"):
        workbench_url(value)


def test_failed_refresh_disables_confirmation_and_preserves_readonly_last_state(managed):
    controller, service, _opened, _threads = managed
    controller.prepare_start()
    finish(controller)
    service.status_failure = OSError("明确自制状态读取失败")
    controller.refresh()
    finish(controller)
    assert controller.status["active_release"]["package"]["version"] == "0.13.0"
    assert not controller.status_current and controller.plan is None
    assert not controller.confirm()
    assert not controller.prepare_start()
    assert not controller.open_current()


def test_status_and_plan_are_detached_from_service_owned_mutable_values(managed):
    controller, service, _opened, _threads = managed
    controller.prepare_start()
    finish(controller)
    service.value["active_release"]["package"]["version"] = "0.99.0"
    next(iter(service.plans.values()))["target_release"]["package"]["version"] = "0.99.0"
    assert controller.status["active_release"]["package"]["version"] == "0.13.0"
    assert controller.plan["target_release"]["package"]["version"] == "0.13.0"


def test_plan_description_names_real_selected_snapshot_and_retained_generation(managed):
    controller, service, _opened, _threads = managed
    controller.prepare_import(Path("authored-B.zip"))
    finish(controller)
    controller.select_release(service.b["release_id"])
    controller.prepare_switch()
    finish(controller)
    description = plan_description(controller.plan, controller.status)
    for expected in (
        "0.13.0 → 0.14.0",
        "222222222222",
        "111111111111",
        "X:/authored-only/A",
        "新版本增加的记录",
        "不会恢复旧任务",
    ):
        assert expected in description
    assert "明确自制" in description


def test_no_plan_can_claim_user_acceptance_or_use_forged_confirmation_identity(managed):
    controller, _service, _opened, _threads = managed
    controller.prepare_start()
    finish(controller)
    for key, value in (
        ("token", "bad"),
        ("expected_revision", True),
        ("ready_for_user_acceptance", True),
    ):
        invalid = {**controller.plan, key: value}
        with pytest.raises(ValueError):
            checked_plan(invalid, controller.status)


def test_broken_runtime_shape_is_readable_validation_error():
    value = AuthoredService().status()
    value["runtime"] = None
    with pytest.raises(ValueError, match="状态不完整"):
        checked_status(value)


def test_uncommitted_owned_candidate_is_normally_stopped_before_closing(managed):
    controller, service, _opened, _threads = managed
    service.value["runtime"].update(state="failed", can_stop=True, version="0.14.0")
    controller.refresh()
    finish(controller)
    assert controller.request_close()
    finish(controller)
    assert controller.plan["action"] == "stop"
    assert not service.closed
    controller.confirm()
    finish(controller)
    assert controller.closed and service.closed
    assert service.value["runtime"]["state"] == "stopped"


def test_changed_release_does_not_block_normal_stop_of_existing_owned_child(managed):
    controller, service, _opened, _threads = managed
    service.value["active_release"].update(integrity_state="invalid", installation_state="invalid")
    service.value["runtime"].update(state="failed", can_stop=True, version="0.13.0")
    controller.refresh()
    finish(controller)
    assert controller.prepare_stop()
    finish(controller)
    assert confirmation_label(controller.plan) == "确认正常停止"
    assert controller.confirm()
    finish(controller)
    assert service.value["runtime"]["state"] == "stopped"


@pytest.mark.parametrize("changed", [False, True])
def test_manager_entry_verifies_complete_bundle_before_loading_ui(monkeypatch, changed):
    from scripts.player_preview import manage

    errors, calls = [], []
    monkeypatch.setattr(manage, "runtime_supported", lambda: True)
    monkeypatch.setattr(manage, "startup_error", errors.append)

    def verify(path):
        calls.append(path)
        if changed:
            raise ValueError("安装包字节已变化")
        return {"package": {"version": "0.13.0"}}

    def unexpected_tk():
        pytest.fail("manager UI opened before its complete-container contract was verified")

    monkeypatch.setitem(
        sys.modules,
        "preview_common",
        SimpleNamespace(VERSION_MANAGER_CONTRACT={"schema_version": 1}, verify_bundle=verify),
    )
    monkeypatch.setitem(sys.modules, "tkinter", SimpleNamespace(Tk=unexpected_tk))
    assert manage.main([]) == 1
    assert len(calls) == 1 and len(errors) == 1
    assert ("字节已变化" if changed else "没有独立版本管理器合同") in errors[0]


def test_real_manager_dto_and_thread_ownership_without_install_or_native_claim(
    tmp_path, monkeypatch
):
    helpers = Path(__file__).parents[1] / "scripts/player_preview"
    monkeypatch.syspath_prepend(str(helpers))
    manager_module = importlib.import_module("version_manager")
    service = manager_module.VersionManager(tmp_path / "actual-manager-readonly")
    controller = ManagerController(service)
    try:
        controller.refresh()
        finish(controller)
        assert controller.status_current and controller.status["active_release"] is None
        original = Path(__file__).parent / "fixtures/releases/MapleVision-0.13.0-A.zip"
        controller.prepare_import(original)
        # This is a real immutable ZIP/manifest inspection.  A loaded Windows
        # CI runner can take longer than the authored in-memory controller's
        # three-second bound, while the production UI remains responsive.
        finish(controller, timeout=15)
        assert not controller.error
        assert controller.plan["target_release"]["package"]["version"] == "0.13.0"
        assert controller.status["active_release"] is None
        assert controller.status["runtime"]["state"] == "stopped"
        assert all(
            item["installation_state"] == "not_installed" for item in controller.status["releases"]
        )
        assert not list(service.root.rglob(".venv"))
        assert controller.plan["expected_revision"] == controller.status["revision"]
    finally:
        finish(controller)
        controller.request_close()
        finish(controller)
        assert controller.closed


def test_native_workspace_oracle_compares_raw_business_rows_not_coordination_bytes(tmp_path):
    from contextlib import closing

    from scripts.verify_player_version_manager_native import workspace_identity

    source = tmp_path / "authored-oracle-only"
    source.mkdir()
    path = source / "authored.sqlite"
    with closing(sqlite3.connect(path)) as database:
        database.execute("CREATE TABLE saved (id INTEGER PRIMARY KEY, value TEXT, payload BLOB)")
        database.execute("INSERT INTO saved VALUES (1, ?, ?)", ('{ "kept": true }\n', b"exact"))
        database.execute("PRAGMA user_version=2")
        database.commit()
    before = workspace_identity(source)
    raw_before = path.read_bytes()
    with closing(sqlite3.connect(path)) as database:
        database.execute("PRAGMA journal_mode=WAL")
    assert path.read_bytes() != raw_before
    assert workspace_identity(source) == before
    with closing(sqlite3.connect(path)) as database:
        database.execute("UPDATE saved SET value=?", ('{"kept":true}',))
        database.commit()
    assert workspace_identity(source) != before
