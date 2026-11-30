"""Developer CLI writes durable records without manufacturing user outcomes."""

import json
from pathlib import Path

from maple_vision.cli import main

PLAN = Path(__file__).resolve().parents[1] / "engineering" / "user-acceptance-v1.json"


def call(capsys, root, operation, *rest):
    code = main(["acceptance", operation, str(root), "--plan", str(PLAN), *rest])
    output = capsys.readouterr()
    return code, json.loads(output.out) if output.out else None, output.err


def test_separate_cli_invocations_preserve_failure_history_and_unexecuted_user_cases(
    tmp_path, capsys
):
    root = tmp_path / "ledger"
    code, draft, _ = call(capsys, root, "create")
    assert code == 0 and draft["revision"] == 0
    assert draft["binding"]["environment"] is None
    (root / "proof.txt").write_text("Authored engineering evidence, not real client success.")
    ledger_id = draft["ledger_id"]
    code, failed, _ = call(
        capsys,
        root,
        "record-developer",
        ledger_id,
        "G08",
        "blocked",
        "--expected-revision",
        "0",
        "--note",
        "Final acceptance interface 尚未实现；用户未执行验收",
    )
    assert code == 0 and failed["revision"] == 1
    code, _, _ = call(
        capsys,
        root,
        "record-developer",
        ledger_id,
        "G07",
        "passed",
        "--expected-revision",
        "1",
        "--evidence",
        "proof.txt",
    )
    assert code == 0
    code, saved, _ = call(capsys, root, "show", ledger_id)
    assert code == 0 and saved["revision"] == 2
    assert saved["recorded_failures"][0]["status"] == "blocked"
    assert all(row["choice"] == "未执行" for row in saved["user_cases"])
    assert saved["ready_for_user_acceptance"] is False
    output = tmp_path / "export.json"
    code, receipt, _ = call(capsys, root, "export", ledger_id, str(output))
    assert code == 0 and receipt["revision"] == 2
    exported = json.loads(output.read_text(encoding="utf-8"))["ledger"]
    assert exported["history"] == saved["history"]
    assert exported["history"][0]["note"] == ("Final acceptance interface 尚未实现；用户未执行验收")
    assert all(row["choice"] == "未执行" for row in exported["user_cases"])
    before = output.read_bytes()
    assert call(capsys, root, "export", ledger_id, str(output))[0] == 2
    assert output.read_bytes() == before


def test_cli_stale_revision_does_not_overwrite_another_result(tmp_path, capsys):
    _, draft, _ = call(capsys, tmp_path, "create")
    ledger_id = draft["ledger_id"]
    assert (
        call(
            capsys,
            tmp_path,
            "record-developer",
            ledger_id,
            "D07",
            "blocked",
            "--expected-revision",
            "0",
            "--note",
            "Partial backend only",
        )[0]
        == 0
    )
    code, _, error = call(
        capsys,
        tmp_path,
        "record-developer",
        ledger_id,
        "D07",
        "not_run",
        "--expected-revision",
        "0",
    )
    assert code == 2 and "changed" in error
    assert call(capsys, tmp_path, "show", ledger_id)[1]["revision"] == 1


def test_cli_developer_channel_cannot_write_a_user_case(tmp_path, capsys):
    _, draft, _ = call(capsys, tmp_path, "create")
    code, _, _ = call(
        capsys,
        tmp_path,
        "record-developer",
        draft["ledger_id"],
        "UA01",
        "passed",
        "--expected-revision",
        "0",
    )
    assert code == 2
    assert call(capsys, tmp_path, "show", draft["ledger_id"])[1]["history"] == []


def test_cli_rejects_nonobject_binding_without_creating_a_ledger(tmp_path, capsys):
    binding = tmp_path / "binding.json"
    binding.write_text("[]")
    code, _, error = call(capsys, tmp_path / "ledger", "create", "--binding", str(binding))
    assert code == 2 and "object" in error


def test_cli_unknown_ledger_returns_a_normal_error(tmp_path, capsys):
    code, value, error = call(capsys, tmp_path, "show", "0" * 32)
    assert code == 2 and value is None and "unknown acceptance ledger" in error
