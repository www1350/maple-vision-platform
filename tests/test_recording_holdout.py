"""Self-authored inputs only. No research replay or real image scoring."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from maple_vision import recording_holdout as holdout
from maple_vision.catalog import canonical_json
from maple_vision.recordings import import_recording


def sha(data):
    return hashlib.sha256(data).hexdigest()


def add(case, name, split, shades, *, video=None, **options):
    plan, roots, _ = case
    source = video
    root = roots[name] = case[2].parent / name
    if source is None:
        source = root.with_name(name + "-private")
        source.mkdir()
        for index, shade in enumerate(shades):
            Image.new("RGB", (64, 48), (shade, 0, 0)).save(source / f"{index}.png")
    import_recording(
        source,
        root,
        source_uri="urn:self:private",
        permission="self_authored",
        license="CC0-1.0",
        fps=10,
        **options,
    )
    raw = (root / "manifest.json").read_bytes()
    row = {
        "window_id": name,
        "split": split,
        "source_sha256": json.loads(raw)["source_sha256"],
        "manifest_file_sha256": sha(raw),
        "capture_session": "session-" + name,
        "scene_group": "scene-" + name,
        "development_exposed": split != "test",
    }
    plan["windows"].append(row)
    return row


@pytest.fixture
def case(tmp_path):
    plan = {
        "schema_version": 1,
        "kind": "recording_holdout_plan",
        "domain": "authored_fixture",
        "windows": [],
    }
    result = plan, {}, tmp_path / "plan.json"
    add(result, "a", "train", [1, 2])
    add(result, "b", "test", [0, 3, 4], start_frame=1)
    return result


def freeze(case):
    plan, _, path = case
    raw = canonical_json(plan).encode()
    path.write_bytes(raw)
    return sha(raw)


def check(case, videos=None):
    return holdout.preflight_recording_holdout(
        case[2], case[1], plan_sha256=freeze(case), videos=videos
    )


def test_read_only_and_path_free_module_entry(case):
    _, roots, plan = case
    digest = freeze(case)
    before = {p: p.read_bytes() for p in plan.parent.rglob("*") if p.is_file()}
    report = holdout.preflight_recording_holdout(plan, roots, plan_sha256=digest)
    assert report["counts"]["test"] == {
        "windows": 1,
        "sources": 1,
        "capture_sessions": 1,
        "scene_groups": 1,
        "frames": 2,
    }
    assert report["counts"]["val"]["frames"] == 0
    assert report["windows"][1]["source_start_frame"] == 1
    assert report["domain"] == "authored_fixture"
    assert report["plan_sha256"] == digest
    assert report["independent_holdout_claimed"] is False
    assert report["ready_for_user_acceptance"] is False
    assert report["source_videos_reverified"] is False
    assert report["near_duplicates_checked"] is False
    assert report["new_model_calls"] == 0
    command = [
        sys.executable,
        "-m",
        "maple_vision.recording_holdout",
        str(plan),
        "--plan-sha256",
        digest,
        "--window",
        "b",
        str(roots["b"]),
        "--window",
        "a",
        str(roots["a"]),
    ]
    env = dict(os.environ, PYTHONPATH=str(Path(holdout.__file__).resolve().parents[1]))
    result = subprocess.run(command, env=env, capture_output=True, check=True)
    assert json.loads(result.stdout) == report
    assert b"private" not in result.stdout
    assert str(plan.parent) not in result.stdout.decode()
    duplicate = subprocess.run(command + command[-3:], env=env, capture_output=True)
    assert duplicate.returncode == 2 and not duplicate.stdout
    assert {p: p.read_bytes() for p in plan.parent.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("field", ["source_sha256", "capture_session", "scene_group"])
@pytest.mark.parametrize("split", ["val", "test"])
def test_cross_split_identifiers(case, field, split):
    source = case[0]["windows"][0]
    row = add(case, "c", split, [5, 6])
    row[field] = source[field]
    with pytest.raises(ValueError, match=field + " crosses splits"):
        check(case)


def test_partial_pixel_overlap_across_different_sources(case):
    add(case, "c", "val", [9, 3])
    with pytest.raises(ValueError, match="exact RGB crosses splits"):
        check(case)


def test_duplicate_same_split_by_another_import_name(case):
    row = add(case, "c", "train", [1, 2])
    with pytest.raises(ValueError, match="conflicting capture sessions"):
        check(case)
    row["capture_session"] = "session-a"
    with pytest.raises(ValueError, match="duplicate physical source frame"):
        check(case)


def make_mp4(video, shades):
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (64, 48))
    if not writer.isOpened():
        pytest.skip("OpenCV has no fixture MP4 encoder")
    try:
        for value in shades:
            writer.write(np.full((48, 64, 3), value, dtype=np.uint8))
    finally:
        writer.release()


def test_nonoverlapping_windows_still_share_original_mp4(case):
    video = case[2].parent / "self-authored.mp4"
    make_mp4(video, (50, 100, 150, 200))
    add(case, "head", "val", [], video=video, max_frames=2)
    tail = add(case, "tail", "test", [], video=video, start_frame=2)
    with pytest.raises(ValueError, match="source_sha256 crosses splits"):
        check(case)
    tail.update(split="val", capture_session="session-head")
    verified = check(case, {tail["source_sha256"]: video})
    assert len(verified["verified_video_hashes"]) == 1
    video.unlink()
    assert check(case)["counts"]["val"] == {
        "windows": 2,
        "sources": 1,
        "capture_sessions": 1,
        "scene_groups": 2,
        "frames": 4,
    }


def test_exposed_sources_precluded_even_when_declared_new(case):
    archive = (
        Path(__file__).resolve().parents[1]
        / "reports"
        / "recording-collections"
        / "2026-11-30-semantic-counterexamples"
        / "assignment.json"
    )
    groups = json.loads(archive.read_bytes())["source_groups"]
    assert len(groups) == 2
    for group in groups:
        case[0]["windows"][1]["source_sha256"] = group["source_sha256s"][0]
        with pytest.raises(ValueError, match="development-exposed"):
            check(case)


@pytest.mark.parametrize(
    "change",
    [
        {"development_exposed": True},
        {"development_exposed": 0},
        {"split": "val"},
        {"split": "holdout"},
        {"scene_group": "Scene-A"},
        {"capture_session": ""},
        {"window_id": "a"},
        {"path": "x"},
        {"source_sha256": "0" * 64},
        {"manifest_file_sha256": "0" * 64},
    ],
)
def test_invalid_test_registration(case, change):
    case[0]["windows"][1].update(change)
    with pytest.raises(ValueError):
        check(case)


@pytest.mark.parametrize(
    "change",
    [
        {"schema_version": True},
        {"domain": "game_recording"},
        {"domain": "other"},
        {"unknown": 1},
        {"windows": []},
    ],
)
def test_bad_schema_or_selected_png_as_real_video(case, change):
    case[0].update(change)
    with pytest.raises(ValueError):
        check(case)


def test_bad_binding_and_raw_input_hashes(case):
    _, roots, path = case
    digest = freeze(case)
    for altered in ({"a": roots["a"]}, {**roots, "c": roots["b"]}):
        with pytest.raises(ValueError, match="bindings"):
            holdout.preflight_recording_holdout(path, altered, plan_sha256=digest)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="plan SHA"):
        holdout.preflight_recording_holdout(path, roots, plan_sha256=digest)
    manifest = roots["a"] / "manifest.json"
    manifest.write_bytes(manifest.read_bytes() + b" ")
    with pytest.raises(ValueError, match="manifest bytes"):
        check(case)


@pytest.mark.parametrize("target", ["plan", "frame"])
def test_late_input_changes_rejected(case, monkeypatch, target):
    _, roots, plan = case
    original = holdout._validated_manifest

    def validate(root):
        result = original(root)
        if root == roots["b"]:
            changed = plan if target == "plan" else roots["a"] / "frames" / "000001.png"
            changed.write_bytes(changed.read_bytes() + b" ")
        return result

    monkeypatch.setattr(holdout, "_validated_manifest", validate)
    with pytest.raises(ValueError, match="plan changed|frame SHA256"):
        check(case)


@pytest.fixture
def mp4_case(tmp_path):
    # Exercise the game_recording contract with self-authored clips only.
    plan = {
        "schema_version": 1,
        "kind": "recording_holdout_plan",
        "domain": "game_recording",
        "windows": [],
    }
    result = plan, {}, tmp_path / "plan.json"
    files = {}
    for name, split, shades in (("dev", "train", [23, 48]), ("held", "test", [129, 185])):
        video = tmp_path / f"private-{name}.mp4"
        make_mp4(video, shades)
        add(result, name, split, [], video=video, max_frames=1)
        files[sha(video.read_bytes())] = video
    return result, files


def test_video_binding_covers_files_not_just_imported_prefix(mp4_case, monkeypatch):
    case, videos = mp4_case
    monkeypatch.setattr("cv2.VideoCapture", lambda *args: pytest.fail("unexpected video decode"))
    report = check(case, videos)
    assert report["source_videos_reverified"] is True
    assert report["verified_video_hashes"] == [
        {"source_sha256": key, "bytes": videos[key].stat().st_size} for key in sorted(videos)
    ]
    assert report["video_pixels_compared_to_import"] is False
    assert report["independent_holdout_claimed"] is False
    path = next(iter(videos.values()))
    raw = path.read_bytes()
    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        check(case, videos)


def test_exact_video_inventory_and_optional_fixture_mode(mp4_case):
    case, videos = mp4_case
    first, second = videos
    for bindings in (None, {}, {first: videos[first]}, {**videos, "f" * 64: videos[first]}):
        with pytest.raises(ValueError, match="video bindings"):
            check(case, bindings)
    with pytest.raises(ValueError, match="duplicate MP4"):
        check(case, {first: videos[first], second: videos[first]})
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        check(case, {first: videos[second], second: videos[first]})
    case[0]["domain"] = "authored_fixture"
    assert check(case)["verified_video_hashes"] == []
    with pytest.raises(ValueError, match="video bindings"):
        check(case, {first: videos[first]})
    assert check(case, videos)["source_videos_reverified"] is True


def test_reject_video_links_limits_and_disappearance(mp4_case, monkeypatch):
    case, videos = mp4_case
    path = next(iter(videos.values()))
    with monkeypatch.context() as patch:
        patch.setattr(holdout, "MAX_VIDEO_BYTES", path.stat().st_size - 1)
        with pytest.raises(ValueError, match="size limit"):
            check(case, videos)
    link = path.with_name("extra.mp4")
    link.hardlink_to(path)
    with pytest.raises(ValueError, match="unlinked"):
        check(case, videos)
    link.unlink()
    path.unlink()
    with pytest.raises(ValueError, match="unable to read") as error:
        check(case, videos)
    assert "private" not in str(error.value)


@pytest.mark.skipif(os.name == "nt", reason="Windows symlinks require optional privileges")
def test_reject_linked_video_and_parent(mp4_case):
    case, videos = mp4_case
    key, path = next(iter(videos.items()))
    link = path.with_name("alias.mp4")
    link.symlink_to(path)
    parent = path.with_name("alias-dir")
    parent.symlink_to(path.parent, target_is_directory=True)
    for target in (link, parent / path.name):
        with pytest.raises(ValueError, match="links"):
            check(case, {**videos, key: target})


def test_reject_video_change_during_remaining_window_checks(mp4_case, monkeypatch):
    case, videos = mp4_case
    original = holdout._validated_manifest
    calls = 0

    def validate(root):
        nonlocal calls
        calls += 1
        if calls == 3:
            with next(iter(videos.values())).open("ab") as stream:
                stream.write(b"changed")
        return original(root)

    monkeypatch.setattr(holdout, "_validated_manifest", validate)
    with pytest.raises(ValueError, match="MP4 input changed"):
        check(case, videos)


def test_cli_requires_one_binding_per_source_and_hides_private_paths(mp4_case):
    case, videos = mp4_case
    command = [
        sys.executable,
        "-m",
        "maple_vision.recording_holdout",
        str(case[2]),
        "--plan-sha256",
        freeze(case),
    ]
    for key, root in case[1].items():
        command.extend(["--window", key, str(root)])
    for key, path in videos.items():
        command.extend(["--video", key, str(path)])
    env = dict(os.environ, PYTHONPATH=str(Path(holdout.__file__).resolve().parents[1]))
    result = subprocess.run(command, env=env, capture_output=True, check=True)
    assert json.loads(result.stdout) == check(case, videos)
    assert b"private" not in result.stdout
    for invalid in (command + command[-3:], command[:-1] + ["private-missing.mp4"]):
        failed = subprocess.run(invalid, env=env, capture_output=True)
        assert failed.returncode == 2 and not failed.stdout
        assert b"private" not in failed.stderr


def test_video_snapshot_matches_descriptor_and_rejects_replacement(tmp_path):
    # A header-only authored byte fixture exercises file identity, not decoding.
    path = tmp_path / "recording.mp4"
    raw = b"\x00\x00\x00\x10ftypisom0000"
    path.write_bytes(raw)
    snapshot = holdout._video_snapshot(path)
    with path.open("rb") as stream:
        assert holdout._descriptor_identity(stream.fileno()) == snapshot
    assert holdout._verify_video(path, sha(raw), snapshot) == len(raw)

    replacement = tmp_path / "replacement.mp4"
    replacement.write_bytes(raw)
    os.utime(replacement, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns))
    replacement.replace(path)
    with pytest.raises(ValueError, match="changed before reading"):
        holdout._verify_video(path, sha(raw), snapshot)
