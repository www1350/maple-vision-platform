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
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from manager_legacy import capture_legacy_source, inspect_legacy_source
from manager_programs import plan_program_removal, program_status, remove_programs
from manager_runtime import (
    PRIVATE_RUNTIME_MARKER,
    ManagerBusy,
    ManagerConflict,
    ManagerFailure,
    RuntimeController,
    canonical,
    checked_environment,
    installation_state,
)
from manager_storage import ManagerStorage
from preview_common import file_hash

if TYPE_CHECKING:
    from manager_private_installation import PrivateInstallation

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
    def __init__(
        self, root: Path, *, private_installation: PrivateInstallation | None = None
    ) -> None:
        self.root = Path(root).absolute()
        bound_root = False
        if private_installation is not None:
            from manager_private_installation import PrivateInstallation

            if not isinstance(private_installation, PrivateInstallation):
                raise ManagerConflict("private mode requires a verified installation binding")
            bound_root = private_installation.preflight_manager_root(self.root)
        else:
            marker = self.root / "runtime" / PRIVATE_RUNTIME_MARKER
            if marker.exists() or marker.is_symlink():
                raise ManagerConflict(
                    "this manager root requires its explicit private runtime mode"
                )
        self.private_installation = private_installation
        self.lock = threading.RLock()
        self.storage = ManagerStorage(self.root, allow_create=not bound_root)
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
            mode = "rw" if bound_root else "rwc"
            with closing(sqlite3.connect(f"{self.database.as_uri()}?mode={mode}", uri=True)) as db:
                schema = db.execute("PRAGMA user_version").fetchone()[0]
                names = db.execute(
                    "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if schema == 0 and not names:
                    if bound_root:
                        raise ManagerConflict(f"原管理数据库 {self.database.name} 缺少已登记的表。")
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
            self.runtime = (
                RuntimeController(self.root / "runtime", private_installation=private_installation)
                if private_installation is not None
                else RuntimeController(self.root / "runtime")
            )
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
        return self._release_details(self._registered_release(release_id))

    def _release_details(self, value: dict[str, Any]) -> dict[str, Any]:
        # The already registered DTO describes a failure. Successful status
        # always uses the receipt and bundle verified together below.
        release_id = value["release_id"]
        program: dict[str, Any] = {
            "state": "invalid",
            "can_remove": False,
            "reason": "registered_release_integrity_failed",
            "inventory_sha256": None,
            "remaining_files": None,
            "remaining_bytes": None,
            "removed_files": 0,
            "unknown_files": 0,
            "program_root": str(self.root / "releases" / release_id / "bundle" / ".venv"),
            "scope": "installed_environment_only",
            "retained": ["installation_media", "receipts", "workspaces", "snapshots"],
            "ready_for_user_acceptance": False,
        }
        try:
            verified, bundle = self.storage.release_with_path(release_id)
            program = program_status(bundle, verified)
            state = (
                str(program["state"])
                if program["state"] in {"removed", "partial", "unknown", "invalid"}
                else installation_state(bundle, verified)
            )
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
                "program_ownership": program,
            }
        return {
            **verified,
            "installed": state == "installed",
            "installation_state": state,
            "integrity_state": "invalid" if state == "invalid" else "valid",
            "identity_scope": "registered_bundle_identity",
            "program_ownership": program,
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

    def _normal_snapshot_for_code(
        self, release: dict[str, Any], events: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        for saved in reversed(self._retained(events)):
            if self._registered_release(saved["release_id"])["code_id"] == release["code_id"]:
                return self.storage.snapshot(saved["snapshot_id"])
        return None

    def _removal_context(
        self,
        release: dict[str, Any],
        active: dict[str, Any],
        events: list[dict[str, Any]],
        runtime: dict[str, Any],
    ) -> dict[str, Any]:
        """Qualify process facts, never infer exit from a port or absent lock."""
        if runtime["state"] == "unowned_pending":
            raise ManagerConflict("实例归属或退出状态未知，不能卸载程序。")
        if runtime.get("busy_jobs"):
            raise ManagerBusy("工作台仍有进行中的请求或任务，不能卸载程序。")
        is_active = release["release_id"] == active["release_id"]
        if is_active and runtime["state"] == "running":
            return {"mode": "normal_snapshot", "exit_proof": None}
        if is_active:
            proof = self._proved_recovery_exit(active, events)
            if proof is None:
                raise ManagerConflict("尚未核验自有进程退出，不能卸载活动版本。")
            mode = (
                "normal_snapshot"
                if runtime["state"] == "stopped" and proof["normal_exit_claimed"]
                else "preserve_failed_generation"
            )
            return {"mode": mode, "exit_proof": proof}
        if runtime["state"] == "failed" and self.runtime.child is not None:
            if self.runtime.child.process.poll() is None:
                raise ManagerConflict("仍持有未正常关闭的实例，不能卸载程序。")
        for launch in self._launches(events):
            if launch["release_id"] != release["release_id"]:
                continue
            if launch["instance_id"] == runtime.get("instance_id"):
                raise ManagerConflict("所选版本仍有自有实例；请先明确正常停止。")
            ended = self._exit_for(launch, events)
            if ended is None or not (
                ended.get("graceful") is True
                or ended.get("owned_process_exited") is True
                or ended.get("state") in {"exited", "not_launched"}
            ):
                raise ManagerConflict("所选版本的既有实例退出尚未核验，不能卸载。")
        return {"mode": "inactive_preserved", "exit_proof": None}

    def _maintenance_capabilities(
        self,
        release: dict[str, Any],
        active: dict[str, Any],
        events: list[dict[str, Any]],
        runtime: dict[str, Any],
        *,
        active_valid: bool,
    ) -> dict[str, Any]:
        can_remove = (
            release["program_ownership"]["can_remove"] is True
            and release["integrity_state"] == "valid"
        )
        remove_reason = release["program_ownership"]["reason"]
        if can_remove:
            try:
                self._removal_context(release, active, events, runtime)
            except (OSError, ValueError) as exc:
                can_remove, remove_reason = False, str(exc)
        can_reinstall = False
        reinstall_reason: str | None = "仅从所选代码版本已验证的正常快照找回数据。"
        if not release["installed"] and runtime["state"] != "unowned_pending":
            try:
                can_reinstall = self._normal_snapshot_for_code(release, events) is not None
                if not can_reinstall:
                    reinstall_reason = "没有该代码版本已验证的正常快照；不能用另一版本的数据代替。"
                elif runtime.get("busy_jobs"):
                    can_reinstall = False
                    reinstall_reason = "工作台仍有进行中的请求或任务。"
                elif active["release_id"] is not None and runtime["state"] == "failed":
                    can_reinstall = self._proved_recovery_exit(active, events) is not None
                    reinstall_reason = (
                        None if can_reinstall else "当前故障实例尚未核验自有进程退出。"
                    )
                else:
                    reinstall_reason = None
            except (OSError, ValueError):
                reinstall_reason = "该代码版本的保留快照无法核验。"
        import_reason = None
        if not release["installed"] or release["integrity_state"] != "valid":
            import_reason = "请先安装并核验所选版本，再导入旧工作台数据。"
        elif runtime["state"] not in {"running", "stopped"} or not active_valid:
            import_reason = "当前实例或活动版本状态未核验；请先完成正常停止或故障恢复。"
        elif runtime.get("busy_jobs") or runtime.get("inflight_requests"):
            import_reason = "工作台仍有进行中的请求或任务。"
        elif active["workspace_id"] is not None and runtime["state"] == "stopped":
            proof = self._proved_recovery_exit(active, events)
            if proof is None or proof["normal_exit_claimed"] is not True:
                import_reason = "当前数据代际尚无可核验的正常退出记录。"
        return {
            **release,
            "can_remove_program": can_remove,
            "remove_program_reason": remove_reason,
            "can_reinstall": can_reinstall,
            "reinstall_reason": reinstall_reason,
            "can_import_legacy_data": import_reason is None,
            "import_legacy_reason": import_reason,
        }

    def _retained_detail(
        self, row: dict[str, Any], release: dict[str, Any], failed_versions: set[str]
    ) -> dict[str, Any]:
        try:
            data_path: str | None = str(self.storage.workspace_path(row["workspace_id"]))
        except (OSError, ValueError):
            data_path = None
        try:
            snapshot_path: str | None = str(self.storage.snapshot_path(row["snapshot_id"]))
        except (OSError, ValueError):
            snapshot_path = None
        return {
            **row,
            "data_path": data_path,
            "data_directory_available": data_path is not None,
            "data_manifest_scope": "creation_copy",
            "snapshot_path": snapshot_path,
            "snapshot_verified": snapshot_path is not None,
            "return_ready": row["release_id"] not in failed_versions
            and release["integrity_state"] == "valid"
            and release["installed"]
            and snapshot_path is not None,
        }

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
            runtime = self._runtime_state(events, active)
            registered = [self._release_details(row) for row in self.storage.list_releases()]
            active_valid = active["release_id"] is None or any(
                row["release_id"] == active["release_id"]
                and row["installed"]
                and row["integrity_state"] == "valid"
                for row in registered
            )
            releases = [
                self._maintenance_capabilities(
                    row, active, events, runtime, active_valid=active_valid
                )
                for row in registered
            ]
            release_by_id = {item["release_id"]: item for item in releases}
            return {
                "schema_version": 1,
                "revision": len(events),
                "manager_root": str(self.root),
                "active_release": release_by_id[active["release_id"]]
                if active["release_id"]
                else None,
                "active_workspace": self._workspace(active["workspace_id"])
                if active["workspace_id"]
                else None,
                "releases": releases,
                "retained_versions": [
                    self._retained_detail(item, release_by_id[item["release_id"]], failed_versions)
                    for item in self._retained(events)
                ],
                "preserved_failed_generations": preserved,
                "runtime": runtime,
                "operations": values[-20:],
                "last_operation": values[-1] if values else None,
                "scope": _SCOPE,
                "ready_for_user_acceptance": False,
            }

    def _preflight_plan_capacity(self) -> None:
        events = self._events()
        if len(events) >= MAX_EVENTS:
            raise ManagerConflict("manager journal is full")
        if sum(event["kind"] == "operation_requested" for event in events) >= MAX_OPERATIONS:
            raise ManagerConflict("manager operation budget is exhausted")

    def _prepare(
        self,
        action: str,
        target: dict[str, Any],
        *,
        restore_snapshot_id: str | None = None,
        new_installation_attempt: bool = False,
        preserve_failed_generation: bool = False,
        maintenance: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._preflight_plan_capacity()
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
            action not in {"switch_release", "reinstall"}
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
        if maintenance is not None:
            plan.update(maintenance)
        if self.private_installation is not None and action in {
            "install_and_switch",
            "switch_release",
            "reinstall",
            "import_legacy_data",
        }:
            plan["private_installation"] = self.private_installation.plan_binding(
                self.storage.release_path(target["release_id"])
            )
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

    def _maintenance_details(self, release_id: str) -> dict[str, Any]:
        release_root = self.root / "releases" / release_id
        retained_data = []
        for row in self.storage.list_workspaces():
            try:
                data_path: str | None = str(self.storage.workspace_path(row["workspace_id"]))
            except (OSError, ValueError):
                # A historical mutable copy is not the source of snapshot recovery.
                # Keep its registration visible, without following a replacement
                # link or claiming missing/unverified bytes are still available.
                data_path = None
            retained_data.append(
                {
                    "workspace_id": row["workspace_id"],
                    "data_path": data_path,
                    "data_directory_available": data_path is not None,
                }
            )
        return {
            "retained_data": retained_data,
            "retained_materials": [str(release_root / "archive.zip"), str(release_root / "bundle")],
        }

    def plan_remove_program(self, release_id: str) -> dict[str, Any]:
        with self.lock:
            _identity(release_id)
            status = self.status()
            target = next(
                (row for row in status["releases"] if row["release_id"] == release_id), None
            )
            if target is None:
                self.storage.release(release_id)
                raise AssertionError("unreachable")
            if not target["can_remove_program"]:
                raise ManagerConflict(
                    target["remove_program_reason"] or "所选程序当前不能自动卸载。"
                )
            active = self.storage.state()
            context = self._removal_context(target, active, self._events(), status["runtime"])
            program = plan_program_removal(
                self.storage.release_path(release_id), self.storage.release(release_id)
            )
            return self._prepare(
                "remove_program",
                target,
                maintenance={
                    **self._maintenance_details(release_id),
                    "program_removal": program,
                    "program_removal_mode": context["mode"],
                    "removal_exit_proof": context["exit_proof"],
                    "snapshot_before_removal": context["mode"] == "normal_snapshot",
                    "reinstall_of_release_id": None,
                    "data_restore_required": False,
                    "summary": (
                        "卸载所选版本已安装的程序，保留安装材料和数据。"
                        + (
                            "活动版本将先正常退出并保存正常快照。"
                            if context["mode"] == "normal_snapshot"
                            else "异常代际仅保留，不生成正常快照，也不承诺可恢复。"
                            if context["mode"] == "preserve_failed_generation"
                            else "其它版本与所有既有数据、快照保持保留。"
                        )
                    ),
                },
            )

    def plan_reinstall(self, release_id: str, zip_path: Path) -> dict[str, Any]:
        with self.lock:
            _identity(release_id)
            self._preflight_plan_capacity()
            status = self.status()
            selected = next(
                (row for row in status["releases"] if row["release_id"] == release_id), None
            )
            if selected is None:
                self.storage.release(release_id)
                raise AssertionError("unreachable")
            if not selected["can_reinstall"]:
                raise ManagerConflict(selected["reinstall_reason"] or "所选版本暂不能找回数据。")
            snapshot = self._normal_snapshot_for_code(selected, self._events())
            if snapshot is None:
                raise ManagerConflict("该代码版本没有正常快照；不会改用其它版本的数据。")
            path = Path(zip_path).absolute()
            digest = file_hash(path)
            if digest != selected["bundle_sha256"]:
                raise ManagerConflict("请选择所选版本完整且完全匹配的原 ZIP。")
            preserve_failed = (
                status["runtime"]["state"] == "failed"
                or (status["active_release"] or {}).get("integrity_state") == "invalid"
            )
            if (
                preserve_failed
                and self._proved_recovery_exit(self.storage.state(), self._events()) is None
            ):
                raise ManagerConflict("当前故障实例尚未核验自有退出；未创建新安装目录。")
            # Validate registered history and build the review before allocating
            # another release. A deterministic preparation failure must not consume
            # a fresh installation slot; later filesystem races remain rechecked.
            maintenance = {
                **self._maintenance_details(release_id),
                "program_removal": None,
                "program_removal_mode": None,
                "snapshot_before_removal": False,
                "reinstall_of_release_id": release_id,
                "data_restore_required": True,
                "summary": (
                    "使用完全匹配的原 ZIP 创建新的独立安装目录；从同一代码版本"
                    "已验证的正常快照创建新工作副本。原程序残留、数据登记和仍可用的副本"
                    "继续保留，旧任务不自动续跑。"
                ),
            }
            release = self.storage.import_release(path, digest, new_installation_attempt=True)
            if release["code_id"] != selected["code_id"]:
                raise ManagerConflict("新安装目录与所选版本的代码身份不同。")
            target = self._release(release["release_id"])
            return self._prepare(
                "reinstall",
                target,
                restore_snapshot_id=snapshot["snapshot_id"],
                new_installation_attempt=True,
                preserve_failed_generation=preserve_failed,
                maintenance=maintenance,
            )

    def _legacy_import_target(self, release_id: str) -> dict[str, Any]:
        selected = next(
            (row for row in self.status()["releases"] if row["release_id"] == release_id), None
        )
        if selected is None:
            raise ManagerConflict("所选版本没有登记；请先安装目标版本。")
        if selected["can_import_legacy_data"] is not True:
            raise ManagerConflict(selected["import_legacy_reason"] or "暂不能导入旧工作台数据。")
        return selected

    def plan_import_legacy(self, release_id: str, source_path: Path) -> dict[str, Any]:
        """Review an external producer's stopped data without registering a workspace."""
        with self.lock:
            _identity(release_id)
            self._preflight_plan_capacity()
            target = self._legacy_import_target(release_id)
            details = self._maintenance_details(release_id)
            summary = inspect_legacy_source(Path(source_path).absolute(), manager_root=self.root)
            return self._prepare(
                "import_legacy_data",
                target,
                maintenance={
                    **details,
                    "legacy_import": summary,
                    "summary": (
                        "将已核验的旧工作台数据复制到新的受管工作副本；"
                        "旧目录和现有代际保留，不合并覆盖，也不自动续跑旧任务。"
                    ),
                },
            )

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
        if self.private_installation is not None and action in {
            "install_and_switch",
            "switch_release",
            "reinstall",
            "import_legacy_data",
        }:
            expected_private = self.private_installation.plan_binding(
                self.storage.release_path(plan["target_release"]["release_id"])
            )
            if canonical(plan.get("private_installation")) != canonical(expected_private):
                raise ManagerConflict(
                    "reviewed private runtime or offline dependency source changed"
                )
        elif "private_installation" in plan:
            raise ManagerConflict("reviewed private installation mode is no longer active")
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
                if action == "import_legacy_data":
                    self._legacy_import_target(target["release_id"])
                if action == "reinstall":
                    original = self._registered_release(plan["reinstall_of_release_id"])
                    snapshot = self._normal_snapshot_for_code(original, self._events())
                    if (
                        target["code_id"] != original["code_id"]
                        or target["bundle_sha256"] != original["bundle_sha256"]
                        or target["release_id"] == original["release_id"]
                        or snapshot is None
                        or snapshot["snapshot_id"] != plan["restore_snapshot_id"]
                    ):
                        raise ManagerConflict("找回所需的原版本身份或正常快照已改变。")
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
                imported_workspace = None
                if action == "import_legacy_data":
                    phase = "legacy_source_capture"
                    review = plan["legacy_import"]
                    if (
                        review["acceptance_schema"] == 2
                        and capabilities["acceptance_copy_migration_to_v2"] is False
                    ):
                        raise ManagerConflict("所选旧版本不能打开来源中的新记录格式。")
                    # The cooperative source lease spans capture and workspace
                    # publication. Its final source check must finish before any
                    # active-generation snapshot, migration, startup or CAS.
                    with capture_legacy_source(
                        Path(review["source_path"]),
                        self._directory(token, "legacy-source"),
                        manager_root=self.root,
                        expected_sha256=review["source_sha256"],
                    ) as captured:
                        if canonical(captured.summary) != canonical(review):
                            raise ManagerConflict("旧数据来源或审查摘要已改变；请重新选择核对。")
                        self._phase(
                            token,
                            "legacy_source_captured",
                            source_sha256=review["source_sha256"],
                            producer_version=None,
                            normal_stop_snapshot=False,
                        )
                        imported_workspace = self.storage.create_workspace_from_capture(
                            captured.data, captured.manifest
                        )
                        self._phase(
                            token,
                            "legacy_copy_created",
                            workspace_id=imported_workspace["workspace_id"],
                            source_sha256=review["source_sha256"],
                            normal_stop_snapshot=False,
                        )
                    self._phase(
                        token,
                        "legacy_source_verified_unchanged",
                        source_sha256=review["source_sha256"],
                        source_modified=False,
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
                restore = (
                    None
                    if imported_workspace is not None
                    else plan["restore_snapshot_id"]
                    or (snapshot["snapshot_id"] if snapshot else None)
                )
                workspace = imported_workspace or (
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

    def reinstall(self, token: str, expected_revision: int) -> dict[str, Any]:
        return self._switch(token, expected_revision, "reinstall")

    def import_legacy(self, token: str, expected_revision: int) -> dict[str, Any]:
        return self._switch(token, expected_revision, "import_legacy_data")

    def remove_program(self, token: str, expected_revision: int) -> dict[str, Any]:
        with self.lock:
            plan, active = self._consume(token, expected_revision, "remove_program")
            phase = "program_removal_validation"
            try:
                target = self.storage.release(plan["target_release"]["release_id"])
                for field in (
                    "release_id",
                    "code_id",
                    "bundle_sha256",
                    "package",
                    "source_checkout",
                ):
                    if canonical(target[field]) != canonical(plan["target_release"][field]):
                        raise ManagerConflict("所选卸载版本的登记身份已改变。")
                bundle = self.storage.release_path(target["release_id"])
                program = plan_program_removal(bundle, target)
                if canonical(program) != canonical(plan["program_removal"]):
                    raise ManagerConflict("所选程序的路径、内容或剩余删除范围已改变。")
                events = self._events()
                context = self._removal_context(
                    target, active, events, self._runtime_state(events, active)
                )
                if canonical(context) != canonical(
                    {
                        "mode": plan["program_removal_mode"],
                        "exit_proof": plan["removal_exit_proof"],
                    }
                ):
                    raise ManagerConflict("卸载所需的自有退出证明或数据保留方式已改变。")
                phase = "program_removal_data_preservation"
                if context["mode"] == "normal_snapshot":
                    self._snapshot_active(token, active)
                elif context["mode"] == "preserve_failed_generation":
                    proof = context["exit_proof"]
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
                    self._append(
                        "failed_generation_preserved",
                        {
                            "operation_id": token,
                            "release_id": target["release_id"],
                            "version": target["package"]["version"],
                            "workspace_id": active["workspace_id"],
                            "data_path": str(self.storage.workspace_path(active["workspace_id"])),
                            "snapshot_created": False,
                            "return_ready": False,
                            "source_generation_verified_for_copy": False,
                            "reason": "program_removal_after_failed_owned_exit",
                            "ready_for_user_acceptance": False,
                        },
                    )
                    self._phase(
                        token,
                        "failed_generation_preserved_without_copy",
                        workspace_id=active["workspace_id"],
                        exit_proof=proof,
                    )
                # Normal shutdown may have changed installed files. Never turn
                # those new bytes into a broader deletion permission.
                if canonical(plan_program_removal(bundle, target)) != canonical(program):
                    raise ManagerConflict("正常退出期间程序文件改变；卸载尚未开始。")
                if target["release_id"] == active["release_id"]:
                    phase = "program_removal_deactivation"
                    state = self.storage.deactivate(
                        target["release_id"],
                        expected_revision=active["revision"],
                        expected_nonce=active["nonce"],
                    )
                    self._phase(token, "active_pointer_cleared", storage_state=state)
                phase = "program_removal"
                receipt = remove_programs(bundle, target, expected_plan=program, operation_id=token)
                self._phase(
                    token,
                    "program_removal_result",
                    release_id=target["release_id"],
                    receipt=receipt,
                )
                if receipt["state"] != "removed":
                    raise ManagerFailure("程序卸载未全部完成；已保存实际进度，未自动重试。")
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
