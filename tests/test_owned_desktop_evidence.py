from __future__ import annotations

import hashlib
import json
import os
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from maple_vision import owned_desktop_evidence as evidence
from maple_vision.class_package import ClassPackage
from maple_vision.input_bindings import InputBindingProfile
from maple_vision.map_pack import MapPack
from maple_vision.owned_desktop_protocol import canonical, make_configuration
from maple_vision.scene import SceneRenderer
from maple_vision.sim_types import SimAction
from maple_vision.simulation import Simulator


def write_json(path: Path, value: object) -> None:
    path.write_bytes(canonical(value) + b"\n")


def write_lines(path: Path, values: list[Any]) -> None:
    path.write_bytes(b"".join(canonical(value) + b"\n" for value in values))


def hash_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def completed_fixture(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """Build independent saved facts from actual simulator state transitions.

    This is a passive verifier specimen, not a native Windows qualification.
    One walk and one in-range-independent cast suffice: an accepted cast does
    not imply a hit, and the evidence must keep its visual effect unknown.
    """
    output = tmp_path / "evidence"
    output.mkdir()
    (output / "frames").mkdir()
    config = make_configuration("a" * 32, "b" * 64)
    package = ClassPackage.from_manifest(config["class_package"])
    maps = MapPack.from_manifest(config["map_pack"])
    simulator = Simulator(
        seed=17,
        job="throwing_star",
        map_id="drill_forest_1",
        map_pack=maps,
        class_package=package,
    )
    renderer = SceneRenderer(map_pack=maps)
    profile = InputBindingProfile.from_manifest(config["input_confirmation"]["profile"])
    initial = simulator.save()
    identity = {
        "handle": 42,
        "process_id": 4321,
        "thread_id": 87,
        "process_started_100ns": 999,
        "class_name": "TkTopLevel",
        "title": "Maple Vision owned desktop " + config["run_id"],
        "client_bounds": [80, 80, 400, 272],
        "dpi": 96,
    }
    ready = {
        "protocol": evidence.PROTOCOL,
        "event": "ready",
        **{key: config[key] for key in ("run_id", "nonce", "generation")},
        "pid": 4321,
        "identity": identity,
        "width": 320,
        "height": 192,
        "configuration_sha256": hash_bytes(canonical(config)),
        "child_source_sha256": "c" * 64,
        "ready_ns": 1_000_000_000,
    }
    frames: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    commands: list[dict[str, Any]] = []
    receipts: list[dict[str, Any]] = []
    attempts: list[dict[str, Any]] = []

    def frame() -> dict[str, Any]:
        sample = renderer.render(simulator.snapshot())
        index = len(frames)
        png = sample.png_bytes()
        relative = f"frames/{index:06d}.png"
        (output / relative).write_bytes(png)
        started = 1_010_000_000 + index * 50_000_000
        row = {
            "sequence": index,
            "capture_started_ns": started,
            "captured_monotonic_ns": started + 5_000_000,
            "rgb_sha256": hash_bytes(sample.pixels),
            "width": 320,
            "height": 192,
            "identity": deepcopy(identity),
            "path": relative,
            "png_sha256": hash_bytes(png),
        }
        frames.append(row)
        return row

    for index, action in enumerate((SimAction("move", 1), SimAction("cast", 1, "lucky_seven"))):
        before_frame = frame()
        started = before_frame["capture_started_ns"]
        intent = {
            "schema_version": 1,
            "intent_id": f"intent-{index}-0-{before_frame['sequence']}",
            "plan_id": f"plan-{index}",
            "task_id": "task-0-combat",
            "generation": index,
            "step_index": 0,
            "source_sequence": before_frame["sequence"],
            "source_timestamp_ms": started // 1_000_000,
            "source_map": "drill_forest_1",
            "created_at_ms": started // 1_000_000 + 8,
            "deadline_ms": started // 1_000_000 + 250,
            "action": asdict(action),
            "locks": ["movement"] if action.kind == "move" else ["combat", "resource", "skill"],
        }
        command = {
            "operation": "action",
            **{key: config[key] for key in ("run_id", "nonce", "generation")},
            "sequence": index + 1,
            "intent_id": intent["intent_id"],
            "frame_sequence": before_frame["sequence"],
            "frame_rgb_sha256": before_frame["rgb_sha256"],
            "capture_started_ns": started,
            "deadline_ns": started + 250_000_000,
            "action": asdict(action),
        }
        before = asdict(simulator.snapshot())
        outcome = simulator.step(action)
        assert outcome.accepted
        attempts.append(
            {
                "command": deepcopy(command),
                "before": before,
                "attempted_ns": started + 15_000_000,
                "outcome": "returned",
                "accepted": True,
                "reason": outcome.reason,
                "events": list(outcome.events),
                "after": asdict(outcome.snapshot),
                "returned_ns": started + 16_000_000,
            }
        )
        receipt = {
            "protocol": evidence.PROTOCOL,
            "event": "receipt",
            **{key: config[key] for key in ("run_id", "nonce", "generation")},
            **{
                key: command[key]
                for key in ("sequence", "intent_id", "frame_sequence", "frame_rgb_sha256")
            },
            "disposition": "applied",
            "reason": "applied",
            "execution_ns": started + 15_000_000,
        }
        after_frame = frame()
        effect = {
            "action_kind": action.kind,
            "status": "SUCCESS" if action.kind == "move" else "UNKNOWN",
            "reason": "observed_directional_movement"
            if action.kind == "move"
            else "effect_not_observable_from_fixture_state",
            "before_sequence": before_frame["sequence"],
            "after_sequence": after_frame["sequence"],
            "intent_id": intent["intent_id"],
            "timestamp_ms": after_frame["captured_monotonic_ns"] // 1_000_000 + 1,
        }
        _, binding = profile.dispatch(action, package.class_id, package)
        steps.append(
            {
                "sequence": index,
                "intent": intent,
                "command": command,
                "receipt": receipt,
                "disposition": "applied",
                "effect": effect,
                "before_frame": before_frame["sequence"],
                "after_frame": after_frame["sequence"],
                "write_attempted": True,
                "written": True,
                "decision": {
                    "schema_version": 1,
                    "action": asdict(action),
                    "intent": deepcopy(intent),
                    "task": "combat",
                    "state": "running",
                    "reason": "fixture",
                    "evidence": {},
                },
                "dispatch": {
                    "intent_id": intent["intent_id"],
                    "accepted": True,
                    "reason": "authorized",
                    "action": asdict(action),
                    "timestamp_ms": intent["created_at_ms"] + 1,
                },
                "input_dispatch": binding,
                "receipt_received_ns": started + 18_000_000,
                "failure_reason": None,
            }
        )
        commands.append(command)
        receipts.append(receipt)
    write_json(output / "configuration.json", config)
    write_json(
        output / "source_identity.json",
        {
            "schema_version": 1,
            "files": [
                {"path": "maple_vision/owned_desktop_child.py", "bytes": 123, "sha256": "c" * 64}
            ],
        },
    )
    write_json(output / "start.json", ready)
    write_lines(output / "commands.jsonl", commands)
    write_lines(output / "responses.jsonl", [ready, *receipts])
    (output / "stderr.log").write_bytes(b"")
    write_lines(output / "trace.jsonl", steps)
    write_json(
        output / "oracle.json",
        {
            "schema_version": 1,
            "scope": "project_owned_desktop_synthetic_oracle",
            "run_id": config["run_id"],
            "pid": 4321,
            "configuration_sha256": ready["configuration_sha256"],
            "child_source_sha256": ready["child_source_sha256"],
            "ready_ns": ready["ready_ns"],
            "terminal_reason": "cast_budget_reached",
            "initial": initial,
            "attempts": attempts,
            "final": simulator.save(),
            "real_client_result": False,
            "ready_for_user_acceptance": False,
        },
    )
    summary = {
        "schema_version": 1,
        "producer": evidence.PRODUCER,
        "run_id": config["run_id"],
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "status": "prefix_saved",
        "reason": "cast_budget_reached",
        "move_count": 1,
        "cast_count": 1,
        "capture_count": len(frames),
        "unconfirmed_count": 0,
        "child_exit": {
            "pid": 4321,
            "parent_pid": 8765,
            "returncode": 0,
            "normal_exit": True,
            "forced_termination": False,
            "reader_alive": False,
            "started": True,
            "stop_sent": True,
            "errors": [],
        },
        "effect_verifications": [step["effect"] for step in steps],
        "frames": frames,
        "steps": steps,
        "source_unchanged": True,
        "configuration_sha256": ready["configuration_sha256"],
    }
    return output, summary


def test_seal_and_verify_actual_saved_transitions_without_active_operations(
    completed_fixture: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    output, summary = completed_fixture
    from maple_vision.desktop_window import NativeWindowsBackend
    from maple_vision.state_estimation import TemporalStateEstimator
    from maple_vision.task_runtime import TaskRuntime
    from maple_vision.vision import PixelPerception

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("passive evidence called an active execution component")

    for owner, name in (
        (Simulator, "step"),
        (Simulator, "restore"),
        (SceneRenderer, "render"),
        (PixelPerception, "observe"),
        (TemporalStateEstimator, "update"),
        (TaskRuntime, "decide"),
        (NativeWindowsBackend, "__init__"),
    ):
        monkeypatch.setattr(owner, name, forbidden)
    returned = evidence.seal_owned_desktop_loop(output, summary)
    assert returned == summary and returned is not summary
    before = {
        p.relative_to(output).as_posix(): p.read_bytes() for p in output.rglob("*") if p.is_file()
    }
    result = evidence.verify_owned_desktop_loop(output)
    assert result["verified"] and result["execution_prefix_verified"]
    assert result["cast_effect_statuses"] == ["UNKNOWN"]
    assert result["oracle"]["attempt_count"] == 2
    assert result["oracle"]["cast_hit_segments"] == 0
    assert not result["real_client_result"] and not result["ready_for_user_acceptance"]
    assert all(value == 0 for value in result["operations"].values())
    assert before == {
        p.relative_to(output).as_posix(): p.read_bytes() for p in output.rglob("*") if p.is_file()
    }


@pytest.mark.parametrize(
    "member", ["frames/000000.png", "trace.jsonl", "oracle.json", "summary.json"]
)
def test_changed_original_member_is_not_resealed(
    completed_fixture: tuple[Path, dict[str, Any]], member: str
) -> None:
    output, summary = completed_fixture
    evidence.seal_owned_desktop_loop(output, summary)
    manifest = (output / "manifest.json").read_bytes()
    with (output / member).open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(ValueError, match="changed after sealing"):
        evidence.verify_owned_desktop_loop(output)
    with pytest.raises(FileExistsError):
        evidence.seal_owned_desktop_loop(output, summary)
    assert (output / "manifest.json").read_bytes() == manifest


@pytest.mark.parametrize("mutation", ["missing", "unknown", "directory", "symlink", "hardlink"])
def test_exact_member_inventory_refuses_loss_unknown_and_aliases(
    completed_fixture: tuple[Path, dict[str, Any]], mutation: str
) -> None:
    output, summary = completed_fixture
    if mutation == "missing":
        (output / "frames/000001.png").unlink()
    elif mutation == "unknown":
        (output / "extra.json").write_bytes(b"{}")
    elif mutation == "directory":
        (output / "other").mkdir()
    elif mutation == "symlink":
        path = output / "frames/000001.png"
        original = path.read_bytes()
        path.unlink()
        target = output.parent / "external.png"
        target.write_bytes(original)
        try:
            path.symlink_to(target)
        except OSError:
            pytest.skip("symbolic links require platform privileges")
    else:
        try:
            os.link(output / "frames/000000.png", output.parent / "shared.png")
        except OSError:
            pytest.skip("filesystem does not support hard links")
    with pytest.raises(ValueError):
        evidence.seal_owned_desktop_loop(output, summary)
    assert not (output / "manifest.json").exists()


def test_summary_is_not_written_when_normal_exit_has_no_oracle(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    (output / "oracle.json").unlink()
    with pytest.raises(ValueError, match="requires its saved oracle"):
        evidence.seal_owned_desktop_loop(output, summary)
    assert not (output / "summary.json").exists()


def test_oracle_is_not_even_opened_while_exit_is_unproven(
    completed_fixture: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    output, summary = completed_fixture
    summary["child_exit"]["returncode"] = None
    summary["child_exit"]["normal_exit"] = False
    original = evidence._read
    reads: list[str] = []

    def observe(path: Path, limit: int) -> bytes:
        reads.append(path.name)
        if path.name == "oracle.json":
            raise AssertionError("oracle read before proved exit")
        return original(path, limit)

    monkeypatch.setattr(evidence, "_read", observe)
    with pytest.raises(ValueError, match="held child exit code"):
        evidence.seal_owned_desktop_loop(output, summary)
    write_json(output / "summary.json", summary)
    with pytest.raises(ValueError, match="held child exit code"):
        evidence.verify_owned_desktop_loop(output)
    assert "oracle.json" not in reads


@pytest.mark.parametrize("field", ["move_count", "capture_count", "schema_version"])
def test_bool_cannot_impersonate_summary_integer(
    completed_fixture: tuple[Path, dict[str, Any]], field: str
) -> None:
    output, summary = completed_fixture
    summary[field] = True
    with pytest.raises(ValueError):
        evidence.seal_owned_desktop_loop(output, summary)


def test_complete_trace_and_summary_cannot_falsely_promote_cast_effect(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    summary["steps"][-1]["effect"]["status"] = "SUCCESS"
    summary["effect_verifications"] = [s["effect"] for s in summary["steps"]]
    write_lines(output / "trace.jsonl", summary["steps"])
    with pytest.raises(ValueError, match="cast effect cannot be promoted"):
        evidence.seal_owned_desktop_loop(output, summary)


def test_trace_and_summary_cannot_claim_an_unauthorized_scheduler_dispatch(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    summary["steps"][0]["dispatch"]["accepted"] = False
    write_lines(output / "trace.jsonl", summary["steps"])
    with pytest.raises(ValueError, match="scheduler authorization"):
        evidence.seal_owned_desktop_loop(output, summary)


def test_applied_command_cannot_use_a_capture_that_was_stale_before_return(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    summary["frames"][0]["captured_monotonic_ns"] += 260_000_000
    with pytest.raises(ValueError):
        evidence.seal_owned_desktop_loop(output, summary)


def test_saved_stale_capture_is_retained_for_a_zero_action_stop(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    for path in sorted((output / "frames").iterdir())[1:]:
        path.unlink()
    summary.update(
        status="stopped",
        reason="frame_stale",
        move_count=0,
        cast_count=0,
        capture_count=1,
        steps=[],
        effect_verifications=[],
    )
    summary["frames"] = summary["frames"][:1]
    summary["frames"][0]["captured_monotonic_ns"] += 300_000_000
    write_lines(output / "trace.jsonl", [])
    write_lines(output / "commands.jsonl", [])
    ready = json.loads((output / "start.json").read_bytes())
    write_lines(output / "responses.jsonl", [ready])
    oracle = json.loads((output / "oracle.json").read_bytes())
    oracle["attempts"] = []
    oracle["final"] = deepcopy(oracle["initial"])
    oracle["terminal_reason"] = "frame_stale"
    write_json(output / "oracle.json", oracle)
    evidence.seal_owned_desktop_loop(output, summary)
    result = evidence.verify_owned_desktop_loop(output)
    assert result["capture_count"] == 1 and result["move_count"] == result["cast_count"] == 0
    assert result["reason"] == "frame_stale"


def test_oracle_hit_truth_never_repairs_a_lost_live_acknowledgement(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    step = summary["steps"][-1]
    step.update(
        disposition="unconfirmed",
        receipt=None,
        effect=None,
        after_frame=None,
        receipt_received_ns=None,
        failure_reason="TimeoutError",
    )
    summary.update(
        status="failed", reason="execution_unconfirmed", cast_count=0, unconfirmed_count=1
    )
    summary["effect_verifications"] = [summary["steps"][0]["effect"]]
    write_lines(output / "trace.jsonl", summary["steps"])
    evidence.seal_owned_desktop_loop(output, summary)
    result = evidence.verify_owned_desktop_loop(output)
    assert result["oracle"]["verified"]
    assert not result["execution_prefix_verified"]
    assert result["cast_count"] == 0 and result["unconfirmed_count"] == 1
    assert result["cast_effect_statuses"] == []


def test_no_later_dispatch_after_a_lost_acknowledgement(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    summary["steps"][0].update(
        disposition="unconfirmed",
        receipt=None,
        effect=None,
        after_frame=None,
        receipt_received_ns=None,
    )
    summary.update(
        status="failed", reason="execution_unconfirmed", move_count=0, unconfirmed_count=1
    )
    summary["effect_verifications"] = [summary["steps"][1]["effect"]]
    write_lines(output / "trace.jsonl", summary["steps"])
    with pytest.raises(ValueError, match="later command follows an unconfirmed"):
        evidence.seal_owned_desktop_loop(output, summary)


def test_distinct_child_pid_cannot_be_replaced_with_parent_pid(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    summary["child_exit"]["parent_pid"] = summary["child_exit"]["pid"]
    with pytest.raises(ValueError, match="distinct held child"):
        evidence.seal_owned_desktop_loop(output, summary)


def test_failed_malformed_protocol_is_preserved_without_execution_qualification(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    summary.update(status="failed", reason="protocol_invalid")
    with (output / "responses.jsonl").open("ab") as stream:
        stream.write(b'{"broken":\xff}\n')
    evidence.seal_owned_desktop_loop(output, summary)
    result = evidence.verify_owned_desktop_loop(output)
    assert not result["protocol_verified"] and not result["execution_prefix_verified"]
    assert (output / "responses.jsonl").read_bytes().endswith(b'{"broken":\xff}\n')


def test_duplicate_json_keys_are_not_accepted_as_a_valid_summary(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    evidence.seal_owned_desktop_loop(output, summary)
    original = (output / "summary.json").read_bytes()
    changed = b'{"schema_version":0,' + original[1:]
    (output / "summary.json").write_bytes(changed)
    with pytest.raises(ValueError, match="duplicate summary field"):
        evidence.verify_owned_desktop_loop(output)


def test_total_quota_failure_preserves_originals_and_creates_no_summary(
    completed_fixture: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    output, summary = completed_fixture
    original = (output / "oracle.json").read_bytes()
    monkeypatch.setattr(evidence, "MAX_TOTAL_BYTES", len(original) - 1)
    with pytest.raises(ValueError, match="total byte limit"):
        evidence.seal_owned_desktop_loop(output, summary)
    assert (output / "oracle.json").read_bytes() == original
    assert not (output / "summary.json").exists()


def test_failed_manifest_publication_leaves_original_summary_and_no_reseal(
    completed_fixture: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    output, summary = completed_fixture
    original = evidence.publish_new

    def fail_manifest(path: Path, raw: bytes, limit: int, label: str) -> None:
        if path.name == "manifest.json":
            raise OSError("injected final publication failure")
        original(path, raw, limit, label)

    monkeypatch.setattr(evidence, "publish_new", fail_manifest)
    with pytest.raises(OSError, match="publication failure"):
        evidence.seal_owned_desktop_loop(output, summary)
    original_summary = (output / "summary.json").read_bytes()
    assert original_summary == canonical(summary) + b"\n"
    with pytest.raises(FileExistsError):
        evidence.seal_owned_desktop_loop(output, summary)
    with pytest.raises(ValueError, match="no completed seal"):
        evidence.verify_owned_desktop_loop(output)
    assert (output / "summary.json").read_bytes() == original_summary


@pytest.mark.parametrize("mutation", ["first_player", "final_coins", "final_monster", "other_map"])
def test_oracle_cannot_hide_state_changes_outside_recorded_execution(
    completed_fixture: tuple[Path, dict[str, Any]], mutation: str
) -> None:
    output, summary = completed_fixture
    path = output / "oracle.json"
    oracle = json.loads(path.read_bytes())
    if mutation == "first_player":
        oracle["attempts"][0]["before"]["player"]["x"] += 1
    elif mutation == "final_coins":
        oracle["final"]["player"]["coins"] += 1
    elif mutation == "final_monster":
        oracle["final"]["maps"]["drill_forest_1"]["monsters"][0]["hp"] -= 1
    else:
        oracle["final"]["maps"]["drill_forest_2"]["monsters"][0]["hp"] -= 1
    write_json(path, oracle)
    with pytest.raises(ValueError, match="outside"):
        evidence.seal_owned_desktop_loop(output, summary)
    assert not (output / "summary.json").exists()


def test_oracle_attempt_timestamp_must_equal_the_actual_execution_receipt(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    path = output / "oracle.json"
    oracle = json.loads(path.read_bytes())
    oracle["attempts"][0]["attempted_ns"] += 1
    write_json(path, oracle)
    with pytest.raises(ValueError, match="execution and acknowledgement disagree"):
        evidence.seal_owned_desktop_loop(output, summary)


def test_applied_receipt_cannot_claim_a_rejection_reason(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    summary["steps"][-1]["receipt"]["reason"] = "simulator_rejected"
    write_lines(output / "trace.jsonl", summary["steps"])
    ready = json.loads((output / "start.json").read_bytes())
    write_lines(output / "responses.jsonl", [ready, *(s["receipt"] for s in summary["steps"])])
    with pytest.raises(ValueError, match="disposition and machine reason"):
        evidence.seal_owned_desktop_loop(output, summary)


def test_consecutive_captures_can_share_one_monotonic_clock_tick(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    # The prior post-action capture and the next decision's capture may have
    # equal clocks while retaining distinct sequence IDs and exact pixels.
    tick = summary["frames"][2]["capture_started_ns"]
    summary["frames"][1]["captured_monotonic_ns"] = tick
    summary["steps"][0]["effect"]["timestamp_ms"] = tick // 1_000_000
    write_lines(output / "trace.jsonl", summary["steps"])
    evidence.seal_owned_desktop_loop(output, summary)
    result = evidence.verify_owned_desktop_loop(output)
    assert result["execution_prefix_verified"]
    assert result["move_count"] == result["cast_count"] == 1
    assert result["capture_count"] == 4
    assert result["cast_effect_statuses"] == ["UNKNOWN"]


def test_capture_clock_before_previous_completion_is_still_rejected(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    summary["frames"][2]["capture_started_ns"] = summary["frames"][1]["captured_monotonic_ns"] - 1
    with pytest.raises(ValueError, match="capture start"):
        evidence.seal_owned_desktop_loop(output, summary)
    assert not (output / "summary.json").exists()
