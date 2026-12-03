"""Passive saved-byte projection specimens, not native desktop qualification."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from test_owned_desktop_evidence import completed_fixture as completed_fixture
from test_owned_desktop_evidence import write_json, write_lines

from maple_vision import owned_desktop_evidence as evidence
from maple_vision.owned_desktop_review import build_owned_desktop_review


@pytest.fixture
def sealed_fixture(completed_fixture: tuple[Path, dict[str, Any]]) -> Path:
    output, summary = completed_fixture
    summary["capture_attempt_count"] = summary["capture_count"]
    evidence.seal_owned_desktop_loop(output, summary)
    return output


def test_review_keeps_execution_and_unknown_cast_effect_separate(sealed_fixture: Path) -> None:
    projected = build_owned_desktop_review(sealed_fixture)
    review = projected["review"]
    assert review["schema_version"] == 1
    assert review["scope"] == "project_owned_native_desktop_visual_loop"
    assert review["result_status"] == "prefix_saved"
    assert review["counts"] == {
        "move": 1,
        "cast": 1,
        "frames": 4,
        "unconfirmed": 0,
        "capture_attempts": 4,
    }
    assert review["execution_prefix_verified"] is True
    assert review["cast_effect_statuses"] == ["UNKNOWN"]
    assert [row["visual_effect_status"] for row in review["steps"]] == ["SUCCESS", "UNKNOWN"]
    assert [row["disposition"] for row in review["steps"]] == ["applied", "applied"]
    assert [row["reason"] for row in review["steps"]] == ["applied", "applied"]
    assert [row["action_kind"] for row in review["steps"]] == ["move", "cast"]
    assert [row["skill"] for row in review["steps"]] == ["basic", "lucky_seven"]
    assert not review["real_client_result"] and not review["ready_for_user_acceptance"]
    assert "id" not in review
    assert (
        projected["manifest_sha256"]
        == hashlib.sha256((sealed_fixture / "manifest.json").read_bytes()).hexdigest()
    )
    for frame, member in zip(review["frames"], projected["frame_members"], strict=True):
        raw = (sealed_fixture / member["path"]).read_bytes()
        assert member["path"] == f"frames/{frame['sequence']:06d}.png"
        assert member["sequence"] == frame["sequence"]
        assert member["bytes"] == len(raw)
        assert member["sha256"] == frame["png_sha256"] == hashlib.sha256(raw).hexdigest()
        assert (frame["width"], frame["height"]) == (320, 192)
        assert type(frame["capture_started_ns"]) is str and frame["capture_started_ns"].isdecimal()
        assert type(frame["captured_monotonic_ns"]) is str
        assert frame["captured_monotonic_ns"].isdecimal()
        assert "path" not in frame and "identity" not in frame
    public = json.dumps(review)
    assert '"oracle"' not in public and '"nonce"' not in public and '"receipt"' not in public
    assert "b" * 64 not in public and str(sealed_fixture) not in public


def test_projection_never_reopens_summary_after_verified_snapshot(
    sealed_fixture: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = evidence._validate
    count = 0

    def replace_after_validation(files: dict[str, bytes]) -> dict[str, Any]:
        nonlocal count
        count += 1
        result = original(files)
        replacement = json.loads(files["summary.json"])
        replacement["move_count"] = 999
        replacement["reason"] = "invented_after_verification"
        replacement["steps"][-1]["effect"]["status"] = "SUCCESS"
        write_json(sealed_fixture / "summary.json", replacement)
        return result

    monkeypatch.setattr(evidence, "_validate", replace_after_validation)
    result = build_owned_desktop_review(sealed_fixture)
    assert count == 1
    assert result["review"]["counts"]["move"] == 1
    assert result["review"]["reason"] == "cast_budget_reached"
    assert result["review"]["steps"][-1]["visual_effect_status"] == "UNKNOWN"
    monkeypatch.setattr(evidence, "_validate", original)
    with pytest.raises(ValueError, match="changed after sealing"):
        build_owned_desktop_review(sealed_fixture)


@pytest.mark.parametrize(
    "member", ["summary.json", "trace.jsonl", "oracle.json", "frames/000002.png"]
)
def test_changed_bound_bytes_cannot_supply_a_review(sealed_fixture: Path, member: str) -> None:
    path = sealed_fixture / member
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="changed after sealing"):
        build_owned_desktop_review(sealed_fixture)


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_redirected_or_shared_png_is_rejected(sealed_fixture: Path, link_kind: str) -> None:
    member = sealed_fixture / "frames/000000.png"
    target = sealed_fixture.parent / "external.png"
    try:
        if link_kind == "hardlink":
            os.link(member, target)
        else:
            target.write_bytes(member.read_bytes())
            member.unlink()
            member.symlink_to(target)
    except OSError:
        pytest.skip("the filesystem does not support the requested link")
    with pytest.raises(ValueError, match="symlink|shared member"):
        build_owned_desktop_review(sealed_fixture)


@pytest.mark.parametrize("unproved", ["live_reader", "missing_exit"])
def test_review_checks_actual_exit_before_reading_any_oracle(
    sealed_fixture: Path, monkeypatch: pytest.MonkeyPatch, unproved: str
) -> None:
    summary = json.loads((sealed_fixture / "summary.json").read_bytes())
    if unproved == "live_reader":
        summary["child_exit"]["reader_alive"] = True
    else:
        summary["child_exit"]["returncode"] = None
        summary["child_exit"]["normal_exit"] = False
    write_json(sealed_fixture / "summary.json", summary)
    original = evidence._read

    def reject_early_oracle(path: Path, limit: int) -> bytes:
        assert path.name != "oracle.json", "oracle was opened before the saved exit gate"
        return original(path, limit)

    monkeypatch.setattr(evidence, "_read", reject_early_oracle)
    with pytest.raises(ValueError):
        build_owned_desktop_review(sealed_fixture)


def test_review_does_not_guess_missing_attempt_count_or_accept_unsealed_data(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    write_json(output / "summary.json", summary)
    with pytest.raises(ValueError, match="no completed seal"):
        build_owned_desktop_review(output)
    (output / "summary.json").unlink()
    evidence.seal_owned_desktop_loop(output, summary)
    assert evidence.verify_owned_desktop_loop(output)["verified"] is True
    with pytest.raises(ValueError, match="saved capture attempt count"):
        build_owned_desktop_review(output)


def test_missing_following_frame_and_effect_stay_null(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    summary["capture_attempt_count"] = 5
    summary["status"] = "stopped"
    summary["reason"] = "frame_identity_changed"
    summary["steps"][-1]["after_frame"] = None
    summary["steps"][-1]["effect"] = None
    summary["steps"][-1]["failure_reason"] = "CaptureStopped"
    summary["effect_verifications"] = [summary["steps"][0]["effect"]]
    write_lines(output / "trace.jsonl", summary["steps"])
    evidence.seal_owned_desktop_loop(output, summary)
    review = build_owned_desktop_review(output)["review"]
    assert review["counts"]["capture_attempts"] == 5
    assert review["counts"]["frames"] == 4
    assert review["steps"][-1]["after_frame"] is None
    assert review["steps"][-1]["visual_effect_status"] is None
    assert review["steps"][-1]["reason"] == "CaptureStopped"
    assert review["cast_effect_statuses"] == []
    assert review["result_status"] == "stopped"


def test_oracle_execution_cannot_fill_an_unconfirmed_step(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    summary["capture_attempt_count"] = 4
    summary["status"] = "failed"
    summary["reason"] = "execution_error"
    summary["cast_count"] = 0
    summary["unconfirmed_count"] = 1
    last = summary["steps"][-1]
    last["receipt"] = None
    last["receipt_received_ns"] = None
    last["disposition"] = "unconfirmed"
    last["effect"] = None
    last["after_frame"] = None
    last["failure_reason"] = "TimeoutError"
    summary["effect_verifications"] = [summary["steps"][0]["effect"]]
    write_lines(output / "trace.jsonl", summary["steps"])
    ready = json.loads((output / "start.json").read_bytes())
    write_lines(output / "responses.jsonl", [ready, summary["steps"][0]["receipt"]])
    evidence.seal_owned_desktop_loop(output, summary)
    review = build_owned_desktop_review(output)["review"]
    assert review["execution_prefix_verified"] is False
    assert review["counts"]["cast"] == 0 and review["counts"]["unconfirmed"] == 1
    assert review["steps"][-1]["disposition"] == "unconfirmed"
    assert review["steps"][-1]["reason"] == "TimeoutError"
    assert review["steps"][-1]["visual_effect_status"] is None
    assert review["cast_effect_statuses"] == []


@pytest.mark.parametrize("has_intent", [False, True])
def test_undispatched_request_is_distinct_from_any_executed_action(
    completed_fixture: tuple[Path, dict[str, Any]], has_intent: bool
) -> None:
    output, summary = completed_fixture
    first = deepcopy(summary["steps"][0])
    first.update(
        command=None,
        receipt=None,
        disposition="not_dispatched",
        effect=None,
        after_frame=None,
        write_attempted=False,
        written=False,
        decision=None,
        dispatch=None,
        input_dispatch=None,
        receipt_received_ns=None,
        failure_reason="observation_unavailable",
    )
    if not has_intent:
        first["intent"] = None
    summary.update(
        status="stopped",
        reason="observation_unavailable",
        move_count=0,
        cast_count=0,
        capture_count=1,
        capture_attempt_count=1,
        frames=summary["frames"][:1],
        steps=[first],
        effect_verifications=[],
    )
    for frame in (output / "frames").iterdir():
        if frame.name != "000000.png":
            frame.unlink()
    write_lines(output / "trace.jsonl", [first])
    write_lines(output / "commands.jsonl", [])
    write_lines(output / "responses.jsonl", [json.loads((output / "start.json").read_bytes())])
    oracle = json.loads((output / "oracle.json").read_bytes())
    oracle.update(attempts=[], final=deepcopy(oracle["initial"]))
    write_json(output / "oracle.json", oracle)
    evidence.seal_owned_desktop_loop(output, summary)
    review = build_owned_desktop_review(output)["review"]
    step = review["steps"][0]
    assert review["counts"]["move"] == review["counts"]["cast"] == 0
    assert step["disposition"] == "not_dispatched"
    assert step["after_frame"] is None and step["visual_effect_status"] is None
    assert step["action_kind"] == ("move" if has_intent else None)
    assert step["direction"] == (1 if has_intent else None)
    assert step["skill"] == ("basic" if has_intent else None)


def test_private_free_text_and_retained_runtime_details_do_not_enter_review(
    completed_fixture: tuple[Path, dict[str, Any]],
) -> None:
    output, summary = completed_fixture
    token = "b" * 64
    private = "/private/child/program/" + token
    summary["capture_attempt_count"] = 4
    summary["reason"] = private
    summary["runtime_snapshot"] = {"nonce": token, "pipe": private, "oracle": {"secret": True}}
    summary["errors"] = [private]
    summary["steps"][0]["failure_reason"] = private
    summary["steps"][1]["failure_reason"] = "token:" + token
    write_lines(output / "trace.jsonl", summary["steps"])
    evidence.seal_owned_desktop_loop(output, summary)
    review = build_owned_desktop_review(output)["review"]
    assert review["reason"] is None
    assert [s["reason"] for s in review["steps"]] == [None, None]
    text = json.dumps(review)
    assert private not in text and token not in text
    assert "secret" not in text and '"oracle"' not in text and '"runtime_snapshot"' not in text


def test_review_reads_each_member_once_and_performs_no_active_or_write_operations(
    sealed_fixture: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from maple_vision.desktop_window import NativeWindowsBackend
    from maple_vision.scene import SceneRenderer
    from maple_vision.simulation import Simulator
    from maple_vision.state_estimation import TemporalStateEstimator
    from maple_vision.task_runtime import TaskRuntime
    from maple_vision.vision import PixelPerception

    def snapshot() -> dict[str, bytes]:
        return {
            p.relative_to(sealed_fixture).as_posix(): p.read_bytes()
            for p in sealed_fixture.rglob("*")
            if p.is_file()
        }

    before = snapshot()

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("public saved review attempted an active or write operation")

    for owner, name in (
        (Simulator, "__init__"),
        (Simulator, "step"),
        (Simulator, "restore"),
        (SceneRenderer, "render"),
        (PixelPerception, "observe"),
        (TemporalStateEstimator, "update"),
        (TaskRuntime, "decide"),
        (NativeWindowsBackend, "__init__"),
        (subprocess, "Popen"),
        (evidence, "publish_new"),
    ):
        monkeypatch.setattr(owner, name, forbidden)
    opened: Counter[str] = Counter()
    original_read = evidence._read

    def observe_read(path: Path, limit: int) -> bytes:
        opened[path.relative_to(sealed_fixture).as_posix()] += 1
        return original_read(path, limit)

    monkeypatch.setattr(evidence, "_read", observe_read)
    # Exercise the constant's absence on Windows on every test host.
    monkeypatch.delattr(os, "O_ACCMODE", raising=False)
    original_open = os.open

    def readonly_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        assert flags & (os.O_WRONLY | os.O_RDWR) == os.O_RDONLY
        assert not flags & (os.O_CREAT | os.O_TRUNC | os.O_APPEND)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", readonly_open)
    result = build_owned_desktop_review(sealed_fixture)
    assert set(opened) == set(before) and all(count == 1 for count in opened.values())
    assert result["review"]["counts"]["cast"] == 1
    assert snapshot() == before
