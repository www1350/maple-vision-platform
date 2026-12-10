"""Bounded immutable start intents, separate from execution attempts and job state."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
import threading
import weakref
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn
from uuid import uuid4

from .catalog import canonical_json, strict_json
from .input_bindings import InputBindingProfile, verify_input_profile_confirmation
from .workbench import PreparedRun, SubmissionRejected, Workbench
from .workspace_maps import (
    _DirectoryAccess,
    _hold_windows_directory,
    _identity,
    _not_link,
    _regular,
    _same_file_across_apis,
    _stamp,
)

MAX_REQUESTS = 128
MAX_COMMAND_BYTES = 256 * 1024
MAX_PREVIEW_BYTES = 512 * 1024
MAX_RESULT_BYTES = 768 * 1024
MAX_METADATA_BYTES = 16 * 1024
MAX_ENVELOPE_BYTES = MAX_COMMAND_BYTES + MAX_METADATA_BYTES
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_PATHS = 1024
_ID = re.compile(r"[0-9a-f]{32}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_MEMBER = re.compile(r"start-([0-9a-f]{32})\.(.+)\Z")
_SCOPE = "project_owned_synthetic_start_history"
_MESSAGES = {
    "invalid_request": "开始请求的字段、大小或明确确认无效。",
    "invalid_configuration": "所选任务、地图、职业或参数未通过当前配置核验。",
    "role_confirmation_required": "所选角色缺少有效的键位档案和人工确认，请重新核对。",
    "role_mismatch": "当前角色与键位档案或人工确认不一致，请重新核对。",
    "stale_preview": "任务内容与先前预览不同，请重新预览后另行明确开始。",
    "queue_full": "任务队列已满，本次请求没有派发新任务。",
    "job_id_conflict": "预定任务编号已被其他记录占用，未接管或重新派发。",
    "closed": "工作台正在关闭，本次请求没有派发新任务。",
    "submitted": "开始请求已交给任务队列；执行结果请查看原任务。",
    "dispatch_unknown": "调度结果不确定；仅显示可核验的原任务，不会重新派发。",
    "precheck_unknown": "前置检查未能完成，原请求已保留，本次没有派发任务。",
    "history_incomplete": "该开始请求没有完整完成凭据，原现场保留且不会重放。",
    "history_invalid": "历史内容缺失、改变或未通过核验，原现场保留且不会重放。",
    "not_found": "找不到指定的开始记录。",
    "request_conflict": "该请求编号已用于不同内容，原记录保持不变。",
    "storage_unavailable": "开始记录目录或工作区归属无法核验，请保留原文件。",
    "storage_full": "开始记录或失败残留已达到容量限制，请保留原文件。",
}
_LOCK_POOL_GUARD = threading.Lock()
_LOCK_POOL: weakref.WeakValueDictionary[tuple[int, int], Any] = weakref.WeakValueDictionary()


class TaskStartError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        self.status = (
            422
            if code == "invalid_request"
            else 404
            if code == "not_found"
            else 503
            if code == "storage_unavailable"
            else 409
        )
        super().__init__(_MESSAGES[code])


def _fail(code: str = "invalid_request") -> NoReturn:
    raise TaskStartError(code)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _encode(value: object) -> bytes:
    try:
        return canonical_json(value).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise TaskStartError("invalid_request") from exc


def document(raw: bytes) -> dict[str, Any]:
    try:
        value = strict_json(raw.decode("utf-8"))
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise TaskStartError("invalid_request") from exc
    if not isinstance(value, dict):
        _fail()
    return value


def _object(value: object, names: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != names:
        _fail()
    return value


def _match(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _role(value: object) -> bool:
    return value is None or (
        isinstance(value, str) and 1 <= len(value.strip()) <= 100 and len(value) <= 100
    )


def preview_command(value: object) -> dict[str, Any]:
    value = _object(value, {"config", "role_label"})
    if not isinstance(value["config"], dict) or not _role(value["role_label"]):
        _fail()
    raw = _encode(value)
    if len(raw) > MAX_COMMAND_BYTES:
        _fail()
    return document(raw)


def start_command(value: object) -> dict[str, Any]:
    value = _object(
        value, {"request_id", "expected_preview_sha256", "config", "role_label", "confirmed"}
    )
    if (
        not _match(value["request_id"], _ID)
        or not _match(value["expected_preview_sha256"], _SHA)
        or value["confirmed"] is not True
    ):
        _fail()
    preview_command({k: value[k] for k in ("config", "role_label")})
    raw = _encode(value)
    if len(raw) > MAX_COMMAND_BYTES:
        _fail()
    return document(raw)


def _problem(code: str) -> dict[str, str]:
    return {"code": code, "detail": _MESSAGES[code]}


class TaskStartStore:
    def __init__(
        self,
        workspace: Path,
        manager: Workbench | None = None,
        *,
        validate_config: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        owner_check: Callable[[], None] | None = None,
    ) -> None:
        self.workspace = workspace.absolute()
        self.directory = self.workspace / "task-starts"
        self._workspace_identity = _identity(self.workspace.lstat())
        self._directory_identity: tuple[int, int] | None = None
        self._manager = manager
        self._validate_config = validate_config
        self._owner_check = owner_check
        self._closing = threading.Event()
        with _LOCK_POOL_GUARD:
            shared = _LOCK_POOL.get(self._workspace_identity)
            if shared is None:
                shared = threading.RLock()
                _LOCK_POOL[self._workspace_identity] = shared
            self._lock = shared
        if manager is not None:
            if manager.root != self.workspace:
                _fail("storage_unavailable")
            manager._task_start_owners.append(self)

    def close(self) -> None:
        self._closing.set()
        with self._lock:
            pass

    def _owner(self) -> None:
        if self._closing.is_set() or self._manager is None:
            _fail("storage_unavailable")
        try:
            if not self._manager.guard.in_transaction:
                _fail("storage_unavailable")
            if self._owner_check is not None:
                self._owner_check()
        except Exception as exc:
            raise TaskStartError("storage_unavailable") from exc

    @contextmanager
    def _operation(self, *, write: bool = False) -> Iterator[None]:
        with self._lock:
            try:
                if write:
                    self._owner()
                yield
            except TaskStartError:
                raise
            except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error) as exc:
                raise TaskStartError("storage_unavailable") from exc

    def _guard(self, *, create: bool = False) -> bool:
        info = self.workspace.lstat()
        if (
            not _not_link(info)
            or not stat.S_ISDIR(info.st_mode)
            or _identity(info) != self._workspace_identity
            or self.workspace.resolve(strict=True) != self.workspace
        ):
            _fail("storage_unavailable")
        try:
            info = self.directory.lstat()
        except FileNotFoundError:
            if self._directory_identity is not None:
                _fail("storage_unavailable")
            if not create:
                return False
            self.directory.mkdir()
            info = self.directory.lstat()
        if not _not_link(info) or not stat.S_ISDIR(info.st_mode):
            _fail("storage_unavailable")
        identity = _identity(info)
        if self._directory_identity is not None and identity != self._directory_identity:
            _fail("storage_unavailable")
        self._directory_identity = identity
        return True

    @contextmanager
    def _access(self, *, create: bool = False) -> Iterator[_DirectoryAccess]:
        with ExitStack() as held:
            if os.name == "nt":
                for path in (*reversed(self.workspace.parents), self.workspace):
                    held.enter_context(_hold_windows_directory(path))
                self._guard(create=create)
                held.enter_context(_hold_windows_directory(self.directory))
                self._guard()
                yield _DirectoryAccess(self.directory, None)
            else:
                flags = os.O_RDONLY | getattr(os, "O_DIRECTORY") | getattr(os, "O_NOFOLLOW")
                root = os.open(self.workspace, flags)
                held.callback(os.close, root)
                if _identity(os.fstat(root)) != self._workspace_identity:
                    _fail("storage_unavailable")
                if not self._guard():
                    if not create:
                        _fail("not_found")
                    os.mkdir("task-starts", 0o700, dir_fd=root)
                    os.fsync(root)
                directory = os.open("task-starts", flags, dir_fd=root)
                held.callback(os.close, directory)
                self._guard()
                if _identity(os.fstat(directory)) != self._directory_identity:
                    _fail("storage_unavailable")
                yield _DirectoryAccess(self.directory, directory)

    def _inventory(self) -> dict[str, os.stat_result]:
        if not self._guard():
            return {}
        result: dict[str, os.stat_result] = {}
        total = 0
        folded: set[str] = set()
        for path in self.directory.iterdir():
            info = path.lstat()
            if not _regular(info) or path.name.casefold() in folded:
                _fail("storage_unavailable")
            folded.add(path.name.casefold())
            result[path.name] = info
            total += info.st_size
            if len(result) > MAX_PATHS or total > MAX_TOTAL_BYTES:
                _fail("storage_full")
        self._guard()
        return result

    def _read(self, name: str, inventory: dict[str, os.stat_result], maximum: int) -> bytes:
        expected = inventory.get(name)
        if expected is None or not _regular(expected) or expected.st_size > maximum:
            _fail("history_invalid")
        with self._access() as access:
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            path: str | Path = name if access.descriptor is not None else self.directory / name
            fd = os.open(path, flags, dir_fd=access.descriptor)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(stream.fileno())
                if not _regular(before) or not _same_file_across_apis(expected, before):
                    _fail("storage_unavailable")
                raw = stream.read(maximum + 1)
                after = os.fstat(stream.fileno())
            current = access.stat(name)
            self._guard()
            if (
                len(raw) != expected.st_size
                or not _regular(current)
                or _stamp(before) != _stamp(after)
                or _stamp(expected) != _stamp(current)
            ):
                _fail("storage_unavailable")
            return raw

    def _write(self, access: _DirectoryAccess, name: str, raw: bytes) -> None:
        self._guard()
        # A partial first write already names its intent, so same-ID retries cannot replay it.
        staged = name + ".pending"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        path: str | Path = staged if access.descriptor is not None else self.directory / staged
        fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=access.descriptor)
        with os.fdopen(fd, "wb") as stream:
            identity = _identity(os.fstat(stream.fileno()))
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        info = access.stat(staged)
        if _identity(info) != identity or self._read(staged, {staged: info}, len(raw)) != raw:
            _fail("storage_unavailable")
        access.rename(staged, name)
        if access.descriptor is not None:
            os.fsync(access.descriptor)
        info = access.stat(name)
        if _identity(info) != identity or self._read(name, {name: info}, len(raw)) != raw:
            _fail("storage_unavailable")

    @staticmethod
    def _name(identity: str, member: str) -> str:
        return f"start-{identity}.{member}"

    @staticmethod
    def _counts(inventory: dict[str, os.stat_result]) -> tuple[set[str], dict[str, int]]:
        identities = set()
        unknown = 0
        for name in inventory:
            match = _MEMBER.fullmatch(name)
            if match is None:
                unknown += 1
            else:
                identities.add(match[1])
        return identities, {
            "request_slots": len(identities) + unknown,
            "known_requests": len(identities),
            "unknown_entries": unknown,
            "total_bytes": sum(info.st_size for info in inventory.values()),
        }

    def _envelope(
        self, identity: str, inventory: dict[str, os.stat_result]
    ) -> tuple[dict[str, Any], bytes]:
        raw = self._read(self._name(identity, "request.json"), inventory, MAX_ENVELOPE_BYTES)
        envelope = _object(
            document(raw),
            {"schema_version", "request_id", "job_id", "created_at", "command", "command_sha256"},
        )
        command = start_command(envelope["command"])
        created = envelope["created_at"]
        if (
            type(envelope["schema_version"]) is not int
            or envelope["schema_version"] != 1
            or envelope["request_id"] != identity
            or command["request_id"] != identity
            or not _match(envelope["job_id"], _ID)
            or envelope["command_sha256"] != _sha(_encode(command))
            or not isinstance(created, str)
            or len(created) > 40
            or datetime.fromisoformat(created).utcoffset() != UTC.utcoffset(None)
            or raw != _encode(envelope)
        ):
            _fail("history_invalid")
        return envelope, raw

    @staticmethod
    def _binding(envelope: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "request_id": envelope["request_id"],
            "command_sha256": envelope["command_sha256"],
            "preview_sha256": envelope["command"]["expected_preview_sha256"],
        }

    def _projection(self, envelope: dict[str, Any] | None) -> dict[str, Any]:
        if envelope is None:
            return {"job_binding": "unavailable", "job": None}
        try:
            self._guard()
            path = self.workspace / "sessions.sqlite"
            before = path.lstat()
            if not _regular(before):
                raise ValueError("unverified job database")
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA query_only=ON")
                row = db.execute(
                    "SELECT id,kind,state,outcome,error,substr(config,1,?) AS config "
                    "FROM jobs WHERE id=?",
                    (MAX_RESULT_BYTES + 1, envelope["job_id"]),
                ).fetchone()
            self._guard()
            if _identity(path.lstat()) != _identity(before):
                raise ValueError("job database replaced")
            if row is None:
                return {"job_binding": "absent", "job": None}
            if not isinstance(row["config"], str) or len(row["config"].encode()) > MAX_RESULT_BYTES:
                raise ValueError("invalid job configuration")
            config = document(row["config"].encode())
            if row["kind"] != "run" or _encode(config.get("_task_start_intent")) != _encode(
                self._binding(envelope)
            ):
                return {"job_binding": "mismatch", "job": None}
            if row["state"] not in {
                "queued",
                "running",
                "finished",
                "error",
                "cancelled",
                "interrupted",
            } or any(
                row[key] is not None and (not isinstance(row[key], str) or len(row[key]) > maximum)
                for key, maximum in (("outcome", 256), ("error", 1000))
            ):
                raise ValueError("invalid historical job state")
            return {
                "job_binding": "matched",
                "job": {key: row[key] for key in ("id", "state", "outcome", "error")},
            }
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            return {"job_binding": "unavailable", "job": None}

    def _result(
        self,
        identity: str,
        envelope: dict[str, Any],
        request_raw: bytes,
        inventory: dict[str, os.stat_result],
    ) -> dict[str, Any]:
        prefix = f"start-{identity}."
        if {n.removeprefix(prefix) for n in inventory if n.startswith(prefix)} != {
            "request.json",
            "result.json",
            "committed.json",
        }:
            _fail("history_incomplete")
        raw = self._read(self._name(identity, "result.json"), inventory, MAX_RESULT_BYTES)
        result = _object(
            document(raw),
            {"precheck", "dispatch", "code", "detail", "job_id", "preview", "preview_sha256"},
        )
        commit_raw = self._read(
            self._name(identity, "committed.json"), inventory, MAX_METADATA_BYTES
        )
        expected_commit = {
            "schema_version": 1,
            "request_id": identity,
            "files": {
                "request.json": {"bytes": len(request_raw), "sha256": _sha(request_raw)},
                "result.json": {"bytes": len(raw), "sha256": _sha(raw)},
            },
        }
        if commit_raw != _encode(expected_commit) or raw != _encode(result):
            _fail("history_invalid")
        preview = result["preview"]
        if (
            result["precheck"] not in {"accepted", "rejected", "unknown"}
            or result["dispatch"] not in {"accepted", "not_attempted", "unknown"}
            or result["code"] not in _MESSAGES
            or not isinstance(result["detail"], str)
            or len(result["detail"]) > 512
            or result["job_id"] not in {None, envelope["job_id"]}
            or ((preview is None) != (result["preview_sha256"] is None))
            or (
                preview is not None
                and (
                    not isinstance(preview, dict)
                    or len(_encode(preview)) > MAX_PREVIEW_BYTES
                    or _sha(_encode(preview)) != result["preview_sha256"]
                )
            )
            or (
                result["dispatch"] == "accepted"
                and (
                    result["precheck"] != "accepted"
                    or result["code"] != "submitted"
                    or result["job_id"] != envelope["job_id"]
                )
            )
            or (
                result["precheck"] == "accepted"
                and result["preview_sha256"] != envelope["command"]["expected_preview_sha256"]
            )
        ):
            _fail("history_invalid")
        return result

    def _record(self, identity: str, inventory: dict[str, os.stat_result]) -> dict[str, Any]:
        envelope = None
        result = None
        problems = []
        try:
            envelope, raw = self._envelope(identity, inventory)
            result = self._result(identity, envelope, raw, inventory)
        except (TaskStartError, ValueError, TypeError, KeyError, OverflowError) as error:
            code = (
                error.code
                if isinstance(error, TaskStartError) and error.code == "history_incomplete"
                else "history_invalid"
            )
            problems.append(_problem(code))
        command = None if envelope is None else envelope["command"]
        return {
            "schema_version": 1,
            "scope": _SCOPE,
            "request_id": identity,
            "created_at": None if envelope is None else envelope["created_at"],
            "command_sha256": None if envelope is None else envelope["command_sha256"],
            "expected_preview_sha256": None
            if command is None
            else command["expected_preview_sha256"],
            "config": None if command is None else command["config"],
            "role_label": None if command is None else command["role_label"],
            "record_state": "complete" if result is not None else "incomplete",
            "result": result,
            "projection": self._projection(envelope),
            "problems": problems,
            "read_only": True,
            "ready_for_user_acceptance": False,
        }

    def get(self, identity: str) -> dict[str, Any]:
        if not _match(identity, _ID):
            _fail("not_found")
        with self._operation():
            inventory = self._inventory()
            if identity not in self._counts(inventory)[0]:
                _fail("not_found")
            return document(_encode(self._record(identity, inventory)))

    def catalog(self) -> dict[str, Any]:
        with self._operation():
            inventory = self._inventory()
            identities, counts = self._counts(inventory)
            records = []
            for identity in sorted(identities):
                record = self._record(identity, inventory)
                config = record.pop("config")
                record["selection"] = (
                    {k: config[k] for k in ("job", "map_id", "mission")}
                    if isinstance(config, dict)
                    and all(
                        isinstance(config.get(k), str) and len(config[k]) <= 80
                        for k in ("job", "map_id", "mission")
                    )
                    else None
                )
                if record["result"] is not None:
                    record["result"].pop("preview")
                records.append(record)
            counts["complete"] = sum(r["record_state"] == "complete" for r in records)
            counts["incomplete"] = len(records) - counts["complete"]
            return document(
                _encode(
                    {
                        "schema_version": 1,
                        "scope": _SCOPE,
                        "inventory": counts,
                        "records": records,
                        "read_only": True,
                        "ready_for_user_acceptance": False,
                    }
                )
            )

    def _prepare(self, command: dict[str, Any]) -> PreparedRun:
        if self._manager is None or self._validate_config is None:
            _fail("storage_unavailable")
        config = self._validate_config(document(_encode(command["config"])))
        if config.get("kind") != "run":
            raise ValueError("only offline run starts are supported")
        prepared = self._manager.prepare_run(config, role_label=command["role_label"])
        if len(_encode(prepared.preview)) > MAX_PREVIEW_BYTES:
            raise ValueError("task preview exceeds the bounded contract")
        return prepared

    @staticmethod
    def _precheck_code(command: dict[str, Any]) -> str:
        config = command["config"]
        if command["role_label"] is not None:
            if not isinstance(config.get("input_profile"), dict) or not isinstance(
                config.get("input_confirmation"), dict
            ):
                return "role_confirmation_required"
            try:
                profile = InputBindingProfile.from_manifest(config["input_profile"])
                confirmed, _ = verify_input_profile_confirmation(config["input_confirmation"])
                if profile != confirmed or profile.profile_id != command["role_label"]:
                    return "role_mismatch"
            except (ValueError, TypeError, KeyError, OverflowError):
                return "role_mismatch"
        return "invalid_configuration"

    def preview(self, value: object) -> dict[str, Any]:
        command = preview_command(value)
        try:
            prepared = self._prepare(command)
            preview, digest, problems = prepared.preview, prepared.preview_sha256, []
        except (ValueError, TypeError, KeyError, OverflowError):
            preview, digest, problems = None, None, [_problem(self._precheck_code(command))]
        return {
            "schema_version": 1,
            "scope": "project_owned_synthetic_task_preview",
            "ready": preview is not None,
            "preview": preview,
            "preview_sha256": digest,
            "problems": problems,
            "read_only": True,
        }

    def start(self, value: object) -> tuple[dict[str, Any], bool]:
        command = start_command(value)
        identity = command["request_id"]
        with self._operation(write=True):
            inventory = self._inventory()
            identities, counts = self._counts(inventory)
            if identity in identities:
                try:
                    envelope, _ = self._envelope(identity, inventory)
                except (TaskStartError, ValueError, TypeError, KeyError):
                    return self._record(identity, inventory), False
                if _encode(envelope["command"]) != _encode(command):
                    _fail("request_conflict")
                return self._record(identity, inventory), False
            reserve = 2 * (MAX_ENVELOPE_BYTES + MAX_RESULT_BYTES + MAX_METADATA_BYTES)
            if (
                counts["request_slots"] >= MAX_REQUESTS
                or counts["total_bytes"] + reserve > MAX_TOTAL_BYTES
                or len(inventory) + 6 > MAX_PATHS
            ):
                _fail("storage_full")
            envelope = {
                "schema_version": 1,
                "request_id": identity,
                "job_id": uuid4().hex,
                "created_at": datetime.now(UTC).isoformat(),
                "command": command,
                "command_sha256": _sha(_encode(command)),
            }
            request_raw = _encode(envelope)
            with self._access(create=True) as access:
                self._write(access, self._name(identity, "request.json"), request_raw)
                prepared = None
                code = "precheck_unknown"
                precheck, dispatch, job_id = "unknown", "not_attempted", None
                try:
                    prepared = self._prepare(command)
                except (ValueError, TypeError, KeyError, OverflowError):
                    code, precheck = self._precheck_code(command), "rejected"
                except Exception:
                    code = "precheck_unknown"
                else:
                    if prepared.preview_sha256 != command["expected_preview_sha256"]:
                        code, precheck = "stale_preview", "rejected"
                    else:
                        self._guard()
                        self._owner()
                        precheck = "accepted"
                        assert self._manager is not None
                        try:
                            job_id = self._manager.submit_prepared_run(
                                prepared,
                                identity=envelope["job_id"],
                                intent_binding=self._binding(envelope),
                            )
                            if job_id != envelope["job_id"]:
                                raise RuntimeError("submission returned a different job identity")
                            code, dispatch = "submitted", "accepted"
                        except SubmissionRejected as error:
                            code, precheck = error.code, "rejected"
                        except Exception:
                            code, dispatch = "dispatch_unknown", "unknown"
                            job_id = None
                            projection = self._projection(envelope)
                            if projection["job_binding"] == "matched":
                                job_id = projection["job"]["id"]
                result = {
                    "precheck": precheck,
                    "dispatch": dispatch,
                    "code": code,
                    "detail": _MESSAGES[code],
                    "job_id": job_id,
                    "preview": None if prepared is None else prepared.preview,
                    "preview_sha256": None if prepared is None else prepared.preview_sha256,
                }
                result_raw = _encode(result)
                if len(result_raw) > MAX_RESULT_BYTES:
                    _fail("storage_full")
                self._write(access, self._name(identity, "result.json"), result_raw)
                commit = {
                    "schema_version": 1,
                    "request_id": identity,
                    "files": {
                        "request.json": {"bytes": len(request_raw), "sha256": _sha(request_raw)},
                        "result.json": {"bytes": len(result_raw), "sha256": _sha(result_raw)},
                    },
                }
                self._write(access, self._name(identity, "committed.json"), _encode(commit))
            return self._record(identity, self._inventory()), True
