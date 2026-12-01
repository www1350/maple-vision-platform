"""Authored program-byte fixtures, not installed or native execution evidence."""

import copy
import importlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from test_player_manager_storage import bundle as authored_bundle


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


@pytest.fixture
def programs(monkeypatch):
    directory = Path(__file__).resolve().parents[1] / "scripts" / "player_preview"
    monkeypatch.syspath_prepend(str(directory))
    return importlib.import_module("manager_programs")


def fresh(programs, tmp_path, *, alias=False, complete=True):
    storage = importlib.import_module("manager_storage")
    service = storage.ManagerStorage(tmp_path / "manager")
    path, digest = authored_bundle(tmp_path)
    release = service.import_release(path, digest)
    root = service.release_path(release["release_id"])
    claim = programs.begin_installation_ownership(root, release, operation_id="a" * 32)
    env = root / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    module = env / "lib" / "authored" / "maple_vision" / "__init__.py"
    python.parent.mkdir(parents=True)
    module.parent.mkdir(parents=True)
    python.write_bytes(b"authored non-executable interpreter bytes")
    module.write_bytes(b"# self-authored package fixture\n")
    # Fault injection needs these two files before both Windows Scripts/ and
    # POSIX bin/ in the production case-sensitive path ordering.
    (env / "000-aaa.txt").write_bytes(b"first removable authored fixture")
    (env / "001-bbb.txt").write_bytes(b"second removable authored fixture")
    (env / "keep-until-sorted.txt").write_bytes(b"third authored fixture")
    if alias:
        (env / "lib64").symlink_to("lib", target_is_directory=True)
    identity = {
        "version": release["package"]["version"],
        "prefix": str(env),
        "python": str(python),
        "module": str(module),
        "package_tree_sha256": "a" * 64,
        "package_files": 1,
        "runner_sha256": "b" * 64,
        "capabilities": {},
    }
    receipt = {
        "schema_version": 1,
        "installed": True,
        "manager_installed": True,
        "package": release["package"],
        "source_checkout": release["source_checkout"],
        "installed_identity": identity,
        "ready_for_user_acceptance": False,
    }
    (root / "installation.json").write_bytes(canonical(receipt))
    inventory = (
        programs.complete_installation_ownership(root, release, claim, identity)
        if complete
        else None
    )
    if inventory is not None:
        ordered = sorted(row["path"] for row in inventory["entries"] if row["kind"] != "directory")
        assert ordered[:2] == [".venv/000-aaa.txt", ".venv/001-bbb.txt"]
    return service, release, root, claim, identity, inventory


def preserved(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
        and ".venv" not in path.relative_to(root).parts
        and not path.name.startswith("program-")
    }


def test_fresh_inventory_deletes_only_program_and_preserves_original_material(programs, tmp_path):
    service, release, root, _, _, inventory = fresh(programs, tmp_path)
    workspace = service.create_workspace()
    keep = service.workspace_path(workspace["workspace_id"]) / "业务记录.json"
    keep.write_bytes(b'{"authored_data":true}')
    archive = (root.parent / "archive.zip").read_bytes()
    old = preserved(root)
    assert programs.program_status(root, release)["state"] == "installed"
    plan = programs.plan_program_removal(root, release)
    assert plan["remaining_files"] == 5
    assert len(canonical(plan)) < 4096
    result = programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
    assert result["state"] == "removed" and result["removed_files"] == 5
    assert result["events"] == len(inventory["entries"])
    assert len(canonical(result)) < 4096
    assert not (root / ".venv").exists()
    assert programs.program_status(root, release)["state"] == "removed"
    assert keep.read_bytes() == b'{"authored_data":true}'
    assert (root.parent / "archive.zip").read_bytes() == archive
    assert all((root / name).read_bytes() == raw for name, raw in old.items())
    assert (
        programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32) == result
    )
    assert service.list_releases() == [release]


def test_legacy_scan_cannot_create_deletion_permission(programs, tmp_path):
    storage = importlib.import_module("manager_storage")
    service = storage.ManagerStorage(tmp_path / "manager")
    path, digest = authored_bundle(tmp_path)
    release = service.import_release(path, digest)
    root = service.release_path(release["release_id"])
    (root / ".venv").mkdir()
    (root / ".venv" / "outside-authority.txt").write_bytes(b"unregistered legacy bytes")
    assert programs.program_status(root, release)["state"] == "unsupported"
    assert not (root / "program-maintenance.sqlite").exists()
    with pytest.raises(ValueError, match="fresh"):
        programs.begin_installation_ownership(root, release, operation_id="a" * 32)
    assert (root / ".venv" / "outside-authority.txt").read_bytes() == b"unregistered legacy bytes"


@pytest.mark.parametrize(
    "change", ["fresh_claim", "claim_rehash", "identity_bool", "installation", "seal_twice"]
)
def test_complete_requires_original_fresh_claim_and_actual_identity(programs, tmp_path, change):
    _, release, root, claim, identity, _ = fresh(
        programs, tmp_path, complete=change == "seal_twice"
    )
    if change == "fresh_claim":
        claim = {**claim, "nonce": "c" * 32}
    elif change == "claim_rehash":
        claim["operation_id"] = "c" * 32
        claim = programs._sealed(
            {key: value for key, value in claim.items() if key != "receipt_sha256"}
        )
        (root / programs.CLAIM).write_bytes(canonical(claim))
    elif change == "identity_bool":
        identity["package_files"] = True
    elif change == "installation":
        receipt = json.loads((root / "installation.json").read_bytes())
        receipt["manager_installed"] = 1
        (root / "installation.json").write_bytes(canonical(receipt))
    with pytest.raises(ValueError):
        programs.complete_installation_ownership(root, release, claim, identity)
    assert (root / ".venv" / "000-aaa.txt").exists()


@pytest.mark.parametrize(
    "change",
    [
        "unknown",
        "bytes",
        "identity",
        "missing",
        "hardlink",
        "symlink",
        "inventory_rehash",
        "db_link",
    ],
)
def test_changed_ownership_or_actual_paths_refuse_without_deleting(programs, tmp_path, change):
    _, release, root, _, _, inventory = fresh(programs, tmp_path)
    plan = programs.plan_program_removal(root, release)
    target = root / ".venv" / "001-bbb.txt"
    sentinel = tmp_path / "external-sentinel.txt"
    sentinel.write_bytes(b"must survive")
    if change == "unknown":
        (root / ".venv" / "unregistered.txt").write_bytes(b"unknown")
    elif change == "bytes":
        target.write_bytes(b"X" * target.stat().st_size)
    elif change == "identity":
        raw = target.read_bytes()
        target.rename(target.with_name("moved-outside.txt"))
        target.write_bytes(raw)
    elif change == "missing":
        target.unlink()
    elif change == "hardlink":
        os.link(target, tmp_path / "hardlink")
    elif change == "symlink":
        target.unlink()
        try:
            target.symlink_to(sentinel)
        except OSError:
            pytest.skip("Host does not allow authored symlinks")
    elif change == "inventory_rehash":
        inventory["entries"] = [
            row for row in inventory["entries"] if row["path"] != ".venv/001-bbb.txt"
        ]
        inventory = programs._sealed(
            {key: value for key, value in inventory.items() if key != "receipt_sha256"}
        )
        (root / programs.OWNERSHIP).write_bytes(canonical(inventory))
    else:
        db = root / programs.DATABASE
        moved = tmp_path / "external-maintenance.sqlite"
        db.rename(moved)
        try:
            db.symlink_to(moved)
        except OSError:
            pytest.skip("Host does not allow authored symlinks")
    with pytest.raises((ValueError, OSError)):
        programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
    assert (root / ".venv" / "000-aaa.txt").exists()
    assert sentinel.read_bytes() == b"must survive"
    assert programs.program_status(root, release)["can_remove"] is False


def test_partial_failure_is_persisted_and_new_confirmation_only_removes_remaining(
    programs, tmp_path, monkeypatch
):
    _, release, root, _, _, _ = fresh(programs, tmp_path)
    plan = programs.plan_program_removal(root, release)
    real = programs._remove_entry
    calls = []

    def fail_second(bundle, entry, quarantine):
        calls.append(entry["path"])
        if entry["path"] == ".venv/001-bbb.txt":
            raise PermissionError(13, "authored controlled failure")
        return real(bundle, entry, quarantine)

    monkeypatch.setattr(programs, "_remove_entry", fail_second)
    first = programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
    assert first["state"] == "partial" and first["removed_files"] == 1
    assert first["error_code"] == "access_denied"
    assert calls == [".venv/000-aaa.txt", ".venv/001-bbb.txt"]
    assert programs.program_status(root, release)["state"] == "partial"
    assert (
        programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32) == first
    )
    assert len(calls) == 2
    with pytest.raises(ValueError):
        programs.remove_programs(root, release, expected_plan=plan, operation_id="c" * 32)
    monkeypatch.setattr(programs, "_remove_entry", real)
    second_plan = programs.plan_program_removal(root, release)
    assert second_plan["remaining_files"] == 4 and second_plan["removal_revision"] == 1
    result = programs.remove_programs(
        root, release, expected_plan=second_plan, operation_id="c" * 32
    )
    assert result["state"] == "removed" and result["removed_files"] == 4
    assert result["total_removed_files"] == 5


def test_failure_on_first_file_is_retained_as_partial_not_fresh_installation(
    programs, tmp_path, monkeypatch
):
    _, release, root, _, _, _ = fresh(programs, tmp_path)
    plan = programs.plan_program_removal(root, release)

    def reject(*args):
        raise PermissionError(13, "authored first-file failure")

    monkeypatch.setattr(programs, "_remove_entry", reject)
    result = programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
    assert result["state"] == "partial" and result["removed_files"] == 0
    assert programs.program_status(root, release)["state"] == "partial"
    assert (root / ".venv" / "000-aaa.txt").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX private-quarantine race regression")
def test_swap_between_validation_and_private_rename_is_preserved_and_reported(
    programs, tmp_path, monkeypatch
):
    _, release, root, _, _, _ = fresh(programs, tmp_path)
    plan = programs.plan_program_removal(root, release)
    target = root / ".venv" / "000-aaa.txt"
    owned = target.read_bytes()
    saved = tmp_path / "original-owned.txt"
    real = programs._rename_no_replace
    changed = False

    def swap(source_fd, source, target_fd, name):
        nonlocal changed
        if source == "000-aaa.txt" and not changed:
            changed = True
            target.rename(saved)
            target.write_bytes(b"unregistered concurrent replacement")
        return real(source_fd, source, target_fd, name)

    monkeypatch.setattr(programs, "_rename_no_replace", swap)
    result = programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
    assert result["state"] == "unknown" and result["removed_files"] == 0
    assert target.read_bytes() == b"unregistered concurrent replacement"
    assert saved.read_bytes() == owned
    assert (root / programs.REMOVALS / ("b" * 32) / "result.json").exists()
    assert programs.program_status(root, release)["can_remove"] is False


def test_post_delete_event_failure_remains_unknown_and_never_replays(
    programs, tmp_path, monkeypatch
):
    _, release, root, _, _, _ = fresh(programs, tmp_path)
    plan = programs.plan_program_removal(root, release)
    original = programs._Store.save

    def fail_event(self, name, value, db=None):
        if "/events/" in name:
            raise OSError("authored fault between file deletion and event registration")
        return original(self, name, value, db)

    monkeypatch.setattr(programs._Store, "save", fail_event)
    with pytest.raises(OSError):
        programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
    monkeypatch.setattr(programs._Store, "save", original)
    assert not (root / ".venv" / "000-aaa.txt").exists()
    status = programs.program_status(root, release)
    assert status["state"] == "unknown" and status["removed_files"] == 0
    assert status["can_remove"] is False
    for operation_id in ("b" * 32, "c" * 32):
        with pytest.raises(ValueError):
            programs.remove_programs(root, release, expected_plan=plan, operation_id=operation_id)
    assert (root / ".venv" / "001-bbb.txt").exists()


@pytest.mark.skipif(os.name == "nt", reason="Only trusted POSIX venv has the exact alias exception")
def test_exact_fresh_venv_alias_is_removed_without_following_lib(programs, tmp_path):
    _, release, root, _, _, inventory = fresh(programs, tmp_path, alias=True)
    alias = next(row for row in inventory["entries"] if row["path"] == ".venv/lib64")
    assert alias["kind"] == "symlink" and alias["target"] == "lib"
    plan = programs.plan_program_removal(root, release)
    result = programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
    assert result["state"] == "removed" and result["removed_files"] == 6


@pytest.mark.parametrize("field", ["schema_version", "removal_revision", "remaining_files"])
def test_confirmation_is_typed_canonical_not_python_numeric_equality(programs, tmp_path, field):
    _, release, root, _, _, _ = fresh(programs, tmp_path)
    plan = programs.plan_program_removal(root, release)
    changed = copy.deepcopy(plan)
    changed[field] = float(plan[field])
    with pytest.raises(ValueError):
        programs.remove_programs(root, release, expected_plan=changed, operation_id="b" * 32)
    assert (root / ".venv" / "000-aaa.txt").exists()


@pytest.mark.parametrize(
    "budget",
    [
        "MAX_PROGRAM_ENTRIES",
        "MAX_PROGRAM_BYTES",
        "MAX_PROGRAM_FILE_BYTES",
        "MAX_PROGRAM_RECEIPT_BYTES",
    ],
)
def test_capture_budget_refusal_does_not_grant_permission(programs, tmp_path, monkeypatch, budget):
    _, release, root, claim, identity, _ = fresh(programs, tmp_path, complete=False)
    monkeypatch.setattr(programs, budget, 1)
    with pytest.raises((ValueError, OSError)):
        programs.complete_installation_ownership(root, release, claim, identity)
    assert not (root / programs.OWNERSHIP).exists()
    assert (root / ".venv" / "000-aaa.txt").exists()


def test_operation_receipt_tamper_is_not_used_as_deletion_authority(
    programs, tmp_path, monkeypatch
):
    _, release, root, _, _, _ = fresh(programs, tmp_path)
    real = programs._remove_entry

    def first_only(bundle, entry, quarantine):
        if entry["path"] != ".venv/000-aaa.txt":
            raise PermissionError(13, "authored stop")
        real(bundle, entry, quarantine)

    monkeypatch.setattr(programs, "_remove_entry", first_only)
    plan = programs.plan_program_removal(root, release)
    result = programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
    path = root / programs.REMOVALS / ("b" * 32) / "result.json"
    result["state"] = "removed"
    result = programs._sealed(
        {key: value for key, value in result.items() if key != "receipt_sha256"}
    )
    path.write_bytes(canonical(result))
    assert programs.program_status(root, release)["state"] == "invalid"
    with pytest.raises(ValueError):
        programs.plan_program_removal(root, release)


def test_program_database_unknown_schema_is_not_upgraded(programs, tmp_path):
    _, release, root, _, _, _ = fresh(programs, tmp_path)
    with closing(sqlite3.connect(root / programs.DATABASE)) as db:
        db.execute("PRAGMA user_version=2")
    assert programs.program_status(root, release)["state"] == "invalid"
    with pytest.raises(ValueError):
        programs.plan_program_removal(root, release)
    with closing(sqlite3.connect(root / programs.DATABASE)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2


def test_returned_inventory_does_not_alias_persisted_authority(programs, tmp_path):
    _, release, root, claim, _, inventory = fresh(programs, tmp_path)
    claim["release"]["package"]["version"] = "changed"
    inventory["entries"].clear()
    assert programs.program_status(root, release)["state"] == "installed"


def test_partial_program_cannot_activate_when_interpreter_and_receipt_survive(
    programs, tmp_path, monkeypatch
):
    service, release, root, _, _, _ = fresh(programs, tmp_path)
    workspace = service.create_workspace()
    real = programs._remove_entry

    def stop_second(bundle, entry, quarantine):
        if entry["path"] == ".venv/001-bbb.txt":
            raise PermissionError(13, "authored failure")
        return real(bundle, entry, quarantine)

    monkeypatch.setattr(programs, "_remove_entry", stop_second)
    plan = programs.plan_program_removal(root, release)
    programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
    interpreter = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    assert interpreter.is_file() and (root / "installation.json").is_file()
    state = service.state()
    with pytest.raises(ValueError, match="ownership"):
        service.activate(
            release["release_id"],
            workspace["workspace_id"],
            expected_revision=state["revision"],
            expected_nonce=state["nonce"],
        )
    assert service.state() == state


@pytest.mark.skipif(os.name != "nt", reason="Requires actual Win32 handles and sharing semantics")
@pytest.mark.parametrize("locked_name, removed", [("000-aaa.txt", 0), ("001-bbb.txt", 1)])
def test_windows_real_file_lock_records_actual_partial_without_followup(
    programs, tmp_path, locked_name, removed
):
    _, release, root, _, _, _ = fresh(programs, tmp_path)
    api = programs._Windows()
    handle = api.open(root / ".venv" / locked_name)
    try:
        plan = programs.plan_program_removal(root, release)
        result = programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
        assert result["state"] == "partial" and result["removed_files"] == removed
        assert result["error_code"] == "sharing_violation"
        assert programs.program_status(root, release)["state"] == "partial"
        assert (
            programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
            == result
        )
    finally:
        api.close(handle)
    new_plan = programs.plan_program_removal(root, release)
    result = programs.remove_programs(root, release, expected_plan=new_plan, operation_id="c" * 32)
    assert result["state"] == "removed" and result["total_removed_files"] == 5


def test_unknown_ancestor_link_blocks_delete_and_preserves_external_bytes(programs, tmp_path):
    _, release, root, _, _, _ = fresh(programs, tmp_path)
    plan = programs.plan_program_removal(root, release)
    original = root / ".venv" / "lib"
    moved = tmp_path / "moved-program-lib"
    original.rename(moved)
    try:
        original.symlink_to(moved, target_is_directory=True)
    except OSError:
        pytest.skip("Host does not allow authored directory symlinks")
    before = (moved / "authored" / "maple_vision" / "__init__.py").read_bytes()
    with pytest.raises((ValueError, OSError)):
        programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
    assert (root / ".venv" / "000-aaa.txt").exists()
    assert (moved / "authored" / "maple_vision" / "__init__.py").read_bytes() == before


def test_added_then_removed_unknown_directory_does_not_mutate_ownership(programs, tmp_path):
    _, release, root, _, _, _ = fresh(programs, tmp_path)
    before = (root / programs.OWNERSHIP).read_bytes()
    plan = programs.plan_program_removal(root, release)
    extra = root / ".venv" / "extra"
    extra.mkdir()
    with pytest.raises(ValueError):
        programs.plan_program_removal(root, release)
    extra.rmdir()
    assert programs.plan_program_removal(root, release) == plan
    assert (root / programs.OWNERSHIP).read_bytes() == before


def test_link_replacement_at_actual_removal_has_unknown_result_and_preserves_sentinel(
    programs, tmp_path, monkeypatch
):
    _, release, root, _, _, _ = fresh(programs, tmp_path)
    plan = programs.plan_program_removal(root, release)
    real = programs._remove_entry
    sentinel = tmp_path / "external.txt"
    sentinel.write_bytes(b"external never authorized")
    probe = tmp_path / "link-capability-probe"
    try:
        probe.symlink_to(sentinel)
    except OSError:
        pytest.skip("Host does not allow authored symlinks")
    probe.unlink()

    def replace(bundle, entry, quarantine):
        path = bundle / entry["path"]
        path.rename(tmp_path / "retained-owned.txt")
        path.symlink_to(sentinel)
        return real(bundle, entry, quarantine)

    monkeypatch.setattr(programs, "_remove_entry", replace)
    result = programs.remove_programs(root, release, expected_plan=plan, operation_id="b" * 32)
    assert result["state"] == "unknown" and result["removed_files"] == 0
    assert result["remaining_files"] is None
    assert sentinel.read_bytes() == b"external never authorized"
    assert (root / programs.REMOVALS / ("b" * 32) / "result.json").is_file()
