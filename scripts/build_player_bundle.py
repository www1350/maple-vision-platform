"""Package the exact Windows-verified wheel and reviewable player launch helpers.

This standard-library builder performs no network access and no installation. A
bundle is a Python/Tcl-Tk-dependent synthetic-practice preview, not a standalone
executable or a real-client release. Hashes bind evidence, not publisher identity.
"""

from __future__ import annotations

import argparse
import base64
import configparser
import csv
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path, PurePosixPath

MAX_BUNDLE_BYTES = 256 * 1024 * 1024
MAX_WHEEL_BYTES = 64 * 1024 * 1024
MAX_MEDIA_BYTES = 25_000_000
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_GIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]*)==([A-Za-z0-9][A-Za-z0-9_.+!-]*)\Z")
_VERSION = re.compile(r"[0-9][0-9A-Za-z_.+]*\Z")
_REQUIREMENTS = (
    "requirements-player.txt",
    "requirements-runtime.txt",
    "requirements-workbench.txt",
)
_HELPERS = (
    "Install-Maple.cmd",
    "Start-Workbench.cmd",
    "Start-Practice.cmd",
    "Manage-Versions.cmd",
    "README.txt",
    "install.py",
    "start.py",
    "preview_common.py",
    "manage.py",
    "manager_ui.py",
    "manager_storage.py",
    "manager_programs.py",
    "manager_legacy.py",
    "manager_runtime.py",
    "manager_dependencies.py",
    "manager_private_installation.py",
    "version_manager.py",
    "managed_server.py",
)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _encoded(value) -> bytes:
    return _canonical(value) + b"\n"


def _no_links(path: Path) -> None:
    for item in (path.absolute(), *path.absolute().parents):
        if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
            raise ValueError("Preview inputs and output must not traverse links or junctions")


def _read(path: Path, limit: int, label: str) -> bytes:
    _no_links(path)
    if not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f"{label} must be a bounded regular file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"{label} exceeds its byte budget")
    return raw


def _json(raw: bytes, label: str) -> dict:
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"{label} has duplicate keys")
            value[key] = item
        return value

    def invalid(value):
        raise ValueError(f"{label} has an invalid numeric constant: {value}")

    try:
        result = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid {label}") from exc
    if not isinstance(result, dict):
        raise ValueError(f"{label} must be an object")
    return result


def _relative(value: object) -> str:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError("Expected a portable relative file path")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or str(path) != value
        or any(
            part in {".", ".."} or part.endswith((".", " ")) or any(ord(char) < 32 for char in part)
            for part in path.parts
        )
    ):
        raise ValueError("Expected a portable relative file path")
    return value


def _git(checkout: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(checkout), *arguments], check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def _source(checkout: Path) -> dict:
    _no_links(checkout)
    if _git(checkout, "status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("Build the preview from a clean committed checkout")
    commit = _git(checkout, "rev-parse", "HEAD")
    tree = _git(checkout, "rev-parse", "HEAD^{tree}")
    if not _GIT.fullmatch(commit) or not _GIT.fullmatch(tree):
        raise ValueError("Invalid checked-out Git identity")
    return {"commit": commit, "tree": tree, "tracked_dirty": False}


def _ci_context() -> dict | None:
    """Keep the checked-out merge commit distinct from a pull request's head."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return None
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if not event_path:
        raise ValueError("GitHub packaging requires its bounded event identity")
    event = _json(_read(Path(event_path), 4 * 1024 * 1024, "GitHub event"), "GitHub event")
    pull = event.get("pull_request")
    head = base = None
    if pull is not None:
        if not isinstance(pull, dict):
            raise ValueError("Invalid GitHub pull request event")
        for key in ("head", "base"):
            value = pull.get(key)
            if (
                not isinstance(value, dict)
                or not isinstance(value.get("sha"), str)
                or not _GIT.fullmatch(value["sha"])
            ):
                raise ValueError("Invalid GitHub pull request source identity")
        head, base = pull["head"]["sha"], pull["base"]["sha"]
    return {
        "event_name": os.environ.get("GITHUB_EVENT_NAME"),
        "workflow": os.environ.get("GITHUB_WORKFLOW"),
        "workflow_sha": os.environ.get("GITHUB_SHA"),
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "repository": os.environ.get("GITHUB_REPOSITORY"),
        "pull_request_head_sha": head,
        "pull_request_base_sha": base,
    }


def _tracked_read(checkout: Path, relative: str, limit: int = 4 * 1024 * 1024) -> bytes:
    path = checkout / _relative(relative)
    raw = _read(path, limit, relative)
    expected = _git(checkout, "rev-parse", f"HEAD:{relative}")
    observed = (
        subprocess.run(
            ["git", "-C", str(checkout), "hash-object", f"--path={relative}", "--stdin"],
            input=raw,
            check=True,
            capture_output=True,
        )
        .stdout.decode()
        .strip()
    )
    # Git's clean filters normalize legitimate Windows CRLF checkouts. The
    # wheel and bundle still bind the actual working-tree bytes used to build.
    if observed != expected:
        raise ValueError(f"Input differs from the committed source: {relative}")
    return raw


def _package_files(checkout: Path) -> dict[str, bytes]:
    paths = _git(checkout, "ls-files", "-z", "src/maple_vision").split("\0")
    result = {}
    for relative in paths:
        if not relative:
            continue
        path = PurePosixPath(relative)
        packaged = (
            path.suffix == ".py"
            or path.name == "py.typed"
            or path.parent == PurePosixPath("src/maple_vision/resources")
            and path.suffix == ".yaml"
            or path.parent == PurePosixPath("src/maple_vision/resources/workbench")
            or path.parent == PurePosixPath("src/maple_vision/resources/acceptance")
            and path.suffix == ".json"
            or path.parent == PurePosixPath("src/maple_vision/resources/feedback-practice")
            and path.suffix == ".json"
            or path.parent.parent == PurePosixPath("src/maple_vision/resources/practice")
            and path.suffix == ".json"
        )
        if packaged:
            result[path.relative_to("src").as_posix()] = _tracked_read(checkout, relative)
    required = {
        "maple_vision/__init__.py",
        "maple_vision/cli.py",
        "maple_vision/owned_window.py",
        "maple_vision/owned_desktop_protocol.py",
        "maple_vision/owned_desktop_child.py",
        "maple_vision/owned_desktop_loop.py",
        "maple_vision/owned_desktop_evidence.py",
        "maple_vision/owned_desktop_review.py",
        "maple_vision/owned_desktop_workbench.py",
        "maple_vision/owned_desktop_api.py",
        "maple_vision/owned_desktop_feedback.py",
        "maple_vision/owned_desktop_feedback_workbench.py",
        "maple_vision/resources/workbench/desktop-observation.js",
        "maple_vision/resources/workbench/owned-desktop-practice.js",
        "maple_vision/resources/acceptance/user-acceptance-v1.json",
        "maple_vision/resources/feedback-practice/target-wait-v1.json",
        "maple_vision/resources/practice/classes/throwing_star.json",
        "maple_vision/resources/practice/owned-desktop/throwing_star_ground.json",
        "maple_vision/resources/practice/maps/dead-forest-drill.json",
        "maple_vision/resources/practice/missions/dead-forest-layered-hunt.json",
    }
    if not required <= set(result):
        raise ValueError(
            "Committed player package is missing required entrypoints or practice resources"
        )
    return result


def _wheel(wheel: Path, checkout: Path, raw: bytes) -> dict:
    project = tomllib.loads(_tracked_read(checkout, "pyproject.toml").decode())["project"]
    version = project.get("version")
    if (
        project.get("name") != "maple-vision-platform"
        or not isinstance(version, str)
        or not _VERSION.fullmatch(version)
    ):
        raise ValueError("Unsupported player project identity")
    prefix = f"maple_vision_platform-{version}.dist-info"
    if wheel.name != f"maple_vision_platform-{version}-py3-none-any.whl":
        raise ValueError(
            "Wheel filename differs from the committed package version or pure-Python tag"
        )
    expected_package = _package_files(checkout)
    expected_metadata = {
        f"{prefix}/{name}"
        for name in ("METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD")
    }
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        if (
            not 1 <= len(members) <= 1024
            or sum(item.file_size for item in members) > MAX_WHEEL_BYTES
        ):
            raise ValueError("Wheel exceeds its file or unpacked byte budget")
        names = []
        for item in members:
            name = _relative(item.filename)
            mode = item.external_attr >> 16
            if item.is_dir() or stat.S_ISLNK(mode) or item.flag_bits & 1:
                raise ValueError("Wheel contains a directory, symlink or encrypted member")
            names.append(name)
        if (
            len({name.casefold() for name in names}) != len(names)
            or set(names) != set(expected_package) | expected_metadata
        ):
            raise ValueError("Wheel package inventory differs from committed source")
        payload = {name: archive.read(name) for name in names}
    if any(payload[name] != content for name, content in expected_package.items()):
        raise ValueError("Wheel package content differs from committed source")
    metadata = BytesParser().parsebytes(payload[f"{prefix}/METADATA"])
    if metadata.get("Name") != project["name"] or metadata.get("Version") != version:
        raise ValueError("Wheel metadata identity differs")
    wheel_metadata = BytesParser().parsebytes(payload[f"{prefix}/WHEEL"])
    if (
        wheel_metadata.get_all("Tag") != ["py3-none-any"]
        or wheel_metadata.get("Root-Is-Purelib") != "true"
    ):
        raise ValueError("Player wheel must use the audited pure-Python tag")
    points = configparser.ConfigParser(interpolation=None)
    points.optionxform = str
    points.read_string(payload[f"{prefix}/entry_points.txt"].decode())
    expected_points = {
        "console_scripts": project.get("scripts", {}),
        "gui_scripts": project.get("gui-scripts", {}),
    }
    if {section: dict(points[section]) for section in points.sections()} != expected_points:
        raise ValueError("Wheel entrypoints differ from the committed project")
    record_name = f"{prefix}/RECORD"
    rows = list(csv.reader(io.StringIO(payload[record_name].decode())))
    if (
        len(rows) != len(payload)
        or any(len(row) != 3 for row in rows)
        or len({row[0] for row in rows}) != len(rows)
    ):
        raise ValueError("Invalid wheel RECORD inventory")
    for name, digest, length in rows:
        if name not in payload:
            raise ValueError("Wheel RECORD contains an unknown member")
        if name == record_name:
            if digest or length:
                raise ValueError("Wheel RECORD must not hash itself")
        else:
            expected = (
                "sha256="
                + base64.urlsafe_b64encode(hashlib.sha256(payload[name]).digest())
                .rstrip(b"=")
                .decode()
            )
            if digest != expected or length != str(len(payload[name])):
                raise ValueError("Wheel RECORD differs from its bytes")
    return {
        "name": project["name"],
        "version": version,
        "wheel": f"wheel/{wheel.name}",
        "wheel_sha256": _sha(raw),
    }


def _requirements(files: dict[str, bytes]) -> dict[str, str]:
    versions = {}
    visited = set()
    visiting = set()

    def visit(name):
        if name in visiting:
            raise ValueError("Player requirements must not contain inclusion cycles")
        if name in visited:
            return
        visiting.add(name)
        for line in files[name].decode().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("-r "):
                child = line[3:].strip()
                if child not in files or child == name:
                    raise ValueError(
                        "Player requirements may only include the three bundled pin files"
                    )
                visit(child)
                continue
            match = _PIN.fullmatch(line)
            if match is None:
                raise ValueError("Player dependencies must use exact package==version pins")
            package, version = match.groups()
            package = re.sub(r"[-_.]+", "-", package).lower()
            if package in versions and versions[package] != version:
                raise ValueError("Player requirement files contain conflicting pins")
            versions[package] = version
        visiting.remove(name)
        visited.add(name)

    visit("requirements-player.txt")
    if visited != set(files) or not {
        "numpy",
        "pillow",
        "fastapi",
        "uvicorn",
        "typing-extensions",
    } <= set(versions):
        raise ValueError("Player requirements must include all runtime and workbench pins")
    if any(name in versions for name in ("torch", "torchvision", "ultralytics", "onnxruntime")):
        raise ValueError("This preview must not install training or unapproved model runtimes")
    return dict(sorted(versions.items()))


def _native_evidence(verification: Path, receipt: dict) -> dict[str, bytes]:
    relative = _relative(receipt.get("evidence_directory"))
    if relative != "installed-player/owned-window-first-use":
        raise ValueError("Installed native evidence must use its fixed relative archive path")
    root = verification.parent / relative
    _no_links(root)
    raw = _read(root / "evidence.json", 1_000_000, "native evidence manifest")
    report = _json(raw, "native evidence manifest")
    if (
        report.get("schema_version") != 2
        or report.get("verified") is not True
        or report.get("scope") != "project_owned_native_tk_window"
        or report.get("platform") != "Windows"
    ):
        raise ValueError("Expected verified Windows project-owned native evidence")
    integrity = report.get("integrity")
    digest = _sha(_canonical({key: value for key, value in report.items() if key != "integrity"}))
    if integrity != {"algorithm": "sha256", "manifest_sha256": digest}:
        raise ValueError("Native evidence manifest integrity differs")
    captures, key, replay = (
        report.get("captures"),
        report.get("confirmed_key"),
        report.get("replay"),
    )
    if (
        not isinstance(captures, list)
        or len(captures) != 5
        or not isinstance(key, dict)
        or not isinstance(replay, dict)
    ):
        raise ValueError(
            "Native first-use proof requires five captures, a confirmed key and a replay"
        )
    if (
        replay.get("frame_count") != 5
        or not isinstance(replay.get("frames"), list)
        or len(replay["frames"]) != 5
    ):
        raise ValueError("Native first-use replay frame count differs")
    expected_verification = {
        "verified": True,
        "scope": report["scope"],
        "manifest_sha256": digest,
        "media_files": 7,
        "replay_frames": 5,
    }
    if receipt.get("verification") != expected_verification:
        raise ValueError("Native media differs from the prior decoded verification receipt")
    result = {f"acceptance/{relative}/evidence.json": raw}
    names = {"evidence.json"}
    for item, suffix in [(item, ".png") for item in captures] + [(key, ".png"), (replay, ".gif")]:
        if not isinstance(item, dict):
            raise ValueError("Invalid native media entry")
        name = _relative(item.get("file"))
        if "/" in name or not name.endswith(suffix) or name.casefold() in names:
            raise ValueError("Invalid or duplicate native media name")
        names.add(name.casefold())
        data = _read(root / name, MAX_MEDIA_BYTES, "native media")
        if item.get("file_sha256") != _sha(data):
            raise ValueError("Native media bytes differ from the decoded verification")
        result[f"acceptance/{relative}/{name}"] = data
    entries = list(root.iterdir())
    if len(entries) != len(names) or {path.name.casefold() for path in entries} != names:
        raise ValueError("Native evidence contains extra or missing entries")
    return result


def build_player_bundle(wheel: Path, verification: Path, output: Path, checkout: Path) -> dict:
    """Create a portable ZIP only after the exact installed Windows wheel passes."""
    wheel, verification, output, checkout = map(Path, (wheel, verification, output, checkout))
    _no_links(output)
    if output.exists():
        raise FileExistsError(f"Preview output already exists: {output}")
    if output.suffix.lower() != ".zip":
        raise ValueError("Preview output must be a ZIP file")
    source = _source(checkout)
    wheel_raw = _read(wheel, MAX_WHEEL_BYTES, "player wheel")
    package = _wheel(wheel, checkout, wheel_raw)
    raw_verification = _read(verification, 8 * 1024 * 1024, "installed wheel verification")
    report = _json(raw_verification, "installed wheel verification")
    checks = report.get("checks")
    if not isinstance(checks, dict):
        raise ValueError("Installed wheel verification is missing its checks")
    installed = checks.get("installed_package", {})
    workbench = checks.get("installed_player_workbench", {})
    native = checks.get("installed_native_first_use", {})
    if (
        type(report.get("schema_version")) is not int
        or report["schema_version"] != 1
        or report.get("passed") is not True
        or report.get("platform") != "Windows"
        or report.get("wheel") != wheel.name
        or report.get("wheel_sha256") != package["wheel_sha256"]
        or report.get("source_checkout") != source
        or not isinstance(installed, dict)
        or installed.get("version") != package["version"]
        or not isinstance(workbench, dict)
        or workbench.get("passed") is not True
        or not isinstance(native, dict)
        or native.get("status") != "passed"
    ):
        raise ValueError(
            "Exact wheel, clean source and installed Windows player checks must all pass"
        )
    expected_workbench = {
        "scope": "project_owned_synthetic_practice",
        "examples_argument": None,
        "class_id": "throwing_star",
        "map_pack": "dead-forest-drill",
        "mission": "dead-forest-layered-hunt",
        "confirmed_skill_key": "J",
        "casts": 4,
        "action_replay_verified": True,
        "transport": "real_loopback_http",
    }
    if any(
        key not in workbench or _canonical(workbench[key]) != _canonical(value)
        for key, value in expected_workbench.items()
    ):
        raise ValueError("Installed default workbench did not verify the required bundled route")
    acceptance = workbench.get("acceptance_and_feedback")
    expected_acceptance = {
        "scope": "authored_saved_evidence_not_player_acceptance",
        "passed": True,
        "packaged_plan_sha256": _sha(
            _tracked_read(
                checkout,
                "src/maple_vision/resources/acceptance/user-acceptance-v1.json",
                256 * 1024,
            )
        ),
        "developer_items": 30,
        "user_cases": 15,
        "unqualified_user_write_rejected": True,
        "user_cases_unexecuted": True,
        "preview_matches_zip": True,
        "ready_for_user_acceptance": False,
    }
    if not isinstance(acceptance, dict) or any(
        key not in acceptance or _canonical(acceptance[key]) != _canonical(value)
        for key, value in expected_acceptance.items()
    ):
        raise ValueError("Installed acceptance and feedback checks must match the packaged plan")
    practice = workbench.get("packaged_feedback_practice")
    expected_practice = {
        "scope": "packaged_public_feedback_practice_installed_http_not_user_acceptance",
        "passed": True,
        "source_manifest_sha256": _sha(
            _tracked_read(
                checkout,
                "src/maple_vision/resources/feedback-practice/target-wait-v1.json",
                256 * 1024,
            )
        ),
        "packaged_example_without_recordings_or_tasks": True,
        "actual_nickname_and_chat_masks": True,
        "png_metadata_removed": True,
        "preview_and_zip_bytes_equal": True,
        "source_event_mapping_preserved": True,
        "observed_environment_separate_from_scenario": True,
        "acceptance_catalog_and_attempt_denominator_unchanged": True,
        "persisted_across_server_process_restart": True,
        "ready_for_user_acceptance": False,
    }
    if not isinstance(practice, dict) or any(
        key not in practice or _canonical(practice[key]) != _canonical(value)
        for key, value in expected_practice.items()
    ):
        raise ValueError("Installed feedback practice checks must match the packaged resource")
    observations = workbench.get("user_observations_and_case_evidence")
    expected_observations = {
        "scope": "authored_installed_observations_and_case_http_not_actual_user_acceptance",
        "passed": True,
        "four_empty_note_choices_preserved": True,
        "no_fabricated_release_identity": True,
        "workflow_did_not_write_user_results": True,
        "actual_source_and_output_bytes_bound": True,
        "private_processing_parameters_not_exported": True,
        "developer_results_and_task_denominator_unchanged": True,
        "http_response_does_not_claim_browser_disk_save": True,
        "persisted_across_server_process_restart": True,
        "ready_for_user_acceptance": False,
    }
    if not isinstance(observations, dict) or any(
        key not in observations or _canonical(observations[key]) != _canonical(value)
        for key, value in expected_observations.items()
    ):
        raise ValueError("Installed user observation and case checks must pass before packaging")
    requirements = {name: _tracked_read(checkout, name, 64 * 1024) for name in _REQUIREMENTS}
    requirement_hashes = {name: _sha(raw) for name, raw in requirements.items()}
    if report.get("player_requirements_sha256") != requirement_hashes:
        raise ValueError("Installed player requirements differ from the bundled pins")
    versions = _requirements(requirements)
    files = {
        package["wheel"]: wheel_raw,
        "acceptance/wheel-smoke.json": raw_verification,
        **requirements,
        **_native_evidence(verification, native),
    }
    for name in _HELPERS:
        files[name] = _tracked_read(checkout, f"scripts/player_preview/{name}")
    if sum(len(data) for data in files.values()) > MAX_BUNDLE_BYTES:
        raise ValueError("Preview payload exceeds the bundle byte budget")
    manifest = {
        "schema_version": 1,
        "kind": "maple_player_preview",
        "scope": "project_owned_synthetic_practice",
        "target_platform": "Windows",
        "real_client_execution": False,
        "version_manager": {
            "schema_version": 1,
            "entrypoint": "Manage-Versions.cmd",
            "scope": "managed_project_owned_preview",
            "manager_runtime": "base_python_3.12_tk",
            "data_strategy": "separate_workspace_generations",
        },
        "version_maintenance": {
            "schema_version": 1,
            "entrypoint": "Manage-Versions.cmd",
            "operation": "remove_installed_environment_preserve_data",
            "ownership": "installation_time_file_inventory",
            "reinstall": "new_environment_from_original_package",
        },
        "legacy_preview_import": {
            "schema_version": 1,
            "entrypoint": "Manage-Versions.cmd",
            "operation": "explicit_legacy_preview_data_copy",
            "source_lease": "existing_owner_database_shared_lock",
            "target": "new_workspace_generation",
            "source_normal_snapshot": False,
            "tasks_automatically_started": False,
        },
        "private_offline_installation": {
            "schema_version": 1,
            "mode": "explicit_private_runtime_offline",
            "runtime_candidate": "private-cpython-3.12.16-windows-amd64-v1",
            "dependency_materials_schema": 1,
            "automatic_network_fallback": False,
        },
        "source_checkout": source,
        "ci_context": _ci_context(),
        "package": package,
        "prerequisites": {
            "python": "3.12",
            "python_bits": 64,
            "tk_required": True,
            "dependency_install_requires_network": True,
        },
        "requirements": {
            "entrypoint": "requirements-player.txt",
            "versions": versions,
            "file_sha256": requirement_hashes,
        },
        "verification": {
            "file": "acceptance/wheel-smoke.json",
            "sha256": _sha(raw_verification),
            "native_media_validation": "encoded_hashes_bound_to_prior_decoded_verification",
            "native_manifest_sha256": native["verification"]["manifest_sha256"],
        },
        "files": [
            {"path": name, "bytes": len(raw), "sha256": _sha(raw)}
            for name, raw in sorted(files.items())
        ],
    }
    manifest_raw = _encoded(manifest)
    files["manifest.json"] = manifest_raw
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{output.name}-", dir=output.parent)
    stage = Path(temporary)
    try:
        with (
            os.fdopen(descriptor, "wb") as stream,
            zipfile.ZipFile(
                stream, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
            ) as archive,
        ):
            for name, data in sorted(files.items()):
                info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                archive.writestr(info, data)
        if (
            _source(checkout) != source
            or _read(wheel, MAX_WHEEL_BYTES, "player wheel") != wheel_raw
            or _read(verification, 8 * 1024 * 1024, "installed verification") != raw_verification
        ):
            raise ValueError("Preview source or acceptance inputs changed during packaging")
        # Recheck every external receipt/media input, rather than publishing a
        # stale subset if a parallel writer replaces evidence during packaging.
        if _native_evidence(verification, native) != {
            name: raw
            for name, raw in files.items()
            if name.startswith("acceptance/installed-player/")
        }:
            raise ValueError("Native acceptance evidence changed during packaging")
        bundle_hash = hashlib.sha256()
        with stage.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                bundle_hash.update(block)
        size = stage.stat().st_size
        if size > MAX_BUNDLE_BYTES:
            raise ValueError("Compressed preview exceeds its byte budget")
        os.link(stage, output)
        return {
            "schema_version": 1,
            "created": True,
            "output": str(output.absolute()),
            "bundle_sha256": bundle_hash.hexdigest(),
            "bundle_bytes": size,
            "manifest_sha256": _sha(manifest_raw),
            "wheel_sha256": package["wheel_sha256"],
            "source_checkout": source,
            "ci_context": manifest["ci_context"],
            "package_version": package["version"],
            "files": len(files),
            "scope": manifest["scope"],
            "real_client_execution": False,
            "windows_installed_verification_sha256": _sha(raw_verification),
        }
    finally:
        stage.unlink(missing_ok=True)


def main() -> int:
    checkout = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path)
    parser.add_argument(
        "--verification", type=Path, default=checkout / "artifacts/wheel-smoke.json"
    )
    parser.add_argument("--output-dir", type=Path, default=checkout / "artifacts/player-preview")
    args = parser.parse_args()
    try:
        wheel = args.wheel
        if wheel is None:
            wheels = list((checkout / "dist").glob("*.whl"))
            if len(wheels) != 1:
                raise ValueError("Choose a wheel explicitly or keep exactly one dist/*.whl")
            wheel = wheels[0]
        source = _source(checkout)
        version = tomllib.loads(_tracked_read(checkout, "pyproject.toml").decode())["project"][
            "version"
        ]
        name = f"maple-vision-player-preview-{version}-{source['commit'][:12]}-windows"
        receipt_path = args.output_dir / f"{name}.json"
        if receipt_path.exists() or receipt_path.is_symlink():
            raise FileExistsError(f"Preview receipt already exists: {receipt_path}")
        receipt = build_player_bundle(
            wheel, args.verification, args.output_dir / f"{name}.zip", checkout
        )
        with receipt_path.open("xb") as stream:
            stream.write(_encoded(receipt))
        print(json.dumps(receipt, sort_keys=True, allow_nan=False))
        return 0
    except (
        ValueError,
        OSError,
        KeyError,
        UnicodeError,
        zipfile.BadZipFile,
        subprocess.SubprocessError,
    ) as exc:
        print(f"Preview was not published: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
