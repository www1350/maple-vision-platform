"""Pure preparation/identity refusal tests, with no installation or HTTP service.

Every candidate/CI document and ZIP in this file is a self-authored fixture.
These checks do not count as installed-wheel, native Windows, browser, model,
candidate-quality, or real-recording acceptance. The actual driver requires a
completed independently audited v5 run and the final Windows delivery artifact.
"""

from __future__ import annotations

import base64
import copy
import csv
import hashlib
import importlib.util
import io
import json
import os
import stat
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts/verify_position_installed_results.py"
SPEC = importlib.util.spec_from_file_location("position_installed_results_pure_fixture", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
driver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(driver)

PROTOCOL_SHA = "1" * 64
SUMMARY_SHA = "2" * 64
MODEL_SHA = "3" * 64
ENVELOPE_SHA = "4" * 64


def encode(value):
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(value))


def mutate(value, path, replacement):
    for name in path[:-1]:
        value = value[name]
    value[path[-1]] = replacement


def never(*args, **kwargs):
    pytest.fail("pure preflight crossed into installation, a service, or an executable")


@pytest.fixture
def protocol():
    return {
        "kind": "recording_position_candidate_protocol",
        "input_spec": {"contract": driver.CONTRACT, "fixture_metadata_only": True},
        "registered_output": "collection-work/position-candidate-v5-run",
        "references": [
            {
                "reference_id": f"authored-{index:02d}",
                "frame_count": 16 if index == 0 else 13,
                "split": "train" if index < 15 else "val",
            }
            for index in range(25)
        ],
        "legacy": {
            "frame_count": 85,
            "anchor": 2231,
            "initialization": copy.deepcopy(driver.INITIALIZATION),
            "post_anchor_visible_frames": 48,
            "post_anchor_uncertain_frames": 25,
        },
        "derived_contract": {"fixture_metadata_only": True},
        "inference": {"confidence": 0.25, "nms_iou": 0.45},
    }


@pytest.fixture
def completed(protocol):
    summary = {
        "kind": "position_candidate_result",
        "status": "completed",
        "input_contract": driver.CONTRACT,
        "real_candidate_training_attempts": 1,
        "export_attempts": 1,
        "deployment_promoted": False,
        "real_client_execution": "none",
        "identity_acceptance_established": False,
        "independent_session_evaluation": False,
        "post_export_real_frame_detect_calls": 911,
        "proof": {"protocol_sha256": PROTOCOL_SHA},
        "derived_contract": copy.deepcopy(protocol["derived_contract"]),
        "development_screening": {"passed": False},
        "model_sha256": MODEL_SHA,
        "recording_model_contract_sha256": ENVELOPE_SHA,
    }
    audit = {
        "kind": "independent_saved_position_candidate_result_audit",
        "audit_passed": True,
        "failures": [],
        "provenance": {"protocol_sha256": PROTOCOL_SHA, "summary_sha256": SUMMARY_SHA},
        "model_inference_calls_performed_by_audit": 0,
        "training_runs_performed_by_audit": 0,
        "export_calls_performed_by_audit": 0,
        "checkpoint_or_onnx_loaded_by_audit": False,
        "post_export_detection_calls": {"stage_count": 53, "total": 911},
        "model": {
            "model_sha256": MODEL_SHA,
            "recording_model_contract_sha256": ENVELOPE_SHA,
        },
    }
    return protocol, summary, audit


def test_descriptor_preserves_new_run_and_all_overlapping_windows(protocol):
    original = copy.deepcopy(protocol)
    catalog, windows = driver.catalog_for(protocol)
    assert protocol == original
    assert catalog["schema_version"] == 1
    assert catalog["kind"] == "recording_result_catalog"
    assert len(catalog["entries"]) == len(windows) == 26
    assert sum(windows.values()) == 413
    assert sum(len(entry["benchmarks"]) for entry in catalog["entries"]) == 27
    for reference, entry in zip(protocol["references"], catalog["entries"][:-1], strict=True):
        identity = reference["reference_id"]
        assert entry["recording"] == "recordings/" + identity
        assert entry["replay"] == f"evaluation/{identity}/tracking"
        assert entry["benchmarks"] == [
            {
                "report": f"evaluation/{identity}/benchmark.json",
                "labels": f"projections/{identity}/projected-annotations.json",
                "collection": "training/input_snapshot",
                "projection": f"projections/{identity}",
            }
        ]
    assert "fresh B" in catalog["entries"][-1]["title"]
    assert catalog["entries"][-1]["benchmarks"] == [
        {
            "report": "evaluation/legacy-85/candidates.json",
            "labels": "viewer-labels/legacy-candidates.json",
        },
        {
            "report": "evaluation/legacy-85/actor.json",
            "labels": "viewer-labels/legacy-actor.json",
        },
    ]


@pytest.mark.parametrize(
    ("path", "replacement"),
    [
        (("kind",), "recording_coverage_candidate_protocol"),
        (("input_spec", "contract"), "project_canvas320_v1"),
        (("registered_output",), "collection-work/coverage-candidate-run"),
        (("references", 0, "reference_id"), "legacy-85"),
        (("references", 0, "reference_id"), "authored-01"),
        (("references", 0, "reference_id"), "nested/id"),
        (("references", 0, "reference_id"), "../outside"),
        (("references", 0, "frame_count"), 15),
        (("references", 0, "frame_count"), True),
        (("references", 0, "split"), "test"),
        (("legacy", "frame_count"), 84),
        (("legacy", "anchor"), 2232),
        (("legacy", "post_anchor_visible_frames"), 49),
        (("legacy", "post_anchor_uncertain_frames"), 0),
        (("legacy", "initialization", "mode"), "continue_accumulated_state"),
    ],
)
def test_descriptor_refuses_different_policy(protocol, path, replacement):
    mutate(protocol, path, replacement)
    with pytest.raises(ValueError):
        driver.catalog_for(protocol)


def test_descriptor_requires_all_references(protocol):
    protocol["references"].pop()
    with pytest.raises(ValueError, match="25 references"):
        driver.catalog_for(protocol)


def test_failed_quality_is_displayed_without_fabricating_acceptance(completed):
    protocol, summary, audit = completed
    original = copy.deepcopy(completed)
    catalog, windows = driver.completed_contract(
        protocol, summary, audit, PROTOCOL_SHA, SUMMARY_SHA
    )
    assert sum(windows.values()) == 413 and len(catalog["entries"]) == 26
    assert completed == original
    assert summary["development_screening"]["passed"] is False
    assert all(entry["title"].startswith("开发门槛未通过 · ") for entry in catalog["entries"])


def test_passing_screening_still_displays_an_unpromoted_candidate(completed):
    completed[1]["development_screening"]["passed"] = True
    catalog, _ = driver.completed_contract(*completed, PROTOCOL_SHA, SUMMARY_SHA)
    assert all(
        entry["title"].startswith("开发门槛通过，候选未推广 · ") for entry in catalog["entries"]
    )


@pytest.mark.parametrize(
    ("document", "path", "replacement"),
    [
        (1, ("status",), "training"),
        (1, ("kind",), "coverage_candidate_result"),
        (1, ("input_contract",), "project_canvas320_v1"),
        (1, ("real_candidate_training_attempts",), 2),
        (1, ("real_candidate_training_attempts",), True),
        (1, ("export_attempts",), 2),
        (1, ("deployment_promoted",), True),
        (1, ("real_client_execution",), "performed"),
        (1, ("identity_acceptance_established",), True),
        (1, ("independent_session_evaluation",), True),
        (1, ("post_export_real_frame_detect_calls",), 912),
        (1, ("proof", "protocol_sha256"), "5" * 64),
        (1, ("derived_contract", "fixture_metadata_only"), False),
        (1, ("development_screening", "passed"), 1),
        (2, ("audit_passed",), False),
        (2, ("failures",), ["preserved failure"]),
        (2, ("kind",), "coverage_result_audit"),
        (2, ("provenance", "protocol_sha256"), "5" * 64),
        (2, ("provenance", "summary_sha256"), "5" * 64),
        (2, ("model_inference_calls_performed_by_audit",), 1),
        (2, ("training_runs_performed_by_audit",), 1),
        (2, ("export_calls_performed_by_audit",), 1),
        (2, ("checkpoint_or_onnx_loaded_by_audit",), True),
        (2, ("post_export_detection_calls", "stage_count"), 52),
        (2, ("post_export_detection_calls", "total"), 910),
        (2, ("model", "model_sha256"), "5" * 64),
        (2, ("model", "recording_model_contract_sha256"), "5" * 64),
    ],
)
def test_completed_contract_refuses_incomplete_or_changed_evidence(
    completed, document, path, replacement
):
    mutate(completed[document], path, replacement)
    with pytest.raises(ValueError):
        driver.completed_contract(*completed, PROTOCOL_SHA, SUMMARY_SHA)


@pytest.mark.parametrize(
    "name",
    ["", ".", "..", "/outside", "../outside", "a/../b", "a/./b", "a//b", "a/", "a\\b", "C:x"],
)
def test_relative_paths_reject_escape_or_normalization(name):
    with pytest.raises(ValueError):
        driver.relative(name)


def test_relative_paths_keep_source_unicode():
    assert driver.relative("审查/annotations.json") == "审查/annotations.json"
    assert driver.canonical({"界": "像素"}) == '{"界":"像素"}'


@pytest.mark.parametrize("raw", [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}', b"[]"])
def test_evidence_json_is_strict(raw):
    with pytest.raises(ValueError):
        driver.document(raw)


def test_create_only_receipts_and_symlink_refusal(tmp_path):
    output = tmp_path / "receipts/result.json"
    driver.save(output, {"passed": False, "truth": "preserved"})
    original = output.read_bytes()
    with pytest.raises(FileExistsError):
        driver.save(output, {"passed": True})
    assert output.read_bytes() == original
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(output)
    except OSError:
        pytest.skip("this OS does not permit unprivileged symlinks")
    with pytest.raises(ValueError, match="symlink"):
        driver.read(alias)
    with pytest.raises(ValueError, match="symlink"):
        driver.snapshot(tmp_path)


def test_output_must_be_new_and_disjoint(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "proof.json").write_text("unchanged", encoding="utf-8")
    for output in (source, source / "child", tmp_path):
        with pytest.raises(ValueError):
            driver.isolated_output(output, [source])
    assert driver.isolated_output(tmp_path / "new-output", [source]) == tmp_path / "new-output"
    assert (source / "proof.json").read_text(encoding="utf-8") == "unchanged"


def zip_bytes(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, raw in files.items():
            # Passing a string would let ZipInfo normalize Windows backslashes
            # before the malformed archive reaches the validator under test.
            member = zipfile.ZipInfo("fixture")
            member.filename = member.orig_filename = name
            archive.writestr(member, raw)
    return buffer.getvalue()


def test_checked_zip_inventory_is_read_only():
    raw = zip_bytes({"manifest.json": b"{}", "wheels/authored.whl": b"authored fixture"})
    before = driver.sha(raw)
    with driver.checked_zip(raw) as archive:
        assert archive.read("wheels/authored.whl") == b"authored fixture"
    assert driver.sha(raw) == before


@pytest.mark.parametrize(
    "name", ["../escape", "/absolute", "a\\b", "C:alternate", "dir/", "safe\x00hidden"]
)
def test_checked_zip_refuses_unsafe_names(name):
    raw = zip_bytes({name: b"fixture"})
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        assert archive.infolist()[0].orig_filename == name
    with pytest.raises(ValueError):
        driver.checked_zip(raw)


def test_checked_zip_refuses_original_name_hidden_by_windows_normalization(monkeypatch):
    raw = zip_bytes({"folder\\file": b"fixture"})
    monkeypatch.setattr(zipfile.os, "sep", "\\")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        member = archive.infolist()[0]
        assert member.orig_filename == "folder\\file"
        assert member.filename == "folder/file"
    with pytest.raises(ValueError, match="canonical and relative"):
        driver.checked_zip(raw)
    with driver.checked_zip(zip_bytes({"folder/file": b"ordinary"})) as archive:
        assert archive.read("folder/file") == b"ordinary"


def test_checked_zip_refuses_case_collisions_symlinks_and_corrupt_crc():
    with pytest.raises(ValueError, match="duplicate"):
        driver.checked_zip(zip_bytes({"README.md": b"a", "readme.md": b"b"}))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        member = zipfile.ZipInfo("linked")
        member.create_system = 3
        member.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(member, b"../outside")
    with pytest.raises(ValueError, match="unsupported"):
        driver.checked_zip(buffer.getvalue())
    raw = zip_bytes({"data": b"fixture payload"})
    with pytest.raises((ValueError, zipfile.BadZipFile)):
        driver.checked_zip(raw.replace(b"fixture payload", b"changed payload"))


def test_wheel_preserves_windows_resource_bytes_but_requires_python_bytes():
    source = {
        "maple_vision/__init__.py": b"VERSION = 'authored'\n",
        "maple_vision/resources/workbench/app.js": b"const fixture = true;\n",
    }
    wheel = {**source, "maple_vision/resources/workbench/app.js": b"const fixture = true;\r\n"}
    before = copy.deepcopy(wheel)
    comparisons = driver.package_relations(source, wheel)
    assert wheel == before
    assert comparisons["__init__.py"]["relation"] == "byte_identical"
    resource = comparisons["resources/workbench/app.js"]
    assert resource["relation"] == "windows_resource_crlf_bytes_preserved"
    assert resource["wheel_sha256"] != resource["git_source_sha256"]
    wheel["maple_vision/__init__.py"] = b"VERSION = 'authored'\r\n"
    with pytest.raises(ValueError, match="beyond Windows resource"):
        driver.package_relations(source, wheel)
    wheel.pop("maple_vision/__init__.py")
    with pytest.raises(ValueError, match="inventory"):
        driver.package_relations(source, wheel)


def authored_delivery(tmp_path):
    """Invent a ZIP/RECORD to exercise integrity logic; never install its wheel."""
    source = {"commit": "a" * 40, "tree": "b" * 40, "tracked_dirty": False}
    package = {
        "maple_vision/__init__.py": b"__version__ = '0.13.0'\n",
        "maple_vision/resources/workbench/app.js": b"// authored fixture\n",
    }
    checkout = tmp_path / "viewer"
    checkout.mkdir()
    helper = checkout / "scripts/build_player_bundle.py"
    helper.parent.mkdir()
    pins = {"authored-dependency": "1.0"}
    helper.write_text(
        f"def _package_files(checkout):\n    return {package!r}\n"
        f"def _requirements(files):\n    return {pins!r}\n",
        encoding="utf-8",
    )
    package["maple_vision/resources/workbench/app.js"] = b"// authored fixture\r\n"
    dist = "maple_vision_platform-0.13.0.dist-info/"
    wheel_files = {
        **package,
        dist + "METADATA": b"Metadata-Version: 2.1\nName: maple-vision-platform\nVersion: 0.13.0\n",
        dist + "WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    for name, raw in wheel_files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b"=").decode()
        writer.writerow([name, "sha256=" + digest, str(len(raw))])
    writer.writerow([dist + "RECORD", "", ""])
    wheel_files[dist + "RECORD"] = buffer.getvalue().encode()
    wheel_name = "wheels/maple_vision_platform-0.13.0-py3-none-any.whl"
    wheel = zip_bytes(wheel_files)
    smoke = {
        "passed": True,
        "platform": "Windows",
        "source_checkout": source,
        "wheel_sha256": driver.sha(wheel),
        "checks": {
            "installed_package": {"version": "0.13.0"},
            "installed_player_workbench": {"passed": True},
            "installed_native_first_use": {"status": "passed"},
        },
    }
    files = {
        wheel_name: wheel,
        "acceptance/wheel-smoke.json": encode(smoke),
        "requirements-player.txt": b"authored-dependency==1.0\n",
        "requirements-runtime.txt": b"authored-dependency==1.0\n",
        "requirements-workbench.txt": b"# authored fixture\n",
    }
    manifest = {
        "kind": "maple_player_preview",
        "target_platform": "Windows",
        "source_checkout": source,
        "package": {
            "version": "0.13.0",
            "wheel": wheel_name,
            "wheel_sha256": driver.sha(wheel),
        },
        "files": [
            {"path": name, "bytes": len(raw), "sha256": driver.sha(raw)}
            for name, raw in files.items()
        ],
        "requirements": {"versions": pins},
        "ci_context": {"authored_fixture_only": True},
    }
    files["manifest.json"] = encode(manifest)
    path = tmp_path / "authored-delivery.zip"
    path.write_bytes(zip_bytes(files))
    return path, checkout, source, files


def test_delivery_identity_checks_record_and_preserves_exact_wheel(tmp_path, monkeypatch):
    path, checkout, source, files = authored_delivery(tmp_path)
    monkeypatch.setattr(driver, "git_identity", lambda root: copy.deepcopy(source))
    before = driver.snapshot(tmp_path)
    receipt, selected = driver.delivery_identity(
        path, driver.file_sha(path), checkout, source["commit"]
    )
    assert driver.snapshot(tmp_path) == before
    assert receipt["source_checkout"] == source
    assert receipt["source_artifact_platform"] == "Windows"
    assert selected[receipt["wheel_member"]] == files[receipt["wheel_member"]]
    assert receipt["wheel_sha256"] == driver.sha(selected[receipt["wheel_member"]])
    assert receipt["package_files_sha256"]["__init__.py"] == driver.sha(b"__version__ = '0.13.0'\n")
    assert receipt["git_tree_package_comparison"]["resources/workbench/app.js"]["relation"] == (
        "windows_resource_crlf_bytes_preserved"
    )


@pytest.mark.parametrize("failure", ["head", "archive", "platform", "member", "smoke", "record"])
def test_delivery_identity_refuses_different_source_or_bytes(tmp_path, monkeypatch, failure):
    path, checkout, source, files = authored_delivery(tmp_path)
    monkeypatch.setattr(driver, "git_identity", lambda root: copy.deepcopy(source))
    manifest = json.loads(files["manifest.json"])
    expected_commit = source["commit"]
    digest = driver.file_sha(path)
    if failure == "head":
        expected_commit = "c" * 40
    elif failure == "archive":
        digest = "c" * 64
    else:
        if failure == "platform":
            manifest["target_platform"] = "Linux"
        elif failure == "member":
            files["requirements-player.txt"] += b"# changed bytes\n"
        elif failure == "smoke":
            smoke = json.loads(files["acceptance/wheel-smoke.json"])
            smoke["checks"]["installed_player_workbench"]["passed"] = False
            files["acceptance/wheel-smoke.json"] = encode(smoke)
        elif failure == "record":
            wheel_name = manifest["package"]["wheel"]
            with zipfile.ZipFile(io.BytesIO(files[wheel_name])) as wheel:
                wheel_files = {name: wheel.read(name) for name in wheel.namelist()}
            wheel_files["maple_vision/__init__.py"] += b"# payload changed after RECORD\n"
            files[wheel_name] = zip_bytes(wheel_files)
            manifest["package"]["wheel_sha256"] = driver.sha(files[wheel_name])
            smoke = json.loads(files["acceptance/wheel-smoke.json"])
            smoke["wheel_sha256"] = driver.sha(files[wheel_name])
            files["acceptance/wheel-smoke.json"] = encode(smoke)
        if failure in {"smoke", "record"}:
            manifest["files"] = [
                {"path": name, "bytes": len(raw), "sha256": driver.sha(raw)}
                for name, raw in files.items()
                if name != "manifest.json"
            ]
        files["manifest.json"] = encode(manifest)
        path.write_bytes(zip_bytes(files))
        digest = driver.file_sha(path)
    with pytest.raises(ValueError):
        driver.delivery_identity(path, digest, checkout, expected_commit)


def test_prepare_rejects_unfinished_candidate_before_output_or_installation(
    tmp_path, completed, monkeypatch
):
    protocol, summary, audit = completed
    summary["status"] = "training"
    training = tmp_path / "frozen-training"
    run = tmp_path / "collection-work/position-candidate-v5-run"
    protocol_path, audit_path = tmp_path / "protocol.json", tmp_path / "result-audit.json"
    write(protocol_path, protocol)
    write(audit_path, audit)
    write(run / "summary.json", summary)
    args = SimpleNamespace(
        completed_run=run,
        protocol=protocol_path,
        result_audit=audit_path,
        training_checkout=training,
        viewer_checkout=tmp_path / "final-viewer",
        delivery_archive=tmp_path / "final-artifact.zip",
        output=tmp_path / "new-isolated-verification",
        protocol_sha256=driver.file_sha(protocol_path),
    )
    monkeypatch.setattr(driver, "git_identity", never)
    monkeypatch.setattr(driver, "delivery_identity", never)
    monkeypatch.setattr(driver.subprocess, "run", never)
    before = driver.snapshot(tmp_path)
    with pytest.raises(ValueError, match="completed fixed v5 attempt: status"):
        driver.prepare(args)
    assert driver.snapshot(tmp_path) == before
    assert not args.output.exists()


def test_isolated_environment_drops_source_import_overrides(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/untrusted/source")
    monkeypatch.setenv("PYTHONHOME", "/untrusted/home")
    monkeypatch.setenv("UV_COMPILE_BYTECODE", "1")
    before = dict(os.environ)
    clean = driver.clean_environment()
    assert dict(os.environ) == before
    assert not {"PYTHONPATH", "PYTHONHOME", "UV_COMPILE_BYTECODE"} & set(clean)
    assert clean["PYTHONNOUSERSITE"] == clean["PYTHONDONTWRITEBYTECODE"] == "1"
    assert clean["UV_OFFLINE"] == "1" and clean["UV_LINK_MODE"] == "copy"


@pytest.fixture
def position_metadata(protocol):
    region = [7, 11, 243, 131]
    envelope = {"schema_version": 2, "contract": driver.CONTRACT, "model_sha256": MODEL_SHA}
    transform = {
        "original_width": 236,
        "original_height": 120,
        "canvas_width": 320,
        "canvas_height": 320,
        "model_width": 512,
        "model_height": 512,
        "pad_left": 42,
        "pad_top": 100,
        "pad_right": 42,
        "pad_bottom": 100,
        "content_rect": [42, 100, 278, 220],
        "model_content_rect": [67.2, 160.0, 444.8, 352.0],
        "effective_pad_x": 67.2,
        "effective_pad_y": 160.0,
        "scale_numerator": 8,
        "scale_denominator": 5,
        "scale_x": 1.6,
        "scale_y": 1.6,
        "outside_region_observed": False,
        "slot_id": "center",
    }
    tracking = {
        "schema_version": 1,
        "detector_metadata": {
            "region_identity_bound": True,
            "model_sha256": MODEL_SHA,
            "region_identity": {
                "schema_version": 2,
                "algorithm_version": driver.ALGORITHM,
                "input_contract": driver.CONTRACT,
                "input_spec": copy.deepcopy(protocol["input_spec"]),
                "recording_model_contract": copy.deepcopy(envelope),
                "recording_model_contract_sha256": ENVELOPE_SHA,
                "region": region,
                "output_coordinates": "original_recording_pixels",
                "outside_region_observed": False,
                "identity_verified": False,
                "canvas_transform": transform,
                "model": {
                    "loaded_model_sha256": MODEL_SHA,
                    "manifest": {"model_sha256": MODEL_SHA},
                    "confidence_threshold": 0.25,
                    "nms_iou_threshold": 0.45,
                },
            },
        },
    }
    return tracking, protocol, envelope, ENVELOPE_SHA, region


def test_saved_position_metadata_keeps_tracking_schema_one(position_metadata):
    driver.verify_position_metadata(*position_metadata)
    assert position_metadata[0]["schema_version"] == 1
    assert position_metadata[0]["detector_metadata"]["region_identity"]["schema_version"] == 2


@pytest.mark.parametrize(
    ("path", "replacement"),
    [
        (("schema_version",), 2),
        (("detector_metadata", "model_sha256"), "5" * 64),
        (("detector_metadata", "region_identity_bound"), False),
        (("detector_metadata", "region_identity", "input_contract"), "project_canvas320_v1"),
        (("detector_metadata", "region_identity", "schema_version"), 1),
        (("detector_metadata", "region_identity", "identity_verified"), True),
        (("detector_metadata", "region_identity", "canvas_transform", "slot_id"), "nw"),
        (("detector_metadata", "region_identity", "canvas_transform", "pad_left"), 43),
        (("detector_metadata", "region_identity", "model", "loaded_model_sha256"), "5" * 64),
        (("detector_metadata", "region_identity", "model", "confidence_threshold"), 0.3),
    ],
)
def test_saved_position_metadata_refuses_inference_factor_changes(
    position_metadata, path, replacement
):
    mutate(position_metadata[0], path, replacement)
    with pytest.raises(ValueError):
        driver.verify_position_metadata(*position_metadata)


@pytest.fixture
def legacy(protocol):
    event = {
        "schema_version": 1,
        "new_perception_calls_for_initialization": 0,
        "perception_calls_for_frame": 1,
        "authored_note": "独立夹具，不是实录结果",
    }
    rows = [{"source_sequence": sequence} for sequence in range(2220, 2305)]
    rows[11]["actor_initialization"] = event
    tracking = {
        "actor_selection_analysis": {
            "schema_version": 2,
            "specification": {
                "schema_version": 2,
                "initialization": copy.deepcopy(driver.INITIALIZATION),
                "anchor": {"source_sequence": 2231},
                "config": {"min_confidence": 0.7},
            },
            "identity_scope": "explicit_anchor_fresh_epoch_then_uninterrupted_geometric_track",
            "initialization_events": [copy.deepcopy(event)],
            "initialization_events_sha256": hashlib.sha256(
                encode([event]).rstrip(b"\n")
            ).hexdigest(),
        }
    }
    actor = {
        "diagnostics": [
            {
                "source_sequence": sequence,
                "reference_visibility": "visible" if sequence < 2280 else "uncertain",
                "outcome": "correct_target"
                if sequence in (2231, 2232)
                else "missed_visible_target"
                if sequence < 2280
                else "unscored_uncertain",
            }
            for sequence in range(2220, 2305)
        ]
    }
    summary = {
        "legacy_actor": {
            "correct_reference_matches": 1,
            "visible_reference_frames": 48,
            "uncertain_reference_frames": 25,
            "full_window": {
                "correct_reference_matches": 2,
                "visible_reference_frames": 60,
                "uncertain_reference_frames": 25,
            },
        }
    }
    return tracking, rows, actor, summary, protocol


def test_legacy_ui_full_window_and_strict_post_anchor_scopes_are_distinct(legacy):
    assert driver.legacy_scope(*legacy) == {
        "full_visible": 60,
        "post_anchor_visible": 48,
        "post_anchor_uncertain": 25,
        "post_anchor_correct": 1,
    }


@pytest.mark.parametrize(
    ("document", "path", "replacement"),
    [
        (0, ("actor_selection_analysis", "schema_version"), 1),
        (0, ("actor_selection_analysis", "specification", "schema_version"), 1),
        (0, ("actor_selection_analysis", "specification", "anchor", "source_sequence"), 2232),
        (0, ("actor_selection_analysis", "specification", "config", "min_confidence"), 0.5),
        (0, ("actor_selection_analysis", "identity_scope"), "unverified_tracking"),
        (0, ("actor_selection_analysis", "initialization_events_sha256"), "0" * 64),
        (1, (11, "actor_initialization", "schema_version"), 2),
        (1, (11, "actor_initialization", "new_perception_calls_for_initialization"), 1),
        (1, (11, "actor_initialization", "perception_calls_for_frame"), 2),
        (1, (0, "source_sequence"), 2221),
        (2, ("diagnostics", 12, "source_sequence"), 2231),
        (2, ("diagnostics", 84, "reference_visibility"), "visible"),
        (3, ("legacy_actor", "visible_reference_frames"), 60),
        (3, ("legacy_actor", "correct_reference_matches"), 2),
        (3, ("legacy_actor", "uncertain_reference_frames"), 0),
        (3, ("legacy_actor", "full_window", "visible_reference_frames"), 48),
    ],
)
def test_legacy_scope_refuses_schema_downgrades_and_changed_denominators(
    legacy, document, path, replacement
):
    mutate(legacy[document], path, replacement)
    with pytest.raises(ValueError):
        driver.legacy_scope(*legacy)


@pytest.mark.parametrize("failure", ["missing", "repeated"])
def test_legacy_requires_exactly_one_anchor_initialization(legacy, failure):
    if failure == "missing":
        legacy[1][11].pop("actor_initialization")
    else:
        legacy[1][12]["actor_initialization"] = copy.deepcopy(legacy[1][11]["actor_initialization"])
    with pytest.raises(ValueError, match="missing or repeated"):
        driver.legacy_scope(*legacy)


@pytest.fixture
def display_comparison():
    return (
        {
            "scope": "display_matching_of_provided_references_only",
            "inference_performed": False,
            "iou_threshold": 0.5,
            "confidence_threshold": 0.25,
            "unmatched_reference_ids": ["other-body", "other-caption"],
        },
        {
            "split": "evaluation",
            "objects": [
                {"object_id": "other-body", "class_id": "player", "bbox": [10, 10, 20, 20]},
                {"object_id": "anchor-body", "class_id": "player", "bbox": [30, 10, 40, 20]},
                {
                    "object_id": "other-caption",
                    "class_id": "actor_caption",
                    "bbox": [10, 21, 22, 24],
                },
            ],
        },
        {
            "kind": "recording_assigned_candidate_benchmark",
            "candidate_iou_threshold": 0.5,
            "candidate_confidence_threshold": 0.25,
        },
        {
            "belief": {
                "observation": {
                    "detections": [
                        {"class_id": "player", "bbox": [30, 10, 40, 20], "confidence": 0.9},
                        {"class_id": "player", "bbox": [10, 10, 20, 20], "confidence": 0.24},
                    ]
                }
            }
        },
    )


def test_display_matching_keeps_original_multi_player_object_ids(display_comparison):
    before = copy.deepcopy(display_comparison)
    assert driver.display_comparison_bounds(*display_comparison) is True
    assert display_comparison == before
    display_comparison[0]["unmatched_reference_ids"] = []
    with pytest.raises(ValueError, match="hid or invented"):
        driver.display_comparison_bounds(*display_comparison)
    display_comparison[3]["belief"]["observation"]["detections"].extend(
        [
            {"class_id": "player", "bbox": [10, 10, 20, 20], "confidence": 0.25},
            {"class_id": "actor_caption", "bbox": [10, 21, 22, 24], "confidence": 0.8},
        ]
    )
    assert driver.display_comparison_bounds(*display_comparison) is False


@pytest.mark.parametrize(
    ("key", "replacement"),
    [
        ("scope", "recomputed_model_scores"),
        ("inference_performed", True),
        ("iou_threshold", 0.3),
        ("confidence_threshold", 0.1),
        ("unmatched_reference_ids", ["invented-body"]),
        ("unmatched_reference_ids", ["other-body", "other-body"]),
        ("unmatched_reference_ids", ["other-caption", "other-body"]),
    ],
)
def test_display_matching_refuses_score_or_identity_rewrites(display_comparison, key, replacement):
    display_comparison[0][key] = replacement
    with pytest.raises(ValueError):
        driver.display_comparison_bounds(*display_comparison)


@pytest.mark.parametrize("scope", ["missing", "excluded", "actor"])
def test_unreviewed_and_actor_references_do_not_gain_candidate_scores(display_comparison, scope):
    comparison, reference, report, row = display_comparison
    if scope == "missing":
        reference = None
    elif scope == "excluded":
        reference["split"] = "excluded"
    else:
        report["kind"] = "recording_actor_benchmark"
    assert driver.display_comparison_bounds(None, reference, report, row) is False
    with pytest.raises(ValueError):
        driver.display_comparison_bounds(comparison, reference, report, row)


def test_independent_display_matching_class_priority_and_reference_ties():
    references = {
        "objects": [
            {"object_id": "first-player", "class_id": "player", "bbox": [0, 0, 10, 10]},
            {"object_id": "second-player", "class_id": "player", "bbox": [0, 0, 10, 10]},
            {"object_id": "caption", "class_id": "actor_caption", "bbox": [0, 0, 10, 10]},
        ]
    }
    row = {
        "belief": {
            "observation": {
                "detections": [
                    {"class_id": "player", "bbox": [0, 0, 5, 10], "confidence": 0.25},
                    {"class_id": "actor_caption", "bbox": [0, 0, 10, 10], "confidence": 0.24},
                    {"class_id": "player", "bbox": [30, 30, 40, 40], "confidence": 0.9},
                ]
            }
        }
    }
    assert driver.saved_display_unmatched(row, references, 0.25, 0.5) == [
        "second-player",
        "caption",
    ]
    row["belief"]["observation"]["detections"].append(
        {"class_id": "player", "bbox": [0, 0, 10, 10], "confidence": 0.8}
    )
    assert driver.saved_display_unmatched(row, references, 0.25, 0.5) == ["caption"]
