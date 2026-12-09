"""Passive checks of the exact closed profile used by the installed activation gate.

No product module is imported and no database is opened for writing. The current
workspace is compared by the caller's complete inventory, never by its creation
receipt, whose payload is expected to change during the explicit synthetic task.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path, PurePosixPath

ACTIVATION_SCOPE = "hosted_same_installed_profile_independent_native_activation"
MAX_DATABASE = 16 * 1024 * 1024


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def identity(gate, value):
    gate.require(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None,
        "activated manager identity is invalid",
    )
    return value


def checked_json(gate, raw, digest):
    value = gate.strict_json(raw)
    gate.require(
        isinstance(value, dict) and gate.digest(raw) == digest and canonical(value) == raw,
        "closed manager record bytes or canonical identity differ",
    )
    return value


def closed_databases(gate, state, *, release_id, workspace_id):
    """Bind the selected release/workspace and closed journal without touching SQLite bytes."""
    release_id, workspace_id = identity(gate, release_id), identity(gate, workspace_id)
    manager = gate.plain(Path(state) / "manager")
    result = {}

    def no_sidecars(path):
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(path) + suffix)
            gate.require(
                not sidecar.exists() and not sidecar.is_symlink(),
                "closed activated database has a sidecar; preserve it without checkpointing",
            )

    for name in ("manager.sqlite", "manager-runtime.sqlite"):
        path = gate.plain(manager / name)
        no_sidecars(path)
        original = gate.read(path, MAX_DATABASE)
        no_sidecars(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            objects = {
                (kind, item)
                for kind, item in db.execute("SELECT type,name FROM sqlite_master")
                if not item.startswith("sqlite_")
            }
            gate.require(
                db.execute("PRAGMA user_version").fetchone() == (1,)
                and objects
                == (
                    {("table", "entries"), ("table", "active")}
                    if name == "manager.sqlite"
                    else {("table", "events")}
                ),
                "closed activated manager database schema differs",
            )
            if name == "manager.sqlite":
                rows = db.execute("SELECT id,raw,sha256 FROM active").fetchall()
                gate.require(len(rows) == 1 and rows[0][0] == 1, "active selection is ambiguous")
                active = checked_json(gate, rows[0][1].encode(), rows[0][2])
                gate.require(
                    set(active)
                    == {"schema_version", "revision", "release_id", "workspace_id", "nonce"}
                    and type(active["schema_version"]) is int
                    and active["schema_version"] == 1
                    and type(active["revision"]) is int
                    and 1 <= active["revision"] < 2**53
                    and active["release_id"] == release_id
                    and active["workspace_id"] == workspace_id,
                    "closed manager selected a different or inactive release/workspace",
                )
                identity(gate, active["nonce"])
                result["active"] = active
                result["entries_count"] = db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
                for kind, selected, payload in (
                    ("releases", release_id, "bundle"),
                    ("workspaces", workspace_id, "data"),
                ):
                    rows = db.execute(
                        "SELECT raw,sha256 FROM entries WHERE kind=? AND id=?", (kind, selected)
                    ).fetchall()
                    gate.require(len(rows) == 1, "active selection has no unique registered entry")
                    raw = rows[0][0].encode()
                    receipt = checked_json(gate, raw, rows[0][1])
                    root = manager / kind / selected
                    gate.require(
                        receipt.get("kind") == kind
                        and receipt.get("id") == selected
                        and gate.read(root / "receipt.json", 8 * 1024 * 1024) == raw
                        and gate.plain(root / payload).is_dir(),
                        "active selection differs from its original receipt or owned directory",
                    )
                    result[kind + "_receipt_sha256"] = rows[0][1]
            else:
                rows = db.execute(
                    "SELECT revision,raw,sha256 FROM events ORDER BY revision LIMIT 4097"
                ).fetchall()
                gate.require(0 < len(rows) <= 4096, "activated journal is empty or exceeds budget")
                previous, pending, stopped = None, {}, []
                for index, (revision, raw, digest) in enumerate(rows, 1):
                    gate.require(
                        type(raw) is bytes and len(raw) <= 128 * 1024,
                        "activated journal row is not a bounded BLOB",
                    )
                    event = checked_json(gate, raw, digest)
                    gate.require(
                        revision == index
                        and type(event.get("revision")) is int
                        and event["revision"] == index
                        and type(event.get("schema_version")) is int
                        and event["schema_version"] == 1
                        and event.get("previous_sha256") == previous,
                        "activated journal chain differs",
                    )
                    previous = digest
                    if event.get("kind") == "runtime_launch_requested":
                        data = event["data"]
                        instance = identity(gate, data["instance_id"])
                        gate.require(
                            instance not in pending
                            and instance not in stopped
                            and data["release_id"] == release_id
                            and data["workspace_id"] == workspace_id,
                            "activated journal launch does not bind the selected installation",
                        )
                        pending[instance] = index
                    elif event.get("kind") == "runtime_stopped":
                        data = event["data"]
                        instance, receipt = data["instance_id"], data["receipt"]
                        gate.require(
                            instance in pending
                            and receipt.get("instance_id") == instance
                            and receipt.get("graceful") is True
                            and receipt.get("parent_disconnected") is False
                            and type(receipt.get("exit_code")) is int
                            and receipt["exit_code"] == 0,
                            "activated journal has no matching normal owned shutdown",
                        )
                        pending.pop(instance)
                        stopped.append(instance)
                gate.require(
                    not pending and stopped, "activated journal contains an unclosed launch"
                )
                result.update(
                    events_count=len(rows),
                    events_head_sha256=previous,
                    normally_closed_instances=stopped,
                )
        no_sidecars(path)
        gate.require(
            gate.read(path, MAX_DATABASE) == original,
            "closed activated manager database changed during read",
        )
        no_sidecars(path)
        result[name] = {"bytes": len(original), "sha256": gate.digest(original)}
    return result


def retained_path(gate, root, name):
    path = PurePosixPath(name)
    gate.require(
        isinstance(name, str)
        and name
        and path.as_posix() == name
        and not path.is_absolute()
        and "\\" not in name
        and ":" not in name
        and not any(p in {".", ".."} for p in path.parts),
        "activation evidence path is not a safe relative file",
    )
    return gate.plain(root.joinpath(*path.parts))


def load_activation(gate, path, exit_path, *, target, state, manifest, link_sha256):
    """Require a bound completed activation, its real driver exit, and unchanged saved inputs."""
    raw, exit_raw = gate.read(path, 8 * 1024 * 1024), gate.read(exit_path, 8 * 1024 * 1024)
    prior, exited = gate.strict_json(raw), gate.strict_json(exit_raw)
    gate.require(
        type(prior.get("schema_version")) is int
        and prior["schema_version"] == 1
        and prior.get("scope") == ACTIVATION_SCOPE
        and prior.get("passed") is True
        and prior.get("phase") == "completed"
        and prior.get("clean_machine_verified") is False
        and prior.get("same_shortcut_window_activation") is False
        and prior.get("ready_for_user_acceptance") is False
        and prior.get("same_installed_profile") is True
        and prior.get("original_carrier_unchanged") is True
        and prior.get("retained_data_reopened") is True
        and prior.get("source_link_sha256") == link_sha256,
        "activated reopen requires the exact completed installed-profile activation",
    )
    cleanup, evidence = prior["cleanup"], prior["manager_evidence"]
    facts = cleanup["facts"]
    gate.require(
        cleanup.get("completed") is True
        and facts.get("controller_busy") is False
        and all(
            facts.get(key) is True
            for key in (
                "controller_closed",
                "tasks_closed",
                "root_released",
                "window_released",
                "service_closed",
            )
        )
        and facts.get("owned_child") is None
        and all(worker.get("alive") is False for worker in facts["worker_threads"])
        and evidence.get("complete") is True
        and evidence.get("artifact_errors") == [],
        "activation cleanup or original manager evidence was incomplete",
    )
    gate.require(
        gate.read(path.parent / "native-cleanup.json", 1024 * 1024) == canonical(cleanup) + b"\n",
        "activation original cleanup receipt changed",
    )
    gate.require(
        type(exited.get("schema_version")) is int
        and exited["schema_version"] == 1
        and exited.get("scope") == "held_engineering_driver_process_exit"
        and exited.get("passed") is True
        and exited.get("normal_exit_observed") is True
        and type(exited.get("held_Popen_exit_code")) is int
        and exited["held_Popen_exit_code"] == 0
        and exited["cleanup"].get("terminate_requested") is False
        and exited["cleanup"].get("kill_requested") is False
        and exited.get("failure") is None
        and exited.get("artifact_errors") == []
        and exited.get("operation_timeouts") == []
        and exited.get("operation_timeout_record_error") is None
        and exited.get("lifecycle_stages")
        == ["main_started", "post_verify", "main_returning", "atexit_reached"]
        and canonical(exited.get("scenario_report"))
        == canonical(
            {"path": str(Path(path).absolute()), "bytes": len(raw), "sha256": gate.digest(raw)}
        ),
        "activation driver did not normally exit with this exact scenario report",
    )
    index_raw = gate.read(retained_path(gate, path.parent, evidence["index_path"]), 8 * 1024 * 1024)
    gate.require(
        gate.digest(index_raw) == evidence["index_sha256"]
        and len(index_raw) == evidence["index_bytes"],
        "activation evidence index changed",
    )
    index = gate.strict_json(index_raw)
    gate.require(
        type(index.get("schema_version")) is int
        and index["schema_version"] == 1
        and index.get("scope") == "actual_manager_records_outside_temporary_installations"
        and index.get("ready_for_user_acceptance") is False
        and index.get("complete") is True
        and index.get("artifact_errors") == []
        and not any(row["required"] for row in index["missing_paths"]),
        "activation original manager evidence is incomplete",
    )
    gate.require(
        len(index["files"]) == evidence["file_count"] <= 85000,
        "activation evidence file count differs",
    )
    sources = {row["source_path"] for row in index["files"]}
    gate.require(
        len(sources) == len(index["files"])
        and {"manager.sqlite", "manager-runtime.sqlite"} <= sources,
        "activation evidence omits its original manager databases",
    )
    total = 0
    for row in index["files"]:
        saved = gate.read(retained_path(gate, path.parent, row["artifact_path"]), 128 * 1024 * 1024)
        total += len(saved)
        gate.require(
            len(saved) == row["bytes"]
            and gate.digest(saved) == row["sha256"]
            and total <= 512 * 1024 * 1024,
            "activation original evidence bytes differ",
        )
    gate.require(total == evidence["bytes"], "activation evidence byte total differs")
    actual = {
        "location": gate.verify_location(target, state, manifest),
        "closed_profile": gate.inventory(state),
        "closed_databases": closed_databases(
            gate, state, release_id=prior["release_id"], workspace_id=prior["workspace_id"]
        ),
    }
    for key, value in actual.items():
        gate.require(
            canonical(prior[key]) == canonical(value),
            f"activated profile changed before Shell reopen: {key}",
        )
    return prior, {Path(path): raw, Path(exit_path): exit_raw}
