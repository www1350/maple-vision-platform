"""Prepare and verify completed v5 results using the final Windows artifact wheel.

Preparation requires a completed, independently audited candidate and the exact
final delivery ZIP. It creates a new offline player-only environment and a new
read-only result archive. Verification launches the normal installed workbench
over loopback HTTP. Neither command trains, exports, infers, or creates jobs.
This Linux/macOS/Windows host check does not claim browser or native Windows use.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import importlib.metadata
import importlib.util
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import time
import traceback
import zipfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError
from urllib.request import Request, urlopen

VERSION = "0.13.0"
CONTRACT = "project_canvas320_position_v1"
ALGORITHM = "recording-region-canvas320-position-onnx-v1"
RUN_NAME = "position-candidate-v5-run"
INITIALIZATION = {
    "mode": "fresh_current_observation",
    "algorithm_version": "manual-anchor-fresh-state-v1",
}
NATIVE_PACKAGES = ("torch", "ultralytics", "onnx", "onnxruntime")
MAX_FILE_BYTES = 1024 * 1024 * 1024
MAX_TREE_BYTES = 2 * 1024 * 1024 * 1024
MAX_JSON_BYTES = 32 * 1024 * 1024
MAX_ZIP_BYTES = 128 * 1024 * 1024
SCRIPT_NAME = "verify_position_installed_results.py"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def equal(first, second, label):
    require(canonical(first) == canonical(second), label)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def no_links(path):
    path = Path(path).absolute()
    for item in (path, *path.parents):
        require(not item.is_symlink(), "evidence paths cannot follow symlinks")
        require(
            not getattr(item, "is_junction", lambda: False)(), "junctions are not evidence paths"
        )


def read_raw(path, limit=MAX_JSON_BYTES):
    path = Path(path)
    no_links(path)
    require(
        path.is_file() and stat.S_ISREG(path.stat().st_mode), "expected a regular evidence file"
    )
    require(path.stat().st_size <= limit, "evidence file exceeds its byte budget")
    return path.read_bytes()


def file_sha(path):
    no_links(path)
    require(
        path.is_file() and path.stat().st_size <= MAX_FILE_BYTES, "invalid bounded evidence file"
    )
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def document(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate JSON field")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError("nonfinite JSON is not evidence")

    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    require(isinstance(value, dict), "evidence JSON must be an object")
    return value


def read(path):
    return document(read_raw(path))


def save(path, value):
    raw = (canonical(value) + "\n").encode()
    require(len(raw) <= MAX_JSON_BYTES, "receipt exceeds its byte budget")
    copy_new(path, raw)


def relative(name):
    require(isinstance(name, str) and 0 < len(name) <= 512, "invalid relative evidence path")
    path = PurePosixPath(name)
    require(
        not path.is_absolute()
        and bool(path.parts)
        and path.as_posix() == name
        and "\\" not in name
        and "\x00" not in name
        and ":" not in name
        and all(part not in {".", ".."} for part in path.parts),
        "evidence paths must remain canonical and relative",
    )
    return name


def snapshot(root):
    root = Path(root).absolute()
    no_links(root)
    require(root.is_dir(), "evidence directory is missing")
    result, size = {}, 0
    for path in sorted(root.rglob("*")):
        no_links(path)
        if path.is_dir():
            continue
        require(path.is_file() and stat.S_ISREG(path.stat().st_mode), "nonregular evidence entry")
        size += path.stat().st_size
        require(size <= MAX_TREE_BYTES and len(result) < 12000, "evidence tree exceeds its budget")
        result[path.relative_to(root).as_posix()] = file_sha(path)
    return result


def copy_new(path, raw):
    no_links(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)


def isolated_output(output, inputs):
    output = Path(output).absolute()
    no_links(output)
    require(
        not output.exists(), "verification destination already exists; preserve earlier evidence"
    )
    for source in inputs:
        source = Path(source).absolute()
        no_links(source)
        require(
            output != source
            and not output.is_relative_to(source)
            and not source.is_relative_to(output),
            "verification output must be separate from every immutable input",
        )
    return output


def git_identity(root):
    root = Path(root).absolute()
    no_links(root)

    def git(*arguments):
        return subprocess.check_output(["git", "-C", str(root), *arguments], text=True).strip()

    require(
        not git("status", "--porcelain", "--untracked-files=all"), "source checkout must be clean"
    )
    require(
        Path(git("rev-parse", "--show-toplevel")).resolve() == root.resolve(),
        "invalid source checkout",
    )
    return {
        "commit": git("rev-parse", "HEAD"),
        "tree": git("rev-parse", "HEAD^{tree}"),
        "tracked_dirty": False,
    }


def catalog_for(protocol):
    """Pure descriptor: only the new run's registered windows and reports."""
    require(
        protocol.get("kind") == "recording_position_candidate_protocol",
        "not a v5 position protocol",
    )
    require(
        protocol.get("input_spec", {}).get("contract") == CONTRACT, "wrong result input contract"
    )
    require(
        protocol.get("registered_output") == "collection-work/" + RUN_NAME,
        "wrong sole candidate output",
    )
    refs = protocol["references"]
    require(
        len(refs) == 25 and len({r["reference_id"] for r in refs}) == 25,
        "v5 requires all 25 references",
    )
    entries, windows = [], {}
    for row in refs:
        rid = relative(row["reference_id"])
        require(
            "/" not in rid and rid != "legacy-85", "reference ID is not a unique directory name"
        )
        require(
            type(row["frame_count"]) is int and row["frame_count"] >= 1,
            "invalid source-window denominator",
        )
        require(row["split"] in {"train", "val"}, "unsupported development split")
        windows[rid] = row["frame_count"]
        purpose = "训练诊断" if row["split"] == "train" else "开发验证"
        entries.append(
            {
                "title": f"v5 {purpose} · {rid} · {row['frame_count']}帧",
                "recording": "recordings/" + rid,
                "replay": "evaluation/" + rid + "/tracking",
                "benchmarks": [
                    {
                        "report": "evaluation/" + rid + "/benchmark.json",
                        "labels": "projections/" + rid + "/projected-annotations.json",
                        "collection": "training/input_snapshot",
                        "projection": "projections/" + rid,
                    }
                ],
            }
        )
    legacy = protocol["legacy"]
    equal(
        legacy["initialization"],
        INITIALIZATION,
        "legacy viewer requires explicit fresh-B initialization",
    )
    require(
        legacy["frame_count"] == 85 and legacy["anchor"] == 2231, "legacy window/anchor changed"
    )
    require(
        legacy["post_anchor_visible_frames"] == 48 and legacy["post_anchor_uncertain_frames"] == 25,
        "legacy denominators changed",
    )
    windows["legacy-85"] = 85
    entries.append(
        {
            "title": "v5 已有开发对照 · fresh B · 85帧",
            "recording": "recordings/legacy-85",
            "replay": "evaluation/legacy-85/tracking",
            "benchmarks": [
                {
                    "report": "evaluation/legacy-85/candidates.json",
                    "labels": "viewer-labels/legacy-candidates.json",
                },
                {
                    "report": "evaluation/legacy-85/actor.json",
                    "labels": "viewer-labels/legacy-actor.json",
                },
            ],
        }
    )
    require(
        len(windows) == 26 and sum(windows.values()) == 413,
        "v5 requires exactly 26 windows / 413 overlapping views",
    )
    require(sum(len(e["benchmarks"]) for e in entries) == 27, "v5 requires all 27 saved benchmarks")
    return {"schema_version": 1, "kind": "recording_result_catalog", "entries": entries}, windows


def completed_contract(protocol, summary, audit, protocol_sha, summary_sha):
    catalog, windows = catalog_for(protocol)
    required = {
        "kind": "position_candidate_result",
        "status": "completed",
        "input_contract": CONTRACT,
        "real_candidate_training_attempts": 1,
        "export_attempts": 1,
        "deployment_promoted": False,
        "real_client_execution": "none",
        "identity_acceptance_established": False,
        "independent_session_evaluation": False,
        "post_export_real_frame_detect_calls": 911,
    }
    for key, expected in required.items():
        equal(
            summary.get(key),
            expected,
            "candidate result is not the completed fixed v5 attempt: " + key,
        )
    equal(summary["proof"]["protocol_sha256"], protocol_sha, "completed result protocol changed")
    equal(
        summary["derived_contract"],
        protocol["derived_contract"],
        "completed result coverage changed",
    )
    require(
        type(summary["development_screening"]["passed"]) is bool,
        "screening outcome is not an observed boolean",
    )
    require(
        audit.get("kind") == "independent_saved_position_candidate_result_audit",
        "missing independent saved-result audit",
    )
    require(
        audit.get("audit_passed") is True and audit.get("failures") == [],
        "independent saved-result audit did not pass",
    )
    for key, expected in {
        "protocol_sha256": protocol_sha,
        "summary_sha256": summary_sha,
    }.items():
        equal(audit["provenance"][key], expected, "independent result audit provenance differs")
    for key in (
        "model_inference_calls_performed_by_audit",
        "training_runs_performed_by_audit",
        "export_calls_performed_by_audit",
    ):
        equal(audit[key], 0, "saved-result audit exceeded its no-model boundary")
    equal(audit["checkpoint_or_onnx_loaded_by_audit"], False, "saved audit loaded a model")
    equal(audit["post_export_detection_calls"]["stage_count"], 53, "missing saved detector stages")
    equal(
        audit["post_export_detection_calls"]["total"],
        911,
        "saved detector call denominator changed",
    )
    for key in ("model_sha256", "recording_model_contract_sha256"):
        equal(audit["model"][key], summary[key], "independent model-file identity changed")
    screening_label = (
        "开发门槛通过，候选未推广"
        if summary["development_screening"]["passed"]
        else "开发门槛未通过"
    )
    for entry in catalog["entries"]:
        entry["title"] = screening_label + " · " + entry["title"]
    return catalog, windows


def checked_zip(raw):
    require(len(raw) <= MAX_ZIP_BYTES, "delivery ZIP exceeds its byte budget")
    archive = zipfile.ZipFile(io.BytesIO(raw))
    infos = archive.infolist()
    require(
        0 < len(infos) <= 2048 and sum(i.file_size for i in infos) <= MAX_ZIP_BYTES,
        "delivery ZIP inventory exceeds its budget",
    )
    names = []
    for item in infos:
        # ZipInfo.filename normalizes Windows separators and truncates NULs.
        # Inspect the decoded archive name before either transformation.
        names.append(relative(item.orig_filename))
        require(item.filename == item.orig_filename, "delivery ZIP member name was normalized")
        require(
            not item.is_dir()
            and not stat.S_ISLNK(item.external_attr >> 16)
            and not item.flag_bits & 1,
            "unsupported delivery ZIP member",
        )
    require(len({n.casefold() for n in names}) == len(names), "duplicate delivery ZIP member")
    require(archive.testzip() is None, "delivery ZIP CRC failed")
    return archive


def package_relations(expected, payload):
    require(
        set(expected) == set(payload), "delivered wheel package inventory differs from final source"
    )
    result = {}
    for name, raw in payload.items():
        if raw == expected[name]:
            relation = "byte_identical"
        else:
            require(
                name.startswith("maple_vision/resources/")
                and raw.replace(b"\r\n", b"\n") == expected[name],
                "delivered source changed beyond Windows resource line endings",
            )
            relation = "windows_resource_crlf_bytes_preserved"
        result[name.removeprefix("maple_vision/")] = {
            "wheel_sha256": sha(raw),
            "git_source_sha256": sha(expected[name]),
            "relation": relation,
        }
    return result


def delivery_identity(archive_path, archive_sha, checkout, expected_commit):
    source = git_identity(checkout)
    require(source["commit"] == expected_commit, "viewer checkout differs from final delivery head")
    raw = read_raw(archive_path, MAX_ZIP_BYTES)
    require(sha(raw) == archive_sha, "final Windows delivery ZIP SHA differs")
    helper_path = checkout / "scripts/build_player_bundle.py"
    spec = importlib.util.spec_from_file_location("position_final_wheel_checks", helper_path)
    require(spec is not None and spec.loader is not None, "cannot read committed wheel helper")
    helper = importlib.util.module_from_spec(spec)
    # Loading the committed pure helper must not create cache files in its checkout.
    exec(compile(read_raw(helper_path, 256 * 1024), str(helper_path), "exec"), helper.__dict__)
    with checked_zip(raw) as archive:
        manifest = document(archive.read("manifest.json"))
        equal(
            manifest["source_checkout"],
            source,
            "Windows delivery was built from another source tree",
        )
        require(
            manifest["kind"] == "maple_player_preview" and manifest["target_platform"] == "Windows",
            "not the final Windows player artifact",
        )
        require(manifest["package"]["version"] == VERSION, "wrong delivered viewer version")
        files = {row["path"]: row for row in manifest["files"]}
        require(
            len(files) == len(manifest["files"])
            and set(archive.namelist()) == set(files) | {"manifest.json"},
            "delivery manifest inventory differs",
        )
        for name, row in files.items():
            data = archive.read(name)
            require(
                len(data) == row["bytes"] and sha(data) == row["sha256"],
                "delivery member bytes changed",
            )
        wheel_name = relative(manifest["package"]["wheel"])
        wheel_raw = archive.read(wheel_name)
        require(
            sha(wheel_raw) == manifest["package"]["wheel_sha256"], "artifact wheel digest differs"
        )
        selected = {
            name: archive.read(name)
            for name in (
                "manifest.json",
                "acceptance/wheel-smoke.json",
                "requirements-player.txt",
                "requirements-runtime.txt",
                "requirements-workbench.txt",
                wheel_name,
            )
        }
    smoke = document(selected["acceptance/wheel-smoke.json"])
    require(
        smoke["passed"] is True and smoke["platform"] == "Windows",
        "delivered wheel lacks passing Windows evidence",
    )
    equal(smoke["source_checkout"], source, "Windows smoke source identity differs")
    require(smoke["wheel_sha256"] == sha(wheel_raw), "Windows smoke checked a different wheel")
    require(
        smoke["checks"]["installed_package"]["version"] == VERSION,
        "Windows installed package version differs",
    )
    require(
        smoke["checks"]["installed_player_workbench"]["passed"] is True,
        "Windows workbench smoke failed",
    )
    require(
        smoke["checks"]["installed_native_first_use"]["status"] == "passed",
        "Windows native first-use evidence missing",
    )
    pins = helper._requirements(
        {
            name: selected[name]
            for name in (
                "requirements-player.txt",
                "requirements-runtime.txt",
                "requirements-workbench.txt",
            )
        }
    )
    equal(pins, manifest["requirements"]["versions"], "delivery dependency pins changed")
    with checked_zip(wheel_raw) as wheel:
        require(
            Path(wheel_name).name == f"maple_vision_platform-{VERSION}-py3-none-any.whl",
            "not the delivered universal v0.13 wheel",
        )
        record_name = f"maple_vision_platform-{VERSION}.dist-info/RECORD"
        records = list(csv.reader(io.StringIO(wheel.read(record_name).decode())))
        require(
            len(records) == len(wheel.namelist())
            and {r[0] for r in records} == set(wheel.namelist()),
            "wheel RECORD inventory differs",
        )
        for row in records:
            require(len(row) == 3, "invalid wheel RECORD row")
            name, digest, size = row
            if name == record_name:
                require(digest == size == "", "wheel RECORD self-hash must remain empty")
            else:
                data = wheel.read(name)
                wanted = (
                    "sha256="
                    + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
                )
                require(digest == wanted and size == str(len(data)), "wheel RECORD bytes differ")
        payload = {
            name: wheel.read(name) for name in wheel.namelist() if name.startswith("maple_vision/")
        }
    relations = package_relations(helper._package_files(checkout), payload)
    return {
        "schema_version": 1,
        "kind": "position_final_windows_wheel_identity",
        "source_checkout": source,
        "artifact": str(archive_path),
        "artifact_sha256": archive_sha,
        "artifact_manifest_sha256": sha(selected["manifest.json"]),
        "wheel_member": wheel_name,
        "wheel_sha256": sha(wheel_raw),
        "package_version": VERSION,
        "package_files_sha256": {
            name.removeprefix("maple_vision/"): sha(data) for name, data in payload.items()
        },
        "git_tree_package_comparison": relations,
        "required_dependency_versions": pins,
        "wheel_helper_sha256": file_sha(helper_path),
        "ci_context": manifest["ci_context"],
        "source_artifact_platform": "Windows",
        "verification_host_platform": sys.platform,
        "windows_smoke_sha256": sha(selected["acceptance/wheel-smoke.json"]),
    }, selected


def clean_environment():
    environment = dict(os.environ)
    for name in ("PYTHONPATH", "PYTHONHOME", "UV_COMPILE_BYTECODE"):
        environment.pop(name, None)
    environment.update(
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
        UV_OFFLINE="1",
        UV_LINK_MODE="copy",
    )
    return environment


def prepare(args):
    paths = (
        args.completed_run,
        args.protocol,
        args.result_audit,
        args.training_checkout,
        args.viewer_checkout,
        args.delivery_archive,
    )
    output = isolated_output(args.output, paths)
    run, training, viewer = (
        args.completed_run.absolute(),
        args.training_checkout.absolute(),
        args.viewer_checkout.absolute(),
    )
    protocol_raw = read_raw(args.protocol)
    require(sha(protocol_raw) == args.protocol_sha256, "not the frozen candidate protocol")
    protocol, summary, audit = (
        document(protocol_raw),
        read(run / "summary.json"),
        read(args.result_audit),
    )
    require(
        run == training.parent / "collection-work" / RUN_NAME,
        "only the original new v5 RUN may be packaged",
    )
    catalog, windows = completed_contract(
        protocol, summary, audit, args.protocol_sha256, file_sha(run / "summary.json")
    )
    require(
        not (run / "attempt-failure.json").exists(),
        "failed candidate cannot be treated as completed",
    )
    training_source = git_identity(training)
    equal(
        training_source,
        {
            "commit": protocol["implementation"]["commit"],
            "tree": protocol["implementation"]["tree"],
            "tracked_dirty": False,
        },
        "frozen training checkout changed",
    )
    for name, expected in protocol["implementation"]["files_sha256"].items():
        equal(file_sha(training / relative(name)), expected, "frozen training source bytes changed")
    before = snapshot(run)
    equal(before, audit["run_files_sha256"], "completed RUN differs from the independent audit")
    for name, expected in summary["files_sha256"].items():
        equal(before[relative(name)], expected, "saved summary artifact binding changed")
    identity, selected = delivery_identity(
        args.delivery_archive.absolute(), args.delivery_sha256, viewer, args.viewer_commit
    )
    equal(
        audit["audit_code_sha256"],
        file_sha(viewer / "scripts/audit_recording_position_result.py"),
        "independent audit code differs from the final committed verifier",
    )
    source_driver = viewer / "scripts" / SCRIPT_NAME
    equal(
        read_raw(Path(__file__), 256 * 1024),
        read_raw(source_driver, 256 * 1024),
        "verification driver is not the final committed script",
    )
    uv = shutil.which(args.uv)
    require(uv is not None, "uv is required for the separate offline environment")
    labels = {}
    for key, name in (
        ("candidate_labels", "legacy-candidates.json"),
        ("actor_labels", "legacy-actor.json"),
    ):
        bound = protocol["legacy"][key]
        raw = read_raw(training / relative(bound["path"]))
        equal(sha(raw), bound["sha256"], "original legacy labels changed")
        labels[name] = raw
    output.mkdir(parents=True)
    phase = "copy_completed_results"
    try:
        archive = output / "workspace/recording-results"
        for name, expected in before.items():
            data = read_raw(run / relative(name), MAX_FILE_BYTES)
            equal(sha(data), expected, "completed RUN changed while preparing display")
            copy_new(archive / name, data)
        for name, raw in labels.items():
            copy_new(archive / "viewer-labels" / name, raw)
        save(archive / "index.json", catalog)
        copy_new(output / "protocol.json", protocol_raw)
        copy_new(output / "result-audit.json", read_raw(args.result_audit))
        copy_new(output / SCRIPT_NAME, read_raw(source_driver, 256 * 1024))
        for name, raw in selected.items():
            copy_new(output / "delivery-evidence" / name, raw)
        save(output / "source-identity.json", identity)
        binding = {
            "kind": "position_completed_result_binding",
            "protocol_sha256": args.protocol_sha256,
            "summary_sha256": before["summary.json"],
            "result_audit_sha256": file_sha(args.result_audit),
            "result_audit_code_sha256": audit["audit_code_sha256"],
            "original_run": str(run),
            "original_run_files_sha256": before,
            "archive": str(archive),
            "archive_files_sha256": snapshot(archive),
            "index_sha256": file_sha(archive / "index.json"),
            "windows": windows,
            "window_count": 26,
            "frame_views": 413,
            "unique_source_frames_claimed": False,
            "report_count": 27,
            "training_source": training_source,
            "development_screening_passed": summary["development_screening"]["passed"],
            "model_operations_performed": 0,
        }
        save(output / "completed-result-binding.json", binding)
        environment = clean_environment()
        venv = output / "venv"
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        wheel = output / "delivery-evidence" / identity["wheel_member"]
        commands = [
            [
                uv,
                "venv",
                "--offline",
                "--no-project",
                "--no-managed-python",
                "--no-python-downloads",
                "--python",
                str(args.base_python.absolute()),
                str(venv),
            ],
            [
                uv,
                "pip",
                "install",
                "--offline",
                "--no-deps",
                "--link-mode=copy",
                "--python",
                str(python),
                "-r",
                str(output / "delivery-evidence/requirements-player.txt"),
                str(wheel),
            ],
            [uv, "pip", "check", "--offline", "--python", str(python)],
        ]
        for phase, command in zip(
            ("create_environment", "install_exact_wheel", "check_dependencies"),
            commands,
            strict=True,
        ):
            with (output / (phase + ".log")).open("xb") as log:
                subprocess.run(
                    command,
                    cwd=output,
                    env=environment,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    check=True,
                    timeout=120,
                )
        equal(snapshot(run), before, "original RUN changed during installation preparation")
        equal(
            git_identity(training),
            training_source,
            "frozen training source changed during preparation",
        )
        equal(
            git_identity(viewer),
            identity["source_checkout"],
            "final viewer source changed during preparation",
        )
        config = {
            "schema_version": 1,
            "kind": "position_installed_results_http_configuration",
            "archive": str(archive),
            "original_run": str(run),
            "training_checkout": str(training),
            "viewer_checkout": str(viewer),
            "venv": str(venv),
            "python": str(python),
            "protocol_sha256": args.protocol_sha256,
            "binding_sha256": file_sha(output / "completed-result-binding.json"),
            "source_identity_sha256": file_sha(output / "source-identity.json"),
            "driver_sha256": file_sha(output / SCRIPT_NAME),
            "commands": commands,
        }
        save(output / "verification-config.json", config)
        save(
            output / "preparation.json",
            {
                "schema_version": 1,
                "kind": "position_installed_results_preparation",
                "prepared": True,
                "config_sha256": file_sha(output / "verification-config.json"),
                "windows": 26,
                "overlapping_frame_views": 413,
                "reports": 27,
                "wheel_sha256": identity["wheel_sha256"],
                "artifact_sha256": identity["artifact_sha256"],
                "source_commit": identity["source_checkout"]["commit"],
                "source_tree": identity["source_checkout"]["tree"],
                "old_environment_modified": False,
                "new_virtual_environment": str(venv),
                "http_executed": False,
                "model_operations_performed": 0,
            },
        )
        return {
            "prepared": True,
            "config": str(output / "verification-config.json"),
            "windows": 26,
            "frame_views": 413,
            "reports": 27,
        }
    except BaseException as exc:
        save(
            output / "preparation-failure.json",
            {
                "passed": False,
                "phase": phase,
                "error_type": type(exc).__name__,
                "error": str(exc),
                "partial_output_preserved": True,
            },
        )
        raise


def assert_checks(checks):
    for key, expected in {
        "source_pixels_checked": True,
        "artifact_bindings_checked": True,
        "inference_performed": False,
        "metrics_recomputed": False,
        "saved_verification_is_current_verification": False,
    }.items():
        equal(checks[key], expected, "viewer changed read-only evidence semantics")


def verify_position_metadata(tracking, protocol, envelope, envelope_sha, expected_region):
    equal(tracking["schema_version"], 1, "tracking report schema unexpectedly changed")
    metadata = tracking["detector_metadata"]
    require(metadata["region_identity_bound"] is True, "saved detector lacks source binding")
    equal(metadata["model_sha256"], envelope["model_sha256"], "saved model identity changed")
    region = metadata["region_identity"]
    for key, value in {
        "schema_version": 2,
        "algorithm_version": ALGORITHM,
        "input_contract": CONTRACT,
        "input_spec": protocol["input_spec"],
        "recording_model_contract": envelope,
        "recording_model_contract_sha256": envelope_sha,
        "region": expected_region,
        "output_coordinates": "original_recording_pixels",
        "outside_region_observed": False,
        "identity_verified": False,
    }.items():
        equal(region[key], value, "saved position detector metadata differs: " + key)
    width = expected_region[2] - expected_region[0]
    height = expected_region[3] - expected_region[1]
    require(0 < width <= 320 and 0 < height <= 320, "saved reviewed ROI exceeds the contract")
    left, top = (320 - width) // 2, (320 - height) // 2
    content = [left, top, left + width, top + height]
    equal(
        region["canvas_transform"],
        {
            "original_width": width,
            "original_height": height,
            "canvas_width": 320,
            "canvas_height": 320,
            "model_width": 512,
            "model_height": 512,
            "pad_left": left,
            "pad_top": top,
            "pad_right": 320 - width - left,
            "pad_bottom": 320 - height - top,
            "content_rect": content,
            "model_content_rect": [coordinate * 1.6 for coordinate in content],
            "effective_pad_x": left * 1.6,
            "effective_pad_y": top * 1.6,
            "scale_numerator": 8,
            "scale_denominator": 5,
            "scale_x": 1.6,
            "scale_y": 1.6,
            "outside_region_observed": False,
            "slot_id": "center",
        },
        "viewer result inference was not the exact centered ROI transform",
    )
    equal(
        region["model"]["loaded_model_sha256"],
        envelope["model_sha256"],
        "loaded saved model hash changed",
    )
    equal(
        region["model"]["manifest"]["model_sha256"],
        envelope["model_sha256"],
        "saved model manifest changed",
    )
    equal(
        region["model"]["confidence_threshold"],
        protocol["inference"]["confidence"],
        "saved confidence threshold changed",
    )
    equal(
        region["model"]["nms_iou_threshold"],
        protocol["inference"]["nms_iou"],
        "saved NMS threshold changed",
    )


def legacy_scope(tracking, rows, actor, summary, protocol):
    equal(
        [row["source_sequence"] for row in rows],
        list(range(2220, 2305)),
        "legacy window dropped or reordered original source frames",
    )
    analysis = tracking["actor_selection_analysis"]
    specification = analysis["specification"]
    equal(analysis["schema_version"], 2, "fresh actor analysis schema changed")
    equal(specification["schema_version"], 2, "fresh actor selection schema changed")
    equal(specification["initialization"], INITIALIZATION, "legacy selection did not use fresh B")
    equal(specification["anchor"]["source_sequence"], 2231, "legacy anchor moved")
    equal(specification["config"]["min_confidence"], 0.7, "legacy selection threshold changed")
    equal(
        analysis["identity_scope"],
        "explicit_anchor_fresh_epoch_then_uninterrupted_geometric_track",
        "legacy identity scope changed",
    )
    events = [row["actor_initialization"] for row in rows if "actor_initialization" in row]
    require(
        len(events) == 1
        and "actor_initialization" in rows[11]
        and rows[11]["source_sequence"] == 2231,
        "fresh anchor event missing or repeated",
    )
    equal(events[0]["schema_version"], 1, "anchor event schema changed")
    equal(
        events[0]["new_perception_calls_for_initialization"],
        0,
        "anchor initialization performed extra perception",
    )
    equal(
        events[0]["perception_calls_for_frame"], 1, "anchor frame reused a wrong perception count"
    )
    equal(analysis["initialization_events"], events, "saved initialization event summary differs")
    equal(
        analysis["initialization_events_sha256"],
        sha(canonical(events).encode()),
        "saved initialization event hash differs",
    )
    full = actor["diagnostics"]
    equal(
        [row["source_sequence"] for row in full],
        list(range(2220, 2305)),
        "saved actor diagnostics dropped or reordered original source frames",
    )
    after = [row for row in full if row["source_sequence"] > 2231]
    counts = {
        "full_visible": sum(row["reference_visibility"] == "visible" for row in full),
        "post_anchor_visible": sum(row["reference_visibility"] == "visible" for row in after),
        "post_anchor_uncertain": sum(row["reference_visibility"] == "uncertain" for row in after),
        "post_anchor_correct": sum(
            row["reference_visibility"] == "visible" and row["outcome"] == "correct_target"
            for row in after
        ),
    }
    equal(len(full), 85, "saved actor report dropped source frames")
    equal(
        {k: counts[k] for k in ("full_visible", "post_anchor_visible", "post_anchor_uncertain")},
        {"full_visible": 60, "post_anchor_visible": 48, "post_anchor_uncertain": 25},
        "legacy visible/uncertain denominators changed",
    )
    equal(
        summary["legacy_actor"]["correct_reference_matches"],
        counts["post_anchor_correct"],
        "summary post-anchor result changed",
    )
    equal(
        summary["legacy_actor"]["visible_reference_frames"],
        counts["post_anchor_visible"],
        "summary post-anchor denominator changed",
    )
    equal(
        summary["legacy_actor"]["uncertain_reference_frames"],
        counts["post_anchor_uncertain"],
        "summary uncertainty was removed",
    )
    equal(
        protocol["legacy"]["initialization"],
        specification["initialization"],
        "saved fresh actor mode differs from protocol",
    )
    equal(
        summary["legacy_actor"]["full_window"],
        {
            "visible_reference_frames": counts["full_visible"],
            "correct_reference_matches": sum(row["outcome"] == "correct_target" for row in full),
            "uncertain_reference_frames": sum(
                row["reference_visibility"] == "uncertain" for row in full
            ),
        },
        "summary full-window scope differs from the saved actor report",
    )
    return counts


def saved_display_unmatched(row, reference, confidence, threshold):
    """Independently locate display misses in saved boxes, without model calls."""
    detections = row["belief"]["observation"]["detections"]
    ordered = sorted(
        (index for index, item in enumerate(detections) if item["confidence"] >= confidence),
        key=lambda index: (-detections[index]["confidence"], index),
    )
    matched = set()
    for index in ordered:
        prediction = detections[index]
        best_identity, best_overlap = None, -1.0
        for item in reference["objects"]:
            if item["object_id"] in matched or item["class_id"] != prediction["class_id"]:
                continue
            first, second = prediction["bbox"], item["bbox"]
            intersection = max(0.0, min(first[2], second[2]) - max(first[0], second[0])) * max(
                0.0, min(first[3], second[3]) - max(first[1], second[1])
            )
            first_area = (first[2] - first[0]) * (first[3] - first[1])
            second_area = (second[2] - second[0]) * (second[3] - second[1])
            overlap = intersection / (first_area + second_area - intersection)
            if overlap > best_overlap:
                best_identity, best_overlap = item["object_id"], overlap
        if best_identity is not None and best_overlap >= threshold:
            matched.add(best_identity)
    return [item["object_id"] for item in reference["objects"] if item["object_id"] not in matched]


def display_comparison_bounds(comparison, reference, report, saved_row):
    """Verify exact display matching while leaving all saved aggregate scores intact."""
    candidate = report["kind"] in {
        "recording_candidate_benchmark",
        "recording_assigned_candidate_benchmark",
    }
    if not candidate or reference is None or reference["split"] != "evaluation":
        equal(comparison, None, "unreviewed/excluded/actor frame gained candidate scoring")
        return False
    require(isinstance(comparison, dict), "reviewed reference lost its display comparison")
    require(
        set(comparison)
        == {
            "scope",
            "inference_performed",
            "iou_threshold",
            "confidence_threshold",
            "unmatched_reference_ids",
        },
        "display comparison fields changed",
    )
    for key, expected in {
        "scope": "display_matching_of_provided_references_only",
        "inference_performed": False,
        "iou_threshold": report["candidate_iou_threshold"],
        "confidence_threshold": report["candidate_confidence_threshold"],
    }.items():
        equal(comparison[key], expected, "display comparison changed its bounded scope")
    equal(report["candidate_iou_threshold"], 0.5, "saved candidate IoU threshold changed")
    equal(report["candidate_confidence_threshold"], 0.25, "saved candidate confidence changed")
    unmatched = comparison["unmatched_reference_ids"]
    require(
        isinstance(unmatched, list)
        and all(isinstance(identity, str) for identity in unmatched)
        and len(set(unmatched)) == len(unmatched),
        "display reference IDs must be an ordered unique subset",
    )
    original = [item["object_id"] for item in reference["objects"]]
    equal(
        unmatched,
        [identity for identity in original if identity in set(unmatched)],
        "display comparison dropped source identity or changed original object order",
    )
    equal(
        unmatched,
        saved_display_unmatched(
            saved_row,
            reference,
            report["candidate_confidence_threshold"],
            report["candidate_iou_threshold"],
        ),
        "display comparison hid or invented a provided-reference miss",
    )
    return bool(unmatched)


def worker(root, expected_config_sha):
    """Runs only inside the new venv, from the copied driver outside any checkout."""
    root = root.absolute()
    config_path = root / "verification-config.json"
    require(file_sha(config_path) == expected_config_sha, "HTTP configuration changed")
    config = read(config_path)
    require(
        config["kind"] == "position_installed_results_http_configuration",
        "unbound HTTP configuration",
    )
    require(
        not (root / "http-verification.json").exists()
        and not (root / "http-failure.json").exists(),
        "HTTP evidence already exists",
    )
    require(
        Path.cwd().resolve() == root.resolve()
        and Path(sys.prefix).resolve() == Path(config["venv"]).resolve(),
        "HTTP verifier must use its new isolated venv and CWD",
    )
    require(file_sha(Path(__file__)) == config["driver_sha256"], "copied HTTP driver changed")
    require(
        "PYTHONPATH" not in os.environ and "PYTHONHOME" not in os.environ,
        "installed verification inherited source paths",
    )
    from PIL import Image

    import maple_vision

    imported = Path(maple_vision.__file__).resolve()
    require(
        imported.is_relative_to(Path(sys.prefix).resolve()),
        "viewer package was imported outside its installation",
    )
    for forbidden in (config["training_checkout"], config["viewer_checkout"]):
        require(
            not imported.is_relative_to(Path(forbidden).resolve()),
            "viewer imported source checkout",
        )
    absent = {name: importlib.util.find_spec(name) is None for name in NATIVE_PACKAGES}
    require(
        all(absent.values()) and not any(name in sys.modules for name in NATIVE_PACKAGES),
        "viewer environment contains a native model runtime",
    )
    equal(
        importlib.metadata.version("maple-vision-platform"),
        VERSION,
        "installed viewer version changed",
    )
    require(
        file_sha(root / "source-identity.json") == config["source_identity_sha256"],
        "final wheel identity changed",
    )
    identity = read(root / "source-identity.json")
    equal(
        snapshot(imported.parent),
        identity["package_files_sha256"],
        "installed package inventory differs from exact Windows wheel",
    )
    for name, digest in identity["package_files_sha256"].items():
        equal(
            file_sha(imported.parent / relative(name)),
            digest,
            "installed package differs from exact Windows wheel",
        )
    equal(
        {
            name: importlib.metadata.version(name)
            for name in identity["required_dependency_versions"]
        },
        identity["required_dependency_versions"],
        "installed dependency versions differ from artifact pins",
    )
    require(
        file_sha(root / "completed-result-binding.json") == config["binding_sha256"],
        "completed result binding changed",
    )
    binding = read(root / "completed-result-binding.json")
    archive, original = Path(config["archive"]), Path(config["original_run"])
    equal(
        snapshot(original), binding["original_run_files_sha256"], "original candidate RUN changed"
    )
    equal(snapshot(archive), binding["archive_files_sha256"], "prepared result archive changed")
    protocol, summary, audit = (
        read(root / "protocol.json"),
        read(archive / "summary.json"),
        read(root / "result-audit.json"),
    )
    require(
        file_sha(root / "protocol.json") == config["protocol_sha256"],
        "frozen protocol bytes changed",
    )
    require(
        file_sha(root / "result-audit.json") == binding["result_audit_sha256"],
        "saved independent audit changed",
    )
    equal(
        file_sha(Path(config["viewer_checkout"]) / "scripts/audit_recording_position_result.py"),
        binding["result_audit_code_sha256"],
        "committed independent audit implementation changed",
    )
    index, windows = completed_contract(
        protocol, summary, audit, config["protocol_sha256"], file_sha(archive / "summary.json")
    )
    equal(read(archive / "index.json"), index, "catalog differs from exact new candidate paths")
    envelope_path = archive / "model/recording-model.json"
    envelope, envelope_sha = read(envelope_path), file_sha(envelope_path)
    equal(envelope_sha, summary["recording_model_contract_sha256"], "saved model envelope changed")
    equal(envelope["contract"], CONTRACT, "model envelope is not the position contract")
    training_identity = git_identity(Path(config["training_checkout"]))
    equal(training_identity, binding["training_source"], "frozen training checkout changed")
    viewer_identity = git_identity(Path(config["viewer_checkout"]))
    equal(viewer_identity, identity["source_checkout"], "final delivery source checkout changed")
    wheel = root / "delivery-evidence" / identity["wheel_member"]
    equal(file_sha(wheel), identity["wheel_sha256"], "extracted final wheel changed")
    equal(
        file_sha(Path(identity["artifact"])),
        identity["artifact_sha256"],
        "original final Windows artifact changed",
    )
    auxiliary_files = {
        root / "verification-config.json": expected_config_sha,
        root / "source-identity.json": config["source_identity_sha256"],
        root / "completed-result-binding.json": config["binding_sha256"],
        root / "protocol.json": config["protocol_sha256"],
        root / "result-audit.json": binding["result_audit_sha256"],
        root / SCRIPT_NAME: config["driver_sha256"],
        wheel: identity["wheel_sha256"],
        Path(identity["artifact"]): identity["artifact_sha256"],
    }
    delivery_evidence = snapshot(root / "delivery-evidence")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    requests = Counter()

    def request(path, body=None, *, raw=False, statuses=(200,)):
        query = Request(
            origin + path,
            data=None if body is None else canonical(body).encode(),
            headers={"Origin": origin, "Content-Type": "application/json"},
        )
        try:
            response = urlopen(query, timeout=120)
        except HTTPError as error:
            response = error
        with response:
            require(
                response.status in statuses, f"unexpected HTTP status {response.status}: {path}"
            )
            require(
                response.headers.get("X-Content-Type-Options") == "nosniff",
                "HTTP protection is missing",
            )
            data = response.read(MAX_JSON_BYTES + 1)
            require(len(data) <= MAX_JSON_BYTES, "HTTP response exceeds bounded display budget")
            requests[("POST" if body is not None else "GET") + "/" + str(response.status)] += 1
        if statuses != (200,):
            return response.status
        return data if raw else json.loads(data)

    executable = Path(sys.prefix) / (
        "Scripts/maple-vision.exe" if os.name == "nt" else "bin/maple-vision"
    )
    command = [
        str(executable),
        "workbench",
        "--workspace",
        str(archive.parent),
        "--port",
        str(port),
    ]
    started = datetime.now(UTC).isoformat()
    began = time.perf_counter()
    log_path = root / "workbench-http.log"
    with log_path.open("xb") as log:
        process = subprocess.Popen(
            command, cwd=root, env=clean_environment(), stdout=log, stderr=subprocess.STDOUT
        )
        try:
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                require(process.poll() is None, "installed workbench exited before binding")
                if f"Uvicorn running on {origin}" in log_path.read_text(errors="replace"):
                    break
                time.sleep(0.05)
            else:
                raise TimeoutError("installed workbench did not bind its loopback port")
            catalog = request("/api/recording-results")
            require(
                catalog["ready"] and catalog["error"] is None and catalog["configured"],
                f"saved catalog rejected: {catalog.get('error')}",
            )
            equal(catalog["location"], str(archive), "normal entry loaded a different archive")
            equal(catalog["inference_performed"], False, "viewer claimed inference")
            require(
                len(catalog["results"]) == 26 and len({e["id"] for e in catalog["results"]}) == 26,
                "viewer omitted or duplicated a result",
            )
            equal(request("/api/jobs"), [], "viewer unexpectedly created a task")
            refs = {r["reference_id"]: r for r in protocol["references"]}
            results, legacy_counts = [], None
            for spec, item in zip(index["entries"], catalog["results"], strict=True):
                rid = Path(spec["recording"]).name
                prefix = "/api/recording-results/" + item["id"]
                detail = request(prefix)
                manifest = read(archive / spec["recording"] / "manifest.json")
                tracking = read(archive / spec["replay"] / "report.json")
                rows = [
                    document(line)
                    for line in read_raw(archive / spec["replay"] / "tracks.jsonl").splitlines()
                ]
                equal(item["title"], spec["title"], "catalog title/order changed")
                equal(item["frames"], windows[rid], "catalog frame denominator changed")
                equal(
                    item["source_range"],
                    [rows[0]["source_sequence"], rows[-1]["source_sequence"]],
                    "catalog source range changed",
                )
                require(
                    len(rows) == windows[rid] == manifest["frame_count"] == len(detail["frames"]),
                    "viewer frame coverage changed",
                )
                equal(
                    detail["tracking_report"], tracking, "viewer changed the saved tracking report"
                )
                equal(
                    detail["source"], tracking["source"], "viewer changed original source identity"
                )
                assert_checks(detail["checks"])
                verify_position_metadata(
                    tracking,
                    protocol,
                    envelope,
                    envelope_sha,
                    protocol["legacy"]["region"] if rid == "legacy-85" else refs[rid]["region"],
                )
                expected_kinds = (
                    ["recording_candidate_benchmark", "recording_actor_benchmark"]
                    if rid == "legacy-85"
                    else ["recording_assigned_candidate_benchmark"]
                )
                equal(
                    [b["kind"] for b in detail["benchmarks"]],
                    expected_kinds,
                    "viewer benchmark kinds/order changed",
                )
                equal(
                    item["benchmark_kinds"], expected_kinds, "catalog benchmark inventory changed"
                )
                saved, labels, report_checks = [], [], []
                for benchmark, shown in zip(spec["benchmarks"], detail["benchmarks"], strict=True):
                    path = archive / benchmark["report"]
                    report, annotation = read(path), read(archive / benchmark["labels"])
                    saved.append(report)
                    labels.append(
                        {
                            r["source_sequence"]: r
                            if report["kind"] != "recording_actor_benchmark"
                            else r["review"]
                            for r in annotation["frames"]
                        }
                    )
                    equal(
                        shown["report"],
                        {k: v for k, v in report.items() if k != "diagnostics"},
                        "viewer changed saved benchmark metrics",
                    )
                    equal(
                        shown["report_sha256"], file_sha(path), "viewer benchmark file hash changed"
                    )
                    assert_checks(shown["checks"])
                    require(
                        len(report["diagnostics"]) == len(rows), "saved report omits diagnostics"
                    )
                    if report["kind"] == "recording_assigned_candidate_benchmark":
                        equal(
                            shown["checks"]["projection_assignment_revalidated"],
                            True,
                            "viewer skipped complete collection/projection verification",
                        )
                        projection = read(archive / benchmark["projection"] / "projection.json")
                        equal(
                            {k: report["reference_projection"][k] for k in projection},
                            projection,
                            "saved assignment projection changed",
                        )
                        equal(
                            report["reference_projection"]["selected_source_sequences"],
                            refs[rid]["selected_sequences"],
                            "viewer changed selected references",
                        )
                        equal(
                            report["reviewed_frames"],
                            len(refs[rid]["selected_sequences"]),
                            "viewer changed reviewed denominator",
                        )
                        for class_id in ("player", "actor_caption"):
                            metric = report["class_metrics_on_complete_frames"][class_id]["micro"]
                            count = refs[rid]["derived_counts"]["class_counts"][class_id]
                            equal(
                                metric["tp"] + metric["fn"],
                                count,
                                "saved reference-object denominator changed",
                            )
                            if count == 0:
                                equal(
                                    metric["recall"], None, "empty reference recall was fabricated"
                                )
                    report_checks.append(
                        {
                            "kind": report["kind"],
                            "sha256": file_sha(path),
                            "checks": shown["checks"],
                        }
                    )
                png_hashes = []
                for sequence, row in enumerate(rows):
                    frame = request(prefix + f"/frames/{sequence}")
                    equal(frame["tracking"], row, "HTTP changed a saved tracking frame")
                    equal(
                        frame["issues"],
                        detail["frames"][sequence]["issues"],
                        "frame issue index differs",
                    )
                    for key in (
                        "sequence",
                        "source_sequence",
                        "timestamp_ms",
                        "source_timestamp_ms",
                    ):
                        equal(
                            detail["frames"][sequence][key],
                            row[key],
                            "viewer changed source/window clock",
                        )
                    require(
                        len(frame["benchmarks"]) == len(saved), "frame omitted a saved benchmark"
                    )
                    unmatched_reference = False
                    for displayed, report, reference_rows in zip(
                        frame["benchmarks"], saved, labels, strict=True
                    ):
                        equal(
                            displayed["kind"],
                            report["kind"],
                            "frame changed a saved benchmark kind",
                        )
                        equal(
                            displayed["diagnostic"],
                            report["diagnostics"][sequence],
                            "HTTP changed a saved frame diagnostic",
                        )
                        equal(
                            displayed["reference"],
                            reference_rows.get(row["source_sequence"]),
                            "HTTP changed original multi-player reference",
                        )
                        unmatched_reference |= display_comparison_bounds(
                            displayed["display_comparison"],
                            displayed["reference"],
                            report,
                            row,
                        )
                    equal(
                        "unmatched_reference" in frame["issues"],
                        unmatched_reference,
                        "frame issue index lost a provided-reference mismatch",
                    )
                    for key, expected in {
                        "detections": len(row["belief"]["observation"]["detections"]),
                        "target_status": row.get("actor_selection", {}).get("status"),
                        "movement_state": row.get("movement", {}).get("state"),
                    }.items():
                        equal(
                            detail["frames"][sequence][key],
                            expected,
                            "frame index changed saved multi-player state",
                        )
                    raw = request(prefix + f"/frames/{sequence}/image", raw=True)
                    with Image.open(io.BytesIO(raw)) as picture:
                        require(
                            picture.format == "PNG"
                            and picture.size == (manifest["width"], manifest["height"]),
                            "HTTP source image format/dimensions changed",
                        )
                        digest = sha(picture.convert("RGB").tobytes())
                    equal(
                        digest,
                        manifest["frames"][sequence]["rgb_sha256"],
                        "HTTP changed original source pixels",
                    )
                    png_hashes.append(
                        {
                            "sequence": sequence,
                            "source_sequence": row["source_sequence"],
                            "rgb_sha256": digest,
                        }
                    )
                gif = request(prefix + "/preview", raw=True)
                equal(sha(gif), tracking["preview_sha256"], "HTTP changed stored preview")
                with Image.open(io.BytesIO(gif)) as picture:
                    require(
                        picture.format == "GIF" and picture.n_frames == tracking["preview_frames"],
                        "GIF frame inventory differs",
                    )
                    for frame_index, mapping in enumerate(tracking["preview"]["mapping"]):
                        picture.seek(frame_index)
                        equal(
                            sha(picture.convert("RGB").tobytes()),
                            mapping["rendered_rgb_sha256"],
                            "GIF pixels differ from saved mapping",
                        )
                        equal(
                            picture.info.get("duration"),
                            mapping["duration_ms"],
                            "GIF timing differs",
                        )
                for suffix in ("", "/image"):
                    request(prefix + f"/frames/{len(rows)}" + suffix, statuses=(404, 422))
                if rid == "legacy-85":
                    legacy_counts = legacy_scope(tracking, rows, saved[1], summary, protocol)
                results.append(
                    {
                        "reference_id": rid,
                        "id": item["id"],
                        "frames_checked": len(rows),
                        "png_checks": png_hashes,
                        "gif_frames_checked": tracking["preview_frames"],
                        "reports": report_checks,
                    }
                )
                print(f"Checked saved window {len(results)}/26: {rid}", flush=True)
            require(
                sum(row["frames_checked"] for row in results) == 413,
                "not every overlapping frame view was read",
            )
            require(
                sum(len(row["reports"]) for row in results) == 27, "not every saved report was read"
            )
            equal(request("/api/content")["models"], ["pixel"], "viewing enabled a candidate model")
            assets = {
                path: request(path, raw=True) for path in ("/", "/static/app.js", "/static/app.css")
            }
            for route, filename in (
                ("/", "index.html"),
                ("/static/app.js", "app.js"),
                ("/static/app.css", "app.css"),
            ):
                equal(
                    sha(assets[route]),
                    identity["package_files_sha256"]["resources/workbench/" + filename],
                    "HTTP UI asset differs from the exact installed Windows wheel bytes",
                )
            require(
                b'id="saved-result-canvas"' in assets["/"]
                and b'id="saved-result-initialization"' in assets["/"],
                "installed result/fresh-anchor UI assets missing",
            )
            for payload in ({"path": "/tmp"}, {"root": ".."}, {"entries": []}):
                request("/api/recording-results/reload", payload, statuses=(422,))
            request("/api/recording-results/" + "0" * 64, statuses=(404,))
            request("/api/recording-results/not-a-hash", statuses=(422,))
            first = "/api/recording-results/" + catalog["results"][0]["id"]
            for invalid in ("-1", "5000", "not-an-integer"):
                for suffix in ("", "/image"):
                    request(first + "/frames/" + invalid + suffix, statuses=(404, 422))
            equal(
                request("/api/recording-results"), catalog, "path probes changed the result catalog"
            )
            equal(
                request("/api/recording-results/reload", {}),
                catalog,
                "read-only reload changed saved results",
            )
            equal(request("/api/jobs"), [], "result reads/reload created jobs")
            equal(
                snapshot(archive),
                binding["archive_files_sha256"],
                "archive changed during HTTP display",
            )
            equal(
                snapshot(original),
                binding["original_run_files_sha256"],
                "original RUN changed during HTTP display",
            )
            equal(
                git_identity(Path(config["training_checkout"])),
                training_identity,
                "training checkout changed during display",
            )
            equal(
                git_identity(Path(config["viewer_checkout"])),
                viewer_identity,
                "viewer checkout changed during display",
            )
            for name, digest in identity["package_files_sha256"].items():
                equal(
                    file_sha(imported.parent / name),
                    digest,
                    "installed package changed during HTTP display",
                )
            equal(
                snapshot(imported.parent),
                identity["package_files_sha256"],
                "installed package inventory changed during HTTP display",
            )
            for path, digest in auxiliary_files.items():
                equal(
                    file_sha(path), digest, "bound verification input changed during HTTP display"
                )
            equal(
                snapshot(root / "delivery-evidence"),
                delivery_evidence,
                "extracted final delivery evidence changed during HTTP display",
            )
            receipt = {
                "schema_version": 1,
                "kind": "position_installed_result_http_acceptance",
                "passed": True,
                "started_at": started,
                "completed_at": datetime.now(UTC).isoformat(),
                "elapsed_seconds": time.perf_counter() - began,
                "package_version": VERSION,
                "installed_import_path": str(imported),
                "isolated_prefix": sys.prefix,
                "actual_windows_artifact_wheel_installed": True,
                "windows_artifact_sha256": identity["artifact_sha256"],
                "wheel_sha256": identity["wheel_sha256"],
                "viewer_source_checkout": viewer_identity,
                "training_source_checkout": training_identity,
                "protocol_sha256": config["protocol_sha256"],
                "summary_sha256": binding["summary_sha256"],
                "result_audit_sha256": binding["result_audit_sha256"],
                "result_audit_code_sha256": binding["result_audit_code_sha256"],
                "recording_model_contract_sha256": envelope_sha,
                "result_input_contract": CONTRACT,
                "source_identity_sha256": config["source_identity_sha256"],
                "completed_result_binding_sha256": config["binding_sha256"],
                "config_sha256": expected_config_sha,
                "driver_sha256": config["driver_sha256"],
                "normal_cli_command": command,
                "transport": "real_loopback_http",
                "http_requests": dict(requests),
                "result_count": 26,
                "overlapping_frame_views_checked": 413,
                "source_png_views_checked": 413,
                "unique_source_frames_claimed": False,
                "saved_reports_checked": 27,
                "display_comparison_scope_and_reference_ids_checked": True,
                "display_matching_from_saved_boxes_independently_checked": True,
                "results": results,
                "legacy_scope": legacy_counts,
                "ui_actor_metrics_scope": "saved_full_window_60_visible",
                "summary_actor_metrics_scope": "strictly_after_anchor_48_visible_25_uncertain",
                "served_assets_sha256": {path: sha(raw) for path, raw in assets.items()},
                "original_run_unchanged": True,
                "archive_unchanged": True,
                "installed_package_unchanged": True,
                "original_delivery_archive_unchanged": True,
                "extracted_delivery_evidence_unchanged": True,
                "bound_verification_inputs_unchanged": True,
                "native_model_runtimes_absent": absent,
                "inference_performed": False,
                "metrics_recomputed": False,
                "model_enabled": False,
                "jobs_created": 0,
                "deployment_promoted": False,
                "native_windows_tested": False,
                "browser_interaction_tested": False,
                "verification_host_platform": sys.platform,
                "global_model_forward_counter": False,
                "development_screening_passed": summary["development_screening"]["passed"],
            }
            save(root / "http-verification.json", receipt)
            return {
                "passed": True,
                "receipt": str(root / "http-verification.json"),
                "sha256": file_sha(root / "http-verification.json"),
                "windows": 26,
                "frames": 413,
                "reports": 27,
            }
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)


def verify(root):
    root = root.absolute()
    config = read(root / "verification-config.json")
    require(
        not (root / "http-verification.json").exists()
        and not (root / "http-failure.json").exists(),
        "HTTP verification output already exists",
    )
    command = [
        config["python"],
        "-I",
        "-B",
        str(root / SCRIPT_NAME),
        "_worker",
        str(root),
        file_sha(root / "verification-config.json"),
    ]
    with (root / "http-worker.log").open("xb") as log:
        subprocess.run(
            command,
            cwd=root,
            env=clean_environment(),
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
            timeout=900,
        )
    receipt = read(root / "http-verification.json")
    require(receipt["passed"] is True, "installed HTTP verification did not pass")
    return {
        "passed": True,
        "receipt": str(root / "http-verification.json"),
        "sha256": file_sha(root / "http-verification.json"),
        "windows": 26,
        "frames": 413,
        "reports": 27,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preparer = commands.add_parser(
        "prepare", help="bind completed v5 results and install the exact final artifact wheel"
    )
    for name in (
        "completed-run",
        "protocol",
        "result-audit",
        "training-checkout",
        "viewer-checkout",
        "delivery-archive",
        "output",
        "base-python",
    ):
        preparer.add_argument("--" + name, type=Path, required=True)
    for name in ("protocol-sha256", "delivery-sha256", "viewer-commit"):
        preparer.add_argument("--" + name, required=True)
    preparer.add_argument("--uv", default="uv")
    verifier = commands.add_parser(
        "verify", help="perform actual installed-wheel loopback HTTP verification"
    )
    verifier.add_argument("root", type=Path)
    internal = commands.add_parser("_worker", help=argparse.SUPPRESS)
    internal.add_argument("root", type=Path)
    internal.add_argument("config_sha256")
    args = parser.parse_args()
    try:
        result = (
            prepare(args)
            if args.command == "prepare"
            else verify(args.root)
            if args.command == "verify"
            else worker(args.root, args.config_sha256)
        )
    except BaseException:
        if args.command == "_worker" and not (args.root / "http-failure.json").exists():
            save(
                args.root / "http-failure.json",
                {
                    "passed": False,
                    "failed_at": datetime.now(UTC).isoformat(),
                    "traceback": traceback.format_exc(),
                    "partial_output_preserved": True,
                },
            )
        raise
    print(canonical(result), flush=True)


if __name__ == "__main__":
    main()
