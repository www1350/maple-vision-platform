"""Actual command-line cue creation, replay, reinference and independent scoring."""

import json
import subprocess
import sys

import numpy as np
import pytest
from PIL import Image

from maple_vision.recordings import import_recording


def _cli(root, *arguments):
    return subprocess.run(
        [sys.executable, "-m", "maple_vision", "recording", *map(str, arguments)],
        cwd=root,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )


@pytest.fixture
def recording(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    cue = np.random.default_rng(118).integers(25, 225, (8, 12, 3), dtype=np.uint8)
    for index in range(9):
        local = max(0, index - 5)
        x = 18 + local * 2
        pixels = np.empty((72, 96, 3), dtype=np.uint8)
        pixels[:] = (21, 32, 43)
        pixels[22:38, x + 2 : x + 10] = (150, 72, 200)
        pixels[42:50, x : x + 12] = cue
        Image.fromarray(pixels).save(source / f"{index:04d}.png")
    result = tmp_path / "recording"
    import_recording(
        source,
        result,
        source_uri="urn:self:independent-cue-cli",
        permission="self_authored",
        license="CC0",
        fps=20,
        start_frame=5,
        max_frames=4,
    )
    return result


def test_cli_cue_to_selected_tracking_reinference_and_independent_actor_score(recording, tmp_path):
    cue, selection = tmp_path / "cue.json", tmp_path / "selection.json"
    created = _cli(
        tmp_path,
        "actor-cue",
        recording,
        "--source-frame",
        5,
        "--actor-bbox",
        20,
        22,
        28,
        38,
        "--cue-bbox",
        18,
        42,
        30,
        50,
        "--reviewer",
        "independent fixture author",
        "--subject",
        "target with seeded cue",
        "--output",
        cue,
    )
    assert created.returncode == 0, created.stderr
    assert json.loads(cue.read_text())["kind"] == "recording_actor_cue"
    selected = _cli(
        tmp_path,
        "select-actor",
        recording,
        "--source-frame",
        5,
        "--bbox",
        20,
        22,
        28,
        38,
        "--reviewer",
        "independent fixture author",
        "--subject",
        "target with seeded cue",
        "--output",
        selection,
    )
    assert selected.returncode == 0, selected.stderr
    replay = tmp_path / "replay"
    tracked = _cli(
        tmp_path,
        "track",
        recording,
        "--actor-cue",
        cue,
        "--actor-selection",
        selection,
        "--preview-max-frames",
        2,
        "--output",
        replay,
    )
    assert tracked.returncode == 0, tracked.stderr
    report = json.loads(tracked.stdout)
    assert report["frames_processed"] == 4
    assert report["model_identity_bound"] is False
    assert report["detector_metadata"]["cue_identity_bound"] is True
    assert report["action_execution"] == "none"
    checked = _cli(tmp_path, "verify-tracking", recording, replay, "--actor-cue", cue)
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout)["actor_selection_recomputed"] is True
    # Omitting the cue cannot silently verify with the old palette detector.
    wrong_detector = _cli(tmp_path, "verify-tracking", recording, replay)
    assert wrong_detector.returncode == 2

    labels_path = tmp_path / "reviewed.json"
    labels = _cli(tmp_path, "actor-labels", recording, "--output", labels_path)
    assert labels.returncode == 0, labels.stderr
    document = json.loads(labels_path.read_text())
    document.update(
        domain="authored_fixture", reviewer="independent fixture author", subject="target cue"
    )
    for local, entry in enumerate(document["frames"]):
        entry["review"] = {
            "visibility": "visible",
            "actor_bbox": [20 + local * 2, 22, 28 + local * 2, 38],
            "other_actors": [],
            "note": "Body position comes from fixture authoring, not inferred output.",
        }
    labels_path.write_text(json.dumps(document))
    score_path = tmp_path / "score.json"
    scored = _cli(
        tmp_path,
        "benchmark-actor",
        recording,
        replay,
        "--labels",
        labels_path,
        "--actor-cue",
        cue,
        "--output",
        score_path,
    )
    assert scored.returncode == 0, scored.stderr
    score = json.loads(score_path.read_text())
    assert score["outcomes"]["correct_target"] == 4
    assert score["metrics"]["target_recall"] == 1
    assert score["continuity"]["longest_correct_target_run_frames"] == 4
    # A valid different threshold gives identical exact-match detections here;
    # verification must still reject the changed bound inference configuration.
    changed_spec = json.loads(cue.read_text())
    changed_spec["config"]["min_score"] = 0.91
    cue.write_text(json.dumps(changed_spec))
    changed = _cli(tmp_path, "verify-tracking", recording, replay, "--actor-cue", cue)
    assert changed.returncode == 2


@pytest.mark.parametrize("model_option", ["--model", "--manifest"])
def test_cue_and_model_options_fail_before_loading_any_missing_file(
    recording, tmp_path, model_option
):
    output = tmp_path / "must-not-exist"
    result = _cli(
        tmp_path,
        "track",
        recording,
        "--actor-cue",
        tmp_path / "not-loaded-cue.json",
        model_option,
        tmp_path / "not-loaded-model",
        "--output",
        output,
    )
    assert result.returncode == 2
    assert "cannot be combined" in result.stderr
    assert not output.exists()
