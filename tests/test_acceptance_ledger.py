"""Local lifecycle and adversarial checks; no actual user acceptance is performed."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from maple_vision.acceptance_ledger import AcceptanceConflict, AcceptanceLedger

PROJECT = Path(__file__).parents[1]
PLAN = PROJECT / "engineering/user-acceptance-v1.json"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def ledger(tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_bytes(PLAN.read_bytes())
    store = AcceptanceLedger(tmp_path / "workspace", plan)
    (store.root / "proof.json").write_text('{"domain":"authored_ledger_test","observed":true}')
    return store


def bound_record(store, *, complete=False):
    """A clearly authored context, never a claimed supported player environment."""
    binding = store.create()["binding"]
    release = binding["release_configuration"]
    if complete:
        for key, value in release.items():
            if value is None:
                release[key] = "authored fixture field; not release qualification"
            elif value == []:
                release[key] = ["authored fixture identity"]
    release.update(
        release_id="authored-ledger-test",
        source_commit="a" * 40,
        package_identity={"name": "authored-proof.json", "sha256": digest(b"fixture"), "bytes": 7},
    )
    binding["environment"] = {"domain": "authored_test_fixture", "host": "test only"}
    if complete:
        for key in ("support_combination", "window_identity", "key_profile"):
            binding[key] = {"domain": "authored_test_fixture", "id": key}
    return store.create(binding)


def user_item(snapshot, identity):
    return next(row for row in snapshot["user_cases"] if row["id"] == identity)


def test_actual_plan_initializes_all_items_without_filling_unknowns_or_results(ledger):
    current = ledger.create()
    original = json.loads(PLAN.read_bytes())
    assert current["plan_snapshot"] == original
    assert current["plan_raw_json"].encode() == PLAN.read_bytes()
    assert current["plan_sha256"] == digest(PLAN.read_bytes())
    assert current["binding"]["release_configuration"] == original["release_configuration"]
    assert current["binding"]["environment"] is None
    assert current["revision"] == 0 and current["history"] == []
    assert len(current["user_cases"]) == 15
    assert sum(map(len, current["developer"].values())) == 30
    for row in [*current["user_cases"], *(x for xs in current["developer"].values() for x in xs)]:
        assert row["status"] == row["effective_status"] == "not_run"
        assert row["latest_revision"] is None and row["evidence_verified"] is None
    assert {row["choice"] for row in current["user_cases"]} == {"未执行"}
    assert current["ready_for_user_acceptance"] is False
    assert current["user_action_required_now"] is False
    assert current["readiness"]["default_invitation_scope"] == "full_v8"


def test_developer_result_never_populates_the_user_result(ledger):
    current = ledger.create()
    updated = ledger.record_developer_result(
        current["ledger_id"], "G07", "passed", expected_revision=0, evidence=["proof.json"]
    )
    gate = next(row for row in updated["developer"]["developer_gates"] if row["id"] == "G07")
    assert gate["status"] == "passed" and gate["user_confirmed"] is False
    assert all(row["status"] == "not_run" for row in updated["user_cases"])
    assert updated["ready_for_user_acceptance"] is False


@pytest.mark.parametrize("choice", ["符合", "不符合", "无法判断", "未执行"])
def test_four_exact_user_choices_are_preserved_without_coercing_uncertainty(ledger, choice):
    current = bound_record(ledger)
    updated = ledger.record_user_result(
        current["ledger_id"],
        "UA01",
        choice,
        user_confirmed=choice != "未执行",
        expected_revision=0,
        evidence=["proof.json"] if choice == "符合" else [],
        note="Independent authored result" if choice in {"不符合", "无法判断"} else "",
    )
    result = user_item(updated, "UA01")
    assert result["choice"] == choice
    assert (
        result["status"]
        == {"符合": "passed", "不符合": "failed", "无法判断": "unknown", "未执行": "not_run"}[
            choice
        ]
    )
    assert all(row["status"] == "not_run" for row in updated["developer"]["developer_gates"])
    assert updated["ready_for_user_acceptance"] is False


@pytest.mark.parametrize("confirmation", [False, 1, "true", None])
def test_no_executed_user_result_without_explicit_boolean_confirmation(ledger, confirmation):
    current = bound_record(ledger)
    with pytest.raises(ValueError, match="confirm"):
        ledger.record_user_result(
            current["ledger_id"],
            "UA01",
            "符合",
            user_confirmed=confirmation,
            expected_revision=0,
            evidence=["proof.json"],
        )
    assert ledger.get(current["ledger_id"])["history"] == []


def test_draft_cannot_claim_an_executed_user_result(ledger):
    current = ledger.create()
    with pytest.raises(ValueError, match="identities"):
        ledger.record_user_result(
            current["ledger_id"],
            "UA01",
            "符合",
            user_confirmed=True,
            expected_revision=0,
            evidence=["proof.json"],
        )
    with pytest.raises(ValueError, match="four|choice"):
        ledger.record_user_result(
            current["ledger_id"],
            "UA01",
            "passed",
            user_confirmed=True,
            expected_revision=0,
            evidence=["proof.json"],
        )
    with pytest.raises(ValueError, match="inventory"):
        ledger.record_developer_result(
            current["ledger_id"], "UA01", "passed", expected_revision=0, evidence=["proof.json"]
        )
    assert ledger.get(current["ledger_id"])["revision"] == 0


def test_failure_then_retest_keeps_the_original_failure_and_immutable_binding(ledger):
    current = bound_record(ledger)
    failure = {
        "code": "authored_stop_failure",
        "message": "Authored stop observation",
        "blocking": True,
    }
    failed = ledger.record_user_result(
        current["ledger_id"],
        "UA09",
        "不符合",
        user_confirmed=True,
        expected_revision=0,
        failure=failure,
    )
    failure["message"] = "Caller modified its original dictionary after submission"
    assert failed["history"][0]["failure"]["message"] == "Authored stop observation"
    passed = ledger.record_user_result(
        current["ledger_id"],
        "UA09",
        "符合",
        user_confirmed=True,
        expected_revision=1,
        evidence=["proof.json"],
        note="Separate authored recheck; prior failure remains",
    )
    assert user_item(passed, "UA09")["status"] == "passed"
    assert passed["history"][0] == failed["history"][0]
    assert len(passed["history"]) == 2 and len(passed["recorded_failures"]) == 1
    assert passed["history"][1]["previous_sha256"] == passed["history"][0]["entry_sha256"]
    assert passed["binding_sha256"] == current["binding_sha256"]
    passed["binding"]["environment"]["host"] = "mutated returned dictionary"
    passed["plan_snapshot"]["user_cases"].clear()
    reopened = AcceptanceLedger(ledger.root, ledger.plan_path).get(current["ledger_id"])
    assert reopened["binding"] == current["binding"]
    assert len(reopened["user_cases"]) == 15 and len(reopened["history"]) == 2
    changed = reopened["binding"]
    changed["environment"]["host"] = "different authored host"
    fresh = ledger.create(changed)
    assert fresh["ledger_id"] != current["ledger_id"] and fresh["history"] == []
    assert user_item(fresh, "UA09")["status"] == "not_run"


def test_all_claimed_developer_and_user_passes_still_cannot_issue_readiness(ledger):
    current = bound_record(ledger, complete=True)
    ids = [row["id"] for rows in current["developer"].values() for row in rows]
    for identity in ids:
        current = ledger.record_developer_result(
            current["ledger_id"],
            identity,
            "passed",
            expected_revision=current["revision"],
            evidence=["proof.json"],
            note="Authored bookkeeping claim, not release evidence",
        )
    for identity in [row["id"] for row in current["user_cases"]]:
        current = ledger.record_user_result(
            current["ledger_id"],
            identity,
            "符合",
            user_confirmed=True,
            expected_revision=current["revision"],
            evidence=["proof.json"],
        )
    assert current["readiness"]["developer_records_complete"] is True
    assert current["readiness"]["unresolved_binding_fields"] == []
    assert all(row["status"] == "passed" for row in current["user_cases"])
    assert current["readiness"]["blockers"] == ["release_qualification_validator_not_implemented"]
    assert current["readiness"]["release_qualification_validated"] is False
    assert current["ready_for_user_acceptance"] is False
    assert current["user_action_required_now"] is False


def test_concurrent_writers_using_same_revision_cannot_overwrite_each_other(ledger):
    current = ledger.create()
    other = AcceptanceLedger(ledger.root, ledger.plan_path)
    barrier = threading.Barrier(2)

    def submit(store, identity):
        barrier.wait(timeout=5)
        try:
            return store.record_developer_result(
                current["ledger_id"],
                identity,
                "passed",
                expected_revision=0,
                evidence=["proof.json"],
            )["revision"]
        except AcceptanceConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(submit, ledger, "G01")
        second = executor.submit(submit, other, "G02")
        outcomes = [first.result(), second.result()]
    assert sorted(map(str, outcomes)) == ["1", "conflict"]
    saved = ledger.get(current["ledger_id"])
    assert saved["revision"] == 1 and len(saved["history"]) == 1


def test_sqlite_failure_between_entry_insert_and_revision_update_rolls_back_both(ledger):
    current = ledger.create()
    with sqlite3.connect(ledger.database) as db:
        db.execute("""CREATE TRIGGER injected_storage_failure
            BEFORE UPDATE ON acceptance_ledgers
            BEGIN SELECT RAISE(ABORT, 'injected disk failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="injected disk failure"):
        ledger.record_developer_result(
            current["ledger_id"], "D07", "passed", expected_revision=0, evidence=["proof.json"]
        )
    assert ledger.get(current["ledger_id"])["revision"] == 0
    assert ledger.get(current["ledger_id"])["history"] == []
    with sqlite3.connect(ledger.database) as db:
        db.execute("DROP TRIGGER injected_storage_failure")
    assert (
        ledger.record_developer_result(
            current["ledger_id"], "D07", "passed", expected_revision=0, evidence=["proof.json"]
        )["revision"]
        == 1
    )


def test_plan_byte_drift_cannot_silently_rebind_history(ledger, tmp_path):
    current = ledger.create()
    original = ledger.plan_path.read_bytes()
    ledger.plan_path.write_bytes(original + b"\n")
    with pytest.raises(ValueError, match="plan changed"):
        ledger.get(current["ledger_id"])
    newer = AcceptanceLedger(ledger.root, ledger.plan_path)
    with pytest.raises(ValueError, match="different or changed plan"):
        newer.get(current["ledger_id"])
    with pytest.raises(ValueError):
        ledger.export(current["ledger_id"], tmp_path / "not-exported.json")
    assert not (tmp_path / "not-exported.json").exists()
    ledger.plan_path.write_bytes(original)
    assert ledger.get(current["ledger_id"])["revision"] == 0


@pytest.mark.parametrize(
    "removed",
    [
        "support_matrix",
        "planned_metrics",
        "control_contract",
        "blocking_problem_contract",
        "privacy_and_feedback",
        "item_title",
        "release_fields",
        "release_missing_key",
        "release_extra_key",
        "release_null",
        "release_empty",
        "release_list",
    ],
)
def test_truncated_v1_plan_is_rejected_before_any_database_is_created(tmp_path, removed):
    plan = json.loads(PLAN.read_bytes())
    if removed == "item_title":
        del plan["deliveries"][0]["title"]
    elif removed == "release_fields":
        plan["release_configuration"] = {
            key: plan["release_configuration"][key]
            for key in ("release_id", "source_commit", "package_identity")
        }
    elif removed == "release_missing_key":
        del plan["release_configuration"]["frame_freshness_limit_ms"]
    elif removed == "release_extra_key":
        plan["release_configuration"]["force_release_ready"] = True
    elif removed == "release_null":
        plan["release_configuration"] = None
    elif removed == "release_empty":
        plan["release_configuration"] = {}
    elif removed == "release_list":
        plan["release_configuration"] = []
    else:
        del plan[removed]
    source = tmp_path / "truncated-plan.json"
    source.write_text(json.dumps(plan), encoding="utf-8")
    root = tmp_path / "workspace"
    with pytest.raises(ValueError, match="plan"):
        AcceptanceLedger(root, source)
    assert not (root / "acceptance.sqlite").exists()


@pytest.mark.parametrize("corruption", ["binding", "entry", "deleted_history"])
def test_database_tampering_is_detected_without_claiming_authentication(ledger, corruption):
    current = ledger.create()
    ledger.record_developer_result(
        current["ledger_id"], "G01", "passed", expected_revision=0, evidence=["proof.json"]
    )
    with sqlite3.connect(ledger.database) as db:
        if corruption == "binding":
            binding = current["binding"]
            binding["environment"] = {"host": "substituted"}
            db.execute("UPDATE acceptance_ledgers SET binding_json=?", (json.dumps(binding),))
        elif corruption == "entry":
            raw = json.loads(db.execute("SELECT entry_json FROM acceptance_results").fetchone()[0])
            raw["note"] = "substituted observation"
            db.execute("UPDATE acceptance_results SET entry_json=?", (json.dumps(raw),))
        else:
            db.execute("DELETE FROM acceptance_results")
    with pytest.raises(ValueError, match="altered|integrity|truncated"):
        ledger.get(current["ledger_id"])


def test_changed_evidence_keeps_history_visible_but_invalidates_effective_pass_and_export(
    ledger, tmp_path
):
    current = ledger.create()
    ledger.record_developer_result(
        current["ledger_id"], "G07", "passed", expected_revision=0, evidence=["proof.json"]
    )
    (ledger.root / "proof.json").write_text("replaced report")
    saved = ledger.get(current["ledger_id"])
    gate = next(row for row in saved["developer"]["developer_gates"] if row["id"] == "G07")
    assert gate["status"] == "passed" and gate["effective_status"] == "evidence_unverified"
    assert saved["history"][0]["status"] == "passed" and len(saved["evidence_issues"]) == 1
    with pytest.raises(ValueError, match="missing or changed evidence"):
        ledger.export(current["ledger_id"], tmp_path / "must-not-exist.json")
    assert not (tmp_path / "must-not-exist.json").exists()


def test_one_view_cannot_verify_two_different_contents_at_the_same_evidence_path(
    ledger, monkeypatch
):
    current = ledger.create()
    proof = ledger.root / "proof.json"
    first, second = b"first version", b"second version"
    proof.write_bytes(first)
    ledger.record_developer_result(
        current["ledger_id"], "G01", "passed", expected_revision=0, evidence=["proof.json"]
    )
    proof.write_bytes(second)
    ledger.record_developer_result(
        current["ledger_id"], "G02", "passed", expected_revision=1, evidence=["proof.json"]
    )
    proof.write_bytes(first)
    read_evidence = ledger._evidence_bytes

    def concurrent_replacement(name):
        raw = read_evidence(name)
        proof.write_bytes(second)
        return raw

    monkeypatch.setattr(ledger, "_evidence_bytes", concurrent_replacement)
    snapshot = ledger.get(current["ledger_id"])
    assert [item["revision"] for item in snapshot["evidence_issues"]] == [2]
    gates = {row["id"]: row for row in snapshot["developer"]["developer_gates"]}
    assert gates["G01"]["effective_status"] == "passed"
    assert gates["G02"]["effective_status"] == "evidence_unverified"


@pytest.mark.parametrize(
    "path",
    [
        "../outside.json",
        "/absolute.json",
        "dir/../proof.json",
        "C:\\proof.json",
        "proof.json:stream",
    ],
)
def test_evidence_cannot_escape_workspace_or_use_windows_path_aliases(ledger, path):
    current = ledger.create()
    with pytest.raises(ValueError, match="relative workspace"):
        ledger.record_developer_result(
            current["ledger_id"], "G01", "passed", expected_revision=0, evidence=[path]
        )
    assert ledger.get(current["ledger_id"])["revision"] == 0


def test_evidence_cannot_traverse_symlink_directory(ledger, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "report.json").write_text("unapproved outside file")
    try:
        (ledger.root / "linked").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("host does not permit creating symlinks")
    current = ledger.create()
    with pytest.raises(ValueError, match="symlink"):
        ledger.record_developer_result(
            current["ledger_id"],
            "G01",
            "passed",
            expected_revision=0,
            evidence=["linked/report.json"],
        )


def test_export_is_local_create_only_and_preserves_exact_plan_binding_and_history(ledger, tmp_path):
    current = bound_record(ledger)
    (ledger.root / "proof.json").write_text("private-pixel-bytes-not-to-embed")
    current = ledger.record_user_result(
        current["ledger_id"],
        "UA01",
        "符合",
        user_confirmed=True,
        expected_revision=0,
        evidence=["proof.json"],
    )
    output = tmp_path / "export.json"
    receipt = ledger.export(current["ledger_id"], output)
    raw = output.read_bytes()
    exported = json.loads(raw)
    assert exported["ledger"] == current
    assert digest(raw) == receipt["sha256"] and len(raw) == receipt["bytes"]
    assert exported["ledger"]["plan_raw_json"].encode() == PLAN.read_bytes()
    canonical = json.dumps(current, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert digest(canonical.encode()) == exported["ledger_sha256"]
    assert b"private-pixel-bytes-not-to-embed" not in raw
    assert exported["evidence_bytes_included"] is False and exported["external_upload"] is False
    with pytest.raises(FileExistsError):
        ledger.export(current["ledger_id"], output)
    assert output.read_bytes() == raw


def test_persistence_survives_a_fresh_process_without_loading_model_libraries(ledger):
    current = ledger.create()
    ledger.record_developer_result(
        current["ledger_id"], "D07", "passed", expected_revision=0, evidence=["proof.json"]
    )
    code = """
import json, sys
from pathlib import Path
from maple_vision.acceptance_ledger import AcceptanceLedger
value = AcceptanceLedger(Path(sys.argv[1]), Path(sys.argv[2])).get(sys.argv[3])
models = [name for name in ('torch','onnxruntime','ultralytics') if name in sys.modules]
print(json.dumps({'revision':value['revision'], 'entry':value['history'][0]['item_id'],
                  'ready':value['ready_for_user_acceptance'],
                  'model_imports':models}))
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(ledger.root), str(ledger.plan_path), current["ledger_id"]],
        env={**os.environ, "PYTHONPATH": str(PROJECT / "src")},
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == {
        "revision": 1,
        "entry": "D07",
        "ready": False,
        "model_imports": [],
    }
