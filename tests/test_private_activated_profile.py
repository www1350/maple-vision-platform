"""Authored passive counterexamples; only the separate Windows run proves Shell reopening."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import verify_private_carrier_entry as gate
from scripts.private_outer_installer import activated_profile as profile
from scripts.private_outer_installer import manager_frame as frame


@pytest.fixture
def closed(tmp_path):
    state = tmp_path / "state"
    manager = state / "manager"
    manager.mkdir(parents=True)
    release, workspace = "a" * 32, "b" * 32
    active = {
        "schema_version": 1,
        "revision": 1,
        "release_id": release,
        "workspace_id": workspace,
        "nonce": "c" * 32,
    }
    with closing(sqlite3.connect(manager / "manager.sqlite")) as db:
        db.executescript(
            "PRAGMA user_version=1;"
            "CREATE TABLE entries(kind TEXT,id TEXT,raw TEXT,sha256 TEXT,PRIMARY KEY(kind,id));"
            "CREATE TABLE active(id INTEGER PRIMARY KEY,raw TEXT,sha256 TEXT);"
        )
        raw = profile.canonical(active)
        db.execute("INSERT INTO active VALUES(1,?,?)", (raw.decode(), gate.digest(raw)))
        for kind, selected, content in (
            ("releases", release, "bundle"),
            ("workspaces", workspace, "data"),
        ):
            folder = manager / kind / selected
            (folder / content).mkdir(parents=True)
            raw = profile.canonical({"kind": kind, "id": selected})
            (folder / "receipt.json").write_bytes(raw)
            db.execute(
                "INSERT INTO entries VALUES(?,?,?,?)",
                (kind, selected, raw.decode(), gate.digest(raw)),
            )
        db.commit()
    events = [
        {
            "kind": "runtime_launch_requested",
            "data": {
                "instance_id": "d" * 32,
                "release_id": release,
                "workspace_id": workspace,
            },
        },
        {
            "kind": "runtime_stopped",
            "data": {
                "instance_id": "d" * 32,
                "receipt": {
                    "instance_id": "d" * 32,
                    "graceful": True,
                    "parent_disconnected": False,
                    "exit_code": 0,
                },
            },
        },
    ]
    with closing(sqlite3.connect(manager / "manager-runtime.sqlite")) as db:
        db.executescript(
            "PRAGMA user_version=1; CREATE TABLE events("
            "revision INTEGER PRIMARY KEY,raw BLOB,sha256 TEXT);"
        )
        previous = None
        for revision, event in enumerate(events, 1):
            raw = profile.canonical(
                dict(event, schema_version=1, revision=revision, previous_sha256=previous)
            )
            previous = gate.digest(raw)
            db.execute("INSERT INTO events VALUES(?,?,?)", (revision, raw, previous))
        db.commit()
    return SimpleNamespace(state=state, manager=manager, release=release, workspace=workspace)


def observe(closed, **overrides):
    return profile.closed_databases(
        gate,
        closed.state,
        **{"release_id": closed.release, "workspace_id": closed.workspace, **overrides},
    )


def test_closed_activation_reads_original_bytes_without_creating_sidecars(closed):
    before = gate.inventory(closed.state)
    first = observe(closed)
    assert first == observe(closed)
    assert first["active"]["release_id"] == closed.release
    assert first["normally_closed_instances"] == ["d" * 32]
    assert gate.inventory(closed.state) == before
    with pytest.raises(AssertionError, match="different or inactive"):
        observe(closed, workspace_id="e" * 32)


@pytest.mark.parametrize("change", ["sidecar", "missing_entry", "receipt", "boolean_revision"])
def test_closed_activation_rejects_unclosed_or_changed_selection(closed, change):
    if change == "sidecar":
        (closed.manager / "manager.sqlite-wal").write_bytes(b"preserve this WAL")
    elif change == "receipt":
        (closed.manager / "releases" / closed.release / "receipt.json").write_bytes(b"changed")
    else:
        with closing(sqlite3.connect(closed.manager / "manager.sqlite")) as db:
            if change == "missing_entry":
                db.execute("DELETE FROM entries WHERE kind='workspaces'")
            else:
                active = json.loads(db.execute("SELECT raw FROM active").fetchone()[0])
                active["revision"] = True
                raw = profile.canonical(active)
                db.execute("UPDATE active SET raw=?,sha256=?", (raw.decode(), gate.digest(raw)))
            db.commit()
    before = gate.inventory(closed.state)
    with pytest.raises(AssertionError):
        observe(closed)
    assert gate.inventory(closed.state) == before


@pytest.mark.parametrize("change", ["unclosed", "chain", "boolean_exit"])
def test_closed_activation_rejects_unproved_or_changed_runtime_exit(closed, change):
    with closing(sqlite3.connect(closed.manager / "manager-runtime.sqlite")) as db:
        if change == "unclosed":
            db.execute("DELETE FROM events WHERE revision=2")
        else:
            event = json.loads(db.execute("SELECT raw FROM events WHERE revision=2").fetchone()[0])
            if change == "chain":
                event["previous_sha256"] = "0" * 64
            else:
                event["data"]["receipt"]["exit_code"] = False
            raw = profile.canonical(event)
            db.execute("UPDATE events SET raw=?,sha256=? WHERE revision=2", (raw, gate.digest(raw)))
        db.commit()
    with pytest.raises(AssertionError):
        observe(closed)


def activation_receipts(closed, tmp_path):
    output = tmp_path / "activation"
    capture = output / "manager-evidence" / ("f" * 32)
    capture.mkdir(parents=True)
    files = []
    for name in ("manager.sqlite", "manager-runtime.sqlite"):
        raw = (closed.manager / name).read_bytes()
        (capture / name).write_bytes(raw)
        files.append(
            {
                "source_path": name,
                "artifact_path": (capture / name).relative_to(output).as_posix(),
                "bytes": len(raw),
                "sha256": gate.digest(raw),
                "method": "sqlite_consistent_backup",
            }
        )
    index = {
        "schema_version": 1,
        "scope": "actual_manager_records_outside_temporary_installations",
        "complete": True,
        "ready_for_user_acceptance": False,
        "artifact_errors": [],
        "missing_paths": [],
        "files": files,
    }
    index_raw = profile.canonical(index) + b"\n"
    (capture / "index.json").write_bytes(index_raw)
    cleanup = {
        "schema_version": 1,
        "completed": True,
        "facts": {
            "controller_busy": False,
            "controller_closed": True,
            "tasks_closed": True,
            "root_released": True,
            "window_released": True,
            "service_closed": True,
            "owned_child": None,
            "worker_threads": [{"alive": False}],
        },
    }
    (output / "native-cleanup.json").write_bytes(profile.canonical(cleanup) + b"\n")
    manifest, link_sha = "1" * 64, "2" * 64
    location = {"carrier_manifest_sha256": manifest}
    report = {
        "schema_version": 1,
        "scope": profile.ACTIVATION_SCOPE,
        "passed": True,
        "phase": "completed",
        "clean_machine_verified": False,
        "same_shortcut_window_activation": False,
        "ready_for_user_acceptance": False,
        "same_installed_profile": True,
        "original_carrier_unchanged": True,
        "retained_data_reopened": True,
        "source_link_sha256": link_sha,
        "release_id": closed.release,
        "workspace_id": closed.workspace,
        "cleanup": cleanup,
        "manager_evidence": {
            "complete": True,
            "artifact_errors": [],
            "index_path": (capture / "index.json").relative_to(output).as_posix(),
            "index_bytes": len(index_raw),
            "index_sha256": gate.digest(index_raw),
            "file_count": len(files),
            "bytes": sum(row["bytes"] for row in files),
        },
        "location": location,
        "closed_profile": gate.inventory(closed.state),
        "closed_databases": observe(closed),
    }
    path = output / "activation-report.json"
    raw = profile.canonical(report)
    path.write_bytes(raw)
    exited = {
        "schema_version": 1,
        "scope": "held_engineering_driver_process_exit",
        "passed": True,
        "normal_exit_observed": True,
        "held_Popen_exit_code": 0,
        "cleanup": {"terminate_requested": False, "kill_requested": False},
        "failure": None,
        "artifact_errors": [],
        "operation_timeouts": [],
        "operation_timeout_record_error": None,
        "lifecycle_stages": ["main_started", "post_verify", "main_returning", "atexit_reached"],
        "scenario_report": {"path": str(path), "bytes": len(raw), "sha256": gate.digest(raw)},
    }
    exit_path = tmp_path / "driver-exit.json"
    exit_path.write_bytes(profile.canonical(exited))
    return path, exit_path, report, exited, location, manifest, link_sha, capture


@pytest.mark.parametrize(
    "change", [None, "driver_exit", "report_changed", "evidence_changed", "profile_changed"]
)
def test_real_reopen_requires_bound_exit_original_evidence_and_unchanged_profile(
    closed, tmp_path, monkeypatch, change
):
    path, exit_path, report, exited, location, manifest, link_sha, capture = activation_receipts(
        closed, tmp_path
    )
    monkeypatch.setattr(gate, "verify_location", lambda *_: location)
    if change == "driver_exit":
        exited["held_Popen_exit_code"] = False
        exit_path.write_bytes(profile.canonical(exited))
    elif change == "report_changed":
        report["release_id"] = "0" * 32
        path.write_bytes(profile.canonical(report))
    elif change == "evidence_changed":
        (capture / "manager.sqlite").write_bytes(b"changed backup")
    elif change == "profile_changed":
        (closed.manager / "unexpected-restarted-task.json").write_bytes(b"unexpected")

    def load():
        return profile.load_activation(
            gate,
            path,
            exit_path,
            target=tmp_path / "target",
            state=closed.state,
            manifest=manifest,
            link_sha256=link_sha,
        )

    if change is None:
        prior, inputs = load()
        assert prior == report and len(inputs) == 2
    else:
        with pytest.raises(AssertionError):
            load()


def test_activated_visual_mode_keeps_static_labels_and_rejects_uninstalled_caption(monkeypatch):
    original_open = Path.open

    def ansi_open(path, mode="r", buffering=-1, encoding=None, errors=None, newline=None):
        # Exercise the hosted Windows ANSI default even on a UTF-8 development host.
        if path == frame.REFERENCE and "b" not in mode and encoding in {None, "locale"}:
            encoding = "cp1252"
        return original_open(path, mode, buffering, encoding, errors, newline)

    monkeypatch.setattr(Path, "open", ansi_open)
    reference = json.loads(frame.REFERENCE.read_text(encoding="utf-8"))
    matches = {name: [row["source_rect"]] for name, row in reference["labels"].items()}
    assert frame.complete_layout(matches)
    assert not frame.complete_layout(matches, activated=True)
    matches["new_state"] = []
    assert frame.complete_layout(matches, activated=True)
    assert not frame.complete_layout(matches)
    matches["primary"] = []
    assert not frame.complete_layout(matches, activated=True)


def test_initial_and_activated_reopen_arguments_are_mutually_exclusive(tmp_path):
    driver = (
        Path(__file__).resolve().parents[1]
        / "scripts/private_outer_installer/verify_installed_shortcut.py"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(driver),
            "link",
            "target",
            "manifest",
            str(tmp_path / "out"),
            "--reopen-from",
            "initial.json",
            "--activated-from",
            "activation.json",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2 and "not allowed with argument" in result.stderr
    assert not (tmp_path / "out").exists()
