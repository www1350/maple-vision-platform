"""The follow-up strategy is explicit and cannot reuse the global candidate identity."""

import json

import pytest
from test_recording_actor_continuity import saved as saved  # noqa: F401

from maple_vision.cli import main
from maple_vision.recording_actor_continuity import (
    analyze_recording_actor_continuity,
    benchmark_recording_actor_continuity,
    verify_recording_actor_continuity,
)


def test_scoped_report_is_explicit_and_recomputed_with_its_bound_strategy(saved, tmp_path):
    recording, replay, labels, _ = saved
    global_path, scoped_path = tmp_path / "global.json", tmp_path / "scoped.json"
    historical = analyze_recording_actor_continuity(recording, replay, global_path)
    candidate = analyze_recording_actor_continuity(
        recording, replay, scoped_path, strategy="motion_scoped_appearance"
    )
    assert "strategy" not in historical
    assert candidate["strategy"] == "motion_scoped_appearance"
    assert candidate["candidate_identity"]["algorithm_version"] == (
        "frozen-appearance-motion-scoped-suspension-v1"
    )
    assert historical["candidate_identity"] != candidate["candidate_identity"]
    assert candidate["status_counts"] == historical["status_counts"]
    assert verify_recording_actor_continuity(recording, replay, scoped_path) == candidate
    scored = benchmark_recording_actor_continuity(
        recording, replay, scoped_path, labels, tmp_path / "scored.json"
    )
    assert scored["strategy"] == "motion_scoped_appearance"
    assert scored["sections"]["all_frames"]["metrics"]["correct_target_frames"] == 4


def test_removing_strategy_cannot_relabel_scoped_predictions_as_historical(saved, tmp_path):
    recording, replay, _, _ = saved
    output = tmp_path / "scoped.json"
    result = analyze_recording_actor_continuity(
        recording, replay, output, strategy="motion_scoped_appearance"
    )
    del result["strategy"]
    output.write_text(json.dumps(result), encoding="utf-8")
    with pytest.raises(ValueError, match="complete recomputed continuity report"):
        verify_recording_actor_continuity(recording, replay, output)


def test_cli_scoped_strategy_is_opt_in(saved, tmp_path, capsys):
    recording, replay, _, _ = saved
    output = tmp_path / "scoped.json"
    assert (
        main(
            [
                "recording",
                "actor-continuity",
                str(recording),
                str(replay),
                "--strategy",
                "motion_scoped_appearance",
                "--output",
                str(output),
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["new_model_calls"] == 0
    assert json.loads(output.read_text())["strategy"] == "motion_scoped_appearance"


def test_unknown_strategy_cannot_fall_back_to_default(saved, tmp_path):
    recording, replay, _, _ = saved
    output = tmp_path / "unpublished.json"
    with pytest.raises(ValueError, match="unsupported actor continuity strategy"):
        analyze_recording_actor_continuity(recording, replay, output, strategy="guess")
    assert not output.exists()
