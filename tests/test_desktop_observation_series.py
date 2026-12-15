"""Independent pixels, lifecycle failures, and passive series playback checks."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from maple_vision.desktop_observation import DetectorOnlyPerception
from maple_vision.desktop_observation_series import (
    RESERVED_FINAL_BYTES,
    ObservationSeriesConfig,
    capture_observation_series,
    readonly_series_session,
    verify_observation_series,
)
from maple_vision.desktop_window import DesktopWindowSession, WindowIdentity
from maple_vision.scene import PALETTE
from maple_vision.vision import PixelPerception

IDENTITY = WindowIdentity(71, 72, 73, 74, "Authored", "Two visible actors", (0, 0, 320, 192), 96)


class Clock:
    def __init__(self):
        self.ns = 1_000_000_000

    def __call__(self):
        return self.ns

    def wait(self, seconds):
        self.ns += round(seconds * 1_000_000_000)


class VisibleDesktop:
    def __init__(self, clock):
        self.clock = clock
        self.captures = 0
        self.foreground = IDENTITY.handle
        self.identity = IDENTITY
        self.noise_at = None

    def list_windows(self):
        return (self.identity,)

    def describe(self, handle):
        return self.identity if handle == IDENTITY.handle else None

    def foreground_handle(self):
        return self.foreground

    def capture(self, identity):
        assert identity == self.identity
        self.captures += 1
        self.clock.wait(0.001)
        if self.captures == self.noise_at:
            return Image.fromarray(
                np.random.default_rng(42).integers(0, 256, (192, 320, 3), dtype=np.uint8)
            )
        image = Image.new("RGB", (320, 192), "#123456")
        draw = ImageDraw.Draw(image)
        offset = self.captures * 2
        draw.rectangle((30 + offset, 60, 41 + offset, 80), fill=PALETTE["player"])
        draw.rectangle((150 - offset, 60, 161 - offset, 80), fill=PALETTE["player"])
        return image


def setup_session():
    clock = Clock()
    backend = VisibleDesktop(clock)
    releases = []
    desktop = DesktopWindowSession(backend, release_key=releases.append, clock=clock)
    desktop.select(IDENTITY.handle)
    receipt = desktop.confirm()
    return clock, backend, desktop, receipt, readonly_series_session(desktop), releases


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run(tmp_path, *, frames=3, duration=1000, interval=100, **kwargs):
    clock, backend, desktop, receipt, session, releases = setup_session()
    output = tmp_path / "series"
    report = capture_observation_series(
        session,
        output,
        receipt=receipt,
        config=ObservationSeriesConfig(
            max_frames=frames, max_duration_ms=duration, interval_ms=interval
        ),
        wait=clock.wait,
        **kwargs,
    )
    return output, report, clock, backend, desktop, releases


def test_pixels_produce_two_moving_tracks_without_claiming_an_owner(tmp_path):
    output, report, _, backend, desktop, releases = run(tmp_path)
    assert backend.captures == report["terminal"]["completed_frames"] == 3
    assert report["terminal"]["reason"] == "frame_limit"
    assert report["terminal"]["incomplete_frame"] is None
    rows = [read(output / "frames" / f"{i:06d}" / "observation.json") for i in range(3)]
    for row in rows:
        belief = row["belief"]
        assert belief["actionable"] is False
        assert belief["last_accepted_sequence"] is None
        assert belief["observation"]["hp_ratio"] is None
        assert belief["observation"]["map_id"] is None
        assert row["owner_identity"] == "unconfirmed"
        assert len(belief["tracks"]) == 2
        assert all(track["observed_this_frame"] for track in belief["tracks"])
        assert (
            next(field for field in belief["fields"] if field["name"] == "player_bbox")["value"]
            is None
        )
    first_ids = [track["track_id"] for track in rows[0]["belief"]["tracks"]]
    assert [track["track_id"] for track in rows[-1]["belief"]["tracks"]] == first_ids
    assert rows[-1]["belief"]["tracks"][0]["bbox"] != rows[0]["belief"]["tracks"][0]["bbox"]
    assert all(
        track["velocity_px_per_second"] is not None for track in rows[-1]["belief"]["tracks"]
    )
    assert desktop.state == "closed" and releases == []
    assert not any(
        "dispatch" in event["kind"] or "key_down" in event["kind"] for event in report["events"]
    )
    assert verify_observation_series(output)["completed_frames"] == 3
    assert (output / "index.html").read_text(encoding="utf-8").count("frames/000002") == 1
    viewer = (output / "index.html").read_text(encoding="utf-8")
    assert "采样帧率" in viewer
    assert "p50 帧间隔" in viewer and "p95 帧间隔" in viewer
    assert "不是模型推理 FPS 或端到端延迟" in viewer
    assert '"elapsed_ns":1000000' in viewer


def test_passive_verification_does_not_capture_detect_or_update_state(tmp_path, monkeypatch):
    output, _, _, backend, _, _ = run(tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail("passive verification invoked a live or model operation")

    monkeypatch.setattr(VisibleDesktop, "capture", forbidden)
    monkeypatch.setattr(PixelPerception, "detect", forbidden)
    monkeypatch.setattr("maple_vision.state_estimation.TemporalStateEstimator.update", forbidden)
    checked = verify_observation_series(output)
    assert checked["verified"] and checked["model_calls"] == 0
    assert backend.captures == 3


def test_slow_work_never_causes_catch_up_frames(tmp_path):
    clock, backend, _, receipt, session, _ = setup_session()

    class SlowPixels(PixelPerception):
        def detect(self, frame):
            clock.wait(0.08)
            return super().detect(frame)

    session.perception = DetectorOnlyPerception(SlowPixels())
    output = tmp_path / "slow"
    report = capture_observation_series(
        session,
        output,
        receipt=receipt,
        config=ObservationSeriesConfig(max_frames=8, max_duration_ms=350, interval_ms=100),
        wait=clock.wait,
    )
    assert backend.captures == report["terminal"]["completed_frames"] == 2
    assert report["terminal"]["reason"] == "duration_limit"
    assert verify_observation_series(output)["verified"]


@pytest.mark.parametrize(
    "fault,expected",
    [
        ("focus", "focus_lost"),
        ("identity", "window_identity_changed"),
        ("stale", "stale_observation"),
        ("deadline", "duration_limit"),
    ],
)
def test_fault_during_inference_rejects_the_frame_and_preserves_its_capture(
    tmp_path, fault, expected
):
    clock, backend, desktop, receipt, session, releases = setup_session()

    class InterruptedPixels(PixelPerception):
        def detect(self, frame):
            result = super().detect(frame)
            if fault == "focus":
                backend.foreground = 999
            elif fault == "identity":
                backend.identity = replace(IDENTITY, process_started_100ns=987)
            elif fault == "stale":
                clock.wait(0.3)
            else:
                clock.wait(0.2)
            return result

    session.perception = DetectorOnlyPerception(InterruptedPixels())
    output = tmp_path / fault
    report = capture_observation_series(
        session,
        output,
        receipt=receipt,
        config=ObservationSeriesConfig(
            max_frames=3, max_duration_ms=150 if fault == "deadline" else 1000
        ),
        wait=clock.wait,
    )
    assert report["terminal"]["reason"] == expected
    assert report["terminal"]["completed_frames"] == 0
    assert report["terminal"]["incomplete_frame"] == "incomplete-000000"
    assert (output / "frames/incomplete-000000/capture.png").is_file()
    assert not (output / "frames/incomplete-000000/observation.json").exists()
    assert backend.captures == 1 and desktop.state == "closed" and releases == []
    assert verify_observation_series(output)["verified"]


def test_manual_callback_stops_before_another_capture(tmp_path):
    clock, backend, _, receipt, session, _ = setup_session()
    stopped = False

    def wait(seconds):
        nonlocal stopped
        clock.wait(seconds)
        stopped = True

    report = capture_observation_series(
        session, tmp_path / "manual", receipt=receipt, should_stop=lambda: stopped, wait=wait
    )
    assert report["terminal"]["reason"] == "manual_stop"
    assert report["terminal"]["completed_frames"] == backend.captures == 1


def test_keyboard_interrupt_keeps_its_reason_and_completed_prefix(tmp_path):
    clock, backend, _, receipt, session, _ = setup_session()

    class InterruptPixels(PixelPerception):
        def detect(self, frame):
            if frame.sequence == 1:
                raise KeyboardInterrupt
            return super().detect(frame)

    session.perception = DetectorOnlyPerception(InterruptPixels())
    output = tmp_path / "interrupt"
    report = capture_observation_series(session, output, receipt=receipt, wait=clock.wait)
    assert report["terminal"]["reason"] == "manual_stop"
    assert report["terminal"]["completed_frames"] == 1
    assert backend.captures == 2
    assert verify_observation_series(output)["incomplete_frame"] == "incomplete-000001"


def test_partial_write_failure_keeps_the_prior_frame_playable(tmp_path, monkeypatch):
    import maple_vision.desktop_observation_series as module

    original = module.publish_new

    def fail_second_overlay(path, data, maximum, label):
        if path.name == "tracks.png" and path.parent.name == "incomplete-000001":
            path.write_bytes(data[:17])
            raise OSError("authored full-disk fault")
        return original(path, data, maximum, label)

    monkeypatch.setattr(module, "publish_new", fail_second_overlay)
    output, report, _, backend, _, _ = run(tmp_path)
    assert backend.captures == 2
    assert report["terminal"]["reason"] == "observation_failed"
    assert report["terminal"]["completed_frames"] == 1
    assert report["terminal"]["stage"] == "save_observation"
    assert (output / "frames/incomplete-000001/tracks.png").stat().st_size == 17
    verified = verify_observation_series(output)
    assert verified["verified"] and verified["completed_frames"] == 1


def test_evidence_budget_stops_without_discarding_the_completed_prefix(tmp_path):
    clock, backend, _, receipt, session, _ = setup_session()
    backend.noise_at = 2
    output = tmp_path / "budget"
    report = capture_observation_series(
        session,
        output,
        receipt=receipt,
        config=ObservationSeriesConfig(max_bytes=RESERVED_FINAL_BYTES + 70_000),
        wait=clock.wait,
    )
    assert report["terminal"]["reason"] == "evidence_byte_limit"
    assert report["terminal"]["completed_frames"] == 1
    assert backend.captures == 2
    assert verify_observation_series(output)["total_bytes"] <= RESERVED_FINAL_BYTES + 70_000


def test_minimum_byte_budget_rejects_before_creating_output(tmp_path):
    clock, backend, desktop, receipt, session, _ = setup_session()
    output = tmp_path / "too-small"
    try:
        with pytest.raises(ValueError, match="cannot fit"):
            capture_observation_series(
                session,
                output,
                receipt=receipt,
                config=ObservationSeriesConfig(max_bytes=RESERVED_FINAL_BYTES + 1),
                wait=clock.wait,
            )
        assert backend.captures == 0 and not output.exists()
    finally:
        desktop.close()


def test_oversized_window_identity_is_rejected_before_capture_or_output(tmp_path):
    clock = Clock()
    backend = VisibleDesktop(clock)
    backend.identity = replace(IDENTITY, title="T" * 4096)
    desktop = DesktopWindowSession(backend, release_key=lambda _: None, clock=clock)
    desktop.select(IDENTITY.handle)
    receipt = desktop.confirm()
    output = tmp_path / "oversized-identity"
    try:
        with pytest.raises(ValueError, match="identity exceeds"):
            capture_observation_series(readonly_series_session(desktop), output, receipt=receipt)
        assert backend.captures == 0 and not output.exists()
    finally:
        desktop.close()


def test_dense_300_frame_series_keeps_full_records_and_bounded_playback(tmp_path):
    from maple_vision.contracts import Detection

    clock, backend, _, receipt, session, _ = setup_session()

    class DensePixels:
        def detect(self, frame):
            return tuple(Detection("player", (20, 20, 30, 40), 0.95) for _ in range(128))

    session.perception = DetectorOnlyPerception(DensePixels())
    output = tmp_path / "dense"
    report = capture_observation_series(
        session,
        output,
        receipt=receipt,
        config=ObservationSeriesConfig(max_frames=300, max_duration_ms=30_000, interval_ms=1),
        wait=clock.wait,
    )
    assert backend.captures == report["terminal"]["completed_frames"] == 300
    last = read(output / "frames/000299/observation.json")
    assert len(last["belief"]["tracks"]) == 128
    assert any(len(track["candidate_ids"]) == 128 for track in last["belief"]["tracks"])
    assert (output / "index.html").stat().st_size < RESERVED_FINAL_BYTES // 2
    assert (output / "series.json").stat().st_size < RESERVED_FINAL_BYTES // 2
    assert verify_observation_series(output)["completed_frames"] == 300


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_frames": True},
        {"max_frames": 301},
        {"max_duration_ms": 30001},
        {"interval_ms": 0},
        {"max_bytes": 257 * 1024 * 1024},
    ],
)
def test_limits_are_hard_capped(kwargs):
    with pytest.raises(ValueError):
        ObservationSeriesConfig(**kwargs)


@pytest.mark.parametrize("fault", ["media", "extra", "duplicate_json", "actionable", "frame_order"])
def test_saved_series_rejects_corruption_and_false_state(tmp_path, fault):
    output, _, _, _, _, _ = run(tmp_path)
    if fault == "media":
        (output / "frames/000000/capture.png").write_bytes(b"not PNG")
    elif fault == "extra":
        (output / "unexpected.txt").write_text("extra")
    elif fault == "duplicate_json":
        path = output / "series.json"
        path.write_text(
            path.read_text().replace(
                '"schema_version":1', '"schema_version":1,"schema_version":1', 1
            )
        )
    else:
        path = output / "frames/000001/observation.json"
        row = read(path)
        if fault == "actionable":
            row["belief"]["actionable"] = True
        else:
            row["frame"]["sequence"] = 0
        path.write_text(json.dumps(row))
        report_path = output / "series.json"
        report = read(report_path)
        report["files"][path.relative_to(output).as_posix()] = {
            "size": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        report_path.write_text(json.dumps(report))
    with pytest.raises(ValueError):
        verify_observation_series(output)


def rewrite_member(output, relative, document):
    path = output / relative
    raw = json.dumps(document).encode()
    path.write_bytes(raw)
    report_path = output / "series.json"
    report = read(report_path)
    report["files"][relative] = {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    report_path.write_text(json.dumps(report))


@pytest.mark.parametrize("field", ["header", "observation", "validation"])
def test_repackaged_boolean_cannot_replace_an_integer_identity(tmp_path, field):
    output, _, _, _, _, _ = run(tmp_path, frames=1)
    relative = "session.json" if field == "header" else "frames/000000/observation.json"
    document = read(output / relative)
    if field == "header":
        document["schema_version"] = True
    elif field == "observation":
        document["belief"]["observation"]["sequence"] = False
    else:
        document["validation"]["frame_sequence"] = False
    rewrite_member(output, relative, document)
    with pytest.raises(ValueError):
        verify_observation_series(output)


def test_repackaged_window_bounds_must_still_match_actual_pixels(tmp_path):
    output, _, _, _, _, _ = run(tmp_path, frames=1)
    header = read(output / "session.json")
    header["receipt"]["identity"]["client_bounds"][2] += 1
    rewrite_member(output, "session.json", header)
    capture = read(output / "frames/000000/capture.json")
    capture["identity"]["client_bounds"][2] += 1
    rewrite_member(output, "frames/000000/capture.json", capture)
    row = read(output / "frames/000000/observation.json")
    row["frame"]["identity"]["client_bounds"][2] += 1
    row["validation"]["identity"]["client_bounds"][2] += 1
    rewrite_member(output, "frames/000000/observation.json", row)
    with pytest.raises(ValueError, match="source"):
        verify_observation_series(output)


@pytest.mark.parametrize("relative", [".", "frames"])
def test_reported_windows_junction_is_rejected_before_descending(tmp_path, monkeypatch, relative):
    output, _, _, _, _, _ = run(tmp_path, frames=1)
    target = output / relative
    original = getattr(Path, "is_junction", lambda path: False)
    monkeypatch.setattr(
        Path, "is_junction", lambda path: path == target or original(path), raising=False
    )
    with pytest.raises(ValueError):
        verify_observation_series(output)
