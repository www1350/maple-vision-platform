"""Explicit authored v1 copies; no real installation/version rollback is performed."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from maple_vision import acceptance_ledger as module
from maple_vision.acceptance_ledger import AcceptanceLedger
from maple_vision.acceptance_workbench import AcceptanceWorkbench
from maple_vision.catalog import canonical_json


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def legacy(tmp_path):
    service = AcceptanceWorkbench(tmp_path / "old-acceptance")
    current = service.create()["ledger"]
    identity = current["ledger_id"]
    (service.root / "proof.txt").write_bytes(b"authored migration evidence\n")
    service.ledger.record_developer_result(
        identity, "G07", "passed", expected_revision=0, evidence=["proof.txt"]
    )
    service.ledger.record_user_result(
        identity, "UA12", "未执行", user_confirmed=False, expected_revision=1
    )
    # Produce the actual prior two-table storage schema, retaining noncanonical
    # raw entry JSON to detect an illicit parse/reserialize migration.
    with closing(sqlite3.connect(service.ledger.database)) as db:
        previous = current["identity_sha256"]
        for revision, raw in db.execute(
            "SELECT revision,entry_json FROM acceptance_results ORDER BY revision"
        ).fetchall():
            entry = json.loads(raw)
            entry["previous_sha256"] = previous
            saved = json.dumps(entry, ensure_ascii=False, indent=3) + "\n"
            previous = sha(saved.encode("utf-8"))
            db.execute(
                "UPDATE acceptance_results SET entry_json=?,entry_sha256=? WHERE revision=?",
                (saved, previous, revision),
            )
        for table in (
            "acceptance_case_operations",
            "acceptance_case_events",
            "acceptance_case_sessions",
        ):
            db.execute("DROP TABLE " + table)
        db.execute("PRAGMA user_version=1")
        db.commit()
    return service.root, service.ledger.plan_path, identity


def rows(root):
    with closing(
        sqlite3.connect((root / "acceptance.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as db:
        return {
            "ledgers": db.execute("SELECT * FROM acceptance_ledgers ORDER BY id").fetchall(),
            "entries": db.execute(
                "SELECT * FROM acceptance_results ORDER BY ledger_id,revision"
            ).fetchall(),
        }


def snapshot_files(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def append_legacy_row(database, identity):
    revision, binding, original = database.execute(
        "SELECT revision,binding_sha256,identity_sha256 FROM acceptance_ledgers WHERE id=?",
        (identity,),
    ).fetchone()
    previous = database.execute(
        "SELECT entry_sha256 FROM acceptance_results WHERE ledger_id=? "
        "ORDER BY revision DESC LIMIT 1",
        (identity,),
    ).fetchone()
    entry = {
        "revision": revision + 1,
        "recorded_at_utc": "2026-12-01T00:00:00+00:00",
        "kind": "developer",
        "item_id": "G08",
        "status": "not_run",
        "choice": None,
        "user_confirmed": False,
        "note": "",
        "failure": None,
        "evidence": [],
        "binding_sha256": binding,
        "previous_sha256": previous[0] if previous else original,
    }
    raw = canonical_json(entry)
    database.execute(
        "INSERT INTO acceptance_results VALUES (?,?,?,?)",
        (identity, revision + 1, raw, sha(raw.encode())),
    )
    database.execute(
        "UPDATE acceptance_ledgers SET revision=? WHERE id=?", (revision + 1, identity)
    )
    database.commit()


def test_v1_open_is_read_only_and_new_workspace_uses_v2(legacy, tmp_path):
    root, plan, identity = legacy
    before = snapshot_files(root)
    reader = AcceptanceLedger(root, plan)
    assert reader.storage_schema_version == 1
    assert reader.get(identity)["revision"] == 2
    with pytest.raises(ValueError, match="cannot write"):
        reader.create()
    with pytest.raises(ValueError, match="version-2"):
        reader.record_user_observation(
            identity, "UA12", "不符合", user_confirmed=True, expected_revision=2
        )
    assert snapshot_files(root) == before
    assert AcceptanceLedger(tmp_path / "new-empty", plan).storage_schema_version == 2


def test_copy_preserves_original_raw_rows_files_identity_and_legacy_export_schema(legacy, tmp_path):
    source, plan, identity = legacy
    before, old_rows = snapshot_files(source), rows(source)
    target = tmp_path / "new-copy"
    receipt = module.migrate_acceptance_directory(source, target)
    assert snapshot_files(source) == before
    assert rows(target) == old_rows
    assert receipt["ledger_count"] == 1 and receipt["entry_count"] == 2
    assert receipt["legacy_rows_rewritten"] is receipt["saved_files_rewritten"] is False
    assert receipt["old_program_may_open_v2_copy"] is False
    assert receipt["application_version_switched"] is False
    assert receipt["target_database_sha256"] == sha((target / "acceptance.sqlite").read_bytes())
    for name, raw in before.items():
        if name != "acceptance.sqlite":
            assert (target / name).read_bytes() == raw
    migrated = AcceptanceLedger(target, target / plan.relative_to(source))
    assert migrated.storage_schema_version == 2
    old = migrated.get(identity)
    assert old["schema_version"] == 1
    legacy_export = tmp_path / "old-format.json"
    migrated.export(identity, legacy_export)
    assert json.loads(legacy_export.read_bytes())["schema_version"] == 1
    updated = migrated.record_user_observation(
        identity, "UA12", "不符合", user_confirmed=True, expected_revision=2
    )
    assert updated["schema_version"] == 2
    assert updated["history"][:2] == old["history"]
    assert rows(target)["entries"][:2] == old_rows["entries"]
    assert rows(source) == old_rows
    migrated.export(identity, tmp_path / "mixed-v2.json")
    assert json.loads((tmp_path / "mixed-v2.json").read_bytes())["schema_version"] == 2


def test_wal_backup_includes_committed_rows_absent_from_main_database(legacy, tmp_path):
    source, plan, identity = legacy
    with closing(sqlite3.connect(source / "acceptance.sqlite")) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        append_legacy_row(writer, identity)
        assert (source / "acceptance.sqlite-wal").stat().st_size > 0
        expected = rows(source)
        target = tmp_path / "wal-copy"
        receipt = module.migrate_acceptance_directory(source, target)
        assert receipt["entry_count"] == 3
        assert rows(target) == expected
        assert not (target / "acceptance.sqlite-wal").exists()
        assert not (target / "acceptance.sqlite-shm").exists()
    assert (
        AcceptanceLedger(target, target / plan.relative_to(source)).get(identity)["revision"] == 3
    )


def test_readonly_wal_access_does_not_claim_byte_immutable_source_directory(legacy, tmp_path):
    source, _, _ = legacy
    original_rows = rows(source)
    with closing(sqlite3.connect(source / "acceptance.sqlite")) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
    assert not (source / "acceptance.sqlite-wal").exists()
    assert not (source / "acceptance.sqlite-shm").exists()
    before = snapshot_files(source)
    receipt = module.migrate_acceptance_directory(source, tmp_path / "readonly-wal-copy")
    # mode=ro can create/maintain coordination files. Do not delete them
    # afterward: another writer may have legitimately opened the same files.
    after = snapshot_files(source)
    assert set(after) - set(before) <= {"acceptance.sqlite-wal", "acceptance.sqlite-shm"}
    assert {name: after[name] for name in before} == before
    assert rows(source) == original_rows
    assert "source_directory_modified_by_migration" not in receipt
    assert receipt["source_database_mode"] == "read_only"
    assert receipt["sqlite_coordination_sidecars_may_change"] is True
    assert receipt["legacy_rows_rewritten"] is receipt["saved_files_rewritten"] is False


def test_replaced_staged_bytes_fail_before_publication_even_with_identical_length(
    legacy, tmp_path, monkeypatch
):
    source, _, _ = legacy
    original = (source / "proof.txt").read_bytes()
    inventory = module._migration_inventory
    calls = 0

    def replace_stage(root):
        nonlocal calls
        if root == source:
            calls += 1
            if calls == 2:
                stages = list(tmp_path.glob(".acceptance-migration-*"))
                assert len(stages) == 1
                (stages[0] / "proof.txt").write_bytes(b"X" * len(original))
        return inventory(root)

    monkeypatch.setattr(module, "_migration_inventory", replace_stage)
    target = tmp_path / "changed-stage-copy"
    with pytest.raises(ValueError, match="copy|staged"):
        module.migrate_acceptance_directory(source, target)
    assert not target.exists()
    assert (source / "proof.txt").read_bytes() == original
    assert not list(tmp_path.glob(".acceptance-migration-*"))


def test_backup_is_one_sqlite_snapshot_while_old_writer_appends(legacy, tmp_path, monkeypatch):
    source, _, identity = legacy
    expected = rows(source)
    inventory = module._migration_inventory
    called = False
    with closing(sqlite3.connect(source / "acceptance.sqlite")) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")

        def concurrent(root):
            nonlocal called
            if not called:
                called = True
                append_legacy_row(writer, identity)
            return inventory(root)

        monkeypatch.setattr(module, "_migration_inventory", concurrent)
        target = tmp_path / "snapshot-copy"
        receipt = module.migrate_acceptance_directory(source, target)
        assert receipt["entry_count"] == 2
        assert rows(target) == expected
        assert len(rows(source)["entries"]) == 3


@pytest.mark.parametrize("version", [0, 2, 3, 99])
def test_unknown_or_already_new_schema_never_migrates_in_place(legacy, tmp_path, version):
    source, _, _ = legacy
    with closing(sqlite3.connect(source / "acceptance.sqlite")) as db:
        db.execute("PRAGMA user_version=" + str(version))
        db.commit()
    before = snapshot_files(source)
    target = tmp_path / "refused-copy"
    with pytest.raises(ValueError, match="schema v1"):
        module.migrate_acceptance_directory(source, target)
    assert not target.exists()
    assert snapshot_files(source) == before
    assert not list(tmp_path.glob(".acceptance-migration-*"))


def test_unknown_objects_and_corrupt_history_fail_closed_before_publication(legacy, tmp_path):
    source, _, _ = legacy
    with closing(sqlite3.connect(source / "acceptance.sqlite")) as db:
        db.execute("CREATE TABLE unknown_table(value)")
        db.commit()
    with pytest.raises(ValueError, match="unknown objects"):
        module.migrate_acceptance_directory(source, tmp_path / "unknown-copy")
    with closing(sqlite3.connect(source / "acceptance.sqlite")) as db:
        db.execute("DROP TABLE unknown_table")
        db.execute("UPDATE acceptance_results SET entry_sha256=? WHERE revision=1", ("0" * 64,))
        db.commit()
    with pytest.raises(ValueError, match="integrity"):
        module.migrate_acceptance_directory(source, tmp_path / "corrupt-copy")
    assert not (tmp_path / "corrupt-copy").exists()
    assert not list(tmp_path.glob(".acceptance-migration-*"))


def test_missing_evidence_is_preserved_and_never_repaired_or_promoted(legacy, tmp_path):
    source, plan, identity = legacy
    (source / "proof.txt").unlink()
    target = tmp_path / "missing-copy"
    receipt = module.migrate_acceptance_directory(source, target)
    assert receipt["evidence_repaired"] is False
    snapshot = AcceptanceLedger(target, target / plan.relative_to(source)).get(identity)
    assert snapshot["evidence_issues"][0]["reason"] == "missing_or_changed_evidence"
    assert snapshot["ready_for_user_acceptance"] is False
    assert not (target / "proof.txt").exists()


def test_copy_failure_leaves_source_untouched_and_cleans_only_its_stage(
    legacy, tmp_path, monkeypatch
):
    source, _, _ = legacy
    before = snapshot_files(source)
    unrelated = tmp_path / ".acceptance-migration-keep"
    unrelated.mkdir()
    (unrelated / "keep.txt").write_text("unrelated", encoding="utf-8")
    publish = module.publish_new

    def fail(path, *args, **kwargs):
        if path.name == "proof.txt":
            raise OSError("authored interrupted copy")
        return publish(path, *args, **kwargs)

    monkeypatch.setattr(module, "publish_new", fail)
    target = tmp_path / "failed-copy"
    with pytest.raises(OSError, match="interrupted copy"):
        module.migrate_acceptance_directory(source, target)
    assert not target.exists()
    assert snapshot_files(source) == before
    assert list(tmp_path.glob(".acceptance-migration-*")) == [unrelated]
    assert (unrelated / "keep.txt").read_text() == "unrelated"


def test_target_collision_at_atomic_publication_never_replaces_even_empty_directory(
    legacy, tmp_path, monkeypatch
):
    source, _, _ = legacy
    publish = module._publish_migration_directory
    target = tmp_path / "race-copy"
    identity = []

    def collision(stage, destination):
        assert not destination.exists()
        destination.mkdir()
        identity.append(destination.stat().st_ino)
        return publish(stage, destination)

    monkeypatch.setattr(module, "_publish_migration_directory", collision)
    with pytest.raises(FileExistsError):
        module.migrate_acceptance_directory(source, target)
    assert target.stat().st_ino == identity[0]
    assert list(target.iterdir()) == []
    assert not list(tmp_path.glob(".acceptance-migration-*"))


def test_in_place_nested_existing_and_linked_targets_are_rejected(legacy, tmp_path):
    source, _, _ = legacy
    for target in (source, source / "nested-copy", tmp_path):
        with pytest.raises((ValueError, FileExistsError)):
            module.migrate_acceptance_directory(source, target)
    link = tmp_path / "linked-source"
    try:
        link.symlink_to(source, target_is_directory=True)
    except OSError:
        pytest.skip("OS does not permit authored symlinks")
    with pytest.raises(ValueError, match="links"):
        module.migrate_acceptance_directory(link, tmp_path / "linked-copy")
    (source / "unsafe-file").symlink_to(source / "proof.txt")
    with pytest.raises(ValueError, match="links"):
        module.migrate_acceptance_directory(source, tmp_path / "unsafe-copy")


@pytest.mark.parametrize(
    "constant,limit",
    [("MAX_MIGRATION_FILES", 1), ("MAX_MIGRATION_FILE_BYTES", 1), ("MAX_MIGRATION_BYTES", 1)],
)
def test_copy_budgets_reject_before_publication(legacy, tmp_path, monkeypatch, constant, limit):
    source, _, _ = legacy
    monkeypatch.setattr(module, constant, limit)
    target = tmp_path / "over-budget-copy"
    with pytest.raises(ValueError, match="budget"):
        module.migrate_acceptance_directory(source, target)
    assert not target.exists()
    assert not list(tmp_path.glob(".acceptance-migration-*"))
