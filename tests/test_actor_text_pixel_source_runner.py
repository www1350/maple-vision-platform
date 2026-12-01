"""Authored one-run boundary tests for the frozen pixel/source investigation."""

from __future__ import annotations

import importlib.util
import io
import json
import shutil
import subprocess
import zipfile
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import av
import pytest
from PIL import Image, ImageOps

REPOSITORY = Path(__file__).resolve().parents[1]
RUNNER_PATH = REPOSITORY / "scripts/audit_actor_text_pixel_sources.py"
SPEC = importlib.util.spec_from_file_location("authored_pixel_source_runner", RUNNER_PATH)
assert SPEC is not None and SPEC.loader is not None
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


def sha(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def encoded(value: object) -> bytes:
    return (
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        + "\n"
    ).encode()


def make_video(path: Path) -> list[bytes]:
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("mpeg4", rate=25)
        stream.width = 16
        stream.height = 16
        stream.pix_fmt = "yuv420p"
        for index in range(8):
            image = Image.new("RGB", (16, 16), (index * 20, 40 + index, 100 - index))
            frame = av.VideoFrame.from_image(image)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    result = []
    with av.open(str(path), mode="r") as container:
        for frame in container.decode(container.streams.video[0]):
            result.append(frame.to_image().convert("RGB").tobytes())
    assert len(result) == 8
    return result


def transform(rgb: bytes, box: list[int]) -> tuple[str, str]:
    image = Image.frombytes("RGB", (16, 16), rgb)
    crop = image.crop(tuple(box))
    raw = crop.tobytes()
    scaled = crop.resize((crop.width * 4, crop.height * 4), Image.Resampling.NEAREST)
    processed = ImageOps.expand(ImageOps.invert(scaled), border=10, fill=(255, 255, 255))
    stream = io.BytesIO()
    processed.save(stream, format="PNG")
    return sha(raw), sha(stream.getvalue())


def build_case(tmp_path: Path):
    case = SimpleNamespace(
        source_root=tmp_path / "authored-source",
        package_path=tmp_path / "parent-private.zip",
        video_path=tmp_path / "authorized.mp4",
        freeze_path=tmp_path / "implementation-freeze.json",
        output_dir=tmp_path / "result",
        claim_path=tmp_path / "run-claim.json",
    )
    case.source_root.mkdir()
    frames = make_video(case.video_path)
    video_sha = sha(case.video_path.read_bytes())
    protocol = json.loads((REPOSITORY / runner.PROTOCOL).read_text())
    protocol["authorized_sources"] = [{"source_id": "authored", "sha256": video_sha}]
    frame_rows = []
    records = []
    for index, rgb in enumerate(frames):
        frame_rows.append(
            {
                "frame_index": index,
                "group": "private-authored-group",
                "source_sequence": index,
                "primary_crop_count": 0,
                "oracle_crop_count": 0,
                "source_context": {
                    "schema_version": 1,
                    "source_id": "private-authored-source",
                    "source_sha256": video_sha,
                    "manifest_sha256": "a" * 64,
                    "source_sequence": index,
                    "timestamp_ms": index * 40,
                    "frame_width": 16,
                    "frame_height": 16,
                    "frame_rgb_sha256": sha(rgb),
                    "observation_sha256": "b" * 64,
                },
                "source_pixels_verified": False,
                "manual_region_coverage": [],
            }
        )
    for index in range(56):
        channel = "primary" if index < 10 else "oracle"
        ordinal = index if channel == "primary" else index - 10
        box = [2, 2, 10, 10]
        crop, png = transform(frames[index % 8], box)
        records.append(
            {
                "record_id": f"{channel}-{ordinal:04d}",
                "channel": channel,
                "frame_index": index % 8,
                "caption_index": index,
                "caption_order": index,
                "native_id": index,
                "native_association_basis": "frozen_producer_caption_order",
                "equivalent_byte_native_ids_in_frame": [index],
                "historical_parser_status": "success",
                "native_process_completed": True,
                "crop_bbox": box,
                "crop_rgb_sha256": crop,
                "processed_png_sha256": png,
                "raw_tsv_sha256": "c" * 64,
                "pixel_hashes_are_archived_claims_only": True,
                "geometry": {
                    "schema_valid": True,
                    "rows": [{"level": 5, "processed_bbox": [10, 10, 20, 20]}],
                },
            }
        )
    for frame_row in frame_rows:
        frame_index = frame_row["frame_index"]
        frame_row["primary_crop_count"] = sum(
            record["frame_index"] == frame_index and record["channel"] == "primary"
            for record in records
        )
        frame_row["oracle_crop_count"] = sum(
            record["frame_index"] == frame_index and record["channel"] == "oracle"
            for record in records
        )
    summary = {"schema_version": 1, "private": "must-not-enter-public-result"}
    diagnostic = {
        "schema_version": 1,
        "frames": frame_rows,
        "records": records,
        "duplicate_inputs": [],
        "sealed_file_inventory": {},
        "public_summary": summary,
    }
    diagnostic_raw, summary_raw = encoded(diagnostic), encoded(summary)
    parent_receipt = {
        "outputs": {
            "private-diagnostic.json": {
                "sha256": sha(diagnostic_raw),
                "bytes": len(diagnostic_raw),
            },
            "public-summary.json": {"sha256": sha(summary_raw), "bytes": len(summary_raw)},
        }
    }
    receipt_raw = encoded(parent_receipt)
    with zipfile.ZipFile(case.package_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("private-diagnostic.json", diagnostic_raw)
        archive.writestr("public-summary.json", summary_raw)
        archive.writestr("execution-receipt.json", receipt_raw)
    package_raw = case.package_path.read_bytes()
    protocol["parent_scope"]["private_package"] = {
        "sha256": sha(package_raw),
        "bytes": len(package_raw),
    }
    protocol["parent_scope"]["execution_receipt_sha256"] = sha(receipt_raw)
    protocol["parent_scope"]["public_summary_sha256"] = sha(summary_raw)
    for name in runner.FROZEN_FILES:
        destination = case.source_root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((REPOSITORY / name).read_bytes())
    (case.source_root / runner.PROTOCOL).write_bytes(encoded(protocol))
    rebind(case)
    return case


def rebind(case) -> dict:
    source_hashes = {
        name: sha((case.source_root / name).read_bytes()) for name in runner.FROZEN_FILES
    }
    freeze = {
        "schema_version": 1,
        "kind": "actor_text_pixel_source_implementation_freeze",
        "independent_review_completed": True,
        "authored_tests_passed": True,
        "remotely_published": True,
        "implementation_commit": "a" * 40,
        "implementation_tree": "b" * 40,
        "protocol_local_registration_commit": "c" * 40,
        "protocol_remote_commit": "d" * 40,
        "protocol_tree": "e" * 40,
        "protocol_sha256": source_hashes[runner.PROTOCOL],
        "source_files_sha256": source_hashes,
        "parent_private_package": {
            "path": str(case.package_path),
            "sha256": sha(case.package_path.read_bytes()),
            "bytes": case.package_path.stat().st_size,
        },
        "authorized_source_files": [
            {
                "path": str(case.video_path),
                "sha256": sha(case.video_path.read_bytes()),
                "bytes": case.video_path.stat().st_size,
            }
        ],
        "output_directory": str(case.output_dir),
        "run_claim_path": str(case.claim_path),
    }
    case.freeze_path.write_bytes(encoded(freeze))
    return freeze


def run(case, **changes):
    arguments = {
        "source_root": case.source_root,
        "package_path": case.package_path,
        "source_paths": [case.video_path],
        "freeze_path": case.freeze_path,
        "output_dir": case.output_dir,
    }
    arguments.update(changes)
    return runner.run_pixel_audit(**arguments)


def snapshot(paths):
    return {
        path: (path.read_bytes(), path.stat().st_ino, path.stat().st_size, path.stat().st_mtime_ns)
        for path in paths
    }


def test_success_is_create_only_and_binds_frozen_inputs(tmp_path):
    case = build_case(tmp_path)
    originals = snapshot(
        [case.package_path, case.video_path, case.freeze_path]
        + [case.source_root / name for name in runner.FROZEN_FILES]
    )
    receipt = run(case)
    assert receipt["status"] == "complete_match"
    assert receipt["actual_private_executions"] == 1
    assert receipt["runtime_guard_blocked_operations"] == 0
    assert receipt["diagnostic_calls"] and set(receipt["diagnostic_calls"].values()) == {0}
    assert receipt["overlay_count"] == 56
    assert len(list((case.output_dir / "overlays").glob("*.png"))) == 56
    assert (
        json.loads((case.output_dir / "public-summary.json").read_bytes())[
            "ready_for_user_acceptance"
        ]
        is False
    )
    assert (
        b"must-not-enter-public-result"
        not in (case.output_dir / "public-summary.json").read_bytes()
    )
    assert case.claim_path.is_file()
    assert snapshot(originals) == originals


def test_repeat_is_blocked_even_if_output_is_removed(tmp_path):
    case = build_case(tmp_path)
    run(case)
    claim = snapshot([case.claim_path])
    shutil.rmtree(case.output_dir)
    with pytest.raises(FileExistsError):
        run(case)
    assert snapshot(claim) == claim


def test_saved_claim_discrepancy_is_completed_without_retry(tmp_path):
    case = build_case(tmp_path)
    with zipfile.ZipFile(case.package_path) as archive:
        diagnostic = json.loads(archive.read("private-diagnostic.json"))
        summary_raw = archive.read("public-summary.json")
    diagnostic["records"][0]["processed_png_sha256"] = "0" * 64
    diagnostic_raw = encoded(diagnostic)
    receipt = {
        "outputs": {
            "private-diagnostic.json": {
                "sha256": sha(diagnostic_raw),
                "bytes": len(diagnostic_raw),
            },
            "public-summary.json": {"sha256": sha(summary_raw), "bytes": len(summary_raw)},
        }
    }
    receipt_raw = encoded(receipt)
    with zipfile.ZipFile(case.package_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("private-diagnostic.json", diagnostic_raw)
        archive.writestr("public-summary.json", summary_raw)
        archive.writestr("execution-receipt.json", receipt_raw)
    protocol_path = case.source_root / runner.PROTOCOL
    protocol = json.loads(protocol_path.read_bytes())
    protocol["parent_scope"]["private_package"] = {
        "sha256": sha(case.package_path.read_bytes()),
        "bytes": case.package_path.stat().st_size,
    }
    protocol["parent_scope"]["execution_receipt_sha256"] = sha(receipt_raw)
    protocol_path.write_bytes(encoded(protocol))
    rebind(case)
    result = run(case)
    assert result["status"] == "complete_discrepancy"
    assert (
        json.loads((case.output_dir / "public-summary.json").read_bytes())[
            "saved_claim_mismatches"
        ]["processed_png"]
        == 1
    )
    assert not (case.output_dir / "failure-receipt.json").exists()


def test_source_change_after_freeze_is_rejected_before_claim(tmp_path):
    case = build_case(tmp_path)
    case.video_path.write_bytes(case.video_path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="authorized source files differ"):
        run(case)
    assert not case.claim_path.exists() and not case.output_dir.exists()


def test_frozen_source_drift_is_rejected_before_claim(tmp_path):
    case = build_case(tmp_path)
    (case.source_root / runner.READER).write_bytes(
        (case.source_root / runner.READER).read_bytes() + b"\n# changed\n"
    )
    with pytest.raises(ValueError, match="source differs"):
        run(case)
    assert not case.claim_path.exists() and not case.output_dir.exists()


def test_blocked_result_preserves_generic_reason_without_private_exception(tmp_path):
    case = build_case(tmp_path)
    protocol_path = case.source_root / runner.PROTOCOL
    protocol = json.loads(protocol_path.read_bytes())
    protocol["authorized_sources"][0]["sha256"] = "0" * 64
    protocol_path.write_bytes(encoded(protocol))
    rebind(case)
    with pytest.raises(runner.PixelAuditRunFailure):
        run(case)
    receipt = json.loads((case.output_dir / "failure-receipt.json").read_bytes())
    assert receipt["status"] == "blocked_and_stopped"
    assert receipt["failure_reason"] == "unexpected_source_file"
    assert receipt["automatic_retry_authorized"] is False
    assert receipt["private_exception_text_exported"] is False
    assert b"private-authored-source" not in (case.output_dir / "failure-receipt.json").read_bytes()


def test_windows_identity_ignores_read_touched_ctime_only():
    before = SimpleNamespace(st_dev=1, st_ino=2, st_size=3, st_mtime_ns=4, st_ctime_ns=5)
    after = SimpleNamespace(st_dev=1, st_ino=2, st_size=3, st_mtime_ns=4, st_ctime_ns=6)
    assert runner._identity(before, platform="nt") == runner._identity(after, platform="nt")
    assert runner._identity(before, platform="posix") != runner._identity(after, platform="posix")


def test_pillow_plugin_registration_precedes_guard_but_real_spawn_stays_blocked(
    tmp_path, monkeypatch
):
    case = build_case(tmp_path)
    state = {"guard_active": False, "preinit_guard_states": []}
    original_enter = runner._PassiveGuard.__enter__
    original_exit = runner._PassiveGuard.__exit__
    original_preinit = runner.Image.preinit

    def enter(guard):
        state["guard_active"] = True
        return original_enter(guard)

    def exit_guard(guard, *args):
        state["guard_active"] = False
        return original_exit(guard, *args)

    def preinit():
        state["preinit_guard_states"].append(state["guard_active"])
        return original_preinit()

    monkeypatch.setattr(runner._PassiveGuard, "__enter__", enter)
    monkeypatch.setattr(runner._PassiveGuard, "__exit__", exit_guard)
    monkeypatch.setattr(runner.Image, "preinit", preinit)
    assert run(case)["status"] == "complete_match"
    assert state["guard_active"] is False
    assert state["preinit_guard_states"]
    assert state["preinit_guard_states"][0] is False

    guard = runner._PassiveGuard()
    with guard, pytest.raises(RuntimeError, match="operation blocked"):
        subprocess.run(["never-executed"], check=False)
    assert guard.blocked == 1
