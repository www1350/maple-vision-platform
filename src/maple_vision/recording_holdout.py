"""Audit frozen recording splits against normalized frames, without scoring or inference."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .catalog import canonical_json, strict_json
from .local_files import read_regular
from .recordings import MAX_VIDEO_BYTES, _valid_hash, _validated_manifest

# reports/recording-collections/2026-11-30-semantic-counterexamples/assignment.json
_DEVELOPMENT_SOURCES = frozenset(
    {
        "274efc91aa9bb0d63d0c3546bc2ef1810189ccabe9bb217a7f22ef6e9c901d8f",
        "dd4ccde5c8c05bcfda4823c8b4b818b52b35e56e000694ecdefde90dccc33040",
    }
)
_MAX_PLAN = 128 * 1024
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_FIELDS = {"window_id", "capture_session", "scene_group"}
_HASHES = {"source_sha256", "manifest_file_sha256"}
_SPLITS = ("train", "val", "test")


def _plan(raw: bytes) -> dict[str, Any]:
    plan = strict_json(raw.decode("utf-8"))
    if (
        not isinstance(plan, dict)
        or set(plan) != {"schema_version", "kind", "domain", "windows"}
        or type(plan["schema_version"]) is not int
        or plan["schema_version"] != 1
        or plan["kind"] != "recording_holdout_plan"
        or plan["domain"] not in ("authored_fixture", "game_recording")
        or not isinstance(plan["windows"], list)
        or not 2 <= len(plan["windows"]) <= 32
    ):
        raise ValueError("invalid recording holdout plan")
    names: set[str] = set()
    splits: set[str] = set()
    for row in plan["windows"]:
        if (
            not isinstance(row, dict)
            or set(row) != _FIELDS | _HASHES | {"split", "development_exposed"}
            or any(not isinstance(row[k], str) or not _ID.fullmatch(row[k]) for k in _FIELDS)
            or any(not _valid_hash(row[k]) for k in _HASHES)
            or row["split"] not in _SPLITS
            or type(row["development_exposed"]) is not bool
            or row["window_id"] in names
        ):
            raise ValueError("invalid or duplicate holdout window")
        if row["split"] == "test" and (
            row["development_exposed"] or row["source_sha256"] in _DEVELOPMENT_SOURCES
        ):
            raise ValueError(f"development-exposed test source at {row['window_id']}")
        names.add(row["window_id"])
        splits.add(row["split"])
    if "test" not in splits or len(splits) < 2:
        raise ValueError("holdout requires test and at least one train or val window")
    return plan


def _window(path: Path, row: dict[str, Any]) -> dict[str, Any]:
    file = path / "manifest.json"
    raw = read_regular(file, 16 * 1024 * 1024, "recording manifest")
    if hashlib.sha256(raw).hexdigest() != row["manifest_file_sha256"]:
        raise ValueError(f"unexpected manifest bytes at {row['window_id']}")
    manifest = _validated_manifest(path)  # Includes every actual PNG and its decoded RGB.
    if (
        manifest["source_sha256"] != row["source_sha256"]
        or canonical_json(strict_json(raw.decode("utf-8"))) != canonical_json(manifest)
        or read_regular(file, 16 * 1024 * 1024, "recording manifest") != raw
    ):
        raise ValueError(f"source or manifest changed at {row['window_id']}")
    return manifest


def _video_identity(info: os.stat_result) -> tuple[int, ...]:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or not 12 <= info.st_size <= MAX_VIDEO_BYTES
    ):
        raise ValueError("expected an unlinked regular MP4 within the video size limit")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _video_flags() -> int:
    return (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )


def _descriptor_identity(descriptor: int) -> tuple[int, ...]:
    if sys.platform != "win32":
        return _video_identity(os.fstat(descriptor))

    # Windows path stat and CRT fstat need not report the same identity fields.
    # Use the same native handle information for both snapshots and hashing.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class FileInformation(ctypes.Structure):
        _fields_ = [
            ("attributes", wintypes.DWORD),
            ("creation", wintypes.FILETIME),
            ("access", wintypes.FILETIME),
            ("write", wintypes.FILETIME),
            ("volume", wintypes.DWORD),
            ("size_high", wintypes.DWORD),
            ("size_low", wintypes.DWORD),
            ("links", wintypes.DWORD),
            ("index_high", wintypes.DWORD),
            ("index_low", wintypes.DWORD),
        ]

    query = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandle
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(FileInformation)]
    query.restype = wintypes.BOOL
    info = FileInformation()
    if not query(msvcrt.get_osfhandle(descriptor), ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    size = (info.size_high << 32) | info.size_low
    index = (info.index_high << 32) | info.index_low
    if (
        not stat.S_ISREG(os.fstat(descriptor).st_mode)
        or info.attributes & 0x410  # DIRECTORY or REPARSE_POINT
        or info.links != 1
        or not index
        or not 12 <= size <= MAX_VIDEO_BYTES
    ):
        raise ValueError("expected an unlinked regular MP4 within the video size limit")
    return (
        info.volume,
        index,
        size,
        (info.write.dwHighDateTime << 32) | info.write.dwLowDateTime,
        (info.creation.dwHighDateTime << 32) | info.creation.dwLowDateTime,
    )


def _video_snapshot(path: Path) -> tuple[int, ...]:
    absolute = path.absolute()
    if absolute.suffix.lower() != ".mp4" or any(
        part.is_symlink() or part.is_junction() for part in (absolute, *absolute.parents)
    ):
        raise ValueError("MP4 bindings cannot use links or junctions")
    if sys.platform != "win32":
        return _video_identity(absolute.lstat())
    before = _video_identity(absolute.lstat())
    descriptor = os.open(absolute, _video_flags())
    try:
        stamp = _descriptor_identity(descriptor)
        if _video_identity(absolute.lstat()) != before or any(
            part.is_symlink() or part.is_junction() for part in (absolute, *absolute.parents)
        ):
            raise ValueError("MP4 input changed before reading")
        return stamp
    finally:
        os.close(descriptor)


def _verify_video(path: Path, expected: str, before: tuple[int, ...]) -> int:
    """Hash one bounded descriptor. No demuxing or frame decoding."""
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, _video_flags()), "rb") as stream:
        if _descriptor_identity(stream.fileno()) != before:
            raise ValueError("MP4 input changed before reading")
        size = before[2]
        remaining = size
        while remaining:
            block = stream.read(min(1024 * 1024, remaining))
            if not block:
                raise ValueError("MP4 truncated during verification")
            if remaining == size and block[4:8] != b"ftyp":
                raise ValueError("invalid MP4 header")
            digest.update(block)
            remaining -= len(block)
        if stream.read(1) or _descriptor_identity(stream.fileno()) != before:
            raise ValueError("MP4 input changed while reading")
    if _video_snapshot(path) != before or digest.hexdigest() != expected:
        raise ValueError("MP4 source SHA-256 mismatch or file changed")
    return size


def preflight_recording_holdout(
    plan: Path,
    recordings: Mapping[str, Path],
    *,
    plan_sha256: str,
    videos: Mapping[str, Path] | None = None,
) -> dict[str, Any]:
    """Return a path-free overlap audit for exactly the supplied frozen inventory."""
    raw = read_regular(plan, _MAX_PLAN, "holdout plan")
    if hashlib.sha256(raw).hexdigest() != plan_sha256:
        raise ValueError("unexpected holdout plan SHA-256")
    document = _plan(raw)
    rows = document["windows"]
    roots = dict(recordings)
    if set(roots) != {row["window_id"] for row in rows}:
        raise ValueError("recording bindings must match the frozen window IDs")

    owners: dict[tuple[str, str], tuple[str, str]] = {}
    sessions: dict[str, str] = {}
    physical: set[tuple[str, int]] = set()
    windows = []

    def register(kind: str, key: str, split: str, name: str) -> None:
        prior, first = owners.setdefault((kind, key), (split, name))
        if prior != split:
            raise ValueError(f"{kind} crosses splits between {first} and {name}")

    for row in rows:
        name, split, source = row["window_id"], row["split"], row["source_sha256"]
        for key in ("source_sha256", "capture_session", "scene_group"):
            register(key, row[key], split, name)
        if sessions.setdefault(source, row["capture_session"]) != row["capture_session"]:
            raise ValueError(f"conflicting capture sessions for one source at {name}")
        manifest = _window(roots[name], row)
        if document["domain"] == "game_recording" and manifest["source_kind"] != "mp4":
            raise ValueError("game recordings require an original MP4 file identity")
        start = manifest.get("source_start_frame", 0)
        for frame in manifest["frames"]:
            identity = (source, start + frame["sequence"])
            if identity in physical:
                raise ValueError(f"duplicate physical source frame at {name}")
            physical.add(identity)
            rgb = f"{manifest['width']}x{manifest['height']}:{frame['rgb_sha256']}"
            register("exact RGB", rgb, split, name)
        windows.append(
            {
                **row,
                "session_id": manifest["session_id"],
                "source_hash_basis": manifest["source_hash_basis"],
                "source_start_frame": start,
                "frame_count": manifest["frame_count"],
            }
        )

    # Bind one file per distinct MP4, even when several windows reference it.
    sources = {w["source_sha256"] for w in windows if w["source_hash_basis"] == "mp4_file"}
    files = dict(videos) if videos is not None else {}
    if (document["domain"] == "game_recording" or videos is not None) and set(files) != sources:
        raise ValueError("video bindings must match all distinct MP4 sources")
    try:
        snapshots = {key: _video_snapshot(path) for key, path in files.items()}
        if len({stamp[:2] for stamp in snapshots.values()}) != len(files):
            raise ValueError("duplicate MP4 file binding")
        verified = [
            {"source_sha256": key, "bytes": _verify_video(files[key], key, snapshots[key])}
            for key in sorted(files)
        ]
    except OSError:
        raise ValueError("unable to read a bound MP4 source") from None

    # Catch changes to earlier inputs during validation of subsequent windows.
    for row in rows:
        _window(roots[row["window_id"]], row)
    try:
        if any(_video_snapshot(path) != snapshots[key] for key, path in files.items()):
            raise ValueError("MP4 input changed during preflight")
    except OSError:
        raise ValueError("bound MP4 no longer available") from None
    if read_regular(plan, _MAX_PLAN, "holdout plan") != raw:
        raise ValueError("holdout plan changed during preflight")

    counts = {}
    for split in _SPLITS:
        group = [window for window in windows if window["split"] == split]
        counts[split] = {
            "windows": len(group),
            "sources": len({w["source_sha256"] for w in group}),
            "capture_sessions": len({w["capture_session"] for w in group}),
            "scene_groups": len({w["scene_group"] for w in group}),
            "frames": sum(w["frame_count"] for w in group),
        }
    return {
        "schema_version": 1,
        "kind": "recording_holdout_preflight",
        "domain": document["domain"],
        "plan_sha256": plan_sha256,
        "windows": windows,
        "counts": counts,
        "known_development_sources": sorted(_DEVELOPMENT_SOURCES),
        "declared_split_checks_passed": True,
        "source_videos_reverified": bool(verified),
        "verified_video_hashes": verified,
        "video_pixels_compared_to_import": False,
        "near_duplicates_checked": False,
        "independent_holdout_claimed": False,
        "new_model_calls": 0,
        "read_only": True,
        "action_execution": "none",
        "ready_for_user_acceptance": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--window", nargs=2, action="append", required=True, metavar=("ID", "DIR"))
    parser.add_argument("--video", nargs=2, action="append", metavar=("SHA256", "FILE"))
    args = parser.parse_args()
    roots = {name: Path(path) for name, path in args.window}
    if len(roots) != len(args.window):
        parser.error("duplicate window binding")
    videos = None
    if args.video:
        videos = {key: Path(path) for key, path in args.video}
        if len(videos) != len(args.video):
            parser.error("duplicate video binding")
    try:
        report = preflight_recording_holdout(
            args.plan, roots, plan_sha256=args.plan_sha256, videos=videos
        )
    except OSError:
        parser.error("unable to read a local preflight input")
    except ValueError as error:
        parser.error(str(error))
    print(canonical_json(report))


if __name__ == "__main__":
    main()
