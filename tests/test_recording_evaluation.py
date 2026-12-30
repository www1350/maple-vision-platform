import hashlib
import json
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

from maple_vision import recording_evaluation
from maple_vision.cli import main
from maple_vision.contracts import Detection
from maple_vision.recording_evaluation import (
    benchmark_recordings,
    create_label_template,
    measure_strike,
)
from maple_vision.recordings import import_recording
from maple_vision.scene import PALETTE


def case(root, name, color=(1, 2, 3)):
    folder = root / name
    folder.mkdir()
    for i in range(2):
        image = Image.new("RGB", (160, 96), color)
        if i == 0:
            ImageDraw.Draw(image).rectangle((60, 50, 69, 59), fill=PALETTE["monster"])
        image.save(folder / f"{i}.png")
    recording = root / (name + "-recording")
    import_recording(
        folder,
        recording,
        source_uri="urn:self:authored:" + name,
        permission="self_authored",
        license="CC0",
        fps=12,
    )
    labels = root / (name + ".json")
    create_label_template(recording, labels)
    data = json.loads(labels.read_text())
    data.update(reviewer="fixture-author", domain="authored_fixture")
    for entry in data["frames"]:
        entry.update(map_id=name, objects=[])
    data["frames"][0]["objects"] = [
        {"class_id": "monster", "bbox": [60, 50, 70, 60], "occluded": True}
    ]
    labels.write_text(json.dumps(data))
    return recording, labels


def test_cli_scores_all_frames_and_empty_ground_truth(tmp_path, capsys):
    recording, labels = case(tmp_path, "blue")
    template = tmp_path / "blank.json"
    assert main(["recording", "label-template", str(recording), str(template)]) == 0
    assert all(x["objects"] is None for x in json.loads(template.read_text())["frames"])
    output = tmp_path / "score.json"
    assert (
        main(
            [
                "recording",
                "benchmark",
                "--case",
                str(recording),
                str(labels),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    score = json.loads(output.read_text())
    assert score["frames"] == 2 and score["ground_truth_objects"] == 1
    assert score["metrics_at_50"]["micro"]["tp"] == 1 and score["metrics_at_50"]["micro"]["fn"] == 0
    assert score["recall_at_50"]["occluded"] == {"total": 1, "matched": 1, "recall": 1}
    assert score["recall_at_50"]["other_size"]["recall"] is None
    assert len(score["ap_by_iou"]) == 10 and score["mean_ap_50_95"] == 1
    assert score["training_overlap_verified"] is False
    before = output.read_bytes()
    assert (
        main(
            [
                "recording",
                "benchmark",
                "--case",
                str(recording),
                str(labels),
                "--output",
                str(output),
            ]
        )
        == 2
    )
    assert output.read_bytes() == before


class ImperfectDetector:
    def __init__(self):
        self.frames = []

    def detect(self, frame):
        self.frames.append(frame.sequence)
        if frame.sequence == 0:
            return (Detection("monster", (60, 50, 67, 60), 0.9),)
        return (Detection("monster", (10, 10, 15, 15), 0.8),)


def test_pooled_predictions_and_localization_thresholds(tmp_path):
    first = case(tmp_path, "meadow")
    second = case(tmp_path, "cave", (5, 8, 10))
    detector = ImperfectDetector()
    report = benchmark_recordings([first, second], tmp_path / "report.json", detector)
    assert detector.frames == [0, 1, 0, 1]
    assert len(report["sessions"]) == 2 and set(report["by_map"]) == {"meadow", "cave"}
    assert (
        report["metrics_at_50"]["micro"]["tp"] == 2 and report["metrics_at_50"]["micro"]["fp"] == 2
    )
    assert report["ap_by_iou"][-1]["mean_ap"] == 0 and report["mean_ap_50_95"] == 0.5
    assert report["exact_rgb_hashes_shared_across_sessions"] == 0


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["frames"].pop(),
        lambda d: d.update(reviewer=None),
        lambda d: d.update(session_id="0" * 64),
        lambda d: d["frames"][0].update(sequence=True),
        lambda d: d["frames"][0].update(rgb_sha256="0" * 64),
        lambda d: d["frames"][0].update(objects=None),
        lambda d: d["frames"][0]["objects"][0].update(occluded=1),
        lambda d: d["frames"][0]["objects"][0].update(class_id="unknown"),
        lambda d: d["frames"][0]["objects"][0].update(bbox=[60, 50, 400, 80]),
    ],
)
def test_preflight_rejects_partial_or_unbound_labels_before_any_predictions(tmp_path, change):
    first = case(tmp_path, "first")
    rec, labels = case(tmp_path, "second", (5, 8, 10))
    raw = json.loads(labels.read_text())
    change(raw)
    labels.write_text(json.dumps(raw))
    detector = ImperfectDetector()
    output = tmp_path / "score.json"
    with pytest.raises(ValueError):
        benchmark_recordings([first, (rec, labels)], output, detector)
    assert not detector.frames and not output.exists()


def test_duplicate_sources_and_mixed_domains_rejected(tmp_path):
    pair = case(tmp_path, "duplicate")
    with pytest.raises(ValueError, match="duplicate source"):
        benchmark_recordings([pair, pair], tmp_path / "score.json")
    rec, labels = case(tmp_path, "second", (5, 8, 10))
    doc = json.loads(labels.read_text())
    doc["domain"] = "game_recording"
    labels.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="separate reports"):
        benchmark_recordings([pair, (rec, labels)], tmp_path / "score.json")


def test_declared_development_data_checked_on_decoded_pixels_before_inference(tmp_path):
    from maple_vision.dataset import generate_dataset

    dataset = tmp_path / "development"
    generate_dataset(dataset, sessions=3, frames_per_session=2)
    manifest = json.loads((dataset / "manifest.json").read_bytes())
    development = [r for r in manifest["samples"] if r["split"] in ("train", "val")]
    recording, labels = case(tmp_path, "unseen")
    result = benchmark_recordings(
        [(recording, labels)], tmp_path / "disjoint.json", development_datasets=[dataset]
    )
    check = result["declared_development_exact_rgb_checks"][0]
    assert check["train_val_frames"] == len(development) and len(check["manifest_sha256"]) == 64
    copied = tmp_path / "reencoded"
    copied.mkdir()
    with Image.open(dataset / development[0]["image"]) as original:
        original.convert("RGB").save(copied / "changed.png", compress_level=0)
    overlap = tmp_path / "overlap"
    import_recording(
        copied,
        overlap,
        source_uri="urn:self:copy",
        permission="self_authored",
        license="CC0",
        fps=12,
    )
    label_copy = tmp_path / "overlap.json"
    create_label_template(overlap, label_copy)
    doc = json.loads(label_copy.read_bytes())
    doc.update(reviewer="fixture-author", domain="authored_fixture")
    doc["frames"][0].update(map_id="copy", objects=[])
    label_copy.write_text(json.dumps(doc))
    detector = ImperfectDetector()
    with pytest.raises(ValueError, match="overlap"):
        benchmark_recordings(
            [(overlap, label_copy)],
            tmp_path / "rejected.json",
            detector,
            development_datasets=[dataset],
        )
    assert not detector.frames and not (tmp_path / "rejected.json").exists()


def test_input_bundles_are_immutable(tmp_path):
    recording, labels = case(tmp_path, "protected")
    with pytest.raises(ValueError, match="outside"):
        create_label_template(recording, recording / "labels.json")
    with pytest.raises(ValueError, match="outside"):
        benchmark_recordings([(recording, labels)], recording / "score.json")


@pytest.mark.parametrize(
    "target,listed", [("east_hill", 1), ("east_forest", 0), ("unlisted", 0), ("henesys", 0)]
)
def test_reviewed_map_changes(tmp_path, target, listed):
    from pathlib import Path

    recording, labels = case(tmp_path, "henesys")
    data = json.loads(labels.read_text())
    data["frames"][1]["map_id"] = target
    labels.write_text(json.dumps(data))
    graph = Path(__file__).resolve().parents[1] / "examples/navigation/cms-east-hill.json"
    output = tmp_path / "route.json"
    assert main(["recording", "audit-route", *map(str, [recording, labels, graph, output])]) == 0
    report = json.loads(output.read_text())
    assert report["frames"] == 2 and report["observed_changes"] == int(target != "henesys")
    assert report["listed_direct_changes"] == listed
    assert report["map_ids_outside_graph"] == (["unlisted"] if target == "unlisted" else [])
    if report["changes"]:
        change = report["changes"][0]
        assert (change["before_ms"], change["after_ms"]) == (0, 83)


def test_measure_reviewed_strike(tmp_path):
    session, labels = case(tmp_path, "forest")
    data = json.loads(labels.read_text())
    data["frames"][0]["objects"].append(
        {"class_id": "player", "bbox": [90, 45, 100, 60], "occluded": False}
    )
    labels.write_text(json.dumps(data))
    output = tmp_path / "one.json"
    args = [
        "recording",
        "measure-strike",
        str(session),
        str(labels),
        str(output),
        "--start",
        "0",
        "--end",
        "1",
        "--skill-id",
        "example",
        "--level",
        "1",
        "--weapon",
        "fixture",
        "--reviewer",
        "tester",
        "--facing",
        "left",
        "--feedback",
        "no_feedback",
        "--player-index",
        "1",
        "--monster-index",
        "0",
    ]
    assert main(args) == 0
    report = json.loads(output.read_text())
    assert report["window_ms"] == 83
    assert main(["recording", "verify-strike", str(session), str(labels), str(output)]) == 0
    geometry = report["start_geometry"]
    assert geometry["forward_center_delta_px"] == 30 and geometry["horizontal_edge_gap_px"] == 20
    assert geometry["monster_occluded"] and report["reviewed_feedback"] == "no_feedback"
    assert main(args) == 2
    output.unlink()
    data["frames"][1]["map_id"] = "changed"
    labels.write_text(json.dumps(data))
    assert main(args) == 2 and not output.exists()


def test_sparse_visible_event_review_is_source_bound_and_noncausal(tmp_path):
    recording, _ = case(tmp_path, "visible-events")
    output = tmp_path / "events.json"
    args = [
        "recording",
        "review-events",
        str(recording),
        str(output),
        "--reviewer",
        "tester",
        "--event",
        "damage_feedback_visible",
        "1",
        "1",
        "--event",
        "rope_contact_visible",
        "0",
        "1",
    ]
    assert main(args) == 0
    report = json.loads(output.read_bytes())
    assert report["review_scope"] == "visible_pixels_only"
    assert [event["kind"] for event in report["events"]] == [
        "rope_contact_visible",
        "damage_feedback_visible",
    ]
    assert report["events"][0]["duration_ms"] == 83
    assert (
        report["source"]["session_id"]
        == json.loads((recording / "manifest.json").read_bytes())["session_id"]
    )
    assert any("not keyboard input" in item for item in report["limitations"])
    verify = ["recording", "verify-events", str(recording), str(output)]
    assert main(verify) == 0

    forged = json.loads(json.dumps(report))
    forged["events"][0]["start"]["rgb_sha256"] = "0" * 64
    forged_path = tmp_path / "forged-events.json"
    forged_path.write_text(json.dumps(forged))
    assert main(["recording", "verify-events", str(recording), str(forged_path)]) == 2

    duplicate = args + ["--event", "rope_contact_visible", "0", "1"]
    output.unlink()
    assert main(duplicate) == 2 and not output.exists()
    invalid = args.copy()
    invalid[invalid.index("damage_feedback_visible")] = "lucky_seven"
    assert main(invalid) == 2 and not output.exists()


def test_windowed_visible_event_report_names_its_source_frame_range(tmp_path):
    source = tmp_path / "window-source"
    source.mkdir()
    for index in range(3):
        Image.new("RGB", (32, 24), (index, index, index)).save(source / f"{index}.png")
    recording = tmp_path / "window-recording"
    import_recording(
        source,
        recording,
        source_uri="urn:self:window",
        permission="self_authored",
        license="CC0",
        fps=12,
        start_frame=1,
        max_frames=2,
    )
    output = tmp_path / "window-events.json"
    assert (
        main(
            [
                "recording",
                "review-events",
                str(recording),
                str(output),
                "--reviewer",
                "tester",
                "--event",
                "damage_feedback_visible",
                "0",
                "1",
            ]
        )
        == 0
    )
    report = json.loads(output.read_bytes())
    assert report["source"]["source_start_frame"] == 1
    assert report["source"]["source_end_frame"] == 2
    assert any("local to this imported" in item for item in report["limitations"])
    assert main(["recording", "verify-events", str(recording), str(output)]) == 0


def test_contiguous_recording_windows_are_source_bound_and_reverified(tmp_path):
    from fractions import Fraction

    av = pytest.importorskip("av")
    source = tmp_path / "windows.mp4"
    clock = Fraction(1, 1000)
    with av.open(str(source), "w", format="mp4") as writer:
        stream = writer.add_stream("mpeg4", rate=25)
        stream.width, stream.height = 64, 48
        stream.pix_fmt = "yuv420p"
        stream.codec_context.time_base = clock
        for pts, shade in [(100, 20), (140, 60), (220, 100), (360, 140)]:
            frame = av.VideoFrame.from_image(Image.new("RGB", (64, 48), (shade,) * 3))
            frame.pts, frame.time_base = pts, clock
            for packet in stream.encode(frame):
                writer.mux(packet)
        for packet in stream.encode():
            writer.mux(packet)

    def window(path, start):
        import_recording(
            source,
            path,
            source_uri="urn:self:window-source",
            permission="self_authored",
            license="CC0",
            presentation_time=True,
            start_frame=start,
            max_frames=2,
        )

    first, final = tmp_path / "first", tmp_path / "final"
    window(first, 0)
    window(final, 2)
    report = tmp_path / "coverage.json"
    summary = [
        "recording",
        "summarize-windows",
        "--session",
        str(final),
        "--session",
        str(first),
        "--output",
        str(report),
    ]
    assert main(summary) == 0
    data = json.loads(report.read_bytes())
    assert data["decoded_source_range"] == [0, 3]
    assert data["decoded_frame_count"] == 4
    assert [window["source_start_frame"] for window in data["windows"]] == [0, 2]
    verify = [
        "recording",
        "verify-windows",
        str(report),
        "--session",
        str(first),
        "--session",
        str(final),
    ]
    assert main(verify) == 0

    forged = json.loads(report.read_bytes())
    forged["decoded_frame_count"] = 5
    forged_report = tmp_path / "forged-coverage.json"
    forged_report.write_text(json.dumps(forged))
    forged_verify = verify.copy()
    forged_verify[2] = str(forged_report)
    assert main(forged_verify) == 2

    gap = tmp_path / "gap"
    import_recording(
        source,
        gap,
        source_uri="urn:self:window-source",
        permission="self_authored",
        license="CC0",
        presentation_time=True,
        start_frame=3,
        max_frames=2,
    )
    gap_report = tmp_path / "gap.json"
    assert (
        main(
            [
                "recording",
                "summarize-windows",
                "--session",
                str(first),
                "--session",
                str(gap),
                "--output",
                str(gap_report),
            ]
        )
        == 2
    )
    assert not gap_report.exists()


def test_reviewed_event_replay_renders_verified_windows_without_inventing_actions(tmp_path):
    from fractions import Fraction

    av = pytest.importorskip("av")
    source = tmp_path / "reviewed-replay.mp4"
    clock = Fraction(1, 1000)
    with av.open(str(source), "w", format="mp4") as writer:
        stream = writer.add_stream("mpeg4", rate=25)
        stream.width, stream.height = 64, 48
        stream.pix_fmt = "yuv420p"
        stream.codec_context.time_base = clock
        for pts, shade in [(100, 20), (140, 60), (220, 100), (360, 140)]:
            frame = av.VideoFrame.from_image(Image.new("RGB", (64, 48), (shade,) * 3))
            frame.pts, frame.time_base = pts, clock
            for packet in stream.encode(frame):
                writer.mux(packet)
        for packet in stream.encode():
            writer.mux(packet)

    sessions = []
    reports = []
    for start, kind, event_end in [
        (0, "rope_contact_visible", 1),
        (2, "attack_motion_visible", 0),
    ]:
        session = tmp_path / f"window-{start}"
        import_recording(
            source,
            session,
            source_uri="urn:self:reviewed-replay",
            permission="self_authored",
            license="CC0",
            presentation_time=True,
            start_frame=start,
            max_frames=2,
        )
        report = tmp_path / f"events-{start}.json"
        assert (
            main(
                [
                    "recording",
                    "review-events",
                    str(session),
                    str(report),
                    "--reviewer",
                    "reviewer",
                    "--event",
                    kind,
                    "0",
                    str(event_end),
                ]
            )
            == 0
        )
        sessions.append(session)
        reports.append(report)
    coverage = tmp_path / "coverage.json"
    assert (
        main(
            [
                "recording",
                "summarize-windows",
                "--session",
                str(sessions[0]),
                "--session",
                str(sessions[1]),
                "--output",
                str(coverage),
            ]
        )
        == 0
    )
    queue = tmp_path / "review-queue.json"
    queue_command = [
        "recording",
        "build-review-queue",
        "--window",
        str(sessions[1]),
        str(reports[1]),
        "--window",
        str(sessions[0]),
        str(reports[0]),
        "--coverage",
        str(coverage),
        "--output",
        str(queue),
        "--chunk-frames",
        "2",
    ]
    assert main(queue_command) == 0
    queue_data = json.loads(queue.read_bytes())
    assert queue_data["source"]["decoded_frame_count"] == 4
    assert queue_data["queue_policy"] == {
        "chunk_frames": 2,
        "denominator": "all_decoded_source_frames",
        "segment_count": 2,
    }
    assert queue_data["sparse_review"]["frames_inside_any_visible_event_interval"] == 3
    assert queue_data["sparse_review"]["decoded_frame_fraction"] == 0.75
    assert queue_data["exhaustive_review"] == {
        "status": "not_started",
        "completed_segments": 0,
        "total_segments": 2,
        "complete_frame_denominator": False,
    }
    assert all(row["review_state"] == "pending_exhaustive_review" for row in queue_data["segments"])
    verify_queue = [
        "recording",
        "verify-review-queue",
        str(queue),
        "--window",
        str(sessions[0]),
        str(reports[0]),
        "--window",
        str(sessions[1]),
        str(reports[1]),
        "--coverage",
        str(coverage),
    ]
    assert main(verify_queue) == 0

    forged_queue = json.loads(queue.read_text())
    forged_queue["exhaustive_review"]["completed_segments"] = 2
    forged_queue_path = tmp_path / "forged-review-queue.json"
    forged_queue_path.write_text(json.dumps(forged_queue))
    verify_queue[2] = str(forged_queue_path)
    assert main(verify_queue) == 2

    output = tmp_path / "replay"
    command = [
        "recording",
        "render-reviewed-events",
        "--window",
        str(sessions[1]),
        str(reports[1]),
        "--window",
        str(sessions[0]),
        str(reports[0]),
        "--coverage",
        str(coverage),
        "--output",
        str(output),
        "--stride",
        "1",
        "--context-frames",
        "0",
        "--max-width",
        "160",
    ]
    assert main(command) == 0
    evidence = json.loads((output / "evidence.json").read_bytes())
    assert evidence["kind"] == "reviewed_visible_event_replay"
    assert evidence["scope"] == "source_verified_reviewer_selected_visible_intervals"
    assert evidence["render"]["frames"] == 3
    assert [row["source_sequence"] for row in evidence["replay_frames"]] == [0, 1, 2]
    assert [event["kind"] for event in evidence["reviewed_visible_events"]] == [
        "rope_contact_visible",
        "attack_motion_visible",
    ]
    assert any("do not identify a skill" in item for item in evidence["limitations"])
    with Image.open(output / "reviewed-events.gif") as replay:
        assert replay.n_frames == 3
        assert replay.size == (64, 92)

    assert main(command) == 2
    forged = json.loads(reports[0].read_text())
    forged["events"][0]["start"]["rgb_sha256"] = "0" * 64
    forged_path = tmp_path / "forged-events.json"
    forged_path.write_text(json.dumps(forged))
    bad_command = command.copy()
    bad_command[bad_command.index(str(reports[0]))] = str(forged_path)
    bad_output = tmp_path / "bad-replay"
    bad_command[bad_command.index(str(output))] = str(bad_output)
    assert main(bad_command) == 2
    assert not bad_output.exists()


def test_measure_reviewed_strike_preserves_distinct_feedback_frame_timing(tmp_path):
    session, labels = case(tmp_path, "forest")
    data = json.loads(labels.read_text())
    data["frames"][0]["objects"].append(
        {"class_id": "player", "bbox": [90, 45, 100, 60], "occluded": False}
    )
    labels.write_text(json.dumps(data))
    output = tmp_path / "sequence.json"
    args = [
        "recording",
        "measure-strike",
        str(session),
        str(labels),
        str(output),
        "--start",
        "0",
        "--end",
        "1",
        "--skill-id",
        "example",
        "--level",
        "1",
        "--weapon",
        "fixture",
        "--reviewer",
        "tester",
        "--facing",
        "left",
        "--feedback",
        "damage_visible",
        "--feedback-frame",
        "0",
        "--player-index",
        "1",
        "--monster-index",
        "0",
    ]
    movement_args = args + ["--movement-frame", "1"]
    args.extend(["--feedback-frame", "1"])
    assert main(args) == 0
    report = json.loads(output.read_text())
    verify = ["recording", "verify-strike", str(session), str(labels), str(output)]
    assert main(verify) == 0
    summary_path = tmp_path / "summary.json"
    summary_args = [
        "recording",
        "summarize-strikes",
        "--verified-case",
        str(session),
        str(labels),
        str(output),
        "--output",
        str(summary_path),
    ]
    assert main(summary_args) == 0
    summary = json.loads(summary_path.read_text())
    assert summary["source_fields_verified"] == summary["observations"] == 1
    assert summary["source_reports_sha256"] == [hashlib.sha256(output.read_bytes()).hexdigest()]
    assert summary["domain"] == "authored_fixture"
    assert (
        not summary["calibrated_range"] and not summary["feedback_sequences"]["calibrated_timing"]
    )
    summary_path.unlink()
    for field, key, value in (
        ("start_geometry", "horizontal_edge_gap_px", 999),
        ("end", "rgb_sha256", "0" * 64),
    ):
        changed = json.loads(json.dumps(report))
        changed[field][key] = value
        output.write_text(json.dumps(changed))
        assert main(verify) == 2
        assert main(summary_args) == 2 and not summary_path.exists()
    changed = json.loads(json.dumps(report))
    changed["feedback_frames"][0]["rgb_sha256"] = "0" * 64
    output.write_text(json.dumps(changed))
    assert main(verify) == 2
    assert report["schema_version"] == 2
    assert [frame["offset_ms"] for frame in report["feedback_frames"]] == [0, 83]
    assert [frame["gap_ms"] for frame in report["feedback_frames"]] == [None, 83]
    output.unlink()
    assert main(movement_args) == 0
    measured = json.loads(output.read_text())
    assert measured["schema_version"] == 3
    assert measured["reviewed_movement"]["after_last_feedback_ms"] == 83
    assert main(verify) == 0 and main(summary_args) == 0
    summary = json.loads(summary_path.read_text())
    assert summary["observed_movement_after_feedback_ms"] == {
        "observations": 1,
        "min": 83,
        "median": 83,
        "max": 83,
    }
    measured["reviewed_movement"]["rgb_sha256"] = "0" * 64
    output.write_text(json.dumps(measured))
    assert main(verify) == 2
    output.unlink()
    assert main(args + ["--movement-frame", "0"]) == 2 and not output.exists()
    invalid = args.copy()
    invalid[invalid.index("damage_visible")] = "no_feedback"
    assert main(invalid) == 2 and not output.exists()


def test_summarize_reviewed_strikes_without_inventing_range(tmp_path):
    reports = []
    for index, (feedback, forward, window, facing) in enumerate(
        [
            ("damage_visible", 45, 100, "right"),
            ("damage_visible", 62, 120, "left"),
            ("miss_text_visible", 70, 80, "right"),
            ("no_feedback", 90, 150, "right"),
        ]
    ):
        monster_bbox = [30, 10, 40, 30] if facing == "right" else [-10, 10, 0, 30]
        path = tmp_path / f"strike-{index}.json"
        document = {
            "schema_version": 1,
            "kind": "reviewed_strike_window",
            "session_id": f"session-{index}",
            "domain": "game_recording",
            "labels_sha256": "a" * 64,
            "label_reviewer": "labeler",
            "strike_reviewer": "reviewer",
            "skill_id": "1311001",
            "level": 30,
            "weapon": "spear",
            "facing": facing,
            "map_id": "dead_forest_1",
            "reviewed_feedback": feedback,
            "timebase": "source_pts",
            "start": {"sequence": index * 2, "timestamp_ms": 0, "rgb_sha256": f"{index + 1:064x}"},
            "end": {
                "sequence": index * 2 + 1,
                "timestamp_ms": window,
                "rgb_sha256": f"{index + 20:064x}",
            },
            "window_ms": window,
            "source_frame_size": [1920, 1080],
            "start_geometry": {
                "player_index": 0,
                "monster_index": 1,
                "player_bbox": [10, 10, 20, 30],
                "monster_bbox": monster_bbox,
                "player_occluded": False,
                "monster_occluded": False,
                "forward_center_delta_px": forward,
                "vertical_center_delta_px": 0,
                "horizontal_edge_gap_px": 10,
            },
        }
        path.write_text(json.dumps(document))
        reports.append(path)
    output = tmp_path / "summary.json"
    args = ["recording", "summarize-strikes"]
    for report in reports:
        args.extend(("--report", str(report)))
    args.extend(("--output", str(output)))
    assert main(args) == 0
    summary = json.loads(output.read_text())
    assert summary["schema_version"] == 1 and "feedback_sequences" not in summary
    assert summary["observations"] == 4 and summary["sessions"] == 4
    assert summary["observed_damage_distance_lower_bound_px"] == 62
    assert summary["observed_damage_forward_edge_gap_lower_bound_px"] == 10
    assert summary["range_upper_bound_px"] is None and not summary["calibrated_range"]
    assert summary["by_feedback"]["damage_visible"]["forward_edge_gap_px"] == {
        "min": 10,
        "max": 10,
    }
    assert summary["by_feedback"]["damage_visible"]["vertical_edge_gap_px"] == {
        "min": 0,
        "max": 0,
    }
    assert summary["by_feedback"]["damage_visible"]["vertical_overlap_px"] == {
        "min": 20,
        "max": 20,
    }
    assert summary["by_feedback"]["damage_visible"]["window_ms"] == {
        "min": 100,
        "median": 110.0,
        "max": 120,
    }
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_bytes(reports[0].read_bytes())
    output.unlink()
    assert (
        main(
            [
                "recording",
                "summarize-strikes",
                "--report",
                str(reports[0]),
                "--report",
                str(duplicate),
                "--output",
                str(output),
            ]
        )
        == 2
    )
    assert not output.exists()

    repeat = json.loads(reports[0].read_bytes())
    repeat["end"].update(sequence=3, timestamp_ms=180, rgb_sha256="e" * 64)
    repeat["window_ms"] = 180
    duplicate.write_text(json.dumps(repeat))
    pair = [
        "recording",
        "summarize-strikes",
        "--report",
        str(reports[0]),
        "--report",
        str(duplicate),
        "--output",
        str(output),
    ]
    assert main(pair) == 2 and not output.exists()

    # A later cast can have exactly the same start and end pixels.
    later = json.loads(reports[0].read_bytes())
    for frame in ("start", "end"):
        later[frame]["sequence"] += 10
        later[frame]["timestamp_ms"] += 1000
    duplicate.write_text(json.dumps(later))
    assert main(pair) == 0
    combined = json.loads(output.read_bytes())
    assert combined["sessions"] == 1 and combined["observations"] == 2
    assert combined["timebase"] == later["timebase"]
    output.unlink()
    later["timebase"] = "nominal_fps_user"
    duplicate.write_text(json.dumps(later))
    assert main(pair) == 2 and not output.exists()


def test_summarize_feedback_sequences_without_claiming_hit_timing_calibration(tmp_path):
    reports = []
    for index, offsets in enumerate(([40, 80, 130], [50, 100, 150])):
        frames = []
        for frame_index, offset in enumerate(offsets):
            frames.append(
                {
                    "sequence": index * 10 + frame_index + 1,
                    "timestamp_ms": offset,
                    "rgb_sha256": f"{index * 10 + frame_index + 30:064x}",
                    "offset_ms": offset,
                    "gap_ms": None if frame_index == 0 else offset - offsets[frame_index - 1],
                }
            )
        document = {
            "schema_version": 2,
            "kind": "reviewed_strike_window",
            "session_id": f"session-{index}",
            "domain": "game_recording",
            "labels_sha256": "a" * 64,
            "label_reviewer": "labeler",
            "strike_reviewer": "reviewer",
            "skill_id": "1311001",
            "level": 30,
            "weapon": "spear",
            "facing": "right",
            "map_id": "dead_forest_1",
            "reviewed_feedback": "damage_visible",
            "timebase": "source_pts",
            "start": {"sequence": index * 10, "timestamp_ms": 0, "rgb_sha256": f"{index + 1:064x}"},
            "end": {
                "sequence": index * 10 + 4,
                "timestamp_ms": 180,
                "rgb_sha256": f"{index + 20:064x}",
            },
            "window_ms": 180,
            "source_frame_size": [1920, 1080],
            "start_geometry": {
                "player_index": 0,
                "monster_index": 1,
                "player_bbox": [10, 10, 20, 30],
                "monster_bbox": [30, 10, 40, 30],
                "player_occluded": False,
                "monster_occluded": False,
                "forward_center_delta_px": 45 + index,
                "vertical_center_delta_px": 0,
                "horizontal_edge_gap_px": 10,
            },
            "feedback_frames": frames,
        }
        path = tmp_path / f"sequence-{index}.json"
        path.write_text(json.dumps(document))
        reports.append(path)
    output = tmp_path / "summary.json"
    args = ["recording", "summarize-strikes"]
    for report in reports:
        args.extend(("--report", str(report)))
    args.extend(("--output", str(output)))
    assert main(args) == 0
    summary = json.loads(output.read_text())
    assert summary["schema_version"] == 2
    assert summary["feedback_sequences"] == {
        "observations": 2,
        "event_count_distribution": {"3": 2},
        "first_feedback_offset_ms": {"min": 40, "median": 45.0, "max": 50},
        "inter_feedback_gap_ms": {"observations": 4, "min": 40, "median": 50.0, "max": 50},
        "calibrated_timing": False,
    }
    assert not summary["calibrated_range"]
    output.unlink()
    forged = json.loads(reports[0].read_text())
    forged["feedback_frames"][1]["gap_ms"] = 999
    reports[0].write_text(json.dumps(forged))
    assert main(args) == 2 and not output.exists()


def test_source_verified_intervals_pair_only_ordered_onsets_in_one_session(tmp_path):
    cases = []
    for name in ("first", "second"):
        recording, labels = case(tmp_path, name)
        data = json.loads(labels.read_text())
        for frame in data["frames"]:
            frame["objects"] = [
                {"class_id": "player", "bbox": [10, 10, 20, 30], "occluded": False},
                {"class_id": "monster", "bbox": [30, 10, 40, 30], "occluded": False},
            ]
        labels.write_text(json.dumps(data))
        for index in range(2) if name == "first" else range(1):
            report = tmp_path / f"{name}-{index}.json"
            measure_strike(
                recording,
                labels,
                report,
                start=index,
                end=index,
                player_index=0,
                monster_index=1,
                skill_id="fixture",
                level=1,
                weapon="spear",
                reviewer="tester",
                facing="right",
                feedback="no_feedback",
            )
            cases.append((recording, labels, report))
    output = tmp_path / "summary.json"
    args = ["recording", "summarize-strikes", "--output", str(output)]
    for recording, labels, report in reversed(cases):
        args.extend(["--verified-case", str(recording), str(labels), str(report)])
    with patch.object(recording_evaluation, "_case", wraps=recording_evaluation._case) as verify:
        assert main(args) == 0
        assert verify.call_count == 2
    summary = json.loads(output.read_bytes())
    intervals = summary["reviewed_onset_intervals"]
    assert summary["source_fields_verified"] == 3 and intervals["count"] == 1
    assert intervals["pairs"] == [
        {
            "session_id": json.loads(cases[0][2].read_bytes())["session_id"],
            "map_id": "first",
            "first_sequence": 0,
            "second_sequence": 1,
            "elapsed_ms": 83,
            "first_report_sha256": hashlib.sha256(cases[0][2].read_bytes()).hexdigest(),
            "second_report_sha256": hashlib.sha256(cases[1][2].read_bytes()).hexdigest(),
        }
    ]


def test_source_verified_strike_readiness_uses_explicit_collection_contract(tmp_path):
    recording, labels = case(tmp_path, "readiness")
    label_data = json.loads(labels.read_bytes())
    for frame in label_data["frames"]:
        frame["objects"] = [
            {"class_id": "player", "bbox": [10, 10, 20, 30], "occluded": False},
            {"class_id": "monster", "bbox": [30, 10, 40, 30], "occluded": False},
        ]
    labels.write_text(json.dumps(label_data))
    profile = tmp_path / "layout.json"
    profile.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "profile_id": "reviewed-layout",
                "bindings": [{"key": "S", "skill": "triple_thrust"}],
            }
        )
    )
    cases = []
    for index, facing in enumerate(("left", "right")):
        report = tmp_path / f"strike-{index}.json"
        assert (
            main(
                [
                    "recording",
                    "measure-strike",
                    str(recording),
                    str(labels),
                    str(report),
                    "--start",
                    str(index),
                    "--end",
                    str(index),
                    "--player-index",
                    "0",
                    "--monster-index",
                    "1",
                    "--skill-id",
                    "1311001",
                    "--level",
                    "30",
                    "--weapon",
                    "spear",
                    "--reviewer",
                    "tester",
                    "--facing",
                    facing,
                    "--feedback",
                    "damage_visible",
                    "--feedback-frame",
                    str(index),
                    "--weapon-speed-grade",
                    "6",
                    "--speed-effect",
                    "weapon_booster",
                    "--input-profile",
                    str(profile),
                    "--input-key",
                    "S",
                ]
            )
            == 0
        )
        cases.append(report)

    def requirement(path, *, nondamage=0, movement=False):
        path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "kind": "strike_readiness_requirements",
                    "domain": "authored_fixture",
                    "skill_id": "1311001",
                    "level": 30,
                    "weapon": "spear",
                    "required_feedback_events_per_damage": 1,
                    "minimum_damage_windows": 2,
                    "minimum_nondamage_windows": nondamage,
                    "required_facings": ["left", "right"],
                    "require_single_session": True,
                    "require_attack_context": True,
                    "require_input_binding": True,
                    "require_reviewed_movement_after_damage": movement,
                }
            )
        )

    requirements = tmp_path / "requirements.json"
    requirement(requirements)
    output = tmp_path / "readiness-report.json"
    args = [
        "recording",
        "assess-strike-readiness",
        str(requirements),
        "--output",
        str(output),
    ]
    for report in cases:
        args.extend(["--verified-case", str(recording), str(labels), str(report)])
    assert main(args) == 0
    readiness = json.loads(output.read_bytes())
    assert readiness["source_fields_verified"] == 2
    assert readiness["ready_for_manual_parameter_review"]
    assert not readiness["calibrated_range"] and not readiness["calibrated_timing"]
    assert readiness["feedback_categories"] == {
        "damage_visible": 2,
        "miss_text_visible": 0,
        "no_feedback": 0,
    }
    assert all(gate["passed"] for gate in readiness["gates"])

    blocked_requirements = tmp_path / "blocked-requirements.json"
    requirement(blocked_requirements, nondamage=1, movement=True)
    blocked_output = tmp_path / "blocked.json"
    blocked_args = args.copy()
    blocked_args[2] = str(blocked_requirements)
    blocked_args[blocked_args.index(str(output))] = str(blocked_output)
    assert main(blocked_args) == 0
    blocked = json.loads(blocked_output.read_bytes())
    gates = {gate["name"]: gate for gate in blocked["gates"]}
    assert not blocked["ready_for_manual_parameter_review"]
    assert not gates["nondamage_windows"]["passed"]
    assert not gates["reviewed_movement_after_damage"]["passed"]

    tampered = json.loads(cases[0].read_bytes())
    tampered["start_geometry"]["forward_center_delta_px"] = 999
    cases[0].write_text(json.dumps(tampered))
    rejected = tmp_path / "rejected.json"
    rejected_args = args.copy()
    rejected_args[rejected_args.index(str(output))] = str(rejected)
    assert main(rejected_args) == 2 and not rejected.exists()


def test_reviewed_attack_speed_context_is_bound_and_cannot_be_mixed(tmp_path):
    recording, labels = case(tmp_path, "speed-context")
    data = json.loads(labels.read_text())
    for frame in data["frames"]:
        frame["objects"] = [
            {"class_id": "player", "bbox": [10, 10, 20, 30], "occluded": False},
            {"class_id": "monster", "bbox": [30, 10, 40, 30], "occluded": False},
        ]
    labels.write_text(json.dumps(data))
    contextual = tmp_path / "contextual.json"
    base = [
        "recording",
        "measure-strike",
        str(recording),
        str(labels),
        str(contextual),
        "--start",
        "0",
        "--end",
        "0",
        "--player-index",
        "0",
        "--monster-index",
        "1",
        "--level",
        "30",
        "--skill-id",
        "1311001",
        "--weapon",
        "spear",
        "--reviewer",
        "tester",
        "--facing",
        "right",
        "--feedback",
        "no_feedback",
    ]
    assert (
        main(
            base
            + [
                "--weapon-speed-grade",
                "6",
                "--speed-effect",
                "weapon_booster",
                "--speed-effect",
                "party_aura",
            ]
        )
        == 0
    )
    report = json.loads(contextual.read_bytes())
    assert report["schema_version"] == 4
    assert report["attack_context"] == {
        "weapon_speed_grade": 6,
        "speed_effects": ["party_aura", "weapon_booster"],
    }
    assert main(["recording", "verify-strike", str(recording), str(labels), str(contextual)]) == 0
    combined = tmp_path / "context-with-feedback.json"
    combined_args = base.copy()
    combined_args[combined_args.index(str(contextual))] = str(combined)
    combined_args[combined_args.index("0", combined_args.index("--end"))] = "1"
    combined_args[combined_args.index("no_feedback")] = "damage_visible"
    assert (
        main(
            combined_args
            + [
                "--feedback-frame",
                "0",
                "--movement-frame",
                "1",
                "--weapon-speed-grade",
                "6",
            ]
        )
        == 0
    )
    combined_report = json.loads(combined.read_bytes())
    assert combined_report["schema_version"] == 4
    assert combined_report["feedback_frames"][0]["sequence"] == 0
    assert combined_report["reviewed_movement"]["sequence"] == 1
    assert main(["recording", "verify-strike", str(recording), str(labels), str(combined)]) == 0
    summary = tmp_path / "summary.json"
    verified = [
        "recording",
        "summarize-strikes",
        "--verified-case",
        str(recording),
        str(labels),
        str(contextual),
        "--output",
        str(summary),
    ]
    assert main(verified) == 0
    assert json.loads(summary.read_bytes())["attack_context"] == report["attack_context"]

    summary.unlink()
    plain = tmp_path / "plain.json"
    plain_args = base.copy()
    plain_args[plain_args.index(str(contextual))] = str(plain)
    plain_args[plain_args.index("0", plain_args.index("--start"))] = "1"
    plain_args[plain_args.index("0", plain_args.index("--end"))] = "1"
    assert main(plain_args) == 0
    mixed = [
        "recording",
        "summarize-strikes",
        "--report",
        str(contextual),
        "--report",
        str(plain),
        "--output",
        str(summary),
    ]
    assert main(mixed) == 2 and not summary.exists()

    forged = json.loads(contextual.read_bytes())
    forged["attack_context"]["speed_effects"] = [" weapon_booster"]
    forged_path = tmp_path / "forged-context.json"
    forged_path.write_text(json.dumps(forged))
    forged_summary = mixed.copy()
    forged_summary[forged_summary.index(str(contextual))] = str(forged_path)
    assert main(forged_summary) == 2 and not summary.exists()

    invalid = base.copy()
    invalid[invalid.index(str(contextual))] = str(tmp_path / "invalid.json")
    assert main(invalid + ["--speed-effect", "weapon_booster"]) == 2
    assert (
        main(
            invalid
            + [
                "--weapon-speed-grade",
                "6",
                "--speed-effect",
                "weapon_booster",
                "--speed-effect",
                "weapon_booster",
            ]
        )
        == 2
    )


def test_reviewed_key_profile_is_embedded_verified_and_cannot_be_mixed(tmp_path):
    recording, labels = case(tmp_path, "key-context")
    data = json.loads(labels.read_text())
    for frame in data["frames"]:
        frame["objects"] = [
            {"class_id": "player", "bbox": [10, 10, 20, 30], "occluded": False},
            {"class_id": "monster", "bbox": [30, 10, 40, 30], "occluded": False},
        ]
    labels.write_text(json.dumps(data))
    profile = tmp_path / "layout.json"
    profile.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "profile_id": "reviewed-layout",
                "bindings": [
                    {"key": "S", "skill": "triple_thrust"},
                    {"key": "Ctrl", "skill": "basic"},
                ],
            }
        )
    )
    report_path = tmp_path / "bound.json"
    base = [
        "recording",
        "measure-strike",
        str(recording),
        str(labels),
        str(report_path),
        "--start",
        "0",
        "--end",
        "1",
        "--player-index",
        "0",
        "--monster-index",
        "1",
        "--level",
        "30",
        "--skill-id",
        "1311001",
        "--weapon",
        "spear",
        "--reviewer",
        "tester",
        "--facing",
        "right",
        "--feedback",
        "damage_visible",
        "--feedback-frame",
        "0",
        "--movement-frame",
        "1",
        "--weapon-speed-grade",
        "6",
    ]
    assert main(base + ["--input-profile", str(profile), "--input-key", "s"]) == 0
    report = json.loads(report_path.read_bytes())
    assert report["schema_version"] == 5
    assert report["input_binding"]["profile"]["profile_id"] == "reviewed-layout"
    assert report["input_binding"]["key"] == "S"
    assert report["input_binding"]["normalized_key"] == "s"
    assert report["input_binding"]["configured_skill"] == "triple_thrust"
    assert len(report["input_binding"]["profile_sha256"]) == 64
    assert report["attack_context"]["weapon_speed_grade"] == 6
    assert main(["recording", "verify-strike", str(recording), str(labels), str(report_path)]) == 0

    summary = tmp_path / "summary.json"
    assert (
        main(
            [
                "recording",
                "summarize-strikes",
                "--verified-case",
                str(recording),
                str(labels),
                str(report_path),
                "--output",
                str(summary),
            ]
        )
        == 0
    )
    aggregate = json.loads(summary.read_bytes())
    assert aggregate["schema_version"] == 5
    assert aggregate["input_binding"] == report["input_binding"]
    assert any(
        "recording pixels do not prove keyboard input" in limitation
        for limitation in aggregate["limitations"]
    )

    forged = json.loads(report_path.read_bytes())
    forged["input_binding"]["profile_sha256"] = "0" * 64
    forged_path = tmp_path / "forged.json"
    forged_path.write_text(json.dumps(forged))
    assert main(["recording", "verify-strike", str(recording), str(labels), str(forged_path)]) == 2

    missing = base.copy()
    missing[missing.index(str(report_path))] = str(tmp_path / "missing.json")
    assert main(missing + ["--input-profile", str(profile), "--input-key", "F12"]) == 2
    assert main(missing + ["--input-profile", str(profile)]) == 2
    assert main(missing + ["--input-key", "S"]) == 2

    unbound_path = tmp_path / "unbound.json"
    unbound = base.copy()
    unbound[unbound.index(str(report_path))] = str(unbound_path)
    unbound[unbound.index("0", unbound.index("--start"))] = "1"
    unbound[unbound.index("0", unbound.index("--feedback-frame"))] = "1"
    assert main(unbound) == 0
    summary.unlink()
    assert (
        main(
            [
                "recording",
                "summarize-strikes",
                "--report",
                str(report_path),
                "--report",
                str(unbound_path),
                "--output",
                str(summary),
            ]
        )
        == 2
    )
    assert not summary.exists()


def test_six_state_template_is_source_bound_and_never_prefills_labels(tmp_path):
    source = tmp_path / "six-state-source"
    source.mkdir()
    for index in range(8):
        Image.new("RGB", (160, 96), (index, 2, 3)).save(source / f"{index:06d}.png")
    recording = tmp_path / "six-state-recording"
    import_recording(
        source,
        recording,
        source_uri="urn:self:authored:six-state",
        permission="self_authored",
        license="CC0",
        fps=10,
        start_frame=5,
        max_frames=3,
    )
    output = tmp_path / "six-state-labels.json"
    template = recording_evaluation.create_state_label_template(recording, output)
    assert template["kind"] == "recording_six_state_labels"
    assert template["domain"] is None
    assert template["reviewer"] is None
    assert [row["source_sequence"] for row in template["frames"]] == [5, 6, 7]
    assert all(row["state"] is None for row in template["frames"])
    assert all(row["pts"] is None for row in template["frames"])
    assert all(row["source_timestamp_ms"] is None for row in template["frames"])
    assert [row["timestamp_ms"] for row in template["frames"]] == [0, 100, 200]


def test_six_state_labels_validate_reviewed_unknown_and_unreviewed_separately(tmp_path):
    source = tmp_path / "six-state-source"
    source.mkdir()
    for index in range(3):
        Image.new("RGB", (160, 96), (index, 2, 3)).save(source / f"{index:06d}.png")
    recording = tmp_path / "six-state-recording"
    import_recording(
        source,
        recording,
        source_uri="urn:self:authored:six-state",
        permission="self_authored",
        license="CC0",
        fps=10,
    )
    output = tmp_path / "six-state-labels.json"
    document = recording_evaluation.create_state_label_template(recording, output)
    document["reviewer"] = "independent reviewer"
    with pytest.raises(ValueError, match="game recording"):
        recording_evaluation.verify_state_labels(recording, output)
    document["domain"] = "game_recording"
    document["frames"][0]["state"] = "patrol"
    document["frames"][1]["state"] = "unknown"
    output.write_text(json.dumps(document))
    result = recording_evaluation.verify_state_labels(recording, output)
    assert result["reviewed"] == 2
    assert result["unreviewed"] == 1
    assert result["state_counts"] == {"patrol": 1, "unknown": 1, "unreviewed": 1}
    document["frames"][0]["source_sequence"] = 99
    output.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="frame identity"):
        recording_evaluation.verify_state_labels(recording, output)


@pytest.mark.parametrize("field", ["sequence", "source_sequence", "timestamp_ms"])
def test_six_state_frame_identity_rejects_boolean_integer_aliases(tmp_path, field):
    source = tmp_path / "six-state-source"
    source.mkdir()
    for index in range(2):
        Image.new("RGB", (160, 96), (index, 2, 3)).save(source / f"{index:06d}.png")
    recording = tmp_path / "six-state-recording"
    import_recording(
        source,
        recording,
        source_uri="urn:self:authored:six-state-types",
        permission="self_authored",
        license="CC0",
        fps=10,
    )
    output = tmp_path / "six-state-labels.json"
    document = recording_evaluation.create_state_label_template(recording, output)
    document["domain"] = "game_recording"
    document["reviewer"] = "independent reviewer"
    document["frames"][0][field] = False
    output.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="frame identity"):
        recording_evaluation.verify_state_labels(recording, output)


def test_six_state_frame_identity_rejects_boolean_pts_alias(tmp_path):
    av = pytest.importorskip("av")
    from fractions import Fraction

    source = tmp_path / "six-state-pts.mp4"
    clock = Fraction(1, 1000)
    with av.open(str(source), "w", format="mp4") as writer:
        stream = writer.add_stream("mpeg4", rate=25)
        stream.width, stream.height = 64, 48
        stream.pix_fmt = "yuv420p"
        stream.codec_context.time_base = clock
        for pts in (0, 40):
            frame = av.VideoFrame.from_image(Image.new("RGB", (64, 48), (pts, 2, 3)))
            frame.pts, frame.time_base = pts, clock
            for packet in stream.encode(frame):
                writer.mux(packet)
        for packet in stream.encode():
            writer.mux(packet)
    recording = tmp_path / "six-state-pts-recording"
    import_recording(
        source,
        recording,
        source_uri="urn:self:authored:six-state-pts",
        permission="self_authored",
        license="CC0",
        presentation_time=True,
        start_frame=1,
    )
    output = tmp_path / "six-state-pts-labels.json"
    document = recording_evaluation.create_state_label_template(recording, output)
    document["domain"] = "game_recording"
    document["reviewer"] = "independent reviewer"
    clock = Fraction(
        document["frames"][0]["pts"] * recording_evaluation._validated_manifest(recording)["video_clock"]["numerator"],
        recording_evaluation._validated_manifest(recording)["video_clock"]["denominator"],
    )
    assert document["frames"][0]["source_timestamp_ms"] == round(clock * 1000)
    document["frames"][0]["pts"] = False
    output.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="frame identity"):
        recording_evaluation.verify_state_labels(recording, output)


def test_six_state_label_cli_creates_and_verifies_template(tmp_path, capsys):
    source = tmp_path / "six-state-source"
    source.mkdir()
    Image.new("RGB", (160, 96), (1, 2, 3)).save(source / "000000.png")
    recording = tmp_path / "six-state-recording"
    import_recording(
        source,
        recording,
        source_uri="urn:self:authored:six-state-cli",
        permission="self_authored",
        license="CC0",
        fps=10,
    )
    output = tmp_path / "six-state-labels.json"
    assert main(["recording", "state-labels", str(recording), "--output", str(output)]) == 0
    document = json.loads(output.read_text())
    document["domain"] = "game_recording"
    document["reviewer"] = "reviewer"
    document["frames"][0]["state"] = "combat"
    output.write_text(json.dumps(document))
    assert main(["recording", "verify-state-labels", str(recording), str(output)]) == 0
