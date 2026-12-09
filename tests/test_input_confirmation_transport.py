"""Preserve the real Chromium receipt and its strictly bounded transport fix."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from maple_vision.catalog import canonical_json
from maple_vision.input_bindings import (
    InputBindingProfile,
    confirm_input_profile,
    load_input_profile_confirmation,
    verify_input_profile_confirmation,
)
from maple_vision.key_profile_history import version_command

FIXTURE = Path(__file__).parent / "fixtures/input-bindings/browser-grid-version-request-11fa.json"
REQUEST_SHA256 = "ee53560966c6e95fb4fa753840a9faa6d6bcc1e11450b4bc4b9f0e197f2e69b9"
RECEIPT_SHA256 = "98655cbdb28533ce772bfe885af763c6046636f3ce34124ca28b3c11b38b2445"


def original_request():
    raw = FIXTURE.read_bytes()
    assert len(raw) == 2192
    assert hashlib.sha256(raw).hexdigest() == REQUEST_SHA256
    return json.loads(raw)


def generated_receipt():
    recorded = original_request()["confirmation"]
    profile = InputBindingProfile.from_manifest(recorded["profile"])
    image = {
        key: recorded["source_image"][key]
        for key in ("sha256", "bytes", "media_type", "width", "height")
    }
    review = recorded["key_grid_review"]
    result = confirm_input_profile(
        profile,
        recorded["comparison_source"],
        image,
        {
            "schema_version": 1,
            "row": review["row"],
            "anchors": review["anchors"],
            "algorithm_candidate_keys": review["heuristic"]["candidate_keys"],
            "confirmed_content_keys": review["player_review"]["content_keys"],
            "user_reviewed": True,
        },
    )
    assert result["receipt_sha256"] == RECEIPT_SHA256
    return profile, result


def test_original_browser_receipt_keeps_legacy_hash_and_input_bytes():
    command = original_request()
    before = canonical_json(command)
    profile, expected = generated_receipt()

    actual_profile, actual = verify_input_profile_confirmation(command["confirmation"])

    assert actual_profile == profile
    assert canonical_json(actual) == canonical_json(expected)
    assert actual["receipt_sha256"] == RECEIPT_SHA256
    assert actual["key_grid_review"]["anchors"] == [
        {"key": "A", "x": 50.0, "y": 179.781},
        {"key": "L", "x": 530.0, "y": 179.781},
    ]
    assert canonical_json(command) == before
    assert type(command["confirmation"]["key_grid_review"]["anchors"][0]["x"]) is int


def test_original_browser_command_uses_the_same_canonical_archive_receipt():
    command = original_request()
    before = canonical_json(command)
    _, receipt = generated_receipt()

    frozen = version_command(command)

    assert canonical_json(frozen) == canonical_json({**command, "confirmation": receipt})
    assert frozen["confirmation"]["source_image"]["image_bytes_uploaded"] is False
    assert canonical_json(command) == before


@pytest.mark.parametrize("form", ["schema1", "schema2", "browser_schema2"])
def test_loading_historical_receipts_never_rewrites_original_pretty_crlf_bytes(tmp_path, form):
    profile, canonical = generated_receipt()
    if form == "schema1":
        recorded = canonical = confirm_input_profile(profile, "live_window_manual_comparison")
    elif form == "browser_schema2":
        recorded = original_request()["confirmation"]
    else:
        recorded = canonical
    original = (
        (json.dumps(recorded, ensure_ascii=False, indent=4) + "\n")
        .replace("\n", "\r\n")
        .encode("utf-8")
    )
    path = tmp_path / "original-confirmation.json"
    path.write_bytes(original)
    before_stat = path.stat()

    actual_profile, actual = load_input_profile_confirmation(path)

    assert actual_profile == profile
    assert canonical_json(actual) == canonical_json(canonical)
    assert path.read_bytes() == original
    assert path.stat().st_mtime_ns == before_stat.st_mtime_ns
    assert path.stat().st_ino == before_stat.st_ino


@pytest.mark.parametrize(
    ("path", "changed"),
    [
        (("key_grid_review", "anchors", 0, "x"), 50.0001),
        (("key_grid_review", "anchors", 0, "y"), 179.7811),
        (("key_grid_review", "anchors", 0, "x"), 50.001),
        (("key_grid_review", "anchors", 0, "x"), True),
        (("key_grid_review", "anchors", 0, "x"), "50"),
        (("key_grid_review", "anchors", 0, "x"), float("nan")),
        (("key_grid_review", "anchors", 0, "x"), float("inf")),
        (("schema_version",), 2.0),
        (("key_grid_review", "schema_version"), 1.0),
        (("source_image", "bytes"), 8470.0),
        (("source_image", "width"), 600.0),
        (("key_grid_review", "tile_size"), 54.0),
        (("key_grid_review", "heuristic", "dark_max_channel_lt"), 195.0),
        (("recognition", "automatic_skill_recognition"), 0),
        (("confirmation", "user_confirmed"), 1),
        (("receipt_sha256",), "0" * 64),
        (("extra",), True),
        (("key_grid_review", "extra"), True),
        (("key_grid_review", "anchors", 0, "extra"), True),
    ],
    ids=[
        "x-extra-precision-rounding-to-old-value",
        "y-extra-precision-rounding-to-old-value",
        "changed-coordinate",
        "boolean-coordinate",
        "string-coordinate",
        "nan-coordinate",
        "infinite-coordinate",
        "float-schema",
        "float-review-schema",
        "float-image-byte-count",
        "float-image-width",
        "float-derived-tile-size",
        "float-derived-heuristic-threshold",
        "integer-recognition-boolean",
        "integer-user-confirmation",
        "changed-hash",
        "unknown-receipt-field",
        "unknown-review-field",
        "unknown-anchor-field",
    ],
)
def test_transport_compatibility_rejects_all_other_receipt_changes(path, changed):
    _, receipt = generated_receipt()
    modified = deepcopy(receipt)
    target = modified
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = changed

    with pytest.raises(ValueError):
        verify_input_profile_confirmation(modified)


def test_integer_anchor_digest_is_not_an_alternate_receipt_identity():
    receipt = original_request()["confirmation"]
    del receipt["receipt_sha256"]
    receipt["receipt_sha256"] = hashlib.sha256(canonical_json(receipt).encode()).hexdigest()
    assert receipt["receipt_sha256"] != RECEIPT_SHA256

    with pytest.raises(ValueError):
        verify_input_profile_confirmation(receipt)


@pytest.mark.parametrize("changed", [1.0, True])
def test_schema1_numeric_aliases_are_still_rejected(changed):
    profile, _ = generated_receipt()
    receipt = confirm_input_profile(profile, "live_window_manual_comparison")
    receipt["schema_version"] = changed

    with pytest.raises(ValueError):
        verify_input_profile_confirmation(receipt)
