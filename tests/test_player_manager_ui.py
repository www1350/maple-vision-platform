"""Authored controller tests, not an installed release or native Windows UI receipt."""

from __future__ import annotations

import copy
import gc
import importlib
import sqlite3
import sys
import threading
import time
import weakref
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.player_preview.manager_ui import (
    ManagerController,
    VersionManagerWindow,
    _fit_window_frame,
    checked_plan,
    checked_status,
    confirmation_label,
    idle_description,
    maintenance_description,
    plan_description,
    program_state_label,
    workbench_url,
)


@pytest.mark.parametrize(
    ("frame", "client", "work", "expected"),
    [
        # A 964x678 client fits; move its decorated frame above a taskbar.
        ((42, 51, 1022, 768), (50, 82, 1014, 760), (0, 0, 1024, 728), (42, 11, 1022, 728)),
        # Work areas can exclude a top or left taskbar, not just the bottom edge.
        ((20, 0, 1000, 717), (28, 31, 992, 709), (0, 40, 1024, 768), (20, 40, 1000, 757)),
        ((0, 0, 980, 717), (8, 31, 972, 709), (48, 0, 1024, 768), (48, 0, 1024, 717)),
        # Negative monitor coordinates are absolute desktop coordinates.
        (
            (-1000, 100, -20, 817),
            (-992, 131, -28, 809),
            (-1280, 0, 0, 984),
            (-1000, 100, -20, 817),
        ),
        ((-200, 100, 780, 817), (-192, 131, 772, 809), (-1280, 0, 0, 984), (-980, 100, 0, 817)),
        (
            (100, -1100, 1080, -383),
            (108, -1069, 1072, -391),
            (0, -1024, 1280, -40),
            (100, -1024, 1080, -307),
        ),
        # Larger real non-client extents must be measured, not assumed to be 16x39.
        ((200, 70, 1312, 928), (216, 132, 1296, 912), (0, 0, 1280, 900), (168, 42, 1280, 900)),
        # Shrinking is permitted only down to the existing readable client minimum.
        ((42, 51, 1022, 768), (50, 82, 1014, 760), (10, 20, 866, 659), (10, 20, 866, 659)),
    ],
)
def test_initial_frame_fits_actual_work_area_without_discarding_readable_client(
    frame, client, work, expected
):
    actual = _fit_window_frame(frame, client, work, (840, 600))
    assert actual == expected
    assert work[0] <= actual[0] < actual[2] <= work[2]
    assert work[1] <= actual[1] < actual[3] <= work[3]
    border = (
        frame[2] - frame[0] - client[2] + client[0],
        frame[3] - frame[1] - client[3] + client[1],
    )
    assert actual[2] - actual[0] - border[0] >= 840
    assert actual[3] - actual[1] - border[1] >= 600
    if frame[2] - frame[0] <= work[2] - work[0] and frame[3] - frame[1] <= work[3] - work[1]:
        assert (actual[2] - actual[0], actual[3] - actual[1]) == (
            frame[2] - frame[0],
            frame[3] - frame[1],
        )


@pytest.mark.parametrize("work", [(0, 0, 855, 728), (0, 0, 1024, 638)])
def test_initial_frame_rejects_work_area_that_cannot_keep_the_readable_minimum(work):
    with pytest.raises(ValueError, match="工作区不足"):
        _fit_window_frame((42, 51, 1022, 768), (50, 82, 1014, 760), work, (840, 600))


@pytest.mark.parametrize(
    ("frame", "client", "work"),
    [
        ((0, 0, 0, 700), (8, 31, 972, 709), (0, 0, 1024, 728)),
        ((0, 0, 980, 717), (-1, 31, 972, 709), (0, 0, 1024, 728)),
        ((0, 0, 980, 717), (8, 31, 972, 709), (0, 0, 1024, False)),
    ],
)
def test_initial_frame_rejects_unverified_or_incompatible_coordinate_spaces(frame, client, work):
    with pytest.raises(ValueError, match="无法核实"):
        _fit_window_frame(frame, client, work, (840, 600))


def test_first_map_ignores_child_events_and_releases_its_callback_after_one_placement(monkeypatch):
    window = VersionManagerWindow.__new__(VersionManagerWindow)
    window.root = Mock()
    window._disposed = False
    window._placement_attempted = False
    window._placement_map_binding = "authored-map-command"
    placement = Mock()
    monkeypatch.setattr("scripts.player_preview.manager_ui._place_windows_window", placement)
    window._position_first_map(SimpleNamespace(widget=object()))
    placement.assert_not_called()
    window.root.unbind.assert_not_called()
    window._position_first_map(SimpleNamespace(widget=window.root))
    placement.assert_called_once_with(window.root)
    window.root.unbind.assert_called_once_with("<Map>", "authored-map-command")
    window._position_first_map(SimpleNamespace(widget=window.root))
    assert placement.call_count == 1
    window._disposed = True
    window._placement_attempted = False
    window._position_first_map(SimpleNamespace(widget=window.root))
    assert placement.call_count == 1


def test_first_map_failure_releases_callback_and_does_not_retry(monkeypatch):
    window = VersionManagerWindow.__new__(VersionManagerWindow)
    window.root, window.controller, window.render = Mock(), Mock(), Mock()
    window._disposed = window._placement_attempted = False
    window._placement_map_binding = "failed-map-command"
    failure = ValueError("当前显示器工作区不足。")
    placement = Mock(side_effect=failure)
    message = Mock()
    monkeypatch.setattr("scripts.player_preview.manager_ui._place_windows_window", placement)
    monkeypatch.setattr("tkinter.messagebox.showerror", message)
    window._position_first_map(SimpleNamespace(widget=window.root))
    window.root.unbind.assert_called_once_with("<Map>", "failed-map-command")
    window.controller._fail.assert_called_once_with(failure)
    assert str(failure) in window._placement_error
    window.render.assert_called_once_with()
    message.assert_called_once_with(
        "无法完整显示版本管理器", window._placement_error, parent=window.root
    )
    window._position_first_map(SimpleNamespace(widget=window.root))
    assert placement.call_count == 1 and window._placement_map_binding is None


def test_construction_failure_removes_pending_first_map_callback():
    class FailedBuild(VersionManagerWindow):
        def _build(self):
            self._placement_map_binding = self.root.bind("<Map>", self._position_first_map)
            raise ValueError("authored constructor failure after binding")

    root = Mock()
    root.bind.return_value = "construction-map-command"
    with pytest.raises(ValueError, match="authored constructor failure"):
        FailedBuild(root, Mock())
    root.unbind.assert_called_once_with("<Map>", "construction-map-command")
    root.after.assert_not_called()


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
            "source_workspace_id": (self.value["active_workspace"] or {}).get("workspace_id"),
            "restore_snapshot_id": "2" * 32 if action == "switch_release" else None,
            "retained_workspace_ids": [self.value["active_workspace"]["workspace_id"]]
            if self.value["active_workspace"]
            else [],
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


class AuthoredMaintenanceService(AuthoredService):
    """Maintenance DTO-only fixture; never deletes a real program or user data."""

    def __init__(self) -> None:
        super().__init__()
        self.b = release("b" * 64, "0.15.0")
        self.b.update(
            can_remove_program=True,
            remove_program_reason="可信安装时清单已核验。",
            can_reinstall=True,
            reinstall_reason="存在同代码正常快照。",
            program_ownership={
                "state": "installed",
                "program_root": "X:/自制 界面样例/B/.venv",
                "remaining_files": 8,
                "remaining_bytes": 160,
                "removed_files": 0,
                "unknown_files": 0,
                "scope": "installed_environment_only",
                "inventory_sha256": "e" * 64,
                "ready_for_user_acceptance": False,
            },
        )
        self.a.update(
            can_remove_program=False,
            remove_program_reason="旧安装没有可信清单，不能自动移除。",
            can_reinstall=False,
            reinstall_reason="尚无同代码正常快照。",
            program_ownership={"state": "unsupported"},
        )
        self.value.update(
            active_release=copy.deepcopy(self.b),
            releases=[copy.deepcopy(self.a), copy.deepcopy(self.b)],
        )
        self.saved_workspace = copy.deepcopy(self.value["active_workspace"])
        self.partial = False

    def plan_remove_program(self, identity: str) -> dict[str, Any]:
        target = next(row for row in self.value["releases"] if row["release_id"] == identity)
        plan = self._plan("remove_program", target)
        ownership = target["program_ownership"]
        active = (self.value["active_release"] or {}).get("release_id") == identity
        plan.update(
            program_removal={
                "program_root": ownership["program_root"],
                "remaining_files": ownership["remaining_files"],
                "remaining_bytes": ownership["remaining_bytes"],
                "inventory_sha256": ownership["inventory_sha256"],
                "state_sha256": "f" * 64,
                "removal_revision": 0,
                "plan_sha256": "0" * 64,
            },
            program_removal_mode="normal_snapshot" if active else "inactive_preserved",
            snapshot_before_removal=active,
            retained_data=[
                {"data_directory_available": True, **copy.deepcopy(self.saved_workspace)}
            ],
            retained_materials=["X:/自制 界面样例/B/bundle", "X:/自制 界面样例/B/original.zip"],
            restore_snapshot_id="2" * 32,
            reinstall_of_release_id=None,
            data_restore_required=False,
        )
        self.plans[plan["token"]] = copy.deepcopy(plan)
        return plan

    def plan_reinstall(self, identity: str, path: Path) -> dict[str, Any]:
        self.calls.append(("reinstall_input", identity, path))
        target = copy.deepcopy(self.b)
        target.update(
            release_id="c" * 64,
            same_code_as=identity,
            installed=False,
            installation_state="not_installed",
        )
        self.value["releases"].append(copy.deepcopy(target))
        self.value["revision"] += 1
        plan = self._plan("reinstall", target)
        plan.update(
            program_removal=None,
            snapshot_before_removal=False,
            retained_data=[
                {"data_directory_available": True, **copy.deepcopy(self.saved_workspace)}
            ],
            retained_materials=["X:/自制 界面样例/B/original.zip"],
            restore_snapshot_id="2" * 32,
            reinstall_of_release_id=identity,
            data_restore_required=True,
        )
        self.plans[plan["token"]] = copy.deepcopy(plan)
        return plan

    def remove_program(self, token: str, revision: int) -> dict[str, Any]:
        self._commit("remove_program", token, revision)
        identity = self.plans[token]["target_release"]["release_id"]
        target = next(row for row in self.value["releases"] if row["release_id"] == identity)
        target["program_ownership"].update(
            state="partial" if self.partial else "removed",
            remaining_files=7 if self.partial else 0,
            remaining_bytes=140 if self.partial else 0,
            removed_files=1 if self.partial else 8,
        )
        target.update(installed=False, installation_state="partial" if self.partial else "removed")
        if (self.value["active_release"] or {}).get("release_id") == identity:
            self.value["active_release"] = self.value["active_workspace"] = None
            self.value["retained_versions"] = [
                {
                    "release_id": identity,
                    "snapshot_id": "2" * 32,
                    "workspace_id": self.saved_workspace["workspace_id"],
                }
            ]
        if self.partial:
            raise ManagerFailure("所选程序有文件仍被占用，实际已移除一项，其余保留。")
        target["can_remove_program"] = False
        return self.status()

    def reinstall(self, token: str, revision: int) -> dict[str, Any]:
        self._commit("reinstall", token, revision)
        target = copy.deepcopy(self.plans[token]["target_release"])
        target.update(installed=True, installation_state="installed")
        self.value["active_release"] = target
        self.value["active_workspace"] = {
            "workspace_id": "5" * 32,
            "data_path": "X:/自制 界面样例/恢复副本",
        }
        return self.status()


class AuthoredLegacyImportService(AuthoredService):
    """Only a UI contract: no directory discovery, copying, migration or native result."""

    def __init__(self) -> None:
        super().__init__()
        self.b = release("b" * 64, "0.16.0")
        for target in (self.a, self.b):
            target.update(
                integrity_state="valid",
                can_import_legacy_data=True,
                import_legacy_reason=None,
            )
        self.value.update(
            active_release=copy.deepcopy(self.a),
            releases=[copy.deepcopy(self.a), copy.deepcopy(self.b)],
        )

    def plan_import_legacy(self, identity: str, source_path: Path) -> dict[str, Any]:
        self.calls.append(("legacy_input", identity, source_path))
        target = next(row for row in self.value["releases"] if row["release_id"] == identity)
        plan = self._plan("import_legacy_data", target)
        plan.update(
            new_installation_attempt=False,
            legacy_import={
                "schema_version": 1,
                "source_path": str(source_path),
                "source_format": "recognized_preview_workspace",
                "producer_version": None,
                "source_sha256": "d" * 64,
                "file_count": 7,
                "total_bytes": 17_592,
                "acceptance_schema": 1,
                "record_counts": {"tasks": 3, "completed_tasks": 2, "ledgers": 1},
                "external_paths_followed": False,
                "normal_stop_snapshot": False,
                "source_modified": False,
                "tasks_automatically_started": False,
            },
        )
        self.plans[plan["token"]] = copy.deepcopy(plan)
        return plan

    def import_legacy(self, token: str, revision: int) -> dict[str, Any]:
        self._commit("import_legacy_data", token, revision)
        self.value["active_release"] = copy.deepcopy(self.plans[token]["target_release"])
        self.value["active_workspace"] = {
            "workspace_id": "8" * 32,
            "data_path": "X:/自制 界面样例/旧数据导入副本",
        }
        self.value["runtime"] = {"state": "stopped", "url": None, "busy_jobs": []}
        return self.status()


@pytest.fixture
def legacy_import():
    service = AuthoredLegacyImportService()
    controller = ManagerController(service, open_browser=lambda _url: None)
    controller.refresh()
    finish(controller)
    controller.select_release(service.b["release_id"])
    yield controller, service
    if service.block:
        service.block.set()
    finish(controller)
    if not controller.tasks.closed:
        controller.tasks.close()


@pytest.mark.parametrize("operation", ["remove_program", "reinstall"])
def test_retained_maintenance_plan_exception_does_not_retain_controller(operation):
    service = AuthoredMaintenanceService()
    controller = ManagerController(service)
    controller.refresh()
    finish(controller)
    controller.select_release(service.b["release_id"])
    original_error = RuntimeError("authored maintenance planning failure remains inspectable")
    inputs = []

    def fail(*args):
        inputs.append(args)
        raise original_error

    if operation == "remove_program":
        service.plan_remove_program = fail
        assert controller.prepare_remove_program()
        expected_inputs = (service.b["release_id"],)
    else:
        service.plan_reinstall = fail
        path = Path("authored-maintenance-only.zip")
        assert controller.prepare_reinstall(path)
        expected_inputs = (service.b["release_id"], path)
    completion = None
    deadline = time.monotonic() + 3
    while completion is None and time.monotonic() < deadline:
        completion = controller.tasks.poll()
        if completion is None:
            time.sleep(0.002)
    assert completion is not None and completion.error is original_error
    assert completion.error.__traceback__ is not None and inputs == [expected_inputs]
    controller.tasks.close()
    reference = weakref.ref(controller)
    controller = None
    gc.collect()
    # Keep the original planning error and its frames inspectable, without
    # retaining the controller and its on_change callback through the worker.
    assert reference() is None
    assert str(completion.error) == "authored maintenance planning failure remains inspectable"


def test_retained_legacy_import_plan_exception_does_not_retain_controller():
    service = AuthoredLegacyImportService()
    controller = ManagerController(service)
    controller.refresh()
    finish(controller)
    controller.select_release(service.b["release_id"])
    original_error = RuntimeError("authored legacy planning failure remains inspectable")
    inputs = []

    def fail(*args):
        inputs.append(args)
        raise original_error

    service.plan_import_legacy = fail
    source = Path("authored-legacy-only-directory")
    assert controller.prepare_import_legacy(source)
    completion = None
    deadline = time.monotonic() + 3
    while completion is None and time.monotonic() < deadline:
        completion = controller.tasks.poll()
        if completion is None:
            time.sleep(0.002)
    assert completion is not None and completion.error is original_error
    assert completion.error.__traceback__ is not None
    assert inputs == [(service.b["release_id"], source.absolute())]
    controller.tasks.close()
    reference = weakref.ref(controller)
    controller = None
    gc.collect()
    # The actual planning traceback keeps the declared source/target and error,
    # but must not keep the controller that owns the window callback.
    assert reference() is None
    assert str(completion.error) == "authored legacy planning failure remains inspectable"


@pytest.fixture
def maintenance():
    service = AuthoredMaintenanceService()
    controller = ManagerController(service, open_browser=lambda _url: None)
    controller.refresh()
    finish(controller)
    controller.select_release(service.b["release_id"])
    yield controller, service
    if service.block:
        service.block.set()
    finish(controller)
    if not controller.tasks.closed:
        controller.tasks.close()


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


@pytest.mark.parametrize("builtin", [False, True])
def test_window_package_configuration_reviews_only_the_explicit_source(
    managed, tmp_path, monkeypatch, builtin
):
    controller, service, opened, _threads = managed
    service.value.update(active_release=None, active_workspace=None, releases=[])
    controller.refresh()
    finish(controller)
    package = tmp_path / "provided-package.zip"
    picker_calls = []

    class ReviewOnlyWindow(VersionManagerWindow):
        """No Tk widgets; actual constructor, controller and choose action remain in use."""

        def _build(self):
            pass

        def render(self):
            pass

    root = SimpleNamespace(protocol=lambda *_args: None, after=lambda *_args: "authored-after")
    window = ReviewOnlyWindow(
        root,
        service,
        open_browser=opened.append,
        builtin_package=package if builtin else None,
    )

    def choose(**kwargs):
        picker_calls.append(kwargs)
        return str(package)

    monkeypatch.setattr(window.filedialog, "askopenfilename", choose)
    try:
        finish(window.controller)
        assert not any(call[0] in {"import", "commit"} for call in service.calls)
        assert window.builtin_package == (package if builtin else None)
        guidance = idle_description(window.controller.status, builtin_package=builtin)
        assert ("审查内置离线安装" in guidance) is builtin
        assert ("选择 ZIP" in guidance) is not builtin
        window.choose_zip()
        finish(window.controller)
        assert bool(picker_calls) is not builtin
        assert ("import", package, False) in service.calls
        assert not any(call[0] == "commit" for call in service.calls)
        assert window.controller.confirm()
        finish(window.controller)
        assert [call[1] for call in service.calls if call[0] == "commit"] == ["install_and_switch"]
        assert window.controller.status["runtime"]["state"] == "stopped"
        assert not opened
        if builtin:
            guidance = idle_description(window.controller.status, builtin_package=True)
            assert "当前版本已安装" in guidance and "启动工作台" in guidance
            assert "无需另找 ZIP" not in guidance
    finally:
        finish(window.controller)
        window.controller.tasks.close()


@pytest.mark.parametrize("mode", [None, "unknown_private_mode", "private_runtime_offline"])
def test_install_review_and_progress_use_plan_mode_not_offline_named_zip(managed, mode):
    controller, service, opened, _threads = managed
    assert controller.prepare_import(Path("offline-private-runtime-package.zip"))
    finish(controller)
    if mode is not None:
        # Authored UI protocol only. Real VersionManager creates and revalidates this binding.
        binding = {"runtime": {"mode": mode}}
        controller.plan["private_installation"] = copy.deepcopy(binding)
        service.plans[controller.plan["token"]]["private_installation"] = binding
    offline = mode == "private_runtime_offline"
    assert ("安装无需联网" in plan_description(controller.plan, controller.status)) is offline
    assert controller.confirm()
    assert ("无需联网" in controller.notice) is offline
    assert ("下载依赖" in controller.notice) is not offline
    finish(controller)
    assert controller.status["runtime"]["state"] == "stopped" and not opened
    assert [call[1] for call in service.calls if call[0] == "commit"] == ["install_and_switch"]


@pytest.mark.parametrize("running_at_layout_failure", [False, True])
def test_builtin_first_use_notice_and_review_scroll_follow_user_actions(
    managed, tmp_path, running_at_layout_failure
):
    """Actual render state flow with widget seams; no native visibility claim."""
    controller, service, _opened, _threads = managed
    original_status = copy.deepcopy(service.value)
    service.value.update(active_release=None, active_workspace=None, releases=[])
    controller.refresh()
    finish(controller)
    window = VersionManagerWindow.__new__(VersionManagerWindow)
    window.controller, window.builtin_package = controller, tmp_path / "provided-package.zip"
    window._disposed = window._progress_running = False
    window._table_rows = ()
    for name in (
        "current_var",
        "runtime_var",
        "workspace_var",
        "maintenance_var",
        "notice_var",
        "error_var",
        "choose_button",
        "refresh_button",
        "start_button",
        "stop_button",
        "open_button",
        "switch_button",
        "retry_button",
        "remove_button",
        "reinstall_button",
        "import_legacy_button",
        "confirm_button",
        "cancel_button",
        "version_table",
        "plan_text",
        "progress",
        "body_canvas",
    ):
        setattr(window, name, Mock())
    window.version_table.get_children.return_value = ()
    window.plan_text.get.return_value = ""
    window.plan_text.insert.side_effect = lambda _index, value: setattr(
        window.plan_text.get, "return_value", value
    )

    window.render()
    assert (
        "审查内置离线安装 → 核对并确认安装 → 启动工作台并确认"
        in (window.notice_var.set.call_args.args[0])
    )
    window.body_canvas.yview_moveto.assert_not_called()
    window.builtin_package = None
    window.render()
    window.notice_var.set.assert_called_with(controller.notice)
    window.builtin_package = tmp_path / "provided-package.zip"

    controller.prepare_import(window.builtin_package)
    finish(controller)
    window.render()
    window.body_canvas.yview_moveto.assert_called_once_with(1.0)
    window.render()
    assert window.body_canvas.yview_moveto.call_count == 1
    controller.cancel_plan()
    window.render()
    controller.refresh()
    finish(controller)
    window.render()
    assert window.body_canvas.yview_moveto.call_count == 1
    assert not any(call[0] == "commit" for call in service.calls)

    if running_at_layout_failure:
        original_status["revision"] = service.value["revision"] + 1
        service.value = original_status
        controller.refresh()
        finish(controller)
        assert controller.prepare_start()
        finish(controller)
        assert controller.confirm()
        finish(controller)
        assert controller.status["runtime"]["state"] == "running"
    # Refresh must not reopen business controls after startup layout failed.
    # Existing service state still supports the normal explicit close protocol.
    window._placement_error = "无法完整显示版本管理器：当前显示器工作区不足。"
    controller.refresh()
    finish(controller)
    window.render()
    assert controller.status_current
    window.error_var.set.assert_called_with(window._placement_error)
    for button in (
        window.choose_button,
        window.start_button,
        window.stop_button,
        window.open_button,
        window.switch_button,
        window.retry_button,
        window.remove_button,
        window.reinstall_button,
        window.import_legacy_button,
        window.confirm_button,
    ):
        states = [
            call.kwargs["state"]
            for call in button.configure.call_args_list
            if "state" in call.kwargs
        ]
        assert states[-1] == "disabled"
    before = list(service.calls)
    window.choose_zip()
    window.choose_reinstall()
    window.choose_legacy_import()
    assert service.calls == before
    details = Mock()
    window.root = object()
    window.tk = SimpleNamespace(Toplevel=Mock(), Text=Mock(return_value=details))
    window.show_details()
    assert window._placement_error in details.insert.call_args.args[1]
    window.request_close()
    finish(controller)
    if running_at_layout_failure:
        assert not controller.closed and controller.plan["action"] == "stop"
        window.render()
        assert controller.closing_after_stop
        assert "确认正常停止并关闭" == window.confirm_button.configure.call_args.kwargs["text"]
        states = [
            call.kwargs["state"]
            for call in window.confirm_button.configure.call_args_list
            if "state" in call.kwargs
        ]
        assert states[-1] == "normal"
        assert controller.confirm()
        finish(controller)
    assert controller.closed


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
    guidance = idle_description(controller.status, builtin_package=True)
    assert "原工作台已正常退出" in guidance and "重新读取" in guidance
    assert "启动工作台" not in guidance and "审查内置离线安装" not in guidance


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


def test_remove_review_names_verified_scope_and_preservation_without_deleting(maintenance):
    controller, service = maintenance
    before = copy.deepcopy(service.value)
    assert controller.prepare_remove_program()
    finish(controller)
    assert not controller.error
    assert service.value == before
    assert not any(call[0] == "commit" for call in service.calls)
    plan = controller.plan
    body = plan_description(plan, controller.status)
    assert "卸载所选版本已安装的程序，保留安装材料和数据" in body
    assert plan["program_removal"]["program_root"] in body
    assert "8 个文件，160 字节" in body
    assert all(item["data_path"] in body for item in plan["retained_data"])
    assert all(path in body for path in plan["retained_materials"])
    assert "先正常停止并核验退出" in body
    assert "管理器、共享 Python、其他版本和外部录像不在删除范围" in body
    assert confirmation_label(plan) == "确认卸载 0.15.0 程序，保留数据"


def test_inactive_remove_binds_selected_target_without_replacing_active(maintenance):
    controller, service = maintenance
    service.value["active_release"] = copy.deepcopy(service.a)
    controller.refresh()
    finish(controller)
    assert controller.prepare_remove_program()
    finish(controller)
    assert controller.plan["source_release"]["release_id"] == service.a["release_id"]
    assert controller.plan["target_release"]["release_id"] == service.b["release_id"]
    assert controller.confirm()
    finish(controller)
    assert not controller.error
    assert controller.status["active_release"]["release_id"] == service.a["release_id"]
    assert controller.status["active_workspace"]["workspace_id"] == "1" * 32


def test_stale_remove_plan_clears_confirmation_without_automatic_retry(maintenance):
    controller, service = maintenance
    assert controller.prepare_remove_program()
    finish(controller)
    service.value["revision"] += 1
    assert controller.confirm()
    finish(controller)
    assert "旧确认已作废" in controller.error
    assert controller.plan is None
    assert controller.selected_release()["program_ownership"]["state"] == "installed"
    assert len([call for call in service.calls if call[0] == "commit"]) == 1
    assert not controller.confirm()


def test_partial_remove_preserves_actual_state_and_requires_fresh_explicit_review(maintenance):
    controller, service = maintenance
    service.partial = True
    old_workspace = copy.deepcopy(service.value["active_workspace"])
    assert controller.prepare_remove_program()
    finish(controller)
    old_token = controller.plan["token"]
    assert controller.confirm()
    finish(controller)
    assert controller.status_current and controller.error
    assert controller.plan is None
    target = controller.selected_release()
    assert target["program_ownership"]["state"] == "partial"
    assert target["program_ownership"]["removed_files"] == 1
    assert target["program_ownership"]["remaining_files"] == 7
    assert controller.status["active_workspace"] is None
    assert controller.status["active_release"] is None
    assert service.saved_workspace == old_workspace
    assert "仅部分移除" in program_state_label(target)
    assert "未自动继续删除" in maintenance_description(target)
    assert "没有自动重试" in controller.notice
    controller.refresh()
    finish(controller)
    assert len([call for call in service.calls if call[0] == "commit"]) == 1
    assert not controller.confirm()
    assert controller.prepare_remove_program()
    finish(controller)
    assert controller.plan["token"] != old_token
    assert controller.plan["program_removal"]["remaining_files"] == 7
    assert controller.plan["program_removal_mode"] == "inactive_preserved"
    assert controller.plan["snapshot_before_removal"] is False
    assert len([call for call in service.calls if call[0] == "commit"]) == 1
    first_entry_failed = copy.deepcopy(target)
    first_entry_failed["program_ownership"].update(removed_files=0, remaining_files=8)
    assert program_state_label(first_entry_failed) == "程序卸载未完成，尚无文件被移除"
    assert "未自动继续删除" in maintenance_description(first_entry_failed)


def test_removed_data_reinstall_requires_original_zip_new_directory_and_confirmation(maintenance):
    controller, service = maintenance
    assert controller.prepare_remove_program()
    finish(controller)
    assert controller.confirm()
    finish(controller)
    assert not controller.error
    assert "程序已卸载" in controller.notice
    assert controller.selected_release()["installed"] is False
    assert controller.status["runtime"]["state"] == "stopped"
    assert controller.status["active_release"] is None
    original_workspace = copy.deepcopy(service.saved_workspace)
    current_a_workspace = {"workspace_id": "6" * 32, "data_path": "X:/自制 界面样例/A当前副本"}
    service.value.update(
        active_release=copy.deepcopy(service.a), active_workspace=current_a_workspace
    )
    controller.refresh()
    finish(controller)
    path = Path("X:/自制 原始包/Maple 0.15.0.zip")
    assert controller.prepare_reinstall(path)
    finish(controller)
    assert not controller.error
    plan = controller.plan
    assert plan["action"] == "reinstall"
    assert plan["reinstall_of_release_id"] == service.b["release_id"]
    assert plan["target_release"]["release_id"] != service.b["release_id"]
    assert plan["target_release"]["code_id"] == service.b["code_id"]
    assert controller.status["active_workspace"] == current_a_workspace
    assert ("reinstall_input", service.b["release_id"], path) in service.calls
    description = plan_description(plan, controller.status)
    assert "同一代码的已验证正常快照" in description
    assert "不是版本升级" in description
    assert "完成后需另行启动" in description
    assert "当前版本 0.13.0 → 找回数据后的 0.15.0" in description
    assert "当前数据代际：" + current_a_workspace["workspace_id"][:12] in description
    assert "先正常停止仍在运行的当前工作台并保留其正常快照" in description
    assert "切换后保持停止" in description
    assert controller.confirm()
    finish(controller)
    assert not controller.error
    assert (
        controller.status["active_workspace"]["workspace_id"] != original_workspace["workspace_id"]
    )
    assert controller.status["runtime"]["state"] == "stopped"
    assert "请另行启动" in controller.notice
    assert [call[1] for call in service.calls if call[0] == "commit"] == [
        "remove_program",
        "reinstall",
    ]


def test_reinstall_review_discloses_unavailable_original_workspace_with_valid_snapshot(maintenance):
    controller, service = maintenance
    assert controller.prepare_remove_program()
    finish(controller)
    assert controller.confirm()
    finish(controller)
    service.saved_workspace.update(data_path=None, data_directory_available=False)

    assert controller.prepare_reinstall(Path("same-original.zip"))
    finish(controller)
    assert not controller.error
    plan = controller.plan
    description = plan_description(plan, controller.status)
    assert plan["restore_snapshot_id"] == "2" * 32
    assert "原数据目录当前无法核验" in description
    assert "保留登记不代表目录仍完整" in description
    assert "同一代码的已验证正常快照" in description
    assert service.saved_workspace["workspace_id"][:12] in description
    assert "None" not in description
    assert [call[1] for call in service.calls if call[0] == "commit"] == ["remove_program"]
    assert controller.confirm()
    finish(controller)
    assert not controller.error
    assert controller.status["runtime"]["state"] == "stopped"
    assert controller.status["active_workspace"]["data_path"] is not None


@pytest.mark.parametrize(
    ("available", "path"),
    [(True, None), (False, "X:/unverified/location"), (1, "X:/authored/location"), (None, None)],
)
def test_maintenance_review_rejects_inconsistent_data_availability(maintenance, available, path):
    controller, _service = maintenance
    assert controller.prepare_remove_program()
    finish(controller)
    incomplete = copy.deepcopy(controller.plan)
    incomplete["retained_data"][0].update(data_directory_available=available, data_path=path)
    with pytest.raises(ValueError, match="保留范围不完整"):
        checked_plan(incomplete, controller.status)


def test_unsupported_legacy_install_never_prepares_removal_from_new_scan(maintenance):
    controller, service = maintenance
    controller.select_release(service.a["release_id"])
    before = list(service.calls)
    assert not controller.prepare_remove_program()
    assert not controller.prepare_reinstall(Path("anything.zip"))
    assert service.calls == before
    assert "无可信程序清单" in maintenance_description(controller.selected_release())
    assert "旧安装没有可信清单" in maintenance_description(controller.selected_release())


def test_pending_remove_captures_selected_id_and_rejects_interleaved_operations(maintenance):
    controller, service = maintenance
    service.block = threading.Event()
    service.entered.clear()
    assert controller.prepare_remove_program()
    assert service.entered.wait(1)
    controller.select_release(service.a["release_id"])
    assert controller.selected_release_id == service.b["release_id"]
    assert not controller.prepare_reinstall(Path("changed.zip"))
    assert not controller.refresh()
    assert not controller.confirm()
    service.block.set()
    finish(controller)
    assert controller.plan["target_release"]["release_id"] == service.b["release_id"]
    assert not any(call[0] == "commit" for call in service.calls)


def test_reinstall_picker_cancellation_clears_old_review(maintenance):
    controller, _service = maintenance
    assert controller.prepare_remove_program()
    finish(controller)
    window = VersionManagerWindow.__new__(VersionManagerWindow)
    window.controller, window.root = controller, object()
    window.filedialog = SimpleNamespace(askopenfilename=lambda **_kwargs: "")
    window.choose_reinstall()
    assert controller.plan is None
    assert not controller.confirm()


def test_maintenance_review_rejects_missing_scope_or_wrong_reinstall_snapshot(maintenance):
    controller, _service = maintenance
    assert controller.prepare_remove_program()
    finish(controller)
    incomplete = copy.deepcopy(controller.plan)
    incomplete["program_removal"].pop("program_root")
    with pytest.raises(ValueError, match="实际程序删除范围"):
        checked_plan(incomplete, controller.status)
    controller.cancel_plan()
    assert controller.prepare_reinstall(Path("same-original.zip"))
    finish(controller)
    incomplete = copy.deepcopy(controller.plan)
    incomplete["restore_snapshot_id"] = None
    with pytest.raises(ValueError, match="恢复快照"):
        checked_plan(incomplete, controller.status)


def test_failed_generation_removal_does_not_qualify_a_normal_restore(maintenance):
    controller, _service = maintenance
    assert controller.prepare_remove_program()
    finish(controller)
    plan = copy.deepcopy(controller.plan)
    plan.update(
        program_removal_mode="preserve_failed_generation",
        snapshot_before_removal=False,
        restore_snapshot_id=None,
    )
    plan["target_release"]["can_reinstall"] = False
    body = plan_description(checked_plan(plan, controller.status), controller.status)
    assert "故障代际仅在原位置保留" in body
    assert "不为其生成正常快照，不能保证可找回" in body
    assert "保留数据不代表已经具备自动找回条件" in body


def test_legacy_directory_picker_reviews_unknown_source_before_explicit_import(legacy_import):
    controller, service = legacy_import
    source = Path("旧 工作台/已保存数据").absolute()
    picker_calls = []
    window = VersionManagerWindow.__new__(VersionManagerWindow)
    window.controller, window.root = controller, object()

    def choose(**kwargs):
        picker_calls.append(kwargs)
        return str(source)

    window.filedialog = SimpleNamespace(askdirectory=choose)
    original = copy.deepcopy(controller.status["active_workspace"])
    window.choose_legacy_import()
    finish(controller)
    assert not controller.error
    assert picker_calls == [
        {"parent": window.root, "title": "选择旧工作台数据目录", "mustexist": True}
    ]
    assert ("legacy_input", service.b["release_id"], source) in service.calls
    plan = controller.plan
    assert plan["action"] == "import_legacy_data"
    assert controller.status["active_workspace"] == original
    assert not any(call[0] == "commit" for call in service.calls)
    description = plan_description(plan, controller.status)
    for detail in (
        str(source),
        "来源程序版本尚未证明",
        "不是原版正常快照",
        "不跟随外部素材路径",
        "旧任务不会自动继续",
        "原目录不会被修改",
        "不合并覆盖现有代际",
        "目录变化会使方案作废",
        "刷新或重开管理器不会自动导入",
        "历史任务 3 项，其中完成 2 项",
    ):
        assert detail in description
    assert plan["legacy_import"]["source_sha256"] not in description
    assert confirmation_label(plan) == "确认导入旧数据并切换到 0.16.0"
    assert controller.confirm()
    finish(controller)
    assert not controller.error
    assert controller.plan is None
    assert controller.status["active_release"]["release_id"] == service.b["release_id"]
    assert controller.status["active_workspace"]["workspace_id"] != original["workspace_id"]
    assert controller.status["runtime"]["state"] == "stopped"
    assert "旧工作台数据已导入新的工作副本" in controller.notice
    assert "请另行启动工作台" in controller.notice
    assert [call[1] for call in service.calls if call[0] == "commit"] == ["import_legacy_data"]
    controller.refresh()
    finish(controller)
    assert not controller.confirm()
    assert [call[1] for call in service.calls if call[0] == "commit"] == ["import_legacy_data"]


def test_legacy_import_freezes_target_and_path_during_background_review(legacy_import):
    controller, service = legacy_import
    service.block = threading.Event()
    service.entered.clear()
    source = Path("旧数据 空格/原始目录")
    assert controller.prepare_import_legacy(source)
    assert service.entered.wait(1)
    controller.select_release(service.a["release_id"])
    assert controller.selected_release_id == service.b["release_id"]
    assert not controller.prepare_import_legacy(Path("another-directory"))
    assert not controller.refresh()
    assert not controller.confirm()
    service.block.set()
    finish(controller)
    assert not controller.error
    assert controller.plan["target_release"]["release_id"] == service.b["release_id"]
    assert controller.plan["legacy_import"]["source_path"] == str(source.absolute())
    assert [call for call in service.calls if call[0] == "legacy_input"] == [
        ("legacy_input", service.b["release_id"], source.absolute())
    ]
    assert not any(call[0] == "commit" for call in service.calls)


@pytest.mark.parametrize("changed_selection", [False, True])
def test_legacy_picker_cancel_or_changed_target_cannot_reuse_previous_review(
    legacy_import, changed_selection
):
    controller, service = legacy_import
    assert controller.prepare_import_legacy(Path("first-directory"))
    finish(controller)
    before = list(service.calls)
    window = VersionManagerWindow.__new__(VersionManagerWindow)
    window.controller, window.root = controller, object()

    def choose(**_kwargs):
        if changed_selection:
            controller.select_release(service.a["release_id"])
            return str(Path("second-directory").absolute())
        return ""

    window.filedialog = SimpleNamespace(askdirectory=choose)
    window.choose_legacy_import()
    assert controller.plan is None
    assert not controller.confirm()
    assert service.calls == before


@pytest.mark.parametrize("changed_field", ["source", "target"])
def test_legacy_review_rejects_service_response_for_a_different_choice(
    legacy_import, monkeypatch, changed_field
):
    controller, service = legacy_import
    prepare = service.plan_import_legacy

    def changed(identity, path):
        plan = prepare(identity, path)
        if changed_field == "source":
            plan["legacy_import"]["source_path"] = str(Path("another-directory").absolute())
        else:
            plan["target_release"] = copy.deepcopy(service.a)
        return plan

    monkeypatch.setattr(service, "plan_import_legacy", changed)
    assert controller.prepare_import_legacy(Path("reviewed-directory"))
    finish(controller)
    assert controller.plan is None
    assert "与所选旧目录或目标版本不符" in controller.error
    assert not controller.confirm()
    assert not any(call[0] == "commit" for call in service.calls)


@pytest.mark.parametrize(
    "changed",
    [
        {"schema_version": True},
        {"producer_version": "0.13.0"},
        {"acceptance_schema": True},
        {"file_count": True},
        {"source_sha256": "d" * 63},
        {"normal_stop_snapshot": True},
        {"external_paths_followed": 0},
        {"source_modified": True},
        {"tasks_automatically_started": True},
        {"record_counts": {"tasks": 2, "completed_tasks": 3, "ledgers": 1}},
        {"record_counts": {"tasks": 2, "completed_tasks": 1, "ledgers": False}},
    ],
)
def test_legacy_review_rejects_unproved_provenance_and_untyped_safety_claims(
    legacy_import, changed
):
    controller, _service = legacy_import
    assert controller.prepare_import_legacy(Path("saved-directory"))
    finish(controller)
    broken = copy.deepcopy(controller.plan)
    broken["legacy_import"].update(changed)
    with pytest.raises(ValueError, match="旧工作台"):
        checked_plan(broken, controller.status)


def test_legacy_review_does_not_treat_a_missing_unknown_version_as_a_checked_field(legacy_import):
    controller, _service = legacy_import
    assert controller.prepare_import_legacy(Path("saved-directory"))
    finish(controller)
    broken = copy.deepcopy(controller.plan)
    broken["legacy_import"].pop("producer_version")
    with pytest.raises(ValueError, match="来源、范围或保留说明不完整"):
        checked_plan(broken, controller.status)


def test_legacy_import_rechecks_capability_and_cannot_borrow_snapshot_recovery(legacy_import):
    controller, service = legacy_import
    assert controller.prepare_import_legacy(Path("saved-directory"))
    finish(controller)
    broken = copy.deepcopy(controller.plan)
    broken["restore_snapshot_id"] = "2" * 32
    with pytest.raises(ValueError, match="导入目标或复制方式"):
        checked_plan(broken, controller.status)
    row = next(
        item for item in service.value["releases"] if item["release_id"] == service.b["release_id"]
    )
    row.update(can_import_legacy_data=False, import_legacy_reason="当前仍有运行中的任务。")
    controller.refresh()
    finish(controller)
    assert controller.plan is None
    assert "当前仍有运行中的任务" in maintenance_description(controller.selected_release())
    before = list(service.calls)
    assert not controller.prepare_import_legacy(Path("saved-directory"))
    assert service.calls == before
    wrong = copy.deepcopy(controller.status)
    wrong["releases"][1]["can_import_legacy_data"] = 1
    with pytest.raises(ValueError, match="导入条件不完整"):
        checked_status(wrong)


def test_legacy_source_change_at_confirmation_discards_review_without_replay(legacy_import):
    controller, service = legacy_import
    original = copy.deepcopy(controller.status["active_workspace"])
    assert controller.prepare_import_legacy(Path("saved-directory"))
    finish(controller)
    service.failure = ManagerConflict("旧目录在确认前变化；原目录保留。")
    assert controller.confirm()
    finish(controller)
    assert controller.error
    assert controller.plan is None
    assert controller.status["active_workspace"] == original
    assert "没有自动重试" in controller.notice
    assert not controller.confirm()
    controller.refresh()
    finish(controller)
    reopened = ManagerController(service)
    try:
        reopened.refresh()
        finish(reopened)
        assert reopened.plan is None
        assert not reopened.confirm()
        assert [call[1] for call in service.calls if call[0] == "commit"] == ["import_legacy_data"]
    finally:
        reopened.tasks.close()


@pytest.mark.parametrize("incomplete", ["old_generation", "wrong_target", "running"])
def test_legacy_import_success_message_requires_actual_new_stopped_target(
    legacy_import, monkeypatch, incomplete
):
    controller, service = legacy_import
    original = copy.deepcopy(controller.status["active_workspace"])
    commit = service.import_legacy

    def unfinished(token, revision):
        status = commit(token, revision)
        if incomplete == "old_generation":
            status["active_workspace"] = original
        elif incomplete == "wrong_target":
            status["active_release"] = copy.deepcopy(service.a)
        else:
            status["runtime"] = {
                "state": "running",
                "url": "http://127.0.0.1:49201/",
                "version": service.b["package"]["version"],
                "busy_jobs": [],
            }
        return status

    monkeypatch.setattr(service, "import_legacy", unfinished)
    assert controller.prepare_import_legacy(Path("saved-directory"))
    finish(controller)
    assert controller.confirm()
    finish(controller)
    assert "尚未核实新的停止代际" in controller.error
    assert "已导入新的工作副本" not in controller.notice
    assert not controller.confirm()
