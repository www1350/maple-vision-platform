"""Independent native-TSV checks using authored text and hand-calculated boxes.

These tests never open a private archive, invoke OCR, or replay an observation.
The native parent box is retained even when a word lies outside it.
"""

import builtins
import hashlib
import os
import socket
import subprocess

import pytest

from maple_vision.saved_text_geometry import inspect_native_tsv

FIELDS = (
    "level",
    "page_num",
    "block_num",
    "par_num",
    "line_num",
    "word_num",
    "left",
    "top",
    "width",
    "height",
    "conf",
    "text",
)
CROP = [100, 200, 120, 210]


def native_row(level, box, *, hierarchy=None, confidence="-1", text=""):
    if hierarchy is None:
        hierarchy = [1] * level + [0] * (5 - level)
    x, y, width, height = box
    return [
        str(level),
        *map(str, hierarchy),
        str(x),
        str(y),
        str(width),
        str(height),
        confidence,
        text,
    ]


def tsv(rows, *, fields=FIELDS):
    return ("\t".join(fields) + "\n" + "\n".join("\t".join(row) for row in rows) + "\n").encode(
        "utf-8"
    )


def parents(*, image=(100, 60), line=(20, 20, 50, 20)):
    return [
        native_row(1, (0, 0, *image)),
        native_row(2, (0, 0, *image)),
        native_row(3, (0, 0, *image)),
        native_row(4, line),
    ]


def fixture(*, word=(24, 24, 16, 8), text="Authored-词", confidence="73.5"):
    return tsv([*parents(), native_row(5, word, confidence=confidence, text=text)])


def word_row(result):
    return next(row for row in result["rows"] if row["level"] == 5)


def rational(numerator, denominator=1):
    return {"numerator": numerator, "denominator": denominator}


def test_contained_word_retains_native_boxes_and_exact_fractional_source_coordinates():
    result = inspect_native_tsv(fixture(), CROP)
    word = word_row(result)
    assert word["row_number"] == 5
    assert word["tsv_line_number"] == 6
    assert result["rows"][0]["tsv_line_number"] == 2
    assert word["key"] == [1, 1, 1, 1, 1]
    assert word["processed_bbox"] == [24, 24, 40, 32]
    assert word["parent_line_row_number"] == 4
    assert word["parent_line_bbox"] == [20, 20, 70, 40]
    assert word["signed_overhang"] == [-4, -4, -30, -8]
    assert word["word_within_parent_line"] is True
    assert word["affine_containment_preserved"] is True
    assert word["inside_processed_image"] is True
    assert word["inside_content"] is True
    assert word["source_bbox_rational"] == [
        rational(207, 2),
        rational(407, 2),
        rational(215, 2),
        rational(411, 2),
    ]
    assert word["text_sha256"] == hashlib.sha256("Authored-词".encode()).hexdigest()
    assert result["counts"] == {
        "rows": 5,
        "words": 1,
        "lines": 1,
        "word_line_conflicts": 0,
        "outside_processed_rows": 0,
        "padding_overlap_words": 0,
        "missing_parent_rows": 0,
        "duplicate_hierarchy_rows": 0,
    }
    assert result["maximum_positive_overhang"] == 0
    assert result["producer_semantics"] == "unsupported_or_unknown"
    assert result["source_pixels_verified"] is False


def test_one_processed_pixel_conflict_remains_a_quarter_source_pixel_not_a_tolerance():
    result = inspect_native_tsv(fixture(word=(19, 24, 11, 8)), CROP)
    word = word_row(result)
    assert word["processed_bbox"] == [19, 24, 30, 32]
    assert word["parent_line_bbox"] == [20, 20, 70, 40]
    assert word["signed_overhang"] == [1, -4, -40, -8]
    assert word["word_within_parent_line"] is False
    assert word["affine_containment_preserved"] is True
    assert word["source_bbox_rational"][0] == rational(409, 4)
    assert result["counts"]["word_line_conflicts"] == 1
    assert result["maximum_positive_overhang"] == 1
    assert word["issues"]


def test_all_four_signed_overhangs_are_retained_without_expanding_parent_line():
    result = inspect_native_tsv(fixture(word=(8, 7, 74, 44)), CROP)
    word = word_row(result)
    line = next(row for row in result["rows"] if row["level"] == 4)
    assert word["processed_bbox"] == [8, 7, 82, 51]
    assert word["parent_line_bbox"] == line["processed_bbox"] == [20, 20, 70, 40]
    assert word["signed_overhang"] == [12, 13, 12, 11]
    assert result["maximum_positive_overhang"] == 13
    assert word["word_within_parent_line"] is False
    assert word["affine_containment_preserved"] is True
    assert word["inside_processed_image"] is True
    assert word["inside_content"] is False
    assert word["source_bbox_rational"] is None
    assert result["counts"]["padding_overlap_words"] == 1


def test_word_equal_to_line_uses_exact_half_open_edges():
    result = inspect_native_tsv(fixture(word=(20, 20, 50, 20)), CROP)
    word = word_row(result)
    assert word["signed_overhang"] == [0, 0, 0, 0]
    assert word["word_within_parent_line"] is True
    assert result["counts"]["word_line_conflicts"] == 0


def test_word_inside_parent_can_still_be_unusable_because_it_overlaps_padding():
    rows = parents(line=(4, 4, 90, 50))
    rows.append(native_row(5, (8, 20, 10, 8), confidence="50", text="Authored"))
    result = inspect_native_tsv(tsv(rows), CROP)
    word = word_row(result)
    assert word["word_within_parent_line"] is True
    assert word["inside_processed_image"] is True
    assert word["inside_content"] is False
    assert word["source_bbox_rational"] is None
    assert result["counts"]["word_line_conflicts"] == 0
    assert result["counts"]["padding_overlap_words"] == 1


def test_box_outside_processed_image_is_diagnosed_without_clipping_or_source_claim():
    result = inspect_native_tsv(fixture(word=(95, 24, 10, 8)), CROP)
    word = word_row(result)
    assert word["processed_bbox"] == [95, 24, 105, 32]
    assert word["inside_processed_image"] is False
    assert word["inside_content"] is False
    assert word["source_bbox_rational"] is None
    assert word["signed_overhang"] == [-75, -4, 35, -8]
    assert result["counts"]["outside_processed_rows"] == 1
    assert word["issues"]


def test_padding_word_keeps_unclipped_theoretical_inverse_without_valid_source_measurement():
    result = inspect_native_tsv(fixture(word=(8, 20, 10, 8)), CROP)
    word = word_row(result)
    assert word["unclipped_inverse_bbox_rational"] == [
        rational(199, 2),
        rational(405, 2),
        rational(102),
        rational(409, 2),
    ]
    # The left inverse is 99.5, outside this crop's source left edge of 100.
    assert word["source_bbox_rational"] is None
    assert word["source_coordinate_valid"] is False
    assert word["inside_processed_image"] is True
    assert word["inside_content"] is False
    assert result["source_pixels_verified"] is False


def test_outside_image_word_keeps_unclipped_inverse_beyond_the_original_crop():
    result = inspect_native_tsv(fixture(word=(95, 24, 10, 8)), CROP)
    word = word_row(result)
    assert word["unclipped_inverse_bbox_rational"] == [
        rational(485, 4),
        rational(407, 2),
        rational(495, 4),
        rational(411, 2),
    ]
    # Both horizontal values remain beyond the crop's source right edge of 120.
    assert word["source_bbox_rational"] is None
    assert word["source_coordinate_valid"] is False
    assert word["inside_processed_image"] is False
    assert result["source_pixels_verified"] is False


def test_non_power_of_two_scale_uses_reduced_rationals_without_float_rounding():
    rows = parents(image=(16, 13), line=(3, 3, 10, 7))
    rows.append(native_row(5, (4, 5, 5, 3), confidence="80", text="Authored"))
    result = inspect_native_tsv(tsv(rows), [5, 7, 9, 10], scale=3, padding=2)
    word = word_row(result)
    assert word["source_bbox_rational"] == [
        rational(17, 3),
        rational(8),
        rational(22, 3),
        rational(9),
    ]
    assert word["affine_containment_preserved"] is True


def test_absent_parent_does_not_choose_an_identical_nearby_other_line():
    rows = parents()[:3]
    rows.append(native_row(4, (20, 20, 50, 20), hierarchy=[1, 1, 1, 2, 0]))
    rows.append(native_row(5, (24, 24, 16, 8), confidence="60", text="Authored"))
    result = inspect_native_tsv(tsv(rows), CROP)
    word = word_row(result)
    assert word["parent_line_row_number"] is None
    assert word["parent_line_bbox"] is None
    assert word["signed_overhang"] is None
    assert word["word_within_parent_line"] is None
    assert word["affine_containment_preserved"] is None
    assert result["counts"]["missing_parent_rows"] >= 1
    assert result["counts"]["word_line_conflicts"] == 0
    assert word["issues"]


def test_duplicate_parent_is_ambiguous_instead_of_first_or_last_wins():
    rows = parents()
    rows.append(native_row(4, (10, 10, 80, 40)))
    rows.append(native_row(5, (24, 24, 16, 8), confidence="60", text="Authored"))
    result = inspect_native_tsv(tsv(rows), CROP)
    word = word_row(result)
    assert result["counts"]["lines"] == 2
    assert result["counts"]["duplicate_hierarchy_rows"] >= 1
    assert word["parent_line_row_number"] is None
    assert word["parent_line_bbox"] is None
    assert word["word_within_parent_line"] is None
    assert word["issues"]


@pytest.mark.parametrize("missing_level", [1, 2, 3])
def test_existing_line_with_broken_ancestor_chain_does_not_become_a_valid_parent(missing_level):
    rows = [row for row in parents() if int(row[0]) != missing_level]
    rows.append(native_row(5, (24, 24, 16, 8), confidence="60", text="Authored"))
    result = inspect_native_tsv(tsv(rows), CROP)
    word = word_row(result)
    assert result["counts"]["missing_parent_rows"] >= 1
    assert word["parent_line_bbox"] is None
    assert word["word_within_parent_line"] is None
    assert word["issues"]


def test_duplicate_non_line_ancestor_invalidates_the_chain():
    rows = parents()[:2]
    rows.append(native_row(2, (1, 1, 98, 58)))
    rows.extend(parents()[2:])
    rows.append(native_row(5, (24, 24, 16, 8), confidence="60", text="Authored"))
    result = inspect_native_tsv(tsv(rows), CROP)
    word = word_row(result)
    assert result["counts"]["duplicate_hierarchy_rows"] >= 1
    assert word["parent_line_bbox"] is None
    assert word["word_within_parent_line"] is None


def test_identical_boxes_in_two_lines_keep_distinct_hierarchy_and_text_identity():
    rows = parents()
    rows.append(native_row(5, (24, 24, 16, 8), confidence="10", text="Authored-one"))
    rows.append(native_row(4, (20, 20, 50, 20), hierarchy=[1, 1, 1, 2, 0]))
    rows.append(
        native_row(
            5, (24, 24, 16, 8), hierarchy=[1, 1, 1, 2, 1], confidence="20", text="Authored-two"
        )
    )
    result = inspect_native_tsv(tsv(rows), CROP)
    words = [row for row in result["rows"] if row["level"] == 5]
    assert [word["parent_line_row_number"] for word in words] == [4, 6]
    assert [word["key"] for word in words] == [[1, 1, 1, 1, 1], [1, 1, 1, 2, 1]]
    assert words[0]["text_sha256"] != words[1]["text_sha256"]
    assert result["counts"]["word_line_conflicts"] == 0


@pytest.mark.parametrize("text", ['"literal quotes"', 'a"b', " e\u0301 / 空格 ", ""])
def test_native_text_is_hashed_without_csv_quote_interpretation_or_unicode_normalization(text):
    result = inspect_native_tsv(fixture(text=text), CROP)
    assert word_row(result)["text_sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("confidence", ["-1", "0", "100", "0.125"])
def test_native_confidence_boundaries_do_not_turn_into_recognition_accuracy(confidence):
    result = inspect_native_tsv(fixture(confidence=confidence), CROP)
    assert result["producer_semantics"] == "unsupported_or_unknown"
    assert result["source_pixels_verified"] is False
    assert word_row(result)["word_within_parent_line"] is True


@pytest.mark.parametrize(
    "confidence", ["NaN", "nan", "inf", "-Infinity", "100.01", "-1.01", "true", ""]
)
def test_nonfinite_out_of_range_or_missing_confidence_is_rejected(confidence):
    with pytest.raises(ValueError):
        inspect_native_tsv(fixture(confidence=confidence), CROP)


@pytest.mark.parametrize("value", ["-1", "+1", "1.0", "1e2", "true", "", " 1", "１"])
def test_native_geometry_uses_the_registered_decimal_integer_lexicon(value):
    rows = [*parents(), native_row(5, (24, 24, 16, 8), confidence="80", text="Authored")]
    rows[-1][6] = value
    with pytest.raises(ValueError):
        inspect_native_tsv(tsv(rows), CROP)


@pytest.mark.parametrize(
    "field,value", [("level", "0"), ("level", "6"), ("page_num", "0"), ("line_num", "0")]
)
def test_word_hierarchy_cannot_claim_an_impossible_level_or_zero_parent(field, value):
    rows = [*parents(), native_row(5, (24, 24, 16, 8), confidence="80", text="Authored")]
    rows[-1][FIELDS.index(field)] = value
    with pytest.raises(ValueError):
        inspect_native_tsv(tsv(rows), CROP)


def test_nonzero_unused_hierarchy_component_is_malformed():
    rows = parents()
    rows[0][2] = "1"  # A page row must not already carry a block number.
    with pytest.raises(ValueError):
        inspect_native_tsv(tsv(rows), CROP)


@pytest.mark.parametrize("header", [FIELDS[:-1], (*FIELDS, "extra"), (*FIELDS[:-1], "conf")])
def test_missing_extra_or_duplicate_tsv_column_is_rejected(header):
    with pytest.raises(ValueError):
        inspect_native_tsv(tsv(parents(), fields=header), CROP)


@pytest.mark.parametrize("raw", [b"\xff", b"", b"level\n", b"\xef\xbb\xbf" + fixture()])
def test_unusable_encoding_or_header_is_rejected(raw):
    with pytest.raises(ValueError):
        inspect_native_tsv(raw, CROP)


@pytest.mark.parametrize(
    "text", ["hidden\x00byte", "hidden\x1fbyte", "hidden\x7fbyte", "extra\tcolumn", "extra\nrow"]
)
def test_control_characters_and_extra_native_columns_or_rows_are_not_silently_sanitized(text):
    with pytest.raises(ValueError):
        inspect_native_tsv(fixture(text=text), CROP)


@pytest.mark.parametrize(
    "crop",
    [
        None,
        "100,200,120,210",
        [100, 200, 120],
        [100, 200, 120, 210, 0],
        [True, 200, 120, 210],
        [100.0, 200, 120, 210],
        [100, 200, 100, 210],
        [100, 210, 120, 200],
        [-1, 200, 120, 210],
    ],
)
def test_crop_arguments_reject_ambiguous_types_empty_regions_and_negative_origins(crop):
    with pytest.raises(ValueError):
        inspect_native_tsv(fixture(), crop)


@pytest.mark.parametrize(
    "options",
    [
        {"scale": True},
        {"scale": 0},
        {"scale": 1.5},
        {"padding": True},
        {"padding": -1},
        {"padding": 1.5},
    ],
)
def test_transform_parameters_are_real_bounded_integers(options):
    with pytest.raises(ValueError):
        inspect_native_tsv(fixture(), CROP, **options)


def test_tsv_row_budget_counts_all_hierarchy_and_word_rows():
    rows = parents()
    rows.extend(
        native_row(
            5, (24, 24, 16, 8), hierarchy=[1, 1, 1, 1, index], confidence="50", text="Authored"
        )
        for index in range(1, 4094)
    )
    assert len(rows) == 4097
    with pytest.raises(ValueError, match="budget|limit|rows"):
        inspect_native_tsv(tsv(rows), CROP)


@pytest.mark.parametrize("blank_rows", [1, 4097])
def test_blank_physical_tsv_rows_cannot_disappear_or_bypass_the_row_budget(blank_rows):
    header, body = fixture().split(b"\n", 1)
    raw = header + b"\n" + b"\n" * blank_rows + body
    assert len(raw.splitlines()) - 1 == blank_rows + 5
    with pytest.raises(ValueError, match="empty|blank|row|budget|limit"):
        inspect_native_tsv(raw, CROP)


def test_huge_integer_crop_coordinate_is_a_validation_error_not_float_overflow():
    with pytest.raises(ValueError, match="coordinate|bound"):
        inspect_native_tsv(fixture(), [0, 0, 10**1000, 1])


def test_tsv_byte_budget_is_enforced_on_the_complete_saved_output():
    raw = fixture(text="x" * (8 * 1024 * 1024))
    assert len(raw) > 8 * 1024 * 1024
    with pytest.raises(ValueError, match="byte"):
        inspect_native_tsv(raw, CROP)


def test_inspection_is_pure_and_does_not_execute_or_import_inference_runtimes(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("saved TSV inspection attempted an external/native action")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        assert not name.startswith(
            (
                "torch",
                "onnxruntime",
                "ultralytics",
                "pytesseract",
                "maple_vision.actor_text_evidence",
                "maple_vision.recording_actor_text",
                "maple_vision.state_estimation",
                "maple_vision.actor_selection",
            )
        )
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    raw = fixture()
    crop = list(CROP)
    first = inspect_native_tsv(raw, crop)
    second = inspect_native_tsv(raw, crop)
    assert first == second
    assert raw == fixture() and crop == CROP
    assert first["source_pixels_verified"] is False
