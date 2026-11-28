"""Exercise source-bound actor flow through real CLI replay and identity scoring."""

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
    cells = np.random.default_rng(441).integers(35, 230, (10, 8), dtype=np.uint8)
    gray = np.repeat(np.repeat(cells, 4, axis=0), 4, axis=1)
    figure = np.repeat(gray[:, :, None], 3, axis=2)
    for index in range(12):
        local = max(0, index - 7)
        x, y = 28 + local * 2, 32 + local
        pixels = np.full((128, 192, 3), 20, dtype=np.uint8)
        pixels[y : y + 40, x : x + 32] = figure
        # A distant identical body makes a global identity assumption unsafe;
        # the authorized calibration and causal small motion define this test.
        pixels[48:88, 132:164] = figure
        Image.fromarray(pixels).save(source / f"{index:04d}.png")
    destination = tmp_path / "recording"
    import_recording(
        source,
        destination,
        source_uri="urn:authored:independent-original-seed-flow-cli",
        permission="self_authored",
        license="CC0",
        fps=20,
        start_frame=7,
        max_frames=5,
    )
    return destination


def _create_flow(recording, tmp_path, output, *extra):
    return _cli(
        tmp_path,
        "actor-flow",
        recording,
        "--source-frame",
        7,
        "--actor-bbox",
        28,
        32,
        60,
        72,
        "--reviewer",
        "independent fixture author",
        "--subject",
        "initial textured actor",
        "--output",
        output,
        *extra,
    )


def test_cli_flow_creation_selection_tracking_fresh_reinference_and_independent_score(
    recording, tmp_path
):
    flow = tmp_path / "flow.json"
    selection = tmp_path / "selection.json"
    created = _create_flow(recording, tmp_path, flow)
    assert created.returncode == 0, created.stderr
    document = json.loads(flow.read_text())
    assert document["kind"] == "recording_actor_flow"
    assert document["anchor"]["source_sequence"] == 7
    assert document["anchor"]["sequence"] == 0
    selected = _cli(
        tmp_path,
        "select-actor",
        recording,
        "--source-frame",
        7,
        "--bbox",
        28,
        32,
        60,
        72,
        "--reviewer",
        "independent fixture author",
        "--subject",
        "initial textured actor",
        "--output",
        selection,
    )
    assert selected.returncode == 0, selected.stderr
    replay = tmp_path / "tracking"
    tracked = _cli(
        tmp_path,
        "track",
        recording,
        "--actor-flow",
        flow,
        "--actor-selection",
        selection,
        "--preview-max-frames",
        2,
        "--output",
        replay,
    )
    assert tracked.returncode == 0, tracked.stderr
    report = json.loads(tracked.stdout)
    assert report["frames_processed"] == 5
    assert report["model_identity_bound"] is False
    assert report["detector_metadata"]["flow_identity_bound"] is True
    assert report["action_execution"] == "none"
    checked = _cli(tmp_path, "verify-tracking", recording, replay, "--actor-flow", flow)
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout)["actor_selection_recomputed"] is True
    without_flow = _cli(tmp_path, "verify-tracking", recording, replay)
    assert without_flow.returncode == 2

    label_path = tmp_path / "reviewed.json"
    label_result = _cli(tmp_path, "actor-labels", recording, "--output", label_path)
    assert label_result.returncode == 0, label_result.stderr
    labels = json.loads(label_path.read_text())
    labels.update(
        domain="authored_fixture", reviewer="independent fixture author", subject="textured actor"
    )
    for index, item in enumerate(labels["frames"]):
        item["review"] = {
            "visibility": "visible",
            "actor_bbox": [28 + index * 2, 32 + index, 60 + index * 2, 72 + index],
            "other_actors": [{"actor_id": "distant-copy", "bbox": [132, 48, 164, 88]}],
            "note": "Coordinates were painted by the independent fixture, not inferred.",
        }
    label_path.write_text(json.dumps(labels))
    score_path = tmp_path / "score.json"
    scored = _cli(
        tmp_path,
        "benchmark-actor",
        recording,
        replay,
        "--labels",
        label_path,
        "--actor-flow",
        flow,
        "--output",
        score_path,
    )
    assert scored.returncode == 0, scored.stderr
    score = json.loads(score_path.read_text())
    assert score["outcomes"]["correct_target"] == 5
    assert score["outcomes"]["wrong_other_actor"] == 0
    assert score["metrics"]["target_recall"] == 1
    assert score["continuity"]["longest_correct_target_run_frames"] == 5

    # The new valid configuration leaves this perfect-translation fixture's
    # measurements unchanged, but cannot verify evidence bound to the old one.
    config_path = tmp_path / "changed-config.json"
    config = document["config"]
    config["max_patch_error"] = 24.0
    config_path.write_text(json.dumps(config))
    changed_flow = tmp_path / "changed-flow.json"
    recreated = _create_flow(recording, tmp_path, changed_flow, "--flow-config", config_path)
    assert recreated.returncode == 0, recreated.stderr
    second_replay = tmp_path / "second-tracking"
    rerun = _cli(
        tmp_path,
        "track",
        recording,
        "--actor-flow",
        changed_flow,
        "--actor-selection",
        selection,
        "--preview-max-frames",
        2,
        "--output",
        second_replay,
    )
    assert rerun.returncode == 0, rerun.stderr
    measurements = []
    for path in (replay, second_replay):
        rows = [json.loads(line) for line in (path / "tracks.jsonl").read_text().splitlines()]
        measurements.append([row["belief"]["observation"]["detections"] for row in rows])
    assert measurements[0] == measurements[1]
    changed = _cli(tmp_path, "verify-tracking", recording, replay, "--actor-flow", changed_flow)
    assert changed.returncode == 2


@pytest.mark.parametrize("conflict", ["--actor-cue", "--model", "--manifest"])
@pytest.mark.parametrize(
    "command", ["track", "verify-tracking", "benchmark-actor", "benchmark-movement"]
)
def test_flow_conflicts_reject_before_loading_missing_inputs(
    recording, tmp_path, command, conflict
):
    output = tmp_path / "must-not-exist"
    arguments = [command, recording]
    if command != "track":
        arguments.append(tmp_path / "missing-replay")
    if command.startswith("benchmark-"):
        arguments.extend(["--labels", tmp_path / "missing-labels.json"])
    arguments.extend(
        ["--actor-flow", tmp_path / "missing-flow.json", conflict, tmp_path / "missing"]
    )
    if command != "verify-tracking":
        arguments.extend(["--output", output])
    result = _cli(tmp_path, *arguments)
    assert result.returncode == 2
    assert "cannot be combined" in result.stderr
    assert not output.exists()
