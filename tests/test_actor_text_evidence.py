"""Authored pixels and native-process stubs; no game frames or Chinese models."""

import io
import os
import shutil
import subprocess
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from maple_vision.actor_text_evidence import (
    ACTOR_TEXT_EVIDENCE_ALGORITHM_VERSION,
    ActorTextEvidenceConfig,
    ActorTextEvidenceExtractor,
    ActorTextFrameContext,
    actor_text_observation_sha256,
)
from maple_vision.catalog import canonical_json
from maple_vision.contracts import Detection, Status
from maple_vision.scene import ImageFrame
from maple_vision.vision import VisualObservation

HEADER = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
    "left\ttop\twidth\theight\tconf\ttext\n"
)


def native_tsv(width=180, height=100, *, name="NameO0Il", confidence="83.25"):
    """Two independent native lines, with known processed-image coordinates."""
    return (
        HEADER
        + f"1\t1\t0\t0\t0\t0\t0\t0\t{width}\t{height}\t-1\t\n"
        + "2\t1\t1\t0\t0\t0\t18\t14\t64\t44\t-1\t\n"
        + "3\t1\t1\t1\t0\t0\t18\t14\t64\t44\t-1\t\n"
        + "4\t1\t1\t1\t1\t0\t18\t14\t48\t16\t-1\t\n"
        + "5\t1\t1\t1\t1\t1\t18\t14\t48\t16\t92\tSharedGuild\n"
        + "4\t1\t1\t1\t2\t0\t18\t42\t64\t16\t-1\t\n"
        + f"5\t1\t1\t1\t2\t1\t18\t42\t64\t16\t{confidence}\t{name}\n"
    ).encode("utf-8")


def observation(detections=None, *, sequence=7, timestamp_ms=350):
    if detections is None:
        detections = (
            Detection("player", (20, 5, 38, 28), 0.9),
            Detection("actor_caption", (10, 30, 50, 50), 0.8),
        )
    return VisualObservation(
        sequence,
        timestamp_ms,
        Status.KNOWN,
        0.9,
        detections,
        None,
        None,
        None,
        source_id="recording-window:authored-evidence-test",
    )


def context(frame, observed):
    return ActorTextFrameContext(
        source_id=observed.source_id,
        source_sha256=sha256(b"authored source bytes").hexdigest(),
        manifest_sha256=sha256(b'{"raw": "manifest bytes"}\n').hexdigest(),
        source_sequence=frame.sequence,
        timestamp_ms=frame.timestamp_ms,
        frame_width=frame.width,
        frame_height=frame.height,
        frame_rgb_sha256=sha256(frame.pixels).hexdigest(),
        observation_sha256=actor_text_observation_sha256(observed),
    )


@pytest.fixture
def frame():
    # The gradient exposes channel inversion, crop origin and nearest-neighbor replication.
    pixels = bytes(channel for y in range(80) for x in range(100) for channel in (x, y, 123))
    return ImageFrame(7, 350, 100, 80, pixels)


@pytest.fixture
def local_runtime(tmp_path, monkeypatch):
    binary = tmp_path / "authored-tesseract.exe"
    binary.write_bytes(b"local native executable fixture; never executed")
    binary.chmod(0o700)
    tessdata = tmp_path / "tessdata"
    tessdata.mkdir()
    model = tessdata / "eng.traineddata"
    model.write_bytes(b"authored language model fixture; never inferred")
    calls = []
    state = {
        "payload": None,
        "returncode": 0,
        "timeout": False,
        "version": b"tesseract 5.fixture\nleptonica fixture\n",
        "during_call": None,
    }

    def run(arguments, **kwargs):
        calls.append((list(arguments), kwargs))
        if state["during_call"]:
            state["during_call"](arguments)
        if "--version" in arguments:
            return subprocess.CompletedProcess(arguments, 0, state["version"], b"")
        if state["timeout"]:
            raise subprocess.TimeoutExpired(arguments, kwargs["timeout"])
        with Image.open(io.BytesIO(kwargs["input"])) as image:
            payload = native_tsv(*image.size)
        if state["payload"] is not None:
            payload = state["payload"]
            if callable(payload):
                payload = payload(arguments, kwargs)
        return subprocess.CompletedProcess(arguments, state["returncode"], payload, b"stub error")

    monkeypatch.setattr(subprocess, "run", run)
    return binary, tessdata, model, calls, state


def extractor(runtime, config=None):
    return ActorTextEvidenceExtractor(binary=runtime[0], tessdata_dir=runtime[1], config=config)


def extract(runtime, frame, observed=None, config=None):
    observed = observation() if observed is None else observed
    return extractor(runtime, config).extract(
        frame, observed, source_context=context(frame, observed)
    )


def test_constructor_is_native_call_free_and_identity_is_detached(local_runtime):
    candidate = extractor(local_runtime)
    assert local_runtime[3] == []
    identity = candidate.identity_metadata
    assert identity["algorithm_version"] == ACTOR_TEXT_EVIDENCE_ALGORITHM_VERSION
    assert (
        identity["runtime_files"]["binary"]["sha256"]
        == sha256(local_runtime[0].read_bytes()).hexdigest()
    )
    assert (
        identity["runtime_files"]["traineddata"]["eng"]["sha256"]
        == sha256(local_runtime[2].read_bytes()).hexdigest()
    )
    assert identity["native_ocr"]["oem"] == 1
    assert identity["native_ocr"]["environment_overrides"] == {"OMP_THREAD_LIMIT": "1"}
    assert identity["native_ocr"]["dynamic_library_attestation"] is False
    assert identity["expected_name_hints"] is False
    identity["config"]["language"] = "not-the-original"
    identity["runtime_files"].clear()
    assert candidate.identity_metadata["config"]["language"] == "eng"
    assert candidate.identity_metadata["runtime_files"]
    assert candidate.config == ActorTextEvidenceConfig()


def test_native_arguments_counts_source_binding_and_no_identity_claim(local_runtime, frame):
    observed = observation()
    candidate = extractor(local_runtime)
    identity = candidate.identity_metadata
    result = candidate.extract(frame, observed, source_context=context(frame, observed))
    assert result["status"] == "completed"
    assert result["ocr_calls"] == 1 and result["metadata_calls"] == 1
    assert result["processed_pixels"] == 180 * 100
    assert result["source_id"] == observed.source_id
    assert result["source_id"] != result["engine_version"]
    assert result["manifest_hash_basis"] == "raw_manifest_bytes"
    assert result["identity_metadata"] == candidate.identity_metadata == identity
    assert (
        result["identity_metadata_sha256"] == sha256(canonical_json(identity).encode()).hexdigest()
    )
    assert result["engine_version_output_sha256"] == sha256(local_runtime[4]["version"]).hexdigest()
    assert result["read_only"] is True
    for flag in ("actionable", "identity_verified", "owner_identity_verified", "roles_inferred"):
        assert result[flag] is False
    assert result["text_correctness"] == "unverified"
    assert result["action_execution"] == "none"
    arguments, options = local_runtime[3][1]
    assert arguments == [
        str(local_runtime[0]),
        "stdin",
        "stdout",
        "--oem",
        "1",
        "-l",
        "eng",
        "--psm",
        "6",
        "--tessdata-dir",
        str(local_runtime[1]),
        "-c",
        "tessedit_create_tsv=1",
        "-c",
        "tessedit_create_txt=0",
    ]
    assert options["shell"] is False
    assert options["env"]["OMP_THREAD_LIMIT"] == "1"
    assert options["timeout"] == 5
    assert local_runtime[3][0][0] == [str(local_runtime[0]), "--version"]
    assert local_runtime[3][0][1]["input"] is None


def test_true_hierarchy_keeps_shared_guild_and_distinct_names_on_distinct_lines(
    local_runtime, frame
):
    observed = observation(
        (
            Detection("player", (14, 5, 34, 28), 0.9),
            Detection("actor_caption", (4, 30, 44, 50), 0.8),
            Detection("player", (64, 5, 84, 28), 0.9),
            Detection("actor_caption", (54, 30, 94, 50), 0.8),
        )
    )
    payloads = iter((native_tsv(name="NameA"), native_tsv(name="NameB")))
    local_runtime[4]["payload"] = lambda *_: next(payloads)
    result = extract(local_runtime, frame, observed)
    first, second = result["caption_candidates"]
    assert [item["associated_player_index"] for item in (first, second)] == [0, 2]
    assert [[line["text_parts"] for line in item["lines"]] for item in (first, second)] == [
        [["SharedGuild"], ["NameA"]],
        [["SharedGuild"], ["NameB"]],
    ]
    assert first["lines"][0]["key"] == {"page_num": 1, "block_num": 1, "par_num": 1, "line_num": 1}
    assert first["lines"][1]["key"]["line_num"] == 2
    assert all(line["role"] == "unclassified" for item in (first, second) for line in item["lines"])
    assert "text" not in first and "nickname" not in first
    assert result["ocr_calls"] == 2 and result["metadata_calls"] == 1


@pytest.mark.parametrize("original", [" O0IlＡ甲 ", '"LiteralQuotedName"'])
def test_original_confusables_unicode_and_spaces_are_not_folded(local_runtime, frame, original):
    local_runtime[4]["payload"] = native_tsv(name=original)
    result = extract(local_runtime, frame)
    caption = result["caption_candidates"][0]
    assert caption["words"][1]["text"] == original
    assert caption["lines"][1]["text_parts"] == [original]
    assert caption["lines"][1]["display_text"] == original
    assert caption["lines"][1]["display_text_is_derived_word_join"] is True
    assert caption["raw_tsv"] == local_runtime[4]["payload"].decode()
    assert caption["raw_tsv_sha256"] == sha256(local_runtime[4]["payload"]).hexdigest()


def test_repeated_line_numbers_in_distinct_blocks_keep_distinct_keys(local_runtime, frame):
    local_runtime[4]["payload"] = native_tsv() + (
        b"2\t1\t2\t0\t0\t0\t18\t66\t48\t16\t-1\t\n"
        b"3\t1\t2\t1\t0\t0\t18\t66\t48\t16\t-1\t\n"
        b"4\t1\t2\t1\t1\t0\t18\t66\t48\t16\t-1\t\n"
        b"5\t1\t2\t1\t1\t1\t18\t66\t48\t16\t42\tOtherBlock\n"
    )
    caption = extract(local_runtime, frame)["caption_candidates"][0]
    assert caption["ocr_status"] == "success"
    assert [line["key"] for line in caption["lines"]] == [
        {"page_num": 1, "block_num": 1, "par_num": 1, "line_num": 1},
        {"page_num": 1, "block_num": 1, "par_num": 1, "line_num": 2},
        {"page_num": 1, "block_num": 2, "par_num": 1, "line_num": 1},
    ]
    assert caption["lines"][2]["text_parts"] == ["OtherBlock"]


def test_all_raw_low_confidence_players_can_make_body_association_unknown(local_runtime, frame):
    observed = observation(
        (
            Detection("player", (20, 5, 38, 28), 0.99),
            Detection("actor_caption", (10, 30, 50, 50), 0.0),
            Detection("player", (22, 6, 40, 28), 0.0),
            Detection("platform", (0, 70, 100, 80), 0.2),
        )
    )
    result = extract(local_runtime, frame, observed)
    caption = result["caption_candidates"][0]
    assert result["geometry"]["player_indices"] == [0, 2]
    assert caption["candidate_player_indices"] == [0, 2]
    assert caption["associated_player_index"] is None
    assert caption["association_status"] == "unknown"
    assert caption["confidence"] == 0.0
    assert caption["ocr_status"] == "success"
    assert len(result["observation"]["detections"]) == 4
    assert result["observation_sha256"] == actor_text_observation_sha256(observed)


def test_exact_outward_crop_nearest_inversion_border_and_backprojection(local_runtime, frame):
    observed = observation((Detection("actor_caption", (10.25, 30.25, 50.75, 48.5), 0.5),))
    result = extract(local_runtime, frame, observed)
    caption = result["caption_candidates"][0]
    assert caption["crop_bbox"] == [10, 30, 51, 49]
    raw = bytes(channel for y in range(30, 49) for x in range(10, 51) for channel in (x, y, 123))
    assert caption["crop_rgb_sha256"] == sha256(raw).hexdigest()
    png = local_runtime[3][1][1]["input"]
    assert caption["processed_png_sha256"] == sha256(png).hexdigest()
    assert caption["processed_png_bytes"] == len(png)
    with Image.open(io.BytesIO(png)) as processed:
        assert processed.mode == "RGB" and processed.size == (184, 96)
        assert processed.getpixel((9, 10)) == (255, 255, 255)
        assert processed.getpixel((10, 9)) == (255, 255, 255)
        assert processed.getpixel((10, 10)) == (245, 225, 132)
        assert processed.getpixel((13, 13)) == (245, 225, 132)
        assert processed.getpixel((14, 14)) == (244, 224, 132)
        assert processed.getpixel((173, 85)) == (205, 207, 132)
        assert processed.getpixel((174, 86)) == (255, 255, 255)
        assert caption["processed_rgb_sha256"] == sha256(processed.tobytes()).hexdigest()
    assert caption["words"][0]["bbox"] == [12.0, 31.0, 24.0, 35.0]
    assert caption["lines"][0]["bbox"] == [12.0, 31.0, 24.0, 35.0]
    assert caption["lines"][0]["word_union_bbox"] == caption["words"][0]["bbox"]


def test_word_backprojection_preserves_subpixel_coordinates(local_runtime, frame):
    local_runtime[4]["payload"] = native_tsv().replace(
        b"5\t1\t1\t1\t1\t1\t18\t14\t48\t16",
        b"5\t1\t1\t1\t1\t1\t19\t15\t47\t15",
    )
    caption = extract(local_runtime, frame)["caption_candidates"][0]
    assert caption["words"][0]["bbox"] == [12.25, 31.25, 24.0, 35.0]
    assert caption["lines"][0]["bbox"] == [12.0, 31.0, 24.0, 35.0]
    assert caption["lines"][0]["word_union_bbox"] == [12.25, 31.25, 24.0, 35.0]


@pytest.mark.parametrize("left", [0, 9])
def test_padding_words_are_retained_rejected_and_never_clipped(local_runtime, frame, left):
    payload = native_tsv()
    # The hierarchy is geometrically consistent, but its first line includes padding.
    for level, key in ((2, "1\t1\t0\t0\t0"), (3, "1\t1\t1\t0\t0")):
        payload = payload.replace(
            f"{level}\t{key}\t18\t14\t64\t44".encode(),
            f"{level}\t{key}\t{left}\t14\t{82 - left}\t44".encode(),
        )
    for level, word_number in ((4, 0), (5, 1)):
        payload = payload.replace(
            f"{level}\t1\t1\t1\t1\t{word_number}\t18\t14\t48\t16".encode(),
            f"{level}\t1\t1\t1\t1\t{word_number}\t{left}\t14\t48\t16".encode(),
        )
    local_runtime[4]["payload"] = payload
    caption = extract(local_runtime, frame)["caption_candidates"][0]
    assert caption["ocr_operational_success"] is True and caption["tsv_valid"] is True
    assert caption["words"][0]["text"] == "SharedGuild"
    assert caption["words"][0]["bbox"] is None
    assert caption["words"][0]["coordinate_status"] == "rejected_padding_overlap"
    assert caption["words"][0]["text_status"] == "unknown"
    assert caption["lines"][0]["text_status"] == "unknown"
    assert caption["rejected_word_count"] == 1 and caption["text_status"] == "unknown"


def test_word_outside_its_true_parent_line_is_invalid_tsv(local_runtime, frame):
    local_runtime[4]["payload"] = native_tsv().replace(
        b"5\t1\t1\t1\t1\t1\t18\t14\t48\t16",
        b"5\t1\t1\t1\t1\t1\t110\t14\t20\t16",
    )
    caption = extract(local_runtime, frame)["caption_candidates"][0]
    assert caption["ocr_operational_success"] is True
    assert caption["ocr_status"] == "invalid_tsv" and caption["tsv_valid"] is False
    assert "outside its parent line" in caption["error"]
    assert caption["words"] == caption["lines"] == []
    assert caption["text_status"] == "unknown"


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_id", "recording-window:different"),
        ("source_sequence", 8),
        ("timestamp_ms", 351),
        ("frame_width", 101),
        ("frame_height", 81),
        ("frame_rgb_sha256", "0" * 64),
        ("observation_sha256", "0" * 64),
    ],
)
def test_source_frame_and_observation_mismatch_rejects_before_native(
    local_runtime, frame, field, value
):
    observed = observation()
    bound = replace(context(frame, observed), **{field: value})
    with pytest.raises(ValueError, match="binding differs"):
        extractor(local_runtime).extract(frame, observed, source_context=bound)
    assert local_runtime[3] == []


@pytest.mark.parametrize("field,value", [("sequence", 8), ("timestamp_ms", 351)])
def test_self_consistent_changed_observation_still_must_match_frame(
    local_runtime, frame, field, value
):
    observed = replace(observation(), **{field: value})
    with pytest.raises(ValueError, match="binding differs"):
        extractor(local_runtime).extract(frame, observed, source_context=context(frame, observed))
    assert local_runtime[3] == []


@pytest.mark.parametrize("mode", ["crop_count", "pixels", "raw_geometry"])
def test_whole_frame_budget_overflow_keeps_every_candidate_without_top_k(
    local_runtime, frame, mode
):
    if mode == "crop_count":
        observed = observation(
            tuple(Detection("actor_caption", (10, 30, 50, 50), 1 / (i + 1)) for i in range(17))
        )
        config = ActorTextEvidenceConfig()
    elif mode == "pixels":
        observed, config = observation(), ActorTextEvidenceConfig(max_processed_pixels=17_999)
    else:
        observed = observation(
            tuple(Detection("player", (20, 5, 38, 28), 0.01) for _ in range(128))
            + (Detection("actor_caption", (10, 30, 50, 50), 0.9),)
        )
        config = ActorTextEvidenceConfig()
    result = extract(local_runtime, frame, observed, config)
    assert result["status"] == "budget_unknown"
    assert result["metadata_calls"] == result["ocr_calls"] == result["processed_pixels"] == 0
    assert len(result["caption_candidates"]) == sum(
        d.class_id == "actor_caption" for d in observed.detections
    )
    assert len(result["observation"]["detections"]) == len(observed.detections)
    assert all(c["ocr_status"] == "budget_unknown" for c in result["caption_candidates"])
    assert local_runtime[3] == []
    if mode == "raw_geometry":
        assert result["caption_candidates"][0]["candidate_player_indices"] is None


def test_no_caption_does_not_make_metadata_or_ocr_calls(local_runtime, frame):
    result = extract(
        local_runtime, frame, observation((Detection("player", (20, 5, 38, 28), 0.9),))
    )
    assert result["status"] == "no_captions" and result["caption_candidates"] == []
    assert result["metadata_calls"] == result["ocr_calls"] == 0
    assert local_runtime[3] == []


def test_out_of_frame_caption_is_explicit_unknown_without_crop_clipping(local_runtime, frame):
    result = extract(
        local_runtime, frame, observation((Detection("actor_caption", (90, 30, 101, 50), 0.9),))
    )
    assert result["status"] == "invalid_crops"
    assert result["caption_candidates"][0]["crop_bbox"] is None
    assert result["caption_candidates"][0]["ocr_status"] == "invalid_crop"
    assert local_runtime[3] == []


def malformed_payload(case):
    raw = native_tsv()
    rows = raw.splitlines(keepends=True)
    if case == "duplicate_column":
        return raw.replace(b"page_num", b"level", 1)
    if case == "duplicate_word":
        return raw + rows[-1]
    if case == "duplicate_line":
        return raw + rows[-2]
    if case == "missing_parent":
        return b"".join(rows[:3] + rows[4:])
    if case == "bad_hierarchy":
        return raw.replace(b"4\t1\t1\t1\t2\t0", b"4\t1\t1\t1\t2\t7")
    if case == "nan":
        return raw.replace(b"83.25", b"nan")
    if case == "large_confidence":
        return raw.replace(b"83.25", b"101")
    if case == "negative_integer":
        return raw.replace(b"\t18\t42\t", b"\t-1\t42\t")
    if case == "outside_processed":
        return raw.replace(b"\t18\t42\t64\t16", b"\t179\t42\t64\t16")
    if case == "invalid_utf8":
        return raw.replace(b"NameO0Il", b"\xff")
    if case == "extra_field":
        return raw.replace(b"NameO0Il", b"Name\textra")
    raise AssertionError(case)


@pytest.mark.parametrize(
    "case",
    [
        "duplicate_column",
        "duplicate_word",
        "duplicate_line",
        "missing_parent",
        "bad_hierarchy",
        "nan",
        "large_confidence",
        "negative_integer",
        "outside_processed",
        "invalid_utf8",
        "extra_field",
    ],
)
def test_malformed_native_tsv_is_not_text_success(local_runtime, frame, case):
    payload = malformed_payload(case)
    local_runtime[4]["payload"] = payload
    result = extract(local_runtime, frame)
    caption = result["caption_candidates"][0]
    assert result["status"] == "partial_failure"
    assert caption["ocr_operational_success"] is True
    assert caption["tsv_valid"] is False and caption["ocr_status"] == "invalid_tsv"
    assert caption["raw_tsv_sha256"] == sha256(payload).hexdigest()
    assert caption["text_status"] == "unknown"
    assert caption["words"] == caption["lines"] == []
    assert result["ocr_calls"] == 1


@pytest.mark.parametrize("page_only", [True, False])
def test_blank_native_result_is_operational_success_and_unknown_text(
    local_runtime, frame, page_only
):
    local_runtime[4]["payload"] = (
        HEADER + ("1\t1\t0\t0\t0\t0\t0\t0\t180\t100\t-1\t\n" if page_only else "")
    ).encode()
    result = extract(local_runtime, frame)
    caption = result["caption_candidates"][0]
    assert result["status"] == "completed"
    assert caption["ocr_operational_success"] is True and caption["tsv_valid"] is True
    assert caption["text_status"] == "blank_unknown"
    assert caption["text_correctness"] == "unverified"


@pytest.mark.parametrize("confidence,expected", [("0", 0.0), ("-1", None), ("0.01", 0.0001)])
def test_low_or_unset_ocr_confidence_is_retained_without_threshold_filter(
    local_runtime, frame, confidence, expected
):
    local_runtime[4]["payload"] = native_tsv(confidence=confidence)
    caption = extract(local_runtime, frame)["caption_candidates"][0]
    word = caption["words"][1]
    assert word["text"] == "NameO0Il" and word["confidence"] == expected
    assert word["raw_confidence"] == float(confidence)
    assert word["text_status"] == ("unknown" if expected is None else "observed_unverified")


@pytest.mark.parametrize("target", ["binary", "model"])
def test_runtime_changed_before_extract_is_rejected_without_calls(local_runtime, frame, target):
    candidate = extractor(local_runtime)
    local_runtime[0 if target == "binary" else 2].write_bytes(b"changed runtime")
    observed = observation()
    with pytest.raises(ValueError, match="runtime files changed"):
        candidate.extract(frame, observed, source_context=context(frame, observed))
    assert local_runtime[3] == []


@pytest.mark.parametrize(
    "phase,target", [("metadata", "model"), ("ocr", "model"), ("ocr", "binary")]
)
def test_runtime_changed_during_native_command_fails_closed(local_runtime, frame, phase, target):
    def mutate(arguments):
        if ("--version" in arguments) == (phase == "metadata"):
            local_runtime[0 if target == "binary" else 2].write_bytes(b"changed during command")

    local_runtime[4]["during_call"] = mutate
    with pytest.raises(ValueError, match="runtime files changed"):
        extract(local_runtime, frame)
    assert len(local_runtime[3]) == (1 if phase == "metadata" else 2)


def test_deleted_runtime_is_rejected_as_binding_failure(local_runtime, frame):
    candidate = extractor(local_runtime)
    local_runtime[0].unlink()
    observed = observation()
    with pytest.raises(ValueError, match="runtime files changed"):
        candidate.extract(frame, observed, source_context=context(frame, observed))
    assert local_runtime[3] == []


def test_internal_runtime_configuration_drift_cannot_keep_old_identity(local_runtime, frame):
    candidate = extractor(local_runtime)
    candidate._config = ActorTextEvidenceConfig(timeout_seconds=6)
    observed = observation()
    with pytest.raises(ValueError, match="runtime configuration changed"):
        candidate.extract(frame, observed, source_context=context(frame, observed))
    assert local_runtime[3] == []


@pytest.mark.parametrize("failure", ["timeout", "returncode"])
def test_failed_native_call_is_counted_once_with_no_retry(local_runtime, frame, failure):
    local_runtime[4][failure] = True if failure == "timeout" else 2
    result = extract(local_runtime, frame)
    caption = result["caption_candidates"][0]
    assert result["status"] == "partial_failure" and result["ocr_calls"] == 1
    assert caption["ocr_status"] == "command_failed"
    assert caption["ocr_operational_success"] is False and caption["tsv_valid"] is None
    assert caption["text_status"] == "unknown" and caption["words"] == []
    assert len(local_runtime[3]) == 2


def test_metadata_failure_is_distinct_and_does_not_run_ocr(local_runtime, frame):
    local_runtime[4]["version"] = b"different executable\n"
    result = extract(local_runtime, frame)
    assert result["status"] == "metadata_failed"
    assert result["metadata_calls"] == 1 and result["ocr_calls"] == 0
    assert result["caption_candidates"][0]["text_status"] == "unknown"


def test_repeated_extractions_do_not_cache_text_or_mutate_identity(local_runtime, frame):
    candidate = extractor(local_runtime)
    observed = observation()
    bound = context(frame, observed)
    first = candidate.extract(frame, observed, source_context=bound)
    second = candidate.extract(frame, observed, source_context=bound)
    assert first == second and len(local_runtime[3]) == 4
    first["caption_candidates"][0]["words"][0]["text"] = "caller mutation"
    first["identity_metadata"].clear()
    assert second["caption_candidates"][0]["words"][0]["text"] == "SharedGuild"
    assert candidate.identity_metadata


@pytest.mark.parametrize(
    "kwargs",
    [
        {"scale": 2},
        {"border_pixels": 0},
        {"psm": 7},
        {"max_caption_crops": 0},
        {"max_processed_pixels": True},
        {"timeout_seconds": 0},
        {"timeout_seconds": float("nan")},
        {"language": "eng+eng"},
        {"language": "../eng"},
        {"language": "eng;echo"},
    ],
)
def test_invalid_or_unfrozen_configuration_rejected(kwargs):
    with pytest.raises(ValueError):
        ActorTextEvidenceConfig(**kwargs)


def test_config_and_context_round_trip_and_schema_rejection(frame):
    bound = context(frame, observation())
    assert ActorTextFrameContext.from_dict(bound.to_dict()) == bound
    config = ActorTextEvidenceConfig()
    assert ActorTextEvidenceConfig.from_dict(config.to_dict()) == config
    for cls, value in (
        (ActorTextFrameContext, bound.to_dict()),
        (ActorTextEvidenceConfig, config.to_dict()),
    ):
        with pytest.raises(ValueError):
            cls.from_dict({**value, "schema_version": True})
        with pytest.raises(ValueError):
            cls.from_dict({**value, "extra": "not allowed"})


def test_explicit_absolute_runtime_and_installed_models_are_required(local_runtime):
    with pytest.raises(ValueError, match="absolute"):
        ActorTextEvidenceExtractor(binary="tesseract", tessdata_dir=local_runtime[1])
    with pytest.raises(ValueError, match="traineddata"):
        extractor(local_runtime, ActorTextEvidenceConfig(language="chi_sim+eng"))
    assert local_runtime[3] == []


@pytest.mark.skipif(os.name == "nt", reason="Windows symlink permissions differ")
def test_runtime_model_symlink_is_rejected(local_runtime):
    model = local_runtime[2]
    original = model.with_suffix(".real")
    model.rename(original)
    model.symlink_to(original)
    with pytest.raises(ValueError, match="traineddata"):
        extractor(local_runtime)


def test_real_authored_english_native_tsv_smoke():
    """Only a local system eng model and newly authored text, never game data."""
    executable = shutil.which("tesseract")
    if executable is None:
        pytest.skip("optional local Tesseract executable")
    binary = Path(executable).resolve()
    locations = [binary.parent / "tessdata", Path("/usr/share/tesseract-ocr/5/tessdata")]
    if os.environ.get("TESSDATA_PREFIX"):
        locations.insert(0, Path(os.environ["TESSDATA_PREFIX"]))
    directory = next((path for path in locations if (path / "eng.traineddata").is_file()), None)
    if directory is None:
        pytest.skip("optional local system eng.traineddata")
    picture = Image.new("RGB", (240, 70), "black")
    draw = ImageDraw.Draw(picture)
    font = ImageFont.load_default(size=18)
    draw.text((10, 6), "SHARED", fill="white", font=font)
    draw.text((10, 36), "MAPLE 123", fill="white", font=font)
    frame = ImageFrame(0, 0, picture.width, picture.height, picture.tobytes())
    observed = observation(
        (Detection("actor_caption", (0, 0, 240, 70), 1.0),), sequence=0, timestamp_ms=0
    )
    candidate = ActorTextEvidenceExtractor(binary=binary, tessdata_dir=directory.resolve())
    result = candidate.extract(frame, observed, source_context=context(frame, observed))
    caption = result["caption_candidates"][0]
    assert result["status"] == "completed", caption
    assert result["metadata_calls"] == result["ocr_calls"] == 1
    assert caption["ocr_operational_success"] is True and caption["tsv_valid"] is True
    assert len(caption["lines"]) == 2
    assert caption["lines"][0]["text_parts"] == ["SHARED"]
    assert caption["lines"][1]["text_parts"] == ["MAPLE", "123"]
    assert all(word["coordinate_status"] == "inside_content" for word in caption["words"])
    assert result["text_correctness"] == "unverified" and result["owner_identity_verified"] is False
