"""Trusted manager child runner, launched with a release's actual isolated Python.

The private inherited pipes identify this child. No existing HTTP server is
discovered, adopted or killed. Public HTTP admission starts closed, and ordinary
shutdown is accepted only with no queued/running jobs or in-flight requests.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib.metadata
import json
import os
import socket
import sqlite3
import stat
import sys
import threading
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import uuid4

MAX_MESSAGE = 128 * 1024


def canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def read_message(stream: Any) -> dict[str, Any] | None:
    raw = stream.readline(MAX_MESSAGE + 1)
    if not raw:
        return None
    if len(raw) > MAX_MESSAGE or not raw.endswith("\n"):
        raise ValueError("private command exceeds its framing budget")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("private command must be an object")
    return value


def checked_directory(path: Path) -> Path:
    path = path.absolute()
    if ".." in path.parts:
        raise ValueError("managed child directory contains parent traversal")
    for candidate in (path, *path.parents):
        info = candidate.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
        ):
            raise ValueError("managed child paths cannot cross links or reparse points")
    return path


def checked_file(path: Path, *, missing: bool = False) -> Path:
    checked_directory(path.parent)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return path
        raise
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & 0x400
    ):
        raise ValueError("managed child file cannot be a link or reparse point")
    return path


def package_identity() -> dict[str, Any]:
    import maple_vision

    root = Path(maple_vision.__file__).resolve().parent
    prefix = Path(sys.prefix).resolve()
    if not root.is_relative_to(prefix) or sys.prefix == sys.base_prefix:
        raise ValueError("managed package must come from this isolated release environment")
    records: list[dict[str, Any]] = []
    total = 0
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.relative_to(root).parts:
            continue
        if path.is_symlink() or path.is_junction():
            raise ValueError("installed managed package contains a link")
        if path.is_dir():
            continue
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4 * 1024 * 1024:
            raise ValueError("installed package member is not a bounded regular file")
        raw = path.read_bytes()
        total += len(raw)
        if len(raw) > 4 * 1024 * 1024 or total > 64 * 1024 * 1024 or len(records) >= 2048:
            raise ValueError("managed package inventory exceeds its budget")
        records.append(
            {
                "path": "maple_vision/" + path.relative_to(root).as_posix(),
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
    from maple_vision import acceptance_ledger

    return {
        "version": importlib.metadata.version("maple-vision-platform"),
        "python": str(Path(sys.executable).absolute()),
        "prefix": str(prefix),
        "module": str(root / "__init__.py"),
        "package_tree_sha256": hashlib.sha256(canonical(records)).hexdigest(),
        "package_files": len(records),
        "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "capabilities": {
            "acceptance_copy_migration_to_v2": callable(
                getattr(acceptance_ledger, "migrate_acceptance_directory", None)
            )
        },
    }


class AdmissionGate:
    """The loop serializes admission with the actual idle check before shutdown."""

    def __init__(self, application: Any) -> None:
        self.application = application
        self.active = False
        self.draining = False
        self.inflight = 0
        self.lock = asyncio.Lock()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> Any:
        if scope["type"] not in {"http", "websocket"}:
            return await self.application(scope, receive, send)
        async with self.lock:
            if not self.active or self.draining:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1013})
                else:
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 503,
                            "headers": [
                                (b"content-type", b"application/json"),
                                (b"cache-control", b"no-store"),
                            ],
                        }
                    )
                    await send(
                        {
                            "type": "http.response.body",
                            "body": b'{"detail":"managed instance is not accepting requests"}',
                        }
                    )
                return
            self.inflight += 1
        try:
            await self.application(scope, receive, send)
        finally:
            async with self.lock:
                self.inflight -= 1

    def busy_jobs(self) -> list[dict[str, str]]:
        manager = self.application.state.manager
        with manager.db() as db:
            rows = db.execute(
                "SELECT id,state FROM jobs WHERE state IN ('queued','running') ORDER BY id LIMIT 65"
            ).fetchall()
        busy = [{"id": row[0], "state": row[1]} for row in rows]
        for attribute, label in (
            ("desktop_observations", "observation"),
            ("owned_desktop_practice", "owned desktop practice"),
            ("owned_desktop_feedback", "owned desktop feedback"),
        ):
            service = getattr(self.application.state, attribute, None)
            if service is None:
                continue
            service_jobs = service.busy_jobs()
            if (
                not isinstance(service_jobs, list)
                or len(service_jobs) > 1
                or any(
                    not isinstance(row, dict)
                    or set(row) != {"id", "state"}
                    or not isinstance(row["id"], str)
                    or not row["id"]
                    or not isinstance(row["state"], str)
                    or not row["state"]
                    for row in service_jobs
                )
            ):
                raise ValueError(f"invalid {label} worker inventory for managed shutdown")
            busy.extend(service_jobs)
        if len(busy) > 64:
            raise ValueError("busy job inventory exceeds the managed shutdown budget")
        return busy

    def close_observations(self) -> dict[str, Any]:
        """Confirm actual worker exit after lifespan; unknown state is not graceful."""
        observations = getattr(self.application.state, "desktop_observations", None)
        if observations is None:
            # The unchanged historical A package predates this service.
            return {"present": False, "closed": True, "worker_alive": False}
        try:
            result = observations.close()
            if (
                not isinstance(result, dict)
                or type(result.get("closed")) is not bool
                or type(result.get("worker_alive")) is not bool
            ):
                raise ValueError("observation close did not return an actual worker state")
            return {"present": True, **result}
        except Exception as exc:
            return {
                "present": True,
                "closed": False,
                "worker_alive": None,
                "error_type": type(exc).__name__,
            }

    def close_owned_desktop_practice(self) -> dict[str, Any]:
        """Request stop; only the actual job returning may qualify its close."""
        practice = getattr(self.application.state, "owned_desktop_practice", None)
        if practice is None:
            # The unchanged historical A package predates this service.
            return {"present": False, "closed": True, "job_running": False}
        try:
            result = practice.close()
            if (
                not isinstance(result, dict)
                or set(result) != {"closed", "job_running"}
                or type(result["closed"]) is not bool
                or type(result["job_running"]) is not bool
            ):
                raise ValueError("owned desktop practice close did not return an actual job state")
            return {"present": True, **result}
        except Exception as exc:
            return {
                "present": True,
                "closed": False,
                "job_running": None,
                "error_type": type(exc).__name__,
            }

    def close_owned_desktop_feedback(self) -> dict[str, Any]:
        """Close write admission without blocking the HTTP event loop."""
        feedback = getattr(self.application.state, "owned_desktop_feedback", None)
        if feedback is None:
            return {"present": False, "closed": True, "job_running": False}
        try:
            result = feedback.close(wait=False)
            if (
                not isinstance(result, dict)
                or set(result) != {"closed", "job_running"}
                or type(result["closed"]) is not bool
                or type(result["job_running"]) is not bool
            ):
                raise ValueError(
                    "owned desktop feedback close did not return its actual work state"
                )
            return {"present": True, **result}
        except Exception as exc:
            return {
                "present": True,
                "closed": False,
                "job_running": None,
                "error_type": type(exc).__name__,
            }

    def exit_status(self, parent_disconnected: bool) -> dict[str, Any]:
        practice_close = self.close_owned_desktop_practice()
        practice_ended = practice_close["closed"] is True and practice_close["job_running"] is False
        feedback_close = self.close_owned_desktop_feedback()
        feedback_ended = feedback_close["closed"] is True and feedback_close["job_running"] is False
        observation_close = self.close_observations()
        observation_ended = (
            observation_close["closed"] is True and observation_close["worker_alive"] is False
        )
        return {
            "event": "stopped",
            "graceful": (
                self.draining
                and not parent_disconnected
                and practice_ended
                and feedback_ended
                and observation_ended
            ),
            "parent_disconnected": parent_disconnected,
            "jobs_automatically_started": False,
            "observation_service_close": observation_close,
            "owned_desktop_practice_close": practice_close,
            "owned_desktop_feedback_close": feedback_close,
        }

    async def control(self, action: str, server: Any) -> dict[str, Any]:
        async with self.lock:
            busy = self.busy_jobs()
            status = {
                "busy_jobs": busy,
                "inflight_requests": self.inflight,
                "admission_open": self.active and not self.draining,
            }
            if action == "status":
                return {"state": "running", **status}
            if action == "activate":
                if self.draining:
                    raise ValueError("a draining instance cannot reopen admission")
                self.active = True
                return {"state": "running", **status, "admission_open": True}
            if action != "shutdown":
                raise ValueError("unsupported private runtime command")
            if busy or self.inflight:
                return {"state": "busy", **status, "shutdown_requested": False}
            self.draining, self.active = True, False
            server.should_exit = True
            return {
                "state": "stopping",
                **status,
                "admission_open": False,
                "shutdown_requested": True,
            }

    async def parent_disconnected(self, server: Any) -> None:
        # Losing the owning pipe is not a successful normal-exit receipt. Deny
        # new HTTP work, request irreversible stop of the owned practice, and
        # wait for already-admitted jobs to actually return without any replay.
        async with self.lock:
            self.draining, self.active = True, False
        self.close_owned_desktop_practice()
        self.close_owned_desktop_feedback()
        while self.inflight or self.busy_jobs():
            await asyncio.sleep(0.05)
        server.should_exit = True


async def serve(configuration: dict[str, Any], identity: dict[str, Any], send: Any) -> None:
    import uvicorn

    from maple_vision.workbench_api import create_app

    workspace = checked_directory(Path(configuration["workspace"]))
    bundle = checked_directory(Path(configuration["bundle"]))
    instance = checked_directory(Path(configuration["instance_directory"]))
    examples = Path(identity["module"]).parent / "resources" / "practice"
    app = create_app(workspace, examples, installed_bundle=bundle)
    gate = AdmissionGate(app)
    server = uvicorn.Server(
        uvicorn.Config(
            gate,
            host="127.0.0.1",
            port=0,
            proxy_headers=False,
            log_level="warning",
            access_log=False,
            timeout_graceful_shutdown=30,
        )
    )
    owner_path = instance / "owner.sqlite"
    for suffix in ("", "-journal", "-wal", "-shm"):
        checked_file(Path(str(owner_path) + suffix), missing=True)
    with closing(sqlite3.connect(owner_path, timeout=0)) as owner:
        owner.execute("BEGIN EXCLUSIVE")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            if os.name == "nt":
                listener.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE"), 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(128)
            listener.setblocking(False)
            port = listener.getsockname()[1]
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            while not server.started:
                if serving.done():
                    await serving
                    raise RuntimeError("managed server exited before startup")
                await asyncio.sleep(0.01)
            loop = asyncio.get_running_loop()
            disconnected = threading.Event()

            def commands() -> None:
                try:
                    while True:
                        command = read_message(sys.stdin)
                        if command is None:
                            disconnected.set()
                            asyncio.run_coroutine_threadsafe(gate.parent_disconnected(server), loop)
                            return
                        request_id = command.get("request_id")
                        if (
                            set(command) != {"token", "request_id", "action"}
                            or not isinstance(command["token"], str)
                            or not hmac.compare_digest(command["token"], configuration["token"])
                            or not isinstance(request_id, str)
                            or len(request_id) != 32
                        ):
                            raise ValueError("private runtime authentication failed")
                        answer = asyncio.run_coroutine_threadsafe(
                            gate.control(command["action"], server), loop
                        ).result(timeout=40)
                        send({"event": "response", "request_id": request_id, **answer})
                        if answer.get("shutdown_requested") is True:
                            # Do not leave a daemon thread blocked inside the
                            # buffered stdin reader during interpreter exit.
                            return
                except BaseException:
                    disconnected.set()
                    if not loop.is_closed():
                        asyncio.run_coroutine_threadsafe(gate.parent_disconnected(server), loop)

            thread = threading.Thread(
                target=commands, name="maple-manager-private-control", daemon=True
            )
            thread.start()
            send(
                {
                    "event": "ready",
                    "identity": identity,
                    "pid": os.getpid(),
                    "workspace": str(workspace),
                    "bundle": str(bundle),
                    "instance_id": configuration["instance_id"],
                    "url": f"http://127.0.0.1:{port}/",
                    "admission_open": False,
                }
            )
            await serving
            ended = gate.exit_status(disconnected.is_set())
            # This local receipt allows a later manager to observe a completed
            # child lifetime without adopting a PID or probing an HTTP port.
            # It is written after application lifespan. A still-active or unknown
            # observation worker or owned practice job explicitly prevents a
            # graceful-exit receipt.
            receipt = {
                **ended,
                "schema_version": 1,
                "instance_id": configuration["instance_id"],
                "launch_nonce": configuration["launch_nonce"],
                "identity": identity,
                "workspace": str(workspace),
                "bundle": str(bundle),
                "pid": os.getpid(),
            }
            with checked_file(instance / "exit.json", missing=True).open("xb") as stream:
                stream.write(canonical(receipt) + b"\n")
                stream.flush()
                os.fsync(stream.fileno())
            send(ended)


def migrate(configuration: dict[str, Any], identity: dict[str, Any]) -> dict[str, Any]:
    from maple_vision import acceptance_ledger

    migrate_acceptance_directory = getattr(acceptance_ledger, "migrate_acceptance_directory")

    workspace = checked_directory(Path(configuration["workspace"]))
    acceptance = workspace / "acceptance"
    database = acceptance / "acceptance.sqlite"
    if not database.exists():
        return {"performed": False, "reason": "no_saved_acceptance_database", "identity": identity}
    checked_file(database)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        schema = connection.execute("PRAGMA user_version").fetchone()[0]
    if schema == 2:
        return {"performed": False, "reason": "already_schema_2", "identity": identity}
    if schema != 1:
        raise ValueError("unsupported saved acceptance schema")
    suffix = uuid4().hex
    target = workspace.parent / ("migrated-acceptance-" + suffix)
    retained = workspace.parent / ("retained-acceptance-v1-" + suffix)
    receipt = migrate_acceptance_directory(acceptance, target)
    # Both are new paths inside this new workspace generation's holder. The
    # actual old A workspace/snapshot remains independent and never gets B data.
    os.rename(acceptance, retained)
    os.rename(target, acceptance)
    return {
        "performed": True,
        "source_schema": 1,
        "target_schema": 2,
        "receipt": receipt,
        "retained_copy": retained.name,
        "identity": identity,
    }


def main() -> int:
    # The parent's TextIOWrapper does not set this child's pipe encoding, and
    # isolated Python ignores PYTHONIOENCODING. The private protocol is UTF-8
    # regardless of the Windows code page, including its diagnostic stream.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="strict")
    output = sys.stdout
    sys.stdout = sys.stderr
    configuration = read_message(sys.stdin)
    if (
        configuration is None
        or not isinstance(configuration.get("token"), str)
        or len(configuration["token"]) != 64
    ):
        return 2
    token = configuration["token"]
    lock = threading.Lock()

    def send(value: dict[str, Any]) -> None:
        with lock:
            output.write(canonical({"token": token, **value}).decode() + "\n")
            output.flush()

    try:
        identity = package_identity()
        if configuration["mode"] == "probe":
            send({"event": "probe", "identity": identity})
        elif configuration["mode"] == "migrate":
            send({"event": "migration", **migrate(configuration, identity)})
        elif configuration["mode"] == "serve":
            asyncio.run(serve(configuration, identity, send))
        else:
            raise ValueError("unknown managed child mode")
        return 0
    except BaseException as exc:
        send({"event": "failed", "error_code": type(exc).__name__})
        print(f"Managed child failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
