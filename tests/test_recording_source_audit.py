import hashlib
import json
from fractions import Fraction

import pytest
from PIL import Image

from maple_vision.catalog import canonical_json
from maple_vision.recording_source_audit import audit_recording_source
from maple_vision.recordings import import_recording, validate_recording


def _digest(recording):
    return hashlib.sha256((recording / "manifest.json").read_bytes()).hexdigest()


def _rewrite(recording, edit):
    path = recording / "manifest.json"
    data = json.loads(path.read_bytes())
    data.pop("session_id")
    edit(data)
    data["session_id"] = hashlib.sha256(canonical_json(data).encode()).hexdigest()
    path.write_text(canonical_json(data), encoding="utf-8")
    validate_recording(recording)


@pytest.fixture(params=[False, True], ids=["nominal", "presentation"])
def video_window(tmp_path, request):
    path = tmp_path / "authored.mp4"
    exact = request.param
    if exact:
        av = pytest.importorskip("av")
        clock = Fraction(1, 1000)
        with av.open(str(path), "w", format="mp4") as writer:
            stream = writer.add_stream("mpeg4", rate=25)
            stream.width, stream.height = 64, 48
            stream.pix_fmt = "yuv420p"
            stream.codec_context.time_base = clock
            for pts, shade in [(140, 20), (180, 75), (300, 130), (520, 200)]:
                frame = av.VideoFrame.from_image(Image.new("RGB", (64, 48), (shade,) * 3))
                frame.pts, frame.time_base = pts, clock
                for packet in stream.encode(frame):
                    writer.mux(packet)
            for packet in stream.encode():
                writer.mux(packet)
    else:
        cv2 = pytest.importorskip("cv2")
        import numpy as np

        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (64, 48))
        if not writer.isOpened():
            pytest.skip("local OpenCV has no MP4 encoder")
        try:
            for shade in (20, 75, 130, 200):
                writer.write(np.full((48, 64, 3), shade, dtype=np.uint8))
        finally:
            writer.release()
    recording = tmp_path / "imported"
    import_recording(
        path,
        recording,
        source_uri="urn:self:source-audit",
        permission="self_authored",
        license="CC0-1.0",
        presentation_time=exact,
        start_frame=1,
        max_frames=2,
    )
    return path, recording, exact


def test_source_audit_rechecks_all_selected_pixels_and_preserves_inputs(video_window):
    path, recording, exact = video_window
    before = {p: p.read_bytes() for p in recording.rglob("*") if p.is_file()}
    before[path] = path.read_bytes()
    report = audit_recording_source(recording, path, manifest_sha256=_digest(recording))
    assert report["frames_compared"] == 2
    assert report["source_start_frame"] == 1
    assert report["video_pixels_compared_to_import"] is True
    assert report["presentation_ticks_compared"] is exact
    assert report["independent_holdout_claimed"] is False
    assert report["ready_for_user_acceptance"] is False
    assert report["new_model_calls"] == 0
    assert report["action_execution"] == "none"
    assert {p: p.read_bytes() for p in before} == before


def test_source_audit_rejects_validly_rehashed_wrong_window(video_window):
    path, recording, _ = video_window

    def shift(data):
        data["source_start_frame"] = 2
        for index, frame in enumerate(data["frames"], start=2):
            frame["source_name"] = f"video-frame-{index:06d}"

    _rewrite(recording, shift)
    with pytest.raises(ValueError, match="decoded frame differs"):
        audit_recording_source(recording, path, manifest_sha256=_digest(recording))


def test_source_audit_rejects_wrong_manifest_and_original_bytes(video_window):
    path, recording, _ = video_window
    with pytest.raises(ValueError, match="frozen manifest"):
        audit_recording_source(recording, path, manifest_sha256="0" * 64)
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="source SHA-256"):
        audit_recording_source(recording, path, manifest_sha256=_digest(recording))


def test_source_audit_rejects_shifted_absolute_pts(video_window):
    path, recording, exact = video_window
    if not exact:
        pytest.skip("nominal FPS has no source PTS")

    def shift(data):
        for frame in data["frames"]:
            frame["pts"] += 100

    _rewrite(recording, shift)
    with pytest.raises(ValueError, match="decoded frame differs"):
        audit_recording_source(recording, path, manifest_sha256=_digest(recording))
