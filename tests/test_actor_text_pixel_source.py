"""Authored-pixel tests for the passive saved text source contract."""

from __future__ import annotations

import io
import json
import zipfile
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageOps

from maple_vision import actor_text_pixel_source as pixel

PRIVATE_SENTINEL = "private-source-name-never-public"


def digest(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def encoded(value: object) -> bytes:
    return pixel.canonical_json_bytes(value)


def transformed(frame: pixel.DecodedFrame, box: list[int]) -> tuple[str, str]:
    left, top, right, bottom = box
    raw = b"".join(
        frame.rgb[(y * frame.width + left) * 3 : (y * frame.width + right) * 3]
        for y in range(top, bottom)
    )
    crop = Image.frombytes("RGB", (right - left, bottom - top), raw)
    scaled = crop.resize((crop.width * 4, crop.height * 4), Image.Resampling.NEAREST)
    processed = ImageOps.expand(ImageOps.invert(scaled), border=10, fill=(255, 255, 255))
    stream = io.BytesIO()
    processed.save(stream, format="PNG")
    return digest(raw), digest(stream.getvalue())


def authored(tmp_path: Path):
    source_raw = [b"authored video one", b"authored video two"]
    source_paths = []
    source_digests = []
    for number, raw in enumerate(source_raw):
        path = tmp_path / f"source-{number}.mp4"
        path.write_bytes(raw)
        source_paths.append(path)
        source_digests.append(digest(raw))
    frames = {}
    rows = []
    for index in range(8):
        rgb = bytes(
            channel
            for y in range(12)
            for x in range(16)
            for channel in ((x + index) % 256, (y * 3 + index) % 256, 91)
        )
        frame = pixel.DecodedFrame(index, 16, 12, rgb)
        source = source_digests[index // 4]
        frames[(source, index)] = frame
        rows.append(
            {
                "frame_index": index,
                "group": PRIVATE_SENTINEL,
                "source_sequence": index,
                "primary_crop_count": 0,
                "oracle_crop_count": 0,
                "source_context": {
                    "schema_version": 1,
                    "source_id": PRIVATE_SENTINEL,
                    "source_sha256": source,
                    "manifest_sha256": "a" * 64,
                    "source_sequence": index,
                    "timestamp_ms": index * 40,
                    "frame_width": 16,
                    "frame_height": 12,
                    "frame_rgb_sha256": digest(rgb),
                    "observation_sha256": "b" * 64,
                },
                "source_pixels_verified": False,
                "manual_region_coverage": [],
            }
        )
    records = []
    for index in range(56):
        channel = "primary" if index < 10 else "oracle"
        ordinal = index if channel == "primary" else index - 10
        frame_index = index % 8
        box = [1 + index % 2, 2, 7 + index % 2, 8]
        crop_hash, png_hash = transformed(
            frames[(source_digests[frame_index // 4], frame_index)], box
        )
        records.append(
            {
                "record_id": f"{channel}-{ordinal:04d}",
                "channel": channel,
                "frame_index": frame_index,
                "caption_index": index,
                "caption_order": index,
                "native_id": index,
                "native_association_basis": "frozen_producer_caption_order",
                "equivalent_byte_native_ids_in_frame": [index],
                "historical_parser_status": "success",
                "native_process_completed": True,
                "crop_bbox": box,
                "crop_rgb_sha256": crop_hash,
                "processed_png_sha256": png_hash,
                "raw_tsv_sha256": "c" * 64,
                "pixel_hashes_are_archived_claims_only": True,
                "geometry": {
                    "schema_valid": True,
                    "rows": [
                        {"level": 4, "processed_bbox": [10, 10, 18, 18]},
                        {"level": 5, "processed_bbox": [12, 12, 16, 16]},
                    ],
                },
            }
        )
    for frame_row in rows:
        frame_index = frame_row["frame_index"]
        frame_row["primary_crop_count"] = sum(
            record["frame_index"] == frame_index and record["channel"] == "primary"
            for record in records
        )
        frame_row["oracle_crop_count"] = sum(
            record["frame_index"] == frame_index and record["channel"] == "oracle"
            for record in records
        )
    diagnostic = {
        "schema_version": 1,
        "frames": rows,
        "records": records,
        "duplicate_inputs": [],
        "sealed_file_inventory": {},
        "public_summary": {"scope": PRIVATE_SENTINEL, "schema_version": 1},
    }
    protocol = json.loads(
        (
            Path(__file__).parents[1] / "engineering/actor-text-pixel-source-contract-v1.json"
        ).read_text()
    )
    protocol["authorized_sources"] = [
        {"source_id": f"authored-{index}", "sha256": value}
        for index, value in enumerate(source_digests)
    ]

    calls = []

    def loader(path: Path, sequences: set[int]):
        calls.append((path, set(sequences)))
        source = digest(path.read_bytes())
        return {sequence: frames[(source, sequence)] for sequence in sequences}

    return SimpleNamespace(
        protocol=protocol,
        diagnostic=diagnostic,
        sources=dict(zip(source_digests, source_paths, strict=True)),
        source_digests=source_digests,
        frames=frames,
        loader=loader,
        calls=calls,
    )


def run(case, *, protocol=None, diagnostic=None, sources=None, loader=None):
    return pixel.audit_actor_text_pixel_sources(
        encoded(case.diagnostic if diagnostic is None else diagnostic),
        encoded(case.protocol if protocol is None else protocol),
        case.sources if sources is None else sources,
        frame_loader=case.loader if loader is None else loader,
    )


def test_complete_match_binds_every_fixed_frame_crop_and_overlay(tmp_path):
    case = authored(tmp_path)
    result = run(case)
    public = result["public_summary"]
    assert public["status"] == "complete_match"
    assert public["frame_count"] == 8
    assert public["crop_records"] == {"primary": 10, "oracle": 46}
    assert public["saved_claim_matches"] == {"crop_rgb": 56, "processed_png": 56}
    assert public["saved_claim_mismatches"] == {"crop_rgb": 0, "processed_png": 0}
    assert public["diagnostic_calls"] and set(public["diagnostic_calls"].values()) == {0}
    assert public["source_pixels_verified"] is True
    for claim in (
        "text_accuracy_measured",
        "owner_identity_verified",
        "actionable",
        "real_client_result",
        "ready_for_user_acceptance",
    ):
        assert public[claim] is False
    assert len(result["overlays"]) == 56
    assert all(name.endswith(".png") for name in result["overlays"])
    assert len(result["private_diagnostic"]["records"]) == 56
    assert PRIVATE_SENTINEL.encode() not in encoded(public)
    assert PRIVATE_SENTINEL.encode() not in b"".join(result["overlays"].values())
    assert sorted(len(selection) for _, selection in case.calls) == [4, 4]


@pytest.mark.parametrize("claim", ["crop_rgb_sha256", "processed_png_sha256"])
def test_saved_pixel_claim_difference_is_final_discrepancy_not_repair(tmp_path, claim):
    case = authored(tmp_path)
    diagnostic = deepcopy(case.diagnostic)
    diagnostic["records"][3][claim] = "0" * 64
    result = run(case, diagnostic=diagnostic)
    key = "crop_rgb" if claim.startswith("crop") else "processed_png"
    assert result["public_summary"]["status"] == "complete_discrepancy"
    assert result["public_summary"]["saved_claim_mismatches"][key] == 1
    assert result["private_diagnostic"]["records"][3][key + "_matches"] is False


@pytest.mark.parametrize(
    "mutation,code",
    [
        (lambda case, doc: doc["frames"].pop(), "fixed_inventory_mismatch"),
        (lambda case, doc: doc["records"].pop(), "fixed_inventory_mismatch"),
        (lambda case, doc: doc["frames"][0].update(frame_index=1), "invalid_parent_frame_index"),
        (
            lambda case, doc: doc["frames"][0]["source_context"].update(source_sha256="0" * 64),
            "unauthorized_source_digest",
        ),
        (
            lambda case, doc: doc["frames"][0]["source_context"].update(source_sequence=9),
            "source_sequence_binding_mismatch",
        ),
        (lambda case, doc: doc["records"][0].update(crop_bbox=[0, 0, 99, 2]), "crop_out_of_bounds"),
        (
            lambda case, doc: doc["records"][1].update(record_id="primary-0000"),
            "duplicate_parent_record_id",
        ),
        (
            lambda case, doc: doc["records"][0]["geometry"]["rows"][0].update(
                processed_bbox=[0, 0, 999, 1]
            ),
            "saved_processed_bbox_out_of_bounds",
        ),
        (
            lambda case, doc: doc["frames"][0].update(primary_crop_count=99),
            "frame_crop_inventory_mismatch",
        ),
    ],
)
def test_fixed_inventory_and_geometry_fail_closed(tmp_path, mutation, code):
    case = authored(tmp_path)
    diagnostic = deepcopy(case.diagnostic)
    mutation(case, diagnostic)
    with pytest.raises(pixel.PixelSourceBlocked, match=code):
        run(case, diagnostic=diagnostic)


def test_missing_frame_is_not_replaced_by_an_adjacent_frame(tmp_path):
    case = authored(tmp_path)

    def incomplete(path, sequences):
        selected = case.loader(path, sequences)
        selected.pop(max(selected))
        adjacent = max(sequences) + 1
        selected[adjacent] = pixel.DecodedFrame(adjacent, 16, 12, b"\0" * (16 * 12 * 3))
        return selected

    with pytest.raises(pixel.PixelSourceBlocked, match="decoder_selection_mismatch"):
        run(case, loader=incomplete)


def test_source_hash_and_frame_rgb_are_checked_before_claim_comparison(tmp_path):
    case = authored(tmp_path)
    case.sources[case.source_digests[0]].write_bytes(b"changed")
    with pytest.raises(pixel.PixelSourceBlocked, match="source_file_binding_mismatch"):
        run(case)
    case = authored(tmp_path)
    diagnostic = deepcopy(case.diagnostic)
    diagnostic["frames"][0]["source_context"]["frame_rgb_sha256"] = "0" * 64
    with pytest.raises(pixel.PixelSourceBlocked, match="source_frame_binding_mismatch"):
        run(case, diagnostic=diagnostic)


def test_only_exact_required_source_digests_are_accepted(tmp_path):
    case = authored(tmp_path)
    with pytest.raises(pixel.PixelSourceBlocked, match="required_source_mapping_mismatch"):
        run(case, sources={case.source_digests[0]: case.sources[case.source_digests[0]]})
    extra = tmp_path / "extra.mp4"
    extra.write_bytes(b"extra")
    sources = {**case.sources, digest(extra.read_bytes()): extra}
    with pytest.raises(pixel.PixelSourceBlocked, match="unexpected_source_file"):
        run(case, sources=sources)


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("decoded_distinct_frames_max", 7, "parent_frame_budget"),
        ("classified_crop_records_max", 55, "parent_record_budget"),
        ("private_overlays_max", 55, "overlay_budget"),
        ("public_summary_bytes_max", 100, "public_summary_budget"),
    ],
)
def test_fixed_budgets_are_enforced(tmp_path, field, value, code):
    case = authored(tmp_path)
    protocol = deepcopy(case.protocol)
    protocol["budgets"][field] = value
    with pytest.raises(pixel.PixelSourceBlocked, match=code):
        run(case, protocol=protocol)


def package_fixture(case, *, pretty_summary=False):
    diagnostic_raw = encoded(case.diagnostic)
    summary_raw = (
        (
            json.dumps(case.diagnostic["public_summary"], indent=2, ensure_ascii=False) + "\n"
        ).encode()
        if pretty_summary
        else encoded(case.diagnostic["public_summary"])
    )
    receipt = {
        "outputs": {
            "private-diagnostic.json": {
                "sha256": digest(diagnostic_raw),
                "bytes": len(diagnostic_raw),
            },
            "public-summary.json": {"sha256": digest(summary_raw), "bytes": len(summary_raw)},
        }
    }
    receipt_raw = encoded(receipt)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("private-diagnostic.json", diagnostic_raw)
        archive.writestr("public-summary.json", summary_raw)
        archive.writestr("execution-receipt.json", receipt_raw)
        archive.writestr("unrelated.json", b"{}\n")
    package = stream.getvalue()
    protocol = deepcopy(case.protocol)
    protocol["parent_scope"]["private_package"] = {
        "sha256": digest(package),
        "bytes": len(package),
    }
    protocol["parent_scope"]["execution_receipt_sha256"] = digest(receipt_raw)
    protocol["parent_scope"]["public_summary_sha256"] = digest(summary_raw)
    return package, protocol, diagnostic_raw, receipt


def test_parent_package_is_bound_by_package_receipt_summary_and_diagnostic(tmp_path):
    case = authored(tmp_path)
    package, protocol, diagnostic_raw, receipt = package_fixture(case, pretty_summary=True)
    actual, actual_receipt = pixel.load_parent_diagnostic(package, protocol)
    assert actual == diagnostic_raw
    assert actual_receipt == receipt
    changed = bytearray(package)
    changed[-1] ^= 1
    with pytest.raises(pixel.PixelSourceBlocked, match="parent_package_binding_mismatch"):
        pixel.load_parent_diagnostic(bytes(changed), protocol)


def test_parent_summary_must_match_semantically_not_merely_by_registered_hash(tmp_path):
    case = authored(tmp_path)
    diagnostic_raw = encoded(case.diagnostic)
    different_summary = encoded({"schema_version": 1, "different": True})
    receipt = {
        "outputs": {
            "private-diagnostic.json": {
                "sha256": digest(diagnostic_raw),
                "bytes": len(diagnostic_raw),
            },
            "public-summary.json": {
                "sha256": digest(different_summary),
                "bytes": len(different_summary),
            },
        }
    }
    receipt_raw = encoded(receipt)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("private.json", diagnostic_raw)
        archive.writestr("summary.json", different_summary)
        archive.writestr("receipt.json", receipt_raw)
    package = stream.getvalue()
    protocol = deepcopy(case.protocol)
    protocol["parent_scope"]["private_package"] = {
        "sha256": digest(package),
        "bytes": len(package),
    }
    protocol["parent_scope"]["execution_receipt_sha256"] = digest(receipt_raw)
    protocol["parent_scope"]["public_summary_sha256"] = digest(different_summary)
    with pytest.raises(pixel.PixelSourceBlocked, match="embedded_parent_summary_mismatch"):
        pixel.load_parent_diagnostic(package, protocol)


def test_parent_package_rejects_ambiguous_content_and_unsafe_names(tmp_path):
    case = authored(tmp_path)
    package, protocol, diagnostic_raw, _ = package_fixture(case)
    members = {}
    with zipfile.ZipFile(io.BytesIO(package)) as source:
        for entry in source.infolist():
            members[entry.filename] = source.read(entry)
    members["copy-private.json"] = diagnostic_raw
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, raw in members.items():
            archive.writestr(name, raw)
    ambiguous = stream.getvalue()
    protocol["parent_scope"]["private_package"] = {
        "sha256": digest(ambiguous),
        "bytes": len(ambiguous),
    }
    with pytest.raises(pixel.PixelSourceBlocked, match="parent_diagnostic_not_unique"):
        pixel.load_parent_diagnostic(ambiguous, protocol)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("../escape.json", b"{}")
    unsafe = stream.getvalue()
    protocol["parent_scope"]["private_package"] = {
        "sha256": digest(unsafe),
        "bytes": len(unsafe),
    }
    with pytest.raises(pixel.PixelSourceBlocked, match="unsafe_parent_package_member"):
        pixel.load_parent_diagnostic(unsafe, protocol)


def test_strict_json_rejects_duplicate_keys_and_nonfinite_values():
    with pytest.raises(pixel.PixelSourceBlocked, match="duplicate_json_key"):
        pixel.strict_json_bytes(b'{"a":1,"a":2}')
    with pytest.raises(pixel.PixelSourceBlocked, match="nonfinite_json_number"):
        pixel.strict_json_bytes(b'{"a":NaN}')


def test_exact_video_sequence_decoder_does_not_seek_or_substitute(tmp_path, monkeypatch):
    path = tmp_path / "authored.mp4"
    path.write_bytes(b"authored-container")
    decoded = []
    for index in range(6):
        image = Image.new("RGB", (3, 2), (index, index + 1, index + 2))
        decoded.append(SimpleNamespace(to_image=lambda image=image: image))

    class Container:
        streams = SimpleNamespace(video=[object()])

        def decode(self, stream):
            assert stream is self.streams.video[0]
            yield from decoded

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    fake_av = SimpleNamespace(open=lambda *args, **kwargs: Container())
    monkeypatch.setattr(pixel.importlib, "import_module", lambda name: fake_av)
    result = pixel.decode_referenced_video_frames(path, {1, 4})
    assert set(result) == {1, 4}
    assert result[1].rgb == Image.new("RGB", (3, 2), (1, 2, 3)).tobytes()
    assert result[4].rgb == Image.new("RGB", (3, 2), (4, 5, 6)).tobytes()


def test_video_decoder_reports_missing_exact_sequence(tmp_path, monkeypatch):
    path = tmp_path / "authored.mp4"
    path.write_bytes(b"authored-container")

    class Container:
        streams = SimpleNamespace(video=[object()])

        def decode(self, stream):
            yield SimpleNamespace(to_image=lambda: Image.new("RGB", (1, 1)))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    monkeypatch.setattr(
        pixel.importlib,
        "import_module",
        lambda name: SimpleNamespace(open=lambda *a, **k: Container()),
    )
    with pytest.raises(pixel.PixelSourceBlocked, match="referenced_frame_unavailable"):
        pixel.decode_referenced_video_frames(path, {1})
