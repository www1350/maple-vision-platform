"""Self-authored packaging fixtures; these tests never claim native Windows runs."""

import base64
import configparser
import csv
import hashlib
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from scripts.build_player_bundle import build_player_bundle

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.10.0"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def write_json(path, value):
    path.write_bytes(canonical(value) + b"\n")


def git(root, *arguments):
    return subprocess.run(
        ["git", "-C", str(root), *arguments], check=True, capture_output=True, text=True
    ).stdout.strip()


def create_wheel(checkout, output):
    import zipfile

    files = {
        path.relative_to(checkout / "src").as_posix(): path.read_bytes()
        for path in (checkout / "src").rglob("*")
        if path.is_file()
    }
    metadata = f"maple_vision_platform-{VERSION}.dist-info"
    files[f"{metadata}/METADATA"] = (
        f"Metadata-Version: 2.4\nName: maple-vision-platform\nVersion: {VERSION}\n\n"
        "Unit fixture only.\n"
    ).encode()
    files[f"{metadata}/WHEEL"] = b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    points = configparser.ConfigParser()
    points["console_scripts"] = {"maple-vision": "maple_vision.cli:main"}
    points["gui_scripts"] = {"maple-vision-practice": "maple_vision.owned_window:main"}
    stream = io.StringIO()
    points.write(stream)
    files[f"{metadata}/entry_points.txt"] = stream.getvalue().encode()
    files[f"{metadata}/top_level.txt"] = b"maple_vision\n"
    record_name = f"{metadata}/RECORD"
    record = io.StringIO(newline="")
    writer = csv.writer(record)
    for name, raw in sorted(files.items()):
        digest = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b"=").decode()
        writer.writerow((name, "sha256=" + digest, str(len(raw))))
    writer.writerow((record_name, "", ""))
    files[record_name] = record.getvalue().encode()
    with zipfile.ZipFile(output, "w") as archive:
        for name, raw in sorted(files.items()):
            archive.writestr(name, raw)


def native_fixture(root):
    root.mkdir(parents=True)
    frames = []
    captures = []
    for index in range(5):
        image = Image.new("RGB", (4, 4), (20 + index * 30, 60, 120))
        path = root / f"{index:02}.png"
        image.save(path)
        frames.append(image)
        captures.append(
            {
                "label": f"unit fixture {index}",
                "file": path.name,
                "file_sha256": sha(path.read_bytes()),
                "rgb_sha256": sha(image.tobytes()),
                "width": 4,
                "height": 4,
            }
        )
    key = root / "confirmed-key.png"
    frames[0].save(key)
    replay = root / "replay.gif"
    frames[0].save(replay, save_all=True, append_images=frames[1:], duration=100)
    replay_frames = []
    with Image.open(replay) as image:
        for index in range(image.n_frames):
            image.seek(index)
            replay_frames.append(
                {
                    "index": index,
                    "duration_ms": 100,
                    "rgb_sha256": sha(image.convert("RGB").tobytes()),
                }
            )
    report = {
        "schema_version": 2,
        "verified": True,
        "scope": "project_owned_native_tk_window",
        "platform": "Windows",
        "unit_fixture": "Self-authored metadata; no Windows execution occurred in this unit test",
        "captures": captures,
        "confirmed_key": {
            "file": key.name,
            "file_sha256": sha(key.read_bytes()),
            "rgb_sha256": sha(frames[0].tobytes()),
            "width": 4,
            "height": 4,
        },
        "replay": {
            "file": replay.name,
            "file_sha256": sha(replay.read_bytes()),
            "width": 4,
            "height": 4,
            "frame_count": 5,
            "frames": replay_frames,
        },
    }
    digest = sha(canonical(report))
    report["integrity"] = {"algorithm": "sha256", "manifest_sha256": digest}
    write_json(root / "evidence.json", report)
    return {
        "verified": True,
        "scope": "project_owned_native_tk_window",
        "manifest_sha256": digest,
        "media_files": 7,
        "replay_frames": 5,
    }


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".gitignore").write_text("artifacts/\ndist/\n")
    (checkout / ".gitattributes").write_text(
        "src/maple_vision/resources/acceptance/*.json text eol=lf\n"
        + "\n".join(
            line
            for line in (ROOT / ".gitattributes").read_text().splitlines()
            if line.startswith("src/maple_vision/resources/feedback-practice/")
        )
        + "\n",
        encoding="utf-8",
    )
    (checkout / "pyproject.toml").write_text(f'''[project]
name = "maple-vision-platform"
version = "{VERSION}"
[project.scripts]
maple-vision = "maple_vision.cli:main"
[project.gui-scripts]
maple-vision-practice = "maple_vision.owned_window:main"
''')
    package = checkout / "src/maple_vision"
    package.mkdir(parents=True)
    for name in (
        "__init__.py",
        "cli.py",
        "owned_window.py",
        "owned_desktop_protocol.py",
        "owned_desktop_child.py",
        "owned_desktop_loop.py",
        "owned_desktop_evidence.py",
        "owned_desktop_review.py",
        "owned_desktop_workbench.py",
        "owned_desktop_api.py",
        "owned_desktop_feedback.py",
        "owned_desktop_feedback_workbench.py",
    ):
        (package / name).write_text("# Self-authored packaging fixture; never executed.\n")
    observation_ui = package / "resources/workbench/desktop-observation.js"
    observation_ui.parent.mkdir(parents=True)
    observation_ui.write_text("// Self-authored packaging fixture; never executed.\n")
    (observation_ui.parent / "owned-desktop-practice.js").write_text(
        "// Self-authored packaging fixture; never executed.\n"
    )
    plan = package / "resources/acceptance/user-acceptance-v1.json"
    plan.parent.mkdir(parents=True)
    plan.write_bytes((ROOT / "engineering/user-acceptance-v1.json").read_bytes())
    feedback_practice = package / "resources/feedback-practice/target-wait-v1.json"
    feedback_practice.parent.mkdir(parents=True)
    feedback_practice.write_bytes(
        (ROOT / "src/maple_vision/resources/feedback-practice/target-wait-v1.json").read_bytes()
    )
    for name in (
        "classes/throwing_star.json",
        "owned-desktop/throwing_star_ground.json",
        "maps/dead-forest-drill.json",
        "missions/dead-forest-layered-hunt.json",
    ):
        path = package / "resources/practice" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"unit_fixture":true}\n')
    assets = checkout / "scripts/player_preview"
    assets.parent.mkdir()
    shutil.copytree(
        ROOT / "scripts/player_preview", assets, ignore=shutil.ignore_patterns("__pycache__")
    )
    requirements = {
        "requirements-runtime.txt": b"numpy==2.5.5\nPillow==13.0.0\n",
        "requirements-workbench.txt": b"fastapi==0.165.0\nuvicorn==0.54.0\n",
        "requirements-player.txt": (
            b"-r requirements-runtime.txt\n-r requirements-workbench.txt\n"
            b"typing_extensions==4.16.0\n"
        ),
    }
    for name, raw in requirements.items():
        (checkout / name).write_bytes(raw)
    git(checkout, "init", "-q")
    git(checkout, "config", "core.autocrlf", "input")
    git(checkout, "add", ".")
    git(
        checkout,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "self-authored bundle fixture",
    )
    source = {
        "commit": git(checkout, "rev-parse", "HEAD"),
        "tree": git(checkout, "rev-parse", "HEAD^{tree}"),
        "tracked_dirty": False,
    }
    dist = checkout / "dist"
    dist.mkdir()
    wheel = dist / f"maple_vision_platform-{VERSION}-py3-none-any.whl"
    create_wheel(checkout, wheel)
    evidence = checkout / "artifacts/installed-player/owned-window-first-use"
    native = native_fixture(evidence)
    report = {
        "schema_version": 1,
        "passed": True,
        "platform": "Windows",
        "wheel": wheel.name,
        "wheel_sha256": sha(wheel.read_bytes()),
        "source_checkout": source,
        "player_requirements_sha256": {name: sha(raw) for name, raw in requirements.items()},
        "checks": {
            "installed_package": {
                "version": VERSION,
                "module": "C:\\unit-fixture\\venv\\Lib\\site-packages\\maple_vision\\__init__.py",
            },
            "installed_player_workbench": {
                "passed": True,
                "scope": "project_owned_synthetic_practice",
                "examples_argument": None,
                "class_id": "throwing_star",
                "map_pack": "dead-forest-drill",
                "mission": "dead-forest-layered-hunt",
                "confirmed_skill_key": "J",
                "casts": 4,
                "action_replay_verified": True,
                "transport": "real_loopback_http",
                "browser_clicks_tested": False,
                "acceptance_and_feedback": {
                    "scope": "authored_saved_evidence_not_player_acceptance",
                    "passed": True,
                    "packaged_plan_sha256": sha(plan.read_bytes()),
                    "developer_items": 30,
                    "user_cases": 15,
                    "unqualified_user_write_rejected": True,
                    "user_cases_unexecuted": True,
                    "preview_matches_zip": True,
                    "ready_for_user_acceptance": False,
                },
                "packaged_feedback_practice": {
                    "scope": "packaged_public_feedback_practice_installed_http_not_user_acceptance",
                    "passed": True,
                    "source_manifest_sha256": sha(feedback_practice.read_bytes()),
                    "packaged_example_without_recordings_or_tasks": True,
                    "actual_nickname_and_chat_masks": True,
                    "png_metadata_removed": True,
                    "preview_and_zip_bytes_equal": True,
                    "source_event_mapping_preserved": True,
                    "observed_environment_separate_from_scenario": True,
                    "acceptance_catalog_and_attempt_denominator_unchanged": True,
                    "persisted_across_server_process_restart": True,
                    "ready_for_user_acceptance": False,
                },
                "user_observations_and_case_evidence": {
                    "scope": (
                        "authored_installed_observations_and_case_http_not_actual_user_acceptance"
                    ),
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
                },
            },
            "installed_native_first_use": {
                "status": "passed",
                "evidence_directory": "installed-player/owned-window-first-use",
                "verification": native,
                "loaded_module": (
                    "C:\\unit-fixture\\venv\\Lib\\site-packages\\maple_vision\\owned_window.py"
                ),
            },
        },
    }
    verification = checkout / "artifacts/wheel-smoke.json"
    write_json(verification, report)
    return {
        "checkout": checkout,
        "wheel": wheel,
        "verification": verification,
        "report": report,
        "evidence": evidence,
        "output": tmp_path / "preview.zip",
    }


def build(case):
    return build_player_bundle(
        case["wheel"], case["verification"], case["output"], case["checkout"]
    )


@pytest.mark.parametrize("change", ["missing", "failed", "wrong_plan", "false_ready"])
def test_installed_acceptance_evidence_is_required(inputs, change):
    checks = inputs["report"]["checks"]["installed_player_workbench"]
    if change == "missing":
        checks.pop("acceptance_and_feedback")
    elif change == "failed":
        checks["acceptance_and_feedback"]["passed"] = False
    elif change == "wrong_plan":
        checks["acceptance_and_feedback"]["packaged_plan_sha256"] = "f" * 64
    else:
        checks["acceptance_and_feedback"]["ready_for_user_acceptance"] = True
    write_json(inputs["verification"], inputs["report"])
    with pytest.raises(ValueError, match="acceptance and feedback"):
        build(inputs)
    assert not inputs["output"].exists()


@pytest.mark.parametrize(
    "change", ["missing", "failed", "wrong_resource", "no_restart", "false_ready", "int_true"]
)
def test_installed_feedback_practice_evidence_is_required(inputs, change):
    checks = inputs["report"]["checks"]["installed_player_workbench"]
    if change == "missing":
        checks.pop("packaged_feedback_practice")
    else:
        practice = checks["packaged_feedback_practice"]
        if change == "failed":
            practice["passed"] = False
        elif change == "wrong_resource":
            practice["source_manifest_sha256"] = "f" * 64
        elif change == "no_restart":
            practice["persisted_across_server_process_restart"] = False
        elif change == "false_ready":
            practice["ready_for_user_acceptance"] = True
        else:
            practice["actual_nickname_and_chat_masks"] = 1
    write_json(inputs["verification"], inputs["report"])
    with pytest.raises(ValueError, match="feedback practice"):
        build(inputs)
    assert not inputs["output"].exists()


@pytest.mark.parametrize("change", ["missing", "failed", "no_restart", "false_ready", "int_true"])
def test_installed_user_observation_and_case_evidence_is_required(inputs, change):
    checks = inputs["report"]["checks"]["installed_player_workbench"]
    if change == "missing":
        checks.pop("user_observations_and_case_evidence")
    else:
        observations = checks["user_observations_and_case_evidence"]
        if change == "failed":
            observations["passed"] = False
        elif change == "no_restart":
            observations["persisted_across_server_process_restart"] = False
        elif change == "false_ready":
            observations["ready_for_user_acceptance"] = True
        else:
            observations["four_empty_note_choices_preserved"] = 1
    write_json(inputs["verification"], inputs["report"])
    with pytest.raises(ValueError, match="user observation and case"):
        build(inputs)
    assert not inputs["output"].exists()


def extract(case, tmp_path):
    import zipfile

    build(case)
    root = tmp_path / "extracted"
    with zipfile.ZipFile(case["output"]) as archive:
        archive.extractall(root)
    return root


def load_helper(monkeypatch, name):
    directory = ROOT / "scripts/player_preview"
    monkeypatch.syspath_prepend(str(directory))
    specification = importlib.util.spec_from_file_location(
        f"preview_test_{name}", directory / f"{name}.py"
    )
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def test_bundle_exact_inventory_hashes_source_and_requirements_without_network(
    inputs, tmp_path, monkeypatch
):
    import zipfile

    receipt = build(inputs)
    assert receipt["created"] is True and receipt["real_client_execution"] is False
    assert receipt["bundle_sha256"] == sha(inputs["output"].read_bytes())
    assert receipt["source_checkout"] == inputs["report"]["source_checkout"]
    assert receipt["ci_context"] is None
    with zipfile.ZipFile(inputs["output"]) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert set(archive.namelist()) == {item["path"] for item in manifest["files"]} | {
            "manifest.json"
        }
        assert manifest["prerequisites"] == {
            "python": "3.12",
            "python_bits": 64,
            "tk_required": True,
            "dependency_install_requires_network": True,
        }
        assert manifest["requirements"]["versions"]["typing-extensions"] == "4.16.0"
        assert manifest["version_manager"] == {
            "schema_version": 1,
            "entrypoint": "Manage-Versions.cmd",
            "scope": "managed_project_owned_preview",
            "manager_runtime": "base_python_3.12_tk",
            "data_strategy": "separate_workspace_generations",
        }
        assert manifest["version_maintenance"] == {
            "schema_version": 1,
            "entrypoint": "Manage-Versions.cmd",
            "operation": "remove_installed_environment_preserve_data",
            "ownership": "installation_time_file_inventory",
            "reinstall": "new_environment_from_original_package",
        }
        assert manifest["legacy_preview_import"] == {
            "schema_version": 1,
            "entrypoint": "Manage-Versions.cmd",
            "operation": "explicit_legacy_preview_data_copy",
            "source_lease": "existing_owner_database_shared_lock",
            "target": "new_workspace_generation",
            "source_normal_snapshot": False,
            "tasks_automatically_started": False,
        }
        assert {
            "Manage-Versions.cmd",
            "manage.py",
            "manager_ui.py",
            "manager_storage.py",
            "manager_programs.py",
            "manager_legacy.py",
            "manager_runtime.py",
            "version_manager.py",
            "managed_server.py",
        } <= set(archive.namelist())
        resource = "maple_vision/resources/feedback-practice/target-wait-v1.json"
        with zipfile.ZipFile(io.BytesIO(archive.read(manifest["package"]["wheel"]))) as wheel:
            assert wheel.read(resource) == (ROOT / "src" / resource).read_bytes()
            for name in (
                "owned_desktop_protocol.py",
                "owned_desktop_child.py",
                "owned_desktop_loop.py",
                "owned_desktop_evidence.py",
                "owned_desktop_review.py",
                "owned_desktop_workbench.py",
                "owned_desktop_api.py",
                "owned_desktop_feedback.py",
                "owned_desktop_feedback_workbench.py",
                "resources/workbench/owned-desktop-practice.js",
                "resources/practice/owned-desktop/throwing_star_ground.json",
            ):
                packaged = "maple_vision/" + name
                assert wheel.read(packaged) == (inputs["checkout"] / "src" / packaged).read_bytes()
        assert (
            manifest["verification"]["native_media_validation"]
            == "encoded_hashes_bound_to_prior_decoded_verification"
        )
        for item in manifest["files"]:
            raw = archive.read(item["path"])
            assert item["sha256"] == sha(raw) and item["bytes"] == len(raw)
        root = tmp_path / "unpacked"
        archive.extractall(root)
    common = load_helper(monkeypatch, "preview_common")
    assert common.verify_bundle(root) == manifest
    second = {**inputs, "output": tmp_path / "second.zip"}
    assert build(second)["bundle_sha256"] == receipt["bundle_sha256"]


@pytest.mark.parametrize(
    "member",
    [
        "owned_desktop_protocol.py",
        "owned_desktop_child.py",
        "owned_desktop_loop.py",
        "owned_desktop_evidence.py",
        "owned_desktop_review.py",
        "owned_desktop_workbench.py",
        "owned_desktop_api.py",
        "owned_desktop_feedback.py",
        "owned_desktop_feedback_workbench.py",
        "resources/workbench/owned-desktop-practice.js",
        "resources/practice/owned-desktop/throwing_star_ground.json",
    ],
)
def test_owned_desktop_source_and_ground_class_are_required_in_bundle(inputs, member):
    checkout = inputs["checkout"]
    git(checkout, "rm", "src/maple_vision/" + member)
    git(
        checkout,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "self-authored incomplete package fixture",
    )
    with pytest.raises(ValueError, match="missing required entrypoints or practice resources"):
        build(inputs)
    assert not inputs["output"].exists()


@pytest.mark.parametrize(
    "change", ["missing_helper", "missing_contract", "schema_bool", "snapshot_int", "tasks_int"]
)
def test_legacy_import_bundle_contract_cannot_be_partially_published(
    inputs, tmp_path, monkeypatch, change
):
    root = extract(inputs, tmp_path)
    manifest = json.loads((root / "manifest.json").read_bytes())
    if change == "missing_helper":
        (root / "manager_legacy.py").unlink()
        manifest["files"] = [row for row in manifest["files"] if row["path"] != "manager_legacy.py"]
    elif change == "missing_contract":
        manifest.pop("legacy_preview_import")
    elif change == "schema_bool":
        manifest["legacy_preview_import"]["schema_version"] = True
    elif change == "snapshot_int":
        manifest["legacy_preview_import"]["source_normal_snapshot"] = 0
    else:
        manifest["legacy_preview_import"]["tasks_automatically_started"] = 0
    write_json(root / "manifest.json", manifest)
    common = load_helper(monkeypatch, "preview_common")
    with pytest.raises(ValueError, match="legacy preview import contract"):
        common.verify_bundle(root)


@pytest.mark.parametrize(
    "mutation",
    [
        "linux",
        "failed",
        "wrong_wheel",
        "wrong_source",
        "dirty_receipt",
        "missing_native",
        "wrong_native_proof",
        "old_requirements",
        "missing_route",
        "wrong_key",
        "explicit_examples",
    ],
)
def test_failed_stale_or_incomplete_acceptance_cannot_create_delivery(inputs, mutation):
    report = inputs["report"]
    if mutation == "linux":
        report["platform"] = "Linux"
    elif mutation == "failed":
        report["passed"] = False
    elif mutation == "wrong_wheel":
        report["wheel_sha256"] = "0" * 64
    elif mutation == "wrong_source":
        report["source_checkout"]["commit"] = "0" * 40
    elif mutation == "dirty_receipt":
        report["source_checkout"]["tracked_dirty"] = True
    elif mutation == "missing_native":
        report["checks"]["installed_native_first_use"]["status"] = "not_run"
    elif mutation == "wrong_native_proof":
        report["checks"]["installed_native_first_use"]["verification"]["manifest_sha256"] = "0" * 64
    elif mutation == "old_requirements":
        report["player_requirements_sha256"]["requirements-runtime.txt"] = "0" * 64
    elif mutation == "missing_route":
        report["checks"]["installed_player_workbench"]["casts"] = 0
    elif mutation == "wrong_key":
        report["checks"]["installed_player_workbench"]["confirmed_skill_key"] = "S"
    elif mutation == "explicit_examples":
        report["checks"]["installed_player_workbench"]["examples_argument"] = "checkout/examples"
    write_json(inputs["verification"], report)
    with pytest.raises(ValueError):
        build(inputs)
    assert not inputs["output"].exists()


def test_matching_old_wheel_receipt_cannot_be_relabelled_as_new_source(inputs):
    source = inputs["checkout"] / "src/maple_vision/cli.py"
    source.write_text("# Changed implementation after the accepted wheel was built.\n")
    git(inputs["checkout"], "add", str(source))
    git(
        inputs["checkout"],
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "new untested source",
    )
    inputs["report"]["source_checkout"].update(
        commit=git(inputs["checkout"], "rev-parse", "HEAD"),
        tree=git(inputs["checkout"], "rev-parse", "HEAD^{tree}"),
    )
    write_json(inputs["verification"], inputs["report"])
    with pytest.raises(ValueError, match="Wheel package content differs"):
        build(inputs)


@pytest.mark.parametrize("mutation", ["image", "manifest", "extra", "traversal", "symlink"])
def test_native_media_is_bound_to_the_existing_decoded_receipt(inputs, mutation, tmp_path):
    if mutation == "image":
        (inputs["evidence"] / "00.png").write_bytes(b"changed")
    elif mutation == "manifest":
        path = inputs["evidence"] / "evidence.json"
        report = json.loads(path.read_bytes())
        report["captures"][0]["label"] = "different"
        write_json(path, report)
    elif mutation == "extra":
        (inputs["evidence"] / "extra").mkdir()
    elif mutation == "traversal":
        inputs["report"]["checks"]["installed_native_first_use"]["evidence_directory"] = (
            "../outside"
        )
        write_json(inputs["verification"], inputs["report"])
    else:
        path = inputs["evidence"] / "00.png"
        copied = tmp_path / "copy.png"
        path.rename(copied)
        try:
            path.symlink_to(copied)
        except (OSError, NotImplementedError):
            pytest.skip("Symlinks unavailable")
    with pytest.raises(ValueError):
        build(inputs)
    assert not inputs["output"].exists()


@pytest.mark.parametrize("mutation", ["traversal", "duplicate", "extra", "record"])
def test_wheel_inventory_and_internal_record_are_validated_even_when_receipt_rehashed(
    inputs, mutation
):
    import zipfile

    with zipfile.ZipFile(inputs["wheel"]) as archive:
        files = [(item.filename, archive.read(item)) for item in archive.infolist()]
    if mutation == "traversal":
        files.append(("../escape.py", b"bad"))
    elif mutation == "duplicate":
        files.append(files[0])
    elif mutation == "extra":
        files.append(("untracked.py", b"bad"))
    else:
        files = [
            (name, b"bad,sha256=bad,3\n" if name.endswith("/RECORD") else raw)
            for name, raw in files
        ]
    with zipfile.ZipFile(inputs["wheel"], "w") as archive:
        for name, raw in files:
            archive.writestr(name, raw)
    inputs["report"]["wheel_sha256"] = sha(inputs["wheel"].read_bytes())
    write_json(inputs["verification"], inputs["report"])
    with pytest.raises(ValueError):
        build(inputs)


def test_dirty_checkout_and_create_only_destination_are_not_overwritten(inputs):
    path = inputs["checkout"] / "requirements-player.txt"
    before = path.read_bytes()
    path.write_bytes(before + b"unreviewed>=1\n")
    with pytest.raises(ValueError, match="clean committed checkout"):
        build(inputs)
    path.write_bytes(before)
    build(inputs)
    output = inputs["output"].read_bytes()
    with pytest.raises(FileExistsError):
        build(inputs)
    assert inputs["output"].read_bytes() == output


def test_ci_merge_identity_and_pull_request_head_remain_distinct(inputs, tmp_path, monkeypatch):
    event = tmp_path / "event.json"
    write_json(event, {"pull_request": {"head": {"sha": "a" * 40}, "base": {"sha": "b" * 40}}})
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_SHA", "c" * 40)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    receipt = build(inputs)
    assert receipt["ci_context"]["pull_request_head_sha"] == "a" * 40
    assert receipt["ci_context"]["pull_request_base_sha"] == "b" * 40
    assert receipt["ci_context"]["workflow_sha"] == "c" * 40
    assert receipt["source_checkout"]["commit"] == git(inputs["checkout"], "rev-parse", "HEAD")


def test_extracted_helper_rejects_changed_payload_before_any_install(inputs, tmp_path, monkeypatch):
    root = extract(inputs, tmp_path)
    common = load_helper(monkeypatch, "preview_common")
    (root / "requirements-player.txt").write_text("different==1\n")
    with pytest.raises(ValueError, match="Preview file changed"):
        common.verify_bundle(root)
    assert not (root / ".venv").exists()


def test_launch_requires_completed_exact_install_and_keeps_user_data_outside_bundle(
    inputs, tmp_path, monkeypatch
):
    root = extract(inputs, tmp_path)
    starter = load_helper(monkeypatch, "start")
    with pytest.raises(ValueError, match="Missing regular bundle file"):
        starter.command(root, "workbench", tmp_path / "user-data", 8765)
    manifest = json.loads((root / "manifest.json").read_bytes())
    write_json(
        root / "installation.json",
        {
            "installed": True,
            "package": manifest["package"],
            "source_checkout": manifest["source_checkout"],
        },
    )
    python = root / ".venv/Scripts/python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"unit fixture only")
    with pytest.raises(ValueError, match="outside the application"):
        starter.command(root, "workbench", root / "user-data", 8765)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "user-profile"))
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
    arguments = starter.command(root, "workbench", None, port)
    assert arguments == [
        str(python),
        "-m",
        "maple_vision",
        "workbench",
        "--workspace",
        str(tmp_path / "user-profile/MapleVision/preview"),
        "--port",
        str(port),
        "--installed-bundle",
        str(root),
    ]
    assert not (tmp_path / "user-profile").exists()
    assert starter.command(root, "practice", None, port) == [
        str(python),
        "-m",
        "maple_vision.owned_window",
    ]


def test_busy_port_is_reported_without_claiming_or_stopping_the_existing_server(
    inputs, tmp_path, monkeypatch
):
    root = extract(inputs, tmp_path)
    starter = load_helper(monkeypatch, "start")
    manifest = json.loads((root / "manifest.json").read_bytes())
    write_json(
        root / "installation.json",
        {
            "installed": True,
            "package": manifest["package"],
            "source_checkout": manifest["source_checkout"],
        },
    )
    python = root / ".venv/Scripts/python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"unit fixture only")
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        with pytest.raises(OSError):
            starter.command(root, "workbench", tmp_path / "workspace", port)
        assert server.getsockname()[1] == port
    assert not (tmp_path / "workspace").exists()


@pytest.fixture
def installed_preview(inputs, tmp_path, monkeypatch):
    root = extract(inputs, tmp_path)
    starter = load_helper(monkeypatch, "start")
    manifest = json.loads((root / "manifest.json").read_bytes())
    write_json(
        root / "installation.json",
        {
            "installed": True,
            "package": manifest["package"],
            "source_checkout": manifest["source_checkout"],
        },
    )
    python = root / ".venv/Scripts/python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"unit fixture only")
    return root, starter


@pytest.mark.parametrize("suffix", ["", "user-data"])
def test_launch_rejects_parent_segments_resolving_inside_bundle(
    installed_preview, tmp_path, suffix
):
    root, starter = installed_preview
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    workspace = sibling / ".." / root.name / suffix
    assert not workspace.is_relative_to(root)
    with pytest.raises(ValueError, match="outside the application"):
        starter.command(root, "workbench", workspace, 8765)
    assert not (root / "user-data").exists()


@pytest.mark.parametrize("link_kind", ["symlink", "junction"])
def test_launch_rejects_directory_links_resolving_inside_bundle(
    installed_preview, tmp_path, link_kind
):
    root, starter = installed_preview
    link = tmp_path / "linked-workspace"
    if link_kind == "junction":
        if os.name != "nt":
            pytest.skip("directory junctions are Windows-only")
        result = subprocess.run(
            ["cmd", "/d", "/c", "mklink", "/J", str(link), str(root)],
            capture_output=True,
        )
        if result.returncode != 0:
            pytest.skip("this environment cannot create directory junctions")
    else:
        try:
            link.symlink_to(root, target_is_directory=True)
        except OSError:
            pytest.skip("this environment cannot create directory symlinks")
    try:
        assert link.resolve() == root.resolve()
        with pytest.raises(ValueError, match="outside the application"):
            starter.command(root, "workbench", link / "user-data", 8765)
        assert not (root / "user-data").exists()
    finally:
        if link_kind == "junction":
            link.rmdir()
        else:
            link.unlink()


def test_launch_uses_resolved_explicit_outside_workspace(installed_preview, tmp_path):
    root, starter = installed_preview
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    root_alias = sibling / ".." / root.name
    workspace = sibling / ".." / "outside-workspace" / "new-data"
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
    arguments = starter.command(root_alias, "workbench", workspace, port)
    assert arguments[0] == str(root.resolve() / ".venv/Scripts/python.exe")
    assert arguments[arguments.index("--workspace") + 1] == str(workspace.resolve())
    assert not workspace.exists()


def test_install_preserves_an_existing_environment(inputs, tmp_path, monkeypatch):
    from types import SimpleNamespace

    root = extract(inputs, tmp_path)
    installer = load_helper(monkeypatch, "install")
    monkeypatch.setattr(installer, "os", SimpleNamespace(name="nt"))
    environment = root / ".venv"
    environment.mkdir()
    marker = environment / "keep.txt"
    marker.write_text("Existing environment remains")
    with pytest.raises(FileExistsError, match="already has an environment"):
        installer.install(root)
    assert marker.read_text() == "Existing environment remains"
    assert not (root / "installation.json").exists()


def test_windows_crlf_checkout_uses_git_clean_filters_and_actual_wheel_bytes(inputs):
    original = inputs["checkout"]
    checkout = original.parent / "windows-checkout"
    # A fresh checkout under autocrlf creates CRLF working bytes while retaining
    # LF Git blobs. Changing the setting in an existing checkout does not.
    git(
        original,
        "clone",
        "--quiet",
        "--config",
        "core.autocrlf=true",
        str(original),
        str(checkout),
    )
    shutil.copytree(original / "artifacts", checkout / "artifacts")
    (checkout / "dist").mkdir()
    inputs["checkout"] = checkout
    inputs["wheel"] = checkout / "dist" / inputs["wheel"].name
    inputs["verification"] = checkout / "artifacts/wheel-smoke.json"
    inputs["evidence"] = checkout / "artifacts/installed-player/owned-window-first-use"
    committed = subprocess.run(
        ["git", "-C", str(checkout), "show", "HEAD:src/maple_vision/cli.py"],
        check=True,
        capture_output=True,
    ).stdout
    assert b"\r\n" not in committed
    assert b"\r\n" in (checkout / "src/maple_vision/cli.py").read_bytes()
    assert (
        checkout / "src/maple_vision/resources/acceptance/user-acceptance-v1.json"
    ).read_bytes() == (ROOT / "engineering/user-acceptance-v1.json").read_bytes()
    assert (
        checkout / "src/maple_vision/resources/feedback-practice/target-wait-v1.json"
    ).read_bytes() == (
        ROOT / "src/maple_vision/resources/feedback-practice/target-wait-v1.json"
    ).read_bytes()
    assert git(checkout, "status", "--porcelain") == ""
    create_wheel(checkout, inputs["wheel"])
    inputs["report"]["wheel_sha256"] = sha(inputs["wheel"].read_bytes())
    inputs["report"]["player_requirements_sha256"] = {
        name: sha((checkout / name).read_bytes())
        for name in inputs["report"]["player_requirements_sha256"]
    }
    write_json(inputs["verification"], inputs["report"])
    assert build(inputs)["created"] is True


def fake_installer_runtime(installer, monkeypatch, *, failure=False):
    from types import SimpleNamespace

    monkeypatch.setattr(installer, "os", SimpleNamespace(name="nt"))
    window = SimpleNamespace(
        withdraw=lambda: None,
        update_idletasks=lambda: None,
        destroy=lambda: None,
        tk=SimpleNamespace(call=lambda *args: "unit-tk-version"),
    )
    monkeypatch.setitem(
        __import__("sys").modules,
        "tkinter",
        SimpleNamespace(Tk=lambda: window, TclError=RuntimeError),
    )

    class Environment:
        def __init__(self, *, with_pip):
            assert with_pip

        def create(self, path):
            (path / "Scripts").mkdir()
            (path / "Scripts/python.exe").write_bytes(b"unit fake runtime; no execution")

    commands = []

    class Process:
        def __init__(self, command, **kwargs):
            commands.append((command, kwargs))
            self.stdout = io.StringIO(
                "ERROR: synthetic dependency resolution failure\n"
                if failure
                else "Synthetic installation output\n"
            )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stdout.close()

        def wait(self):
            return 19 if failure else 0

    monkeypatch.setattr(installer.venv, "EnvBuilder", Environment)
    monkeypatch.setattr(installer.subprocess, "Popen", Process)
    return commands


def test_failed_install_retains_real_command_output_and_never_records_success(
    inputs, tmp_path, monkeypatch
):
    root = extract(inputs, tmp_path)
    installer = load_helper(monkeypatch, "install")
    commands = fake_installer_runtime(installer, monkeypatch, failure=True)
    with pytest.raises(subprocess.CalledProcessError) as error:
        installer.install(root)
    assert error.value.returncode == 19
    assert len(commands) == 1
    assert "synthetic dependency resolution failure" in (root / "install.log").read_text()
    assert "CalledProcessError" in (root / "install-failure.txt").read_text()
    assert (root / ".venv/Scripts/python.exe").is_file()
    assert not (root / "installation.json").exists()


def test_successful_install_commands_use_pins_exact_wheel_and_clean_environment(
    inputs, tmp_path, monkeypatch
):
    root = extract(inputs, tmp_path / "directory with spaces and 中文")
    installer = load_helper(monkeypatch, "install")
    monkeypatch.setenv("PYTHONPATH", "unrelated-checkout")
    monkeypatch.setenv("PYTHONHOME", "unrelated-home")
    commands = fake_installer_runtime(installer, monkeypatch)
    result = installer.install(root)
    assert result["installed"] is True and result["user_data_modified"] is False
    assert len(commands) == 4
    assert commands[0][0][-2:] == ["-r", str(root / "requirements-player.txt")]
    assert "--no-index" in commands[1][0] and "--no-deps" in commands[1][0]
    assert commands[1][0][-1] == str(root / result["package"]["wheel"])
    assert commands[2][0][-3:] == ["-m", "pip", "check"]
    for _, options in commands:
        assert options["cwd"] == root
        assert "PYTHONPATH" not in options["env"] and "PYTHONHOME" not in options["env"]
        assert options["env"]["PYTHONUTF8"] == "1"
        assert options["stderr"] == subprocess.STDOUT
    assert (root / "install.log").read_text().count("Synthetic installation output") == 4
    assert json.loads((root / "installation.json").read_text()) == result
    assert not (root / "install-failure.txt").exists()


def test_install_rejects_32_bit_python_before_creating_environment(inputs, tmp_path, monkeypatch):
    from types import SimpleNamespace

    root = extract(inputs, tmp_path)
    installer = load_helper(monkeypatch, "install")
    monkeypatch.setattr(installer, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(installer, "struct", SimpleNamespace(calcsize=lambda value: 4))
    with pytest.raises(ValueError, match="64-bit Python 3.12"):
        installer.install(root)
    assert not (root / ".venv").exists()
