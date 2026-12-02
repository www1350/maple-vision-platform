"""Authored D07 UI-boundary checks; no actual user outcome is collected."""

import hashlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from maple_vision.acceptance_ledger import AcceptanceConflict, AcceptanceLedger
from maple_vision.acceptance_workbench import AcceptanceWorkbench


def authored_binding(plan):
    binding = {
        "release_configuration": json.loads(json.dumps(plan["release_configuration"])),
        "environment": {"scope": "authored_development_fixture", "host": "not a player machine"},
        "support_combination": None,
        "window_identity": None,
        "key_profile": None,
    }
    binding["release_configuration"].update(
        release_id="authored-d07-fixture",
        source_commit="a" * 40,
        package_identity={
            "name": "authored-fixture.txt",
            "sha256": hashlib.sha256(b"authored").hexdigest(),
            "bytes": 8,
        },
    )
    return binding


@pytest.fixture
def service(tmp_path):
    return AcceptanceWorkbench(tmp_path / "acceptance", binding_provider=authored_binding)


def saved_fixture(service):
    draft = service.create()["ledger"]
    (service.root / "proof.txt").write_text(
        "Authored D07 engineering evidence; not real client or user acceptance. 中文。",
        encoding="utf-8",
    )
    service.ledger.record_developer_result(
        draft["ledger_id"], "G07", "passed", expected_revision=0, evidence=["proof.txt"]
    )
    return service.get(draft["ledger_id"])


def test_catalog_uses_complete_installed_plan_and_does_not_create_a_user_attempt(tmp_path):
    store = AcceptanceWorkbench(tmp_path / "acceptance")
    catalog = store.catalog()
    assert catalog["plan_sha256"] == hashlib.sha256(store.ledger.plan_path.read_bytes()).hexdigest()
    assert catalog["ledgers"] == [] and catalog["pagination"]["total"] == 0
    assert len(catalog["plan"]["user_cases"]) == 15
    assert (
        sum(
            len(catalog["plan"][key])
            for key in ("deliveries", "developer_gates", "full_v8_coverage")
        )
        == 30
    )
    assert catalog["context"]["binding"]["release_configuration"]["release_id"] is None
    assert catalog["ready_for_user_acceptance"] is False
    draft = store.create()
    assert draft["ledger"]["history"] == []
    assert all(row["choice"] == "未执行" for row in draft["ledger"]["user_cases"])
    assert draft["submission"]["can_record_user"] is False
    assert draft["submission"]["reasons"]
    assert store.catalog()["pagination"]["total"] == 1
    with pytest.raises(ValueError, match="绑定"):
        store.record_user(
            draft["ledger"]["ledger_id"],
            case_id="UA01",
            choice="无法判断",
            user_confirmed=True,
            expected_revision=0,
            note="unqualified",
        )
    assert store.get(draft["ledger"]["ledger_id"])["ledger"]["revision"] == 0


def test_catalog_distinguishes_identical_plan_values_with_different_original_bytes(
    service, monkeypatch
):
    original = service.catalog()
    alternate = service.root / "plan-with-whitespace.json"
    alternate.write_bytes(service.ledger.plan_path.read_bytes() + b"  \n")
    monkeypatch.setattr(
        "maple_vision.acceptance_workbench.materialize_packaged_plan", lambda root: alternate
    )
    current = AcceptanceWorkbench(service.root, binding_provider=authored_binding)
    updated = current.catalog()
    assert updated["plan"] == original["plan"]
    assert updated["plan_sha256"] == hashlib.sha256(alternate.read_bytes()).hexdigest()
    assert updated["plan_sha256"] != original["plan_sha256"]
    assert updated["pagination"]["total"] == 0
    alternate.write_bytes(alternate.read_bytes() + b"  ")
    with pytest.raises(ValueError, match="plan changed"):
        current.catalog()


def test_environment_check_separates_plan_requirements_from_matching(service, monkeypatch):
    plan = service.ledger.plan_snapshot()
    plan["release_configuration"].update(
        minimum_supported_windows_environment={"edition": "authored Windows requirement"},
        minimum_free_storage="待定",
        installation_permissions=[],
        installation_network_requirement=False,
    )
    plan["support_matrix"]["supported_combinations"] = [{"combination_id": "authored-row"}]
    target = service.root / "authored-plan.json"
    target.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(
        "maple_vision.acceptance_workbench.materialize_packaged_plan", lambda root: target
    )
    store = AcceptanceWorkbench(service.root, binding_provider=authored_binding)
    card = store.current_environment()
    assert card["declared_requirements"] == {
        "minimum_supported_windows_environment": {"edition": "authored Windows requirement"},
        "minimum_free_storage": None,
        "installation_permissions": None,
        "installation_network_requirement": False,
    }
    assert card["supported_combination_count"] == 1
    assert card["live_compatibility_checked"] is False
    assert card["manifest_source_commit"] is card["installed_wheel"] is None
    assert store.ledger.list_summaries()["pagination"]["total"] == 0


def test_restart_retains_full_plan_binding_and_failure_history(service):
    current = saved_fixture(service)
    identity = current["ledger"]["ledger_id"]
    updated = service.record_user(
        identity,
        case_id="UA01",
        choice="不符合",
        user_confirmed=True,
        expected_revision=1,
        note="自制演练：启动按钮未出现",
    )
    restarted = AcceptanceWorkbench(service.root, binding_provider=authored_binding)
    assert restarted.get(identity) == updated
    assert restarted.get(identity)["ledger"]["recorded_failures"][-1]["note"] == (
        "自制演练：启动按钮未出现"
    )
    assert updated["ledger"]["ready_for_user_acceptance"] is False
    assert sum(row["choice"] == "未执行" for row in updated["ledger"]["user_cases"]) == 14


def test_changing_host_resources_never_changes_saved_binding_or_observation_eligibility(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    service = AcceptanceWorkbench(tmp_path / "acceptance")
    saved = saved_fixture(service)
    identity = saved["ledger"]["ledger_id"]
    original_plan = service.ledger.plan_path.read_bytes()
    free_bytes = iter((4096, 0))
    monkeypatch.setattr(
        "maple_vision.local_environment.shutil.disk_usage",
        lambda _: SimpleNamespace(free=next(free_bytes)),
    )
    first = service.current_environment()
    second = service.current_environment()
    assert first["resources"]["workspace_free_bytes"]["value"] == "4096"
    assert second["resources"]["workspace_free_bytes"]["value"] == "0"
    assert service.get(identity) == saved
    assert service.get(identity)["submission"]["can_record_observation"] is True
    assert service.ledger.plan_path.read_bytes() == original_plan
    assert "resources" not in saved["ledger"]["binding"]["environment"]
    assert saved["ledger"]["ready_for_user_acceptance"] is False


@pytest.mark.parametrize("choice", ["符合", "不符合", "无法判断", "未执行"])
def test_exact_four_choices_and_explicit_confirmation(service, choice):
    current = saved_fixture(service)
    kwargs = dict(
        case_id="UA01",
        choice=choice,
        expected_revision=1,
        evidence_ids=[current["submission"]["evidence"][0]["id"]] if choice == "符合" else [],
        note="明确标注的自制开发演练" if choice in {"不符合", "无法判断"} else "",
    )
    for confirmation in (False, 1, "true", None):
        with pytest.raises(ValueError, match="确认"):
            service.record_user(
                current["ledger"]["ledger_id"], user_confirmed=confirmation, **kwargs
            )
    assert service.get(current["ledger"]["ledger_id"])["ledger"]["revision"] == 1
    result = service.record_user(current["ledger"]["ledger_id"], user_confirmed=True, **kwargs)
    assert result["ledger"]["user_cases"][0]["choice"] == choice
    assert result["ledger"]["history"][-1]["user_confirmed"] is True
    assert result["ledger"]["ready_for_user_acceptance"] is False


def test_stale_submission_does_not_overwrite_saved_result(service):
    current = saved_fixture(service)
    identity = current["ledger"]["ledger_id"]
    service.record_user(
        identity,
        case_id="UA01",
        choice="无法判断",
        user_confirmed=True,
        expected_revision=1,
        note="authored unknown",
    )
    with pytest.raises(AcceptanceConflict):
        service.record_user(
            identity, case_id="UA01", choice="未执行", user_confirmed=True, expected_revision=1
        )
    assert service.get(identity)["ledger"]["user_cases"][0]["choice"] == "无法判断"


def test_changed_server_context_preserves_old_binding_and_requires_new_record(service):
    current = saved_fixture(service)
    identity = current["ledger"]["ledger_id"]

    def changed(plan):
        binding = authored_binding(plan)
        binding["environment"]["host"] = "another authored machine"
        return binding

    restarted = AcceptanceWorkbench(service.root, binding_provider=changed)
    old = restarted.get(identity)
    assert old["ledger"]["binding"] == current["ledger"]["binding"]
    assert old["submission"]["can_record_user"] is False
    assert any("当前版本或环境" in reason for reason in old["submission"]["reasons"])
    new = restarted.create()["ledger"]
    assert new["ledger_id"] != identity and new["history"] == []
    assert new["binding"]["environment"]["host"] == "another authored machine"


def changed_plan_service(service, monkeypatch):
    updated = service.ledger.plan_snapshot()
    updated["user_cases"][0]["expected_and_pass"] = "Authored future plan expectation."
    raw = (json.dumps(updated, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    target = service.root / "plans" / (hashlib.sha256(raw).hexdigest() + ".json")
    target.write_bytes(raw)
    monkeypatch.setattr(
        "maple_vision.acceptance_workbench.materialize_packaged_plan", lambda root: target
    )
    return AcceptanceWorkbench(service.root, binding_provider=authored_binding)


def test_historical_plan_stays_readable_exportable_and_cannot_receive_new_results(
    service, monkeypatch
):
    current = saved_fixture(service)
    identity = current["ledger"]["ledger_id"]
    service.record_user(
        identity,
        case_id="UA01",
        choice="不符合",
        user_confirmed=True,
        expected_revision=1,
        note="Authored old-plan failure must survive an application update.",
    )
    original = service.get(identity)
    original_plan_path = service.ledger.plan_path
    newer = changed_plan_service(service, monkeypatch)
    original_plan_path.unlink()
    resumed = newer.get(identity)
    assert resumed["ledger"] == original["ledger"]
    assert resumed["submission"]["plan_matches_current"] is False
    assert resumed["submission"]["can_record_user"] is False
    assert any("历史验收计划" in reason for reason in resumed["submission"]["reasons"])
    assert original_plan_path.read_bytes() == original["ledger"]["plan_raw_json"].encode("utf-8")
    catalog = newer.catalog()
    assert catalog["plan_sha256"] == hashlib.sha256(newer.ledger.plan_path.read_bytes()).hexdigest()
    assert (
        resumed["ledger"]["plan_sha256"]
        == hashlib.sha256(original_plan_path.read_bytes()).hexdigest()
    )
    assert catalog["plan_sha256"] != resumed["ledger"]["plan_sha256"]
    assert catalog["ledgers"][0]["plan_matches_current"] is False
    assert (
        catalog["plan"]["user_cases"][0]["expected_and_pass"] == "Authored future plan expectation."
    )
    with pytest.raises(ValueError, match="different or changed plan"):
        newer.ledger.get(identity)
    reader = AcceptanceLedger(service.root, original_plan_path, read_only=True)
    assert reader.get(identity) == original["ledger"]
    with pytest.raises(ValueError, match="cannot write records"):
        reader.create()
    with pytest.raises(ValueError, match="cannot write records"):
        reader.record_developer_result(
            identity, "G08", "blocked", expected_revision=2, note="Must not append"
        )
    with pytest.raises(ValueError, match="绑定"):
        newer.record_user(
            identity,
            case_id="UA01",
            choice="无法判断",
            user_confirmed=True,
            expected_revision=2,
            note="An old record must not acquire a new-plan user result.",
        )
    receipt = newer.export(identity, expected_revision=2)
    raw, _ = newer.export_bytes(receipt["export_id"])
    assert json.loads(raw)["ledger"] == original["ledger"]
    token = original["submission"]["evidence"][0]["id"]
    assert newer.evidence_bytes(identity, token) == (service.root / "proof.txt").read_bytes()
    fresh = newer.create()["ledger"]
    assert fresh["ledger_id"] != identity and fresh["history"] == []
    assert fresh["plan_sha256"] != original["ledger"]["plan_sha256"]
    assert newer.get(identity)["ledger"]["revision"] == 2


def test_historical_reader_checks_old_evidence_and_never_overwrites_changed_plan(
    service, monkeypatch
):
    original = saved_fixture(service)
    identity = original["ledger"]["ledger_id"]
    newer = changed_plan_service(service, monkeypatch)
    (service.root / "proof.txt").write_text("changed evidence", encoding="utf-8")
    resumed = newer.get(identity)
    assert resumed["ledger"]["evidence_issues"]
    with pytest.raises(ValueError, match="changed"):
        newer.export(identity, expected_revision=1)
    service.ledger.plan_path.write_text("tampered historical plan", encoding="utf-8")
    with pytest.raises(ValueError, match="historical acceptance plan"):
        newer.get(identity)
    assert service.ledger.plan_path.read_text(encoding="utf-8") == "tampered historical plan"


def test_historical_plan_resolver_does_not_skip_ledger_identity_validation(service, monkeypatch):
    original = saved_fixture(service)
    identity = original["ledger"]["ledger_id"]
    newer = changed_plan_service(service, monkeypatch)
    forged = service.ledger.plan_snapshot()
    forged["user_cases"][0]["expected_and_pass"] = "Authored forged historical expectation."
    raw = json.dumps(forged, ensure_ascii=False, sort_keys=True)
    with service.ledger._db(write=True) as database:
        database.execute(
            "UPDATE acceptance_ledgers SET plan_raw=?, plan_sha256=? WHERE id=?",
            (raw, hashlib.sha256(raw.encode("utf-8")).hexdigest(), identity),
        )
    with pytest.raises(ValueError, match="identity or binding was altered"):
        newer.get(identity)
    with pytest.raises(ValueError, match="identity or binding was altered"):
        newer.export(identity, expected_revision=1)


def test_evidence_tokens_are_ledger_bound_and_cannot_select_arbitrary_files(service):
    first = saved_fixture(service)
    second = saved_fixture(service)
    first_token = first["submission"]["evidence"][0]["id"]
    assert first_token != second["submission"]["evidence"][0]["id"]
    assert service.evidence_bytes(first["ledger"]["ledger_id"], first_token).endswith(
        "中文。".encode()
    )
    with pytest.raises(KeyError):
        service.evidence_bytes(second["ledger"]["ledger_id"], first_token)
    for token in (first_token, "../acceptance.sqlite", "f" * 64):
        with pytest.raises(ValueError):
            service.record_user(
                second["ledger"]["ledger_id"],
                case_id="UA01",
                choice="符合",
                user_confirmed=True,
                expected_revision=1,
                evidence_ids=[token],
            )
    assert service.get(second["ledger"]["ledger_id"])["ledger"]["revision"] == 1


def test_evidence_drift_disables_submission_and_export_preserves_recorded_failure(service):
    current = saved_fixture(service)
    identity = current["ledger"]["ledger_id"]
    service.record_user(
        identity,
        case_id="UA01",
        choice="不符合",
        user_confirmed=True,
        expected_revision=1,
        note="authored failure remains",
    )
    (service.root / "proof.txt").write_text("changed", encoding="utf-8")
    detail = service.get(identity)
    assert detail["submission"]["can_record_user"] is False
    assert detail["submission"]["evidence"][0]["available"] is False
    assert detail["ledger"]["recorded_failures"][-1]["note"] == "authored failure remains"
    with pytest.raises(ValueError, match="changed"):
        service.export(identity, expected_revision=2)
    assert list((service.root / "exports").glob("*.json")) == []


def test_export_is_persistent_hashed_and_revision_checked(service):
    current = saved_fixture(service)
    identity = current["ledger"]["ledger_id"]
    with pytest.raises(AcceptanceConflict):
        service.export(identity, expected_revision=0)
    first = service.export(identity, expected_revision=1)
    second = service.export(identity, expected_revision=1)
    assert first["export_id"] != second["export_id"]
    restarted = AcceptanceWorkbench(service.root, binding_provider=authored_binding)
    raw, filename = restarted.export_bytes(first["export_id"])
    assert filename == first["filename"]
    assert hashlib.sha256(raw).hexdigest() == first["sha256"]
    exported = json.loads(raw)
    assert exported["ledger"]["plan_snapshot"] == current["ledger"]["plan_snapshot"]
    assert exported["ledger"]["revision"] == 1
    assert exported["evidence_bytes_included"] is False
    (service.root / "exports" / (first["export_id"] + ".json")).write_bytes(b"{}")
    with pytest.raises(ValueError, match="changed"):
        restarted.export_bytes(first["export_id"])
    assert restarted.export_bytes(second["export_id"])[0] == raw


def test_selected_evidence_cannot_change_between_ui_check_and_transaction_capture(
    service, monkeypatch
):
    current = saved_fixture(service)
    identity = current["ledger"]["ledger_id"]
    original = service.ledger._capture_evidence

    def swapped(paths):
        (service.root / "proof.txt").write_text("replacement after UI review", encoding="utf-8")
        return original(paths)

    monkeypatch.setattr(service.ledger, "_capture_evidence", swapped)
    with pytest.raises(AcceptanceConflict, match="evidence changed"):
        service.record_user(
            identity,
            case_id="UA01",
            choice="符合",
            user_confirmed=True,
            expected_revision=1,
            evidence_ids=[current["submission"]["evidence"][0]["id"]],
        )
    assert service.get(identity)["ledger"]["revision"] == 1
    assert service.get(identity)["ledger"]["user_cases"][0]["choice"] == "未执行"


def test_catalog_paginates_saved_ids_without_claiming_integrity(service):
    ids = {service.create()["ledger"]["ledger_id"] for _ in range(4)}
    first, second = service.catalog(limit=2), service.catalog(limit=2, offset=2)
    assert first["pagination"]["total"] == second["pagination"]["total"] == 4
    assert {row["ledger_id"] for row in first["ledgers"] + second["ledgers"]} == ids
    assert all(row["integrity_checked"] is False for row in first["ledgers"])
    assert all(row["plan_matches_current"] is True for row in first["ledgers"])
    for kwargs in ({"offset": -1}, {"limit": 0}, {"limit": 101}, {"limit": True}):
        with pytest.raises(ValueError):
            service.catalog(**kwargs)


def set_journal_mode(service, mode):
    with closing(sqlite3.connect(service.ledger.database)) as database:
        assert database.execute("PRAGMA journal_mode=" + mode).fetchone()[0] == mode


@pytest.mark.parametrize("journal_mode", ["delete", "wal"])
def test_publication_guard_keeps_revision_stable(service, journal_mode):
    current = saved_fixture(service)["ledger"]
    set_journal_mode(service, journal_mode)
    identity = current["ledger_id"]
    writing = threading.Event()
    finished = threading.Event()
    other = AcceptanceLedger(service.root, service.ledger.plan_path)

    def append():
        writing.set()
        other.record_developer_result(
            identity, "G08", "blocked", expected_revision=1, note="authored concurrent update"
        )
        finished.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with service.ledger.locked_snapshot(identity, expected_revision=1) as snapshot:
            future = pool.submit(append)
            assert writing.wait(2)
            assert snapshot["revision"] == 1
            assert not finished.wait(0.05)
        future.result(timeout=5)
    assert service.get(identity)["ledger"]["revision"] == 2
    with pytest.raises(AcceptanceConflict):
        with service.ledger.locked_snapshot(identity, expected_revision=1):
            pytest.fail("stale guard entered")
