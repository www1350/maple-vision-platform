"""Independent, journalled management of owned preview releases and generations.

This helper is outside every installed wheel. Saved phases are facts, not a
transaction across SQLite, pip and processes. Interrupted operations are never
replayed, and a previous PID or HTTP listener is never adopted.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import threading
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from manager_runtime import (
    ManagerConflict,
    ManagerFailure,
    RuntimeController,
    canonical,
    checked_environment,
    installation_state,
)
from manager_storage import ManagerStorage
from preview_common import file_hash

MAX_EVENTS = 4096
MAX_OPERATIONS = 128
MAX_EVENT_BYTES = 128 * 1024
_SCOPE = "managed_project_owned_preview"


def default_manager_root() -> Path:
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        if not local:
            raise ManagerConflict(
                "LOCALAPPDATA is unavailable; choose an explicit manager directory"
            )
        return Path(local) / "MapleVision" / "version-manager"
    return Path.home() / ".local" / "share" / "MapleVision" / "version-manager"


def _identity(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{32}", value) is None:
        raise ValueError("manager identity must be 32 lowercase hexadecimal characters")
    return value


def _revision(value: object) -> int:
    if type(value) is not int or not 0 <= value < 2**53:
        raise ValueError("manager revision must be an exact nonnegative integer")
    return value


def _regular_database(path: Path) -> None:
    for candidate in (
        path,
        Path(str(path) + "-wal"),
        Path(str(path) + "-shm"),
        Path(str(path) + "-journal"),
    ):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & 0x400
        ):
            raise ManagerConflict(
                "manager database and coordination files must be regular local files"
            )


class VersionManager:
    def __init__(self, root: Path) -> None:
        self.root = Path(root).absolute()
        self.lock = threading.RLock()
        self.storage = ManagerStorage(self.root)
        self._closed = False
        self._owner: sqlite3.Connection | None = None
        self.database = self.root / "manager-runtime.sqlite"
        owner_path = self.root / "manager-owner.sqlite"
        _regular_database(owner_path)
        try:
            # Tk creates this object on its main thread and a single worker uses
            # it afterwards. The RLock serializes all access; the owner lock is
            # not a thread-affine application database connection.
            self._owner = sqlite3.connect(owner_path, timeout=0, check_same_thread=False)
            self._owner.execute("BEGIN EXCLUSIVE")
            _regular_database(self.database)
            with closing(sqlite3.connect(self.database)) as db:
                schema = db.execute("PRAGMA user_version").fetchone()[0]
                names = db.execute(
                    "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if schema == 0 and not names:
                    db.execute(
                        "CREATE TABLE events(revision INTEGER PRIMARY KEY,"
                        "raw BLOB NOT NULL,sha256 TEXT NOT NULL)"
                    )
                    db.execute("PRAGMA user_version=1")
                    db.commit()
                elif schema != 1 or names != [("events",)]:
                    raise ManagerConflict("unknown manager journal schema")
            info = self.database.stat()
            self._database_identity = (info.st_dev, info.st_ino)
            self.runtime = RuntimeController(self.root / "runtime")
            self._events()
        except BaseException:
            if self._owner is not None:
                self._owner.close()
            raise

    def _events(self) -> list[dict[str, Any]]:
        if self._closed:
            raise ManagerConflict("manager is closed")
        _regular_database(self.database)
        info = self.database.stat()
        if (info.st_dev, info.st_ino) != self._database_identity:
            raise ManagerConflict("manager journal identity changed")
        with closing(sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ManagerConflict("manager journal format changed")
            rows = db.execute(
                "SELECT revision,raw,sha256 FROM events ORDER BY revision LIMIT ?",
                (MAX_EVENTS + 1,),
            ).fetchall()
        if len(rows) > MAX_EVENTS:
            raise ManagerConflict("manager journal exceeds its event budget")
        previous = None
        result = []
        for index, (revision, raw, digest) in enumerate(rows, 1):
            raw = bytes(raw)
            if len(raw) > MAX_EVENT_BYTES or hashlib.sha256(raw).hexdigest() != digest:
                raise ManagerConflict("manager journal bytes changed")
            record = json.loads(raw)
            if (
                canonical(record) != raw
                or revision != index
                or type(record.get("revision")) is not int
                or record["revision"] != index
                or record.get("previous_sha256") != previous
                or record.get("schema_version") != 1
                or type(record["schema_version"]) is not int
            ):
                raise ManagerConflict("manager journal chain changed")
            result.append(record)
            previous = digest
        return result

    def _append(self, kind: str, data: dict[str, Any]) -> dict[str, Any]:
        previous = self._events()
        if len(previous) >= MAX_EVENTS:
            raise ManagerConflict("manager journal is full")
        record = {
            "schema_version": 1,
            "revision": len(previous) + 1,
            "previous_sha256": hashlib.sha256(canonical(previous[-1])).hexdigest()
            if previous
            else None,
            "kind": kind,
            "data": data,
            "occurred_utc": datetime.now(UTC).isoformat(),
            "ready_for_user_acceptance": False,
        }
        raw = canonical(record)
        if len(raw) > MAX_EVENT_BYTES:
            raise ValueError("manager journal event exceeds its byte budget")
        with closing(sqlite3.connect(self.database, timeout=1)) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM events").fetchone()[0] != len(previous):
                raise ManagerConflict("manager journal changed during this operation")
            db.execute(
                "INSERT INTO events VALUES(?,?,?)",
                (record["revision"], raw, hashlib.sha256(raw).hexdigest()),
            )
            db.commit()
        return record

    def _registered_release(self, release_id: str) -> dict[str, Any]:
        value = next(
            (item for item in self.storage.list_releases() if item["release_id"] == release_id),
            None,
        )
        if value is None:
            # Preserve the storage service's established unknown-ID behaviour.
            self.storage.release(release_id)
            raise AssertionError("unreachable")
        return value

    def _release(self, release_id: str) -> dict[str, Any]:
        value = self._registered_release(release_id)
        try:
            verified = self.storage.release(release_id)
            bundle = self.storage.release_path(release_id)
            state = installation_state(bundle, verified)
            if state == "installed":
                checked_environment(bundle, required=True)
        except (OSError, ValueError):
            return {
                **value,
                "installed": False,
                "installation_state": "invalid",
                "integrity_state": "invalid",
                "identity_scope": "registered_bundle_identity",
                "error_code": "release_integrity_failed",
            }
        return {
            **verified,
            "installed": state == "installed",
            "installation_state": state,
            "integrity_state": "valid",
            "identity_scope": "registered_bundle_identity",
        }

    def _workspace(self, workspace_id: str) -> dict[str, Any]:
        return {
            **self.storage.workspace(workspace_id),
            "data_path": str(self.storage.workspace_path(workspace_id)),
        }

    def _launches(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [event["data"] for event in events if event["kind"] == "runtime_launch_requested"]

    def _exit_for(
        self, launch: dict[str, Any], events: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        for event in reversed(events):
            if (
                event["kind"]
                in {"runtime_stopped", "runtime_start_failed", "runtime_exit_observed"}
                and event["data"]["instance_id"] == launch["instance_id"]
            ):
                return dict(event["data"]["receipt"])
        directory = self.root / "runtime" / "instances" / launch["instance_id"]
        return self.runtime.recovered_exit(directory)

    def _runtime_state(
        self, events: list[dict[str, Any]], active: dict[str, Any]
    ) -> dict[str, Any]:
        value = self.runtime.status()
        own_instance = value.get("instance_id")
        launches = self._launches(events)
        for launch in launches:
            if launch["instance_id"] == own_instance:
                continue
            ended = self._exit_for(launch, events)
            if ended is None:
                return {
                    "state": "unowned_pending",
                    "url": None,
                    "version": launch["version"],
                    "instance_id": launch["instance_id"],
                    "busy_jobs": [],
                    "can_stop": False,
                    "error_code": "previous_owned_child_exit_unverified",
                }
        if own_instance:
            own_launch = next(
                (item for item in launches if item["instance_id"] == own_instance), None
            )
            if own_launch is None:
                raise ManagerConflict("owned runtime lacks its durable launch fact")
            committed = (
                own_launch["release_id"] == active["release_id"]
                and own_launch["workspace_id"] == active["workspace_id"]
            )
            if value["state"] == "running" and (not committed or not value.get("admission_open")):
                return {
                    **value,
                    "state": "failed",
                    "url": None,
                    "can_stop": True,
                    "error_code": "candidate_not_opened",
                }
            return {**value, "can_stop": value["state"] == "running"}
        if active["workspace_id"]:
            related = [item for item in launches if item["workspace_id"] == active["workspace_id"]]
            if related:
                ended = self._exit_for(related[-1], events)
                if ended is not None and ended.get("graceful") is not True:
                    return {
                        **value,
                        "state": "failed",
                        "url": None,
                        "can_stop": False,
                        "error_code": "previous_exit_was_not_normal",
                    }
        return {**value, "can_stop": False}

    def _retained(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for event in events:
            if event["kind"] == "workspace_retained":
                row = event["data"]
                # A repeated installation can become the most recently retained copy.
                # Keep iteration order aligned with the journal when replacing an entry.
                found.pop(row["release_id"], None)
                found[row["release_id"]] = {
                    key: row[key]
                    for key in ("release_id", "version", "snapshot_id", "workspace_id")
                }
        return list(found.values())

    @staticmethod
    def _preserved_failed(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            dict(event["data"])
            for event in events
            if event["kind"] == "failed_generation_preserved"
        ]

    def _import_restore_snapshot(
        self, target: dict[str, Any], active: dict[str, Any], events: list[dict[str, Any]]
    ) -> str | None:
        """Choose only data belonging to a previously used target code version."""
        if (
            active["release_id"] is not None
            and self._registered_release(active["release_id"])["code_id"] == target["code_id"]
        ):
            # The ordinary path will normally stop and snapshot this current
            # same-code generation before making its new working copy.
            return None
        for retained in reversed(self._retained(events)):
            if self._registered_release(retained["release_id"])["code_id"] == target["code_id"]:
                self.storage.snapshot(retained["snapshot_id"])
                return str(retained["snapshot_id"])
        used_release_ids = set()
        for event in events:
            data = event["data"]
            if event["kind"] == "failed_generation_preserved":
                used_release_ids.add(data["release_id"])
            elif event["kind"] == "operation_phase" and data["phase"] == "active_pointer_committed":
                used_release_ids.add(data["details"]["storage_state"]["release_id"])
        if any(
            self._registered_release(identity)["code_id"] == target["code_id"]
            for identity in used_release_ids
        ):
            raise ManagerConflict(
                "该版本已有使用历史，但没有已验证的正常快照。原数据代际仅保留，"
                "当前不能恢复或修复激活；不会用当前旧版本数据代替。"
            )
        # A first installation that never became active has no target-version
        # user generation to recover. Its explicit retry may still copy A and
        # run the new version's actual migration as on the initial attempt.
        return None

    def _proved_recovery_exit(
        self, active: dict[str, Any], events: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        state = self._runtime_state(events, active)
        if state["state"] in {"running", "unowned_pending"}:
            return None
        if self.runtime.child is not None:
            code = self.runtime.child.process.poll()
            if code is None:
                return None
            return {
                "basis": "own_process_handle_exit",
                "exit_code": code,
                "instance_id": state.get("instance_id"),
                "normal_exit_claimed": False,
            }
        related = [
            item
            for item in self._launches(events)
            if item["workspace_id"] == active["workspace_id"]
        ]
        for launch in reversed(related):
            ended = self._exit_for(launch, events)
            if ended is None:
                return None
            if ended.get("graceful") is True:
                return {
                    "basis": "saved_normal_exit",
                    "instance_id": launch["instance_id"],
                    "normal_exit_claimed": True,
                }
            if ended.get("owned_process_exited") is True or ended.get("state") == "exited":
                return {
                    "basis": "saved_owned_exit",
                    "instance_id": launch["instance_id"],
                    "normal_exit_claimed": False,
                }
            # A failure before Popen cannot erase a previous proved normal exit.
            # An incomplete launch with no verified outcome cannot be skipped.
            if ended.get("state") != "not_launched":
                return None
        return None

    def status(self) -> dict[str, Any]:
        with self.lock:
            events = self._events()
            active = self.storage.state()
            operations: dict[str, dict[str, Any]] = {}
            for event in events:
                data = event["data"]
                if event["kind"] == "operation_requested":
                    operations[data["operation_id"]] = {
                        "operation_id": data["operation_id"],
                        "action": data["action"],
                        "state": "incomplete",
                        "phase": "requested",
                        "error_code": None,
                    }
                elif event["kind"] in {
                    "operation_phase",
                    "operation_completed",
                    "operation_failed",
                }:
                    entry = operations.get(data["operation_id"])
                    if entry is None:
                        raise ManagerConflict("manager operation fact lacks its request")
                    entry["phase"] = data["phase"]
                    if event["kind"] != "operation_phase":
                        entry["state"] = (
                            "completed" if event["kind"] == "operation_completed" else "failed"
                        )
                        entry["error_code"] = data.get("error_code")
            values = list(operations.values())
            preserved = self._preserved_failed(events)
            failed_versions = {item["release_id"] for item in preserved}
            releases = [self._release(row["release_id"]) for row in self.storage.list_releases()]
            release_by_id = {item["release_id"]: item for item in releases}
            return {
                "schema_version": 1,
                "revision": len(events),
                "manager_root": str(self.root),
                "active_release": self._release(active["release_id"])
                if active["release_id"]
                else None,
                "active_workspace": self._workspace(active["workspace_id"])
                if active["workspace_id"]
                else None,
                "releases": releases,
                "retained_versions": [
                    {
                        **item,
                        "return_ready": item["release_id"] not in failed_versions
                        and release_by_id[item["release_id"]]["integrity_state"] == "valid",
                    }
                    for item in self._retained(events)
                ],
                "preserved_failed_generations": preserved,
                "runtime": self._runtime_state(events, active),
                "operations": values[-20:],
                "last_operation": values[-1] if values else None,
                "scope": _SCOPE,
                "ready_for_user_acceptance": False,
            }

    def _prepare(
        self,
        action: str,
        target: dict[str, Any],
        *,
        restore_snapshot_id: str | None = None,
        new_installation_attempt: bool = False,
        preserve_failed_generation: bool = False,
    ) -> dict[str, Any]:
        status = self.status()
        runtime = status["runtime"]
        if runtime["state"] == "unowned_pending":
            raise ManagerConflict(
                "上次管理器启动的实例尚未留下可核验退出记录；不会按端口或 PID 接管它。"
            )
        if action == "start" and runtime["state"] == "running":
            raise ManagerConflict("owned workbench is already running")
        if action == "stop" and not runtime.get("can_stop"):
            raise ManagerConflict("there is no running owned instance that can be normally stopped")
        active = self.storage.state()
        if preserve_failed_generation and (
            action != "switch_release"
            or active["workspace_id"] is None
            or restore_snapshot_id is None
        ):
            raise ManagerConflict("failed-generation recovery lacks a retained target snapshot")
        recovery_exit_proof = None
        if preserve_failed_generation:
            recovery_exit_proof = self._proved_recovery_exit(active, self._events())
            if recovery_exit_proof is None:
                raise ManagerConflict(
                    "故障恢复需要自有进程已退出；运行中、退出未知或未拥有的实例不能恢复。"
                )
            assert restore_snapshot_id is not None
            self.storage.snapshot(restore_snapshot_id)
        plan = {
            "token": uuid4().hex,
            "expected_revision": status["revision"] + 1,
            "action": action,
            "target_release": target,
            "source_release": status["active_release"],
            "source_workspace_id": active["workspace_id"],
            "restore_snapshot_id": restore_snapshot_id,
            "retained_workspace_ids": [
                item["workspace_id"] for item in self.storage.list_workspaces()
            ],
            "new_installation_attempt": new_installation_attempt,
            "recovery_mode": (
                "restore_saved_version_preserve_failed_generation"
                if preserve_failed_generation
                else "none"
            ),
            "source_generation_verified_for_copy": not preserve_failed_generation,
            "recovery_exit_proof": recovery_exit_proof,
            "return_to_failed_version_ready": False if preserve_failed_generation else None,
            "preserved_failed_workspace_id": (
                active["workspace_id"] if preserve_failed_generation else None
            ),
            "summary": (
                "重新安装同一版本到独立新目录；保留此前失败环境。"
                if new_installation_attempt
                else "使用独立版本环境与新数据副本；保留原版本和记录，不自动续跑任务。"
            ),
            "scope": _SCOPE,
            "ready_for_user_acceptance": False,
        }
        if preserve_failed_generation:
            plan["summary"] = (
                "故障恢复：自有进程退出已核验。仅从目标版本已验证快照创建新副本；"
                "故障版本原目录仅保留，不复制、不迁移、不生成正常快照，也不宣称可直接返回。"
            )
        self._append(
            "plan_prepared",
            {
                "plan": plan,
                "storage_state": active,
                "runtime_binding": {
                    "state": runtime["state"],
                    "instance_id": runtime.get("instance_id"),
                },
            },
        )
        return plan

    def plan_import(
        self, zip_path: Path, *, new_installation_attempt: bool = False
    ) -> dict[str, Any]:
        with self.lock:
            self._events()
            if type(new_installation_attempt) is not bool:
                raise ValueError("new installation attempt must be an explicit boolean")
            path = Path(zip_path).absolute()
            digest = file_hash(path)
            known = next(
                (row for row in self.storage.list_releases() if row["bundle_sha256"] == digest),
                None,
            )
            if known is not None:
                # Refuse an unavailable recovery before allocating another
                # registered installation directory or running its installer.
                self._import_restore_snapshot(known, self.storage.state(), self._events())
            try:
                release = self.storage.import_release(
                    path, digest, new_installation_attempt=new_installation_attempt
                )
            except (ValueError, OSError):
                # A known broken copy is displayable for an explicit fresh
                # installation choice. Ordinary confirmation still strictly
                # validates the release; this path executes no broken code.
                matches = [
                    row for row in self.storage.list_releases() if row["bundle_sha256"] == digest
                ]
                if (
                    new_installation_attempt
                    or not matches
                    or file_hash(path) != digest
                    or self._release(matches[0]["release_id"])["integrity_state"] != "invalid"
                ):
                    raise
                release = matches[0]
            target = self._release(release["release_id"])
            active = self.storage.state()
            restore = self._import_restore_snapshot(target, active, self._events())
            return self._prepare(
                "install_and_switch",
                target,
                restore_snapshot_id=restore,
                new_installation_attempt=new_installation_attempt,
            )

    def plan_switch(self, release_id: str) -> dict[str, Any]:
        with self.lock:
            _identity(release_id)
            target = self._release(release_id)
            if not target["installed"]:
                raise ManagerConflict("target release has no completed installation")
            if release_id == self.storage.state()["release_id"]:
                raise ManagerConflict(
                    "target is already active; use start or an explicit reinstall"
                )
            retained = next(
                (
                    item
                    for item in self._retained(self._events())
                    if item["release_id"] == release_id
                ),
                None,
            )
            if retained is None:
                raise ManagerConflict("target release has no retained generation snapshot")
            self.storage.snapshot(retained["snapshot_id"])
            status = self.status()
            preserve_failed = (
                status["runtime"]["state"] == "failed"
                or (status["active_release"] or {}).get("integrity_state") == "invalid"
            )
            return self._prepare(
                "switch_release",
                target,
                restore_snapshot_id=retained["snapshot_id"],
                preserve_failed_generation=preserve_failed,
            )

    def plan_start(self) -> dict[str, Any]:
        with self.lock:
            active = self.storage.state()
            if active["release_id"] is None:
                raise ManagerConflict("no installed version is active")
            target = self._release(active["release_id"])
            if not target["installed"]:
                raise ManagerConflict(
                    "当前版本文件无效；请选择健康旧版本故障恢复或明确的新目录安装。"
                )
            return self._prepare("start", target)

    def plan_stop(self) -> dict[str, Any]:
        with self.lock:
            self.status()
            own = self.runtime.ready
            if own is None:
                raise ManagerConflict("no owned workbench is running")
            launch = next(
                item
                for item in reversed(self._launches(self._events()))
                if item["instance_id"] == own["instance_id"]
            )
            return self._prepare("stop", self._release(launch["release_id"]))

    def _consume(
        self, token: str, expected_revision: int, action: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        _identity(token)
        _revision(expected_revision)
        events = self._events()
        if len(events) != expected_revision or not events or events[-1]["kind"] != "plan_prepared":
            raise ManagerConflict("reviewed manager plan is stale or already consumed")
        saved = events[-1]["data"]
        plan = saved["plan"]
        if (
            plan["token"] != token
            or plan["action"] != action
            or plan["expected_revision"] != expected_revision
        ):
            raise ManagerConflict("confirmation does not belong to this exact manager action")
        if canonical(self.storage.state()) != canonical(saved["storage_state"]):
            raise ManagerConflict("active release or generation changed since review")
        runtime = self._runtime_state(events, saved["storage_state"])
        if canonical(
            {"state": runtime["state"], "instance_id": runtime.get("instance_id")}
        ) != canonical(saved["runtime_binding"]):
            raise ManagerConflict("owned runtime changed since review")
        if sum(item["kind"] == "operation_requested" for item in events) >= MAX_OPERATIONS:
            raise ManagerConflict("manager operation budget is exhausted")
        self._append(
            "operation_requested",
            {
                "operation_id": token,
                "action": action,
                "plan_sha256": hashlib.sha256(canonical(plan)).hexdigest(),
            },
        )
        return plan, saved["storage_state"]

    def _phase(self, operation_id: str, phase: str, **details: Any) -> None:
        self._append(
            "operation_phase", {"operation_id": operation_id, "phase": phase, "details": details}
        )

    def _directory(self, operation_id: str, phase: str) -> Path:
        root = self.root / "runtime" / "operations" / operation_id
        self.runtime.directory(root, create=True)
        directory = root / phase
        if directory.exists():
            raise ManagerConflict("operation phase directory already exists")
        self.runtime.directory(directory, create=True)
        return directory

    def _launch(
        self, operation_id: str, release: dict[str, Any], workspace: dict[str, Any]
    ) -> dict[str, Any]:
        instance_id = uuid4().hex
        directory = self.root / "runtime" / "instances" / instance_id
        self.runtime.directory(directory, create=True)
        launch = {
            "operation_id": operation_id,
            "instance_id": instance_id,
            "release_id": release["release_id"],
            "version": release["package"]["version"],
            "workspace_id": workspace["workspace_id"],
        }
        self._append("runtime_launch_requested", launch)
        try:
            ready = self.runtime.start(
                self.storage.release_path(release["release_id"]),
                release,
                self.storage.workspace_path(workspace["workspace_id"]),
                directory,
            )
            self._phase(
                operation_id,
                "startup_verified",
                instance_id=instance_id,
                identity=ready["identity"],
            )
            return ready
        except BaseException:
            # Runtime.start has already retained its own failed-start cleanup
            # receipt. A missing receipt remains unknown after a manager crash.
            ended = self.runtime.recovered_exit(directory)
            if ended is not None:
                self._append("runtime_start_failed", {"instance_id": instance_id, "receipt": ended})
            raise

    def _normal_stop(self, operation_id: str) -> None:
        if self.runtime.ready is None:
            return
        instance_id = self.runtime.ready["instance_id"]
        receipt = self.runtime.stop()
        if receipt.get("graceful") is not True:
            raise ManagerFailure("snapshot requires a normal exit of this owned instance")
        self._append("runtime_stopped", {"instance_id": instance_id, "receipt": receipt})
        self._phase(operation_id, "normally_stopped", instance_id=instance_id)

    def _snapshot_active(self, operation_id: str, active: dict[str, Any]) -> dict[str, Any] | None:
        if active["workspace_id"] is None:
            return None
        if self.runtime.child is not None:
            state = self.runtime.status()
            if state["state"] != "running":
                raise ManagerConflict(
                    "工作台未正常退出；请明确重新启动并正常停止后再建立切换快照。"
                )
            self._normal_stop(operation_id)
        launches = [
            item
            for item in self._launches(self._events())
            if item["workspace_id"] == active["workspace_id"]
        ]
        if (
            not launches
            or (self._exit_for(launches[-1], self._events()) or {}).get("graceful") is not True
        ):
            raise ManagerConflict("the active generation has no verified normal-stop receipt")
        snapshot = self.storage.snapshot_workspace(active["workspace_id"])
        release = self.storage.release(active["release_id"])
        self._append(
            "workspace_retained",
            {
                "operation_id": operation_id,
                "release_id": active["release_id"],
                "version": release["package"]["version"],
                "workspace_id": active["workspace_id"],
                "snapshot_id": snapshot["snapshot_id"],
                "manifest_sha256": snapshot["manifest_sha256"],
            },
        )
        self._phase(operation_id, "snapshot_created", snapshot_id=snapshot["snapshot_id"])
        return snapshot

    def _acceptance_schema(self, workspace: dict[str, Any]) -> int | None:
        database = (
            self.storage.workspace_path(workspace["workspace_id"])
            / "acceptance"
            / "acceptance.sqlite"
        )
        if not database.exists():
            return None
        _regular_database(database)
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if type(version) is not int:
                raise ManagerConflict("acceptance storage version is not an integer")
            return version

    def _switch(self, token: str, expected_revision: int, action: str) -> dict[str, Any]:
        with self.lock:
            plan, active = self._consume(token, expected_revision, action)
            phase = "installation"
            try:
                target = self.storage.release(plan["target_release"]["release_id"])
                if (
                    action == "install_and_switch"
                    and self._import_restore_snapshot(target, active, self._events())
                    != plan["restore_snapshot_id"]
                ):
                    raise ManagerConflict("reviewed target-version data snapshot changed")
                bundle = self.storage.release_path(target["release_id"])
                installed = self.runtime.install(bundle, target, self._directory(token, "install"))
                identity = installed.get("identity", installed.get("installed_identity"))
                if not isinstance(identity, dict):
                    raise ManagerConflict("actual installed probe identity is missing")
                capabilities = identity.get("capabilities")
                if (
                    not isinstance(capabilities, dict)
                    or set(capabilities) != {"acceptance_copy_migration_to_v2"}
                    or type(capabilities["acceptance_copy_migration_to_v2"]) is not bool
                ):
                    raise ManagerConflict("actual installed migration capability is unavailable")
                self._phase(
                    token,
                    "installation_verified",
                    release_id=target["release_id"],
                    identity=identity,
                )
                phase = "normal_stop_and_snapshot"
                preserve_failed = (
                    plan.get("recovery_mode") == "restore_saved_version_preserve_failed_generation"
                )
                if preserve_failed:
                    proof = self._proved_recovery_exit(active, self._events())
                    if proof is None or canonical(proof) != canonical(
                        plan.get("recovery_exit_proof")
                    ):
                        raise ManagerConflict("owned exit proof changed since recovery review")
                    self.storage.snapshot(plan["restore_snapshot_id"])
                    if proof["basis"] == "own_process_handle_exit":
                        self._append(
                            "runtime_exit_observed",
                            {
                                "instance_id": proof["instance_id"],
                                "receipt": {
                                    "state": "failed",
                                    "owned_process_exited": True,
                                    "was_started": True,
                                    "graceful": False,
                                    "exit_code": proof["exit_code"],
                                    "basis": "own_process_handle_exit",
                                },
                            },
                        )
                    self.runtime.release_exited_handle()
                    source = plan.get("source_release") or {}
                    preserved = {
                        "operation_id": token,
                        "release_id": active["release_id"],
                        "version": (source.get("package") or {}).get("version", "unknown"),
                        "workspace_id": active["workspace_id"],
                        "data_path": str(self.storage.workspace_path(active["workspace_id"])),
                        "snapshot_created": False,
                        "return_ready": False,
                        "source_generation_verified_for_copy": False,
                        "reason": "failed_runtime_or_invalid_release",
                        "ready_for_user_acceptance": False,
                    }
                    self._append("failed_generation_preserved", preserved)
                    self._phase(
                        token,
                        "failed_generation_preserved_without_copy",
                        workspace_id=active["workspace_id"],
                        exit_proof=proof,
                    )
                    snapshot = None
                else:
                    snapshot = self._snapshot_active(token, active)
                restore = plan["restore_snapshot_id"] or (
                    snapshot["snapshot_id"] if snapshot else None
                )
                workspace = (
                    self.storage.restore_snapshot(restore)
                    if restore
                    else self.storage.create_workspace()
                )
                self._phase(
                    token,
                    "generation_created",
                    workspace_id=workspace["workspace_id"],
                    snapshot_id=restore,
                )
                phase = "migration"
                schema = self._acceptance_schema(workspace)
                if schema not in {None, 1, 2}:
                    raise ManagerConflict(
                        "new generation contains an unsupported acceptance schema"
                    )
                if schema == 2 and capabilities["acceptance_copy_migration_to_v2"] is False:
                    raise ManagerConflict("旧版本不能打开新格式；请选择该旧版本保留的原始快照。")
                # A restore never invokes a migration API that A does not own.
                if schema == 1 and capabilities["acceptance_copy_migration_to_v2"]:
                    result = self.runtime.migrate(
                        bundle,
                        target,
                        self.storage.workspace_path(workspace["workspace_id"]),
                        self._directory(token, "migration"),
                    )
                    self._phase(token, "copy_migration_completed", receipt=result)
                else:
                    self._phase(
                        token,
                        "migration_not_required",
                        observed_schema=schema,
                        actual_capability=capabilities["acceptance_copy_migration_to_v2"],
                    )
                phase = "startup_verification"
                self._launch(token, target, workspace)
                # The target's actual application starts with public admission
                # closed, then exits normally before the pointer is changed.
                # Ordinary work starts only after a separate explicit start.
                self._normal_stop(token)
                phase = "activation"
                state = self.storage.activate(
                    target["release_id"],
                    workspace["workspace_id"],
                    expected_revision=active["revision"],
                    expected_nonce=active["nonce"],
                )
                self._phase(token, "active_pointer_committed", storage_state=state)
                self._append("operation_completed", {"operation_id": token, "phase": "completed"})
            except BaseException as exc:
                self._append(
                    "operation_failed",
                    {
                        "operation_id": token,
                        "phase": phase,
                        "error_code": type(exc).__name__,
                        "earlier_phases_preserved": True,
                    },
                )
                raise
            return self.status()

    def install_and_switch(self, token: str, expected_revision: int) -> dict[str, Any]:
        return self._switch(token, expected_revision, "install_and_switch")

    def switch_release(self, token: str, expected_revision: int) -> dict[str, Any]:
        return self._switch(token, expected_revision, "switch_release")

    def start(self, token: str, expected_revision: int) -> dict[str, Any]:
        with self.lock:
            plan, active = self._consume(token, expected_revision, "start")
            try:
                self.runtime.release_exited_handle()
                self._launch(
                    token,
                    self.storage.release(active["release_id"]),
                    self.storage.workspace(active["workspace_id"]),
                )
                self.runtime.activate()
                assert self.runtime.ready is not None
                self._phase(
                    token, "public_admission_opened", instance_id=self.runtime.ready["instance_id"]
                )
                self._append("operation_completed", {"operation_id": token, "phase": "completed"})
            except BaseException as exc:
                self._append(
                    "operation_failed",
                    {"operation_id": token, "phase": "startup", "error_code": type(exc).__name__},
                )
                raise
            return self.status()

    def stop(self, token: str, expected_revision: int) -> dict[str, Any]:
        with self.lock:
            self._consume(token, expected_revision, "stop")
            try:
                self._normal_stop(token)
                self._append("operation_completed", {"operation_id": token, "phase": "completed"})
            except BaseException as exc:
                self._append(
                    "operation_failed",
                    {
                        "operation_id": token,
                        "phase": "normal_stop",
                        "error_code": type(exc).__name__,
                    },
                )
                raise
            return self.status()

    def close(self) -> None:
        with self.lock:
            if self._closed:
                return
            if self.runtime.status()["state"] == "failed":
                self.runtime.release_exited_handle()
            self.runtime.close()
            assert self._owner is not None
            self._owner.close()
            self._closed = True
