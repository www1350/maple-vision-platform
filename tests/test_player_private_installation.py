"""Authored private-mode ownership/order checks; no Windows-install claim."""

import hashlib
import importlib
import json
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from test_player_manager_dependencies import PARSER, build, sha
from test_player_manager_dependencies import material_fixture as material_fixture

from scripts import private_player_carrier as carrier

HELPERS = Path(__file__).resolve().parents[1] / "scripts/player_preview"
sys.path.insert(0, str(HELPERS))
private = importlib.import_module("manager_private_installation")
runtime = importlib.import_module("manager_runtime")
manager = importlib.import_module("version_manager")
common = importlib.import_module("preview_common")


def authored_runtime(tmp_path):
    root = tmp_path / "最终 私有运行时" / "python"
    root.mkdir(parents=True)
    for name in sorted(private._REQUIRED):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("Authored non-executable runtime fixture: " + name).encode())
    (root / "Lib/ensurepip/_bundled" / private.PIP_FILENAME).write_bytes(PARSER.read_bytes())
    files = {
        path.relative_to(root).as_posix(): {
            "size": path.stat().st_size,
            "sha256": sha(path.read_bytes()),
            "git_blob": hashlib.sha1(
                b"blob " + str(path.stat().st_size).encode("ascii") + b"\0" + path.read_bytes()
            ).hexdigest(),
        }
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }
    manifest = {
        "schema_version": 1,
        "candidate_id": private._CANDIDATE,
        "scope": "engineering_runtime_candidate_only",
        "qualification_report_is_external": True,
        "ready_for_user_acceptance": False,
        "runtime": {
            "files": files,
            "count": len(files),
            "bytes": sum(row["size"] for row in files.values()),
            "files_sha256": sha(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()),
        },
    }
    path = tmp_path / "authored-runtime-manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    host = {
        "pid": 10001,
        "os_name": "nt",
        "implementation": "cpython",
        "version": "3.12.16",
        "pointer_bits": 64,
        "python": str(root / "python.exe"),
        "base_executable": str(root / "python.exe"),
        "prefix": str(root),
        "base_prefix": str(root),
        "isolated": 1,
        "no_bytecode": 1,
        "utf8": 1,
        "python_core": str(root / "python312.dll"),
    }
    return root, path, host


@pytest.fixture
def private_mode(material_fixture, tmp_path, monkeypatch):
    root, manifest, host = authored_runtime(tmp_path)
    monkeypatch.setattr(private, "_actual_host_identity", lambda: dict(host))
    bound = private.bind_private_runtime(
        root, manifest_path=manifest, expected_manifest_sha256=sha(manifest.read_bytes())
    )
    source = build(material_fixture)
    mode = private.PrivateInstallation(runtime=bound, dependency_sources=(source,))
    return {
        **material_fixture,
        "mode": mode,
        "host": host,
        "source": source,
        "runtime_root": root,
        "runtime_manifest": manifest,
    }


def test_binding_is_exact_stable_and_not_a_native_qualification(private_mode):
    bound = private_mode["mode"].runtime
    assert bound.python == private_mode["runtime_root"] / "python.exe"
    assert bound.target.python_full_version == "3.12.16"
    assert bound.binding["native_qualification_inferred"] is False
    assert bound.binding["ready_for_user_acceptance"] is False
    assert bound.current_identity()["utf8"] == 1
    detached = bound.binding
    detached["runtime_path"] = "changed"
    assert bound.binding["runtime_path"] == str(private_mode["runtime_root"])


def test_actual_host_is_not_borrowed_as_the_authored_private_runtime(tmp_path):
    root, manifest, host = authored_runtime(tmp_path)
    with pytest.raises(ValueError, match="current manager"):
        private.bind_private_runtime(
            root, manifest_path=manifest, expected_manifest_sha256=sha(manifest.read_bytes())
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("version", "3.12.15"),
        ("os_name", "posix"),
        ("pointer_bits", 32),
        ("isolated", 0),
        ("no_bytecode", 0),
        ("utf8", 0),
        ("utf8", True),
    ],
)
def test_explicit_private_mode_refuses_wrong_actual_runtime_or_flags(private_mode, field, value):
    private_mode["host"][field] = value
    with pytest.raises(ValueError, match="current manager"):
        private_mode["mode"].runtime.revalidate()


@pytest.mark.parametrize(
    "field", ["python", "base_executable", "prefix", "base_prefix", "python_core"]
)
def test_private_identity_never_accepts_an_equal_external_copy(private_mode, tmp_path, field):
    original = Path(private_mode["host"][field])
    if original.is_dir():
        outside = tmp_path / "other-base"
        outside.mkdir()
    else:
        outside = tmp_path / original.name
        outside.write_bytes(original.read_bytes())
    private_mode["host"][field] = str(outside)
    with pytest.raises(ValueError, match="another base runtime"):
        private_mode["mode"].runtime.revalidate()


@pytest.mark.parametrize("mutation", ["changed", "missing", "extra", "extra_directory", "manifest"])
def test_private_runtime_material_failure_is_not_silently_rebased(private_mode, mutation):
    root = private_mode["runtime_root"]
    if mutation == "changed":
        (root / "Lib/os.py").write_bytes(b"changed")
    elif mutation == "missing":
        (root / "Lib/os.py").unlink()
    elif mutation == "extra":
        (root / "unknown.txt").write_bytes(b"extra")
    elif mutation == "extra_directory":
        (root / "unknown-empty").mkdir()
    else:
        path = private_mode["runtime_manifest"]
        path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises((ValueError, OSError)):
        private_mode["mode"].runtime.revalidate()


def test_runtime_directory_cannot_move_after_a_binding(private_mode, tmp_path):
    private_mode["runtime_root"].rename(tmp_path / "moved-runtime")
    with pytest.raises((ValueError, OSError)):
        private_mode["mode"].runtime.revalidate()


def test_git_blob_identity_is_computed_from_actual_bytes_not_only_copied_from_manifest(
    private_mode,
):
    path = private_mode["runtime_manifest"]
    value = json.loads(path.read_bytes())
    value["runtime"]["files"]["Lib/os.py"]["git_blob"] = "0" * 40
    value["runtime"]["files_sha256"] = sha(
        json.dumps(value["runtime"]["files"], sort_keys=True, separators=(",", ":")).encode()
    )
    path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(ValueError, match="actual files differ"):
        private.bind_private_runtime(
            private_mode["runtime_root"],
            manifest_path=path,
            expected_manifest_sha256=sha(path.read_bytes()),
        )


def test_private_manager_uses_new_root_and_reopens_only_with_same_explicit_mode(
    private_mode, tmp_path
):
    root = tmp_path / "受管 持久状态"
    service = manager.VersionManager(root, private_installation=private_mode["mode"])
    assert service.runtime.private_installation is private_mode["mode"]
    assert (root / "runtime" / runtime.PRIVATE_RUNTIME_MARKER).is_file()
    service.close()
    with pytest.raises(runtime.ManagerConflict, match="explicit private runtime"):
        manager.VersionManager(root)
    reopened = manager.VersionManager(root, private_installation=private_mode["mode"])
    assert reopened.status()["releases"] == []
    reopened.close()


@pytest.mark.parametrize("name", ["manager.sqlite", "manager-runtime.sqlite"])
@pytest.mark.parametrize("damage", ["missing", "empty", "schema_less"])
@pytest.mark.parametrize("entry", ["carrier", "manager"])
def test_reopen_preserves_damaged_private_manager(private_mode, tmp_path, name, damage, entry):
    root = tmp_path / "retained manager"
    source_zip = tmp_path / "offline-bundle.zip"
    with zipfile.ZipFile(source_zip, "w") as archive:
        for path in sorted(private_mode["bundle"].rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(private_mode["bundle"]).as_posix())
    modules = {"manager_runtime": runtime, "version_manager": manager}

    def reopen():
        if entry == "manager":
            return manager.VersionManager(root, private_installation=private_mode["mode"])
        return carrier.open_manager_service(root, private_mode["mode"], modules)

    first = reopen()
    try:
        first.plan_import(source_zip)
        expected = first.status()
        assert len(expected["releases"]) == 1 and expected["revision"] > 0
    finally:
        first.close()

    path = root / name
    previous = path.read_bytes()
    path.unlink()
    if damage == "empty":
        path.touch()
    elif damage == "schema_less":
        with closing(sqlite3.connect(path)) as db:
            db.execute("VACUUM")
        assert path.stat().st_size > 0
    before = {p.relative_to(root): sha(p.read_bytes()) for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match=name):
        reopen().close()
    after = {p.relative_to(root): sha(p.read_bytes()) for p in root.rglob("*") if p.is_file()}
    assert after == before

    path.write_bytes(previous)
    restored = reopen()
    try:
        assert restored.status() == expected
    finally:
        restored.close()


@pytest.mark.parametrize("name", ["manager.sqlite", "manager-runtime.sqlite"])
def test_missing_database_after_preflight_is_not_recreated(
    private_mode, tmp_path, monkeypatch, name
):
    root = tmp_path / "retained manager"
    mode = private_mode["mode"]
    first = manager.VersionManager(root, private_installation=mode)
    expected = first.status()
    first.close()
    database = root / name
    backup = tmp_path / "original.sqlite"
    preflight = private.PrivateInstallation.preflight_manager_root

    def move_after_check(self, path):
        bound = preflight(self, path)
        assert bound
        database.rename(backup)
        return bound

    with monkeypatch.context() as scope:
        scope.setattr(private.PrivateInstallation, "preflight_manager_root", move_after_check)
        with pytest.raises((FileNotFoundError, sqlite3.OperationalError)):
            manager.VersionManager(root, private_installation=mode).close()
        assert not database.exists()
    backup.rename(database)
    restored = manager.VersionManager(root, private_installation=mode)
    try:
        assert restored.status() == expected
    finally:
        restored.close()


def test_private_manager_rejects_existing_legacy_state_before_writing(private_mode, tmp_path):
    root = tmp_path / "legacy-manager"
    service = manager.VersionManager(root)
    service.close()
    before = {
        p.relative_to(root).as_posix(): sha(p.read_bytes()) for p in root.rglob("*") if p.is_file()
    }
    with pytest.raises(ValueError, match="fresh manager root"):
        manager.VersionManager(root, private_installation=private_mode["mode"])
    assert {
        p.relative_to(root).as_posix(): sha(p.read_bytes()) for p in root.rglob("*") if p.is_file()
    } == before


@pytest.mark.parametrize("entrypoint", [manager.VersionManager, runtime.RuntimeController])
def test_private_manager_never_places_state_inside_runtime_or_wheelhouse(private_mode, entrypoint):
    for parent in (private_mode["runtime_root"], private_mode["source"].root):
        target = parent / "manager-state"
        with pytest.raises(ValueError) as failure:
            entrypoint(target, private_installation=private_mode["mode"])
        assert not target.exists()
        assert "separate from runtime and wheelhouses" in str(failure.value)


def installer_fixture(private_mode, tmp_path, monkeypatch, failure=None):
    source_zip = tmp_path / "install-authored-source.zip"
    with zipfile.ZipFile(source_zip, "w") as archive:
        for path in sorted(private_mode["bundle"].rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(private_mode["bundle"]).as_posix())
    storage = manager.ManagerStorage(tmp_path / "release-store")
    release = storage.import_release(source_zip, sha(source_zip.read_bytes()))
    bundle = storage.release_path(release["release_id"])
    controller = runtime.RuntimeController(
        tmp_path / "controller", private_installation=private_mode["mode"]
    )
    operation = controller.root / "operations" / ("a" * 32) / "install"
    operation.mkdir(parents=True)
    calls = []
    expected = runtime.expected_identity(bundle, release)
    identity = {
        **expected,
        "module": str(bundle / ".venv" / "Lib/maple_vision/__init__.py"),
        "capabilities": {"acceptance_copy_migration_to_v2": False},
    }

    def command(argv, directory, log, *, environment=None):
        calls.append((list(argv), dict(environment) if environment is not None else None))
        if "venv" in argv:
            if failure == "venv":
                raise subprocess.CalledProcessError(1, argv)
            python = runtime.environment_python(bundle)
            python.parent.mkdir(parents=True)
            python.write_bytes(b"Authored non-executable venv interpreter; never launched")
            (python.parent.parent / "pyvenv.cfg").write_text("authored base configuration")
        elif failure == "pip":
            raise subprocess.CalledProcessError(1, argv)
        elif "--no-deps" in argv:
            module = Path(identity["module"])
            module.parent.mkdir(parents=True)
            with zipfile.ZipFile(bundle / release["package"]["wheel"]) as archive:
                module.write_bytes(archive.read("maple_vision/__init__.py"))
        elif failure == "material" and "check" in argv:
            selected = next((operation / "offline-inputs" / "wheels").glob("*.whl"))
            selected.write_bytes(selected.read_bytes() + b"changed during authored command")
        elif failure == "runtime" and "check" in argv:
            (private_mode["runtime_root"] / "Lib/os.py").write_bytes(b"changed during install")

    def probe(mode, *args, **kwargs):
        assert (operation / "offline-inputs" / "input-verification.json").is_file()
        private_mode["mode"].runtime.revalidate()
        calls.append("probe")
        return {"identity": identity}

    monkeypatch.setattr(controller, "_run_install_command", command)
    monkeypatch.setattr(controller, "_once", probe)
    return controller, bundle, release, operation, calls


def test_private_installation_calls_are_offline_and_exit_context_before_probe(
    private_mode, tmp_path, monkeypatch
):
    controller, bundle, release, operation, calls = installer_fixture(
        private_mode, tmp_path, monkeypatch
    )
    result = controller.install(bundle, release, operation)
    assert calls[-1] == "probe"
    commands = [item[0] for item in calls[:-1]]
    assert len(commands) == 4
    assert commands[0][0] == str(private_mode["mode"].runtime.python)
    assert "--copies" in commands[0] and "venv" in commands[0]
    for argv in commands:
        assert argv[1:5] == ["-I", "-B", "-X", "utf8"]
    assert "--require-hashes" in commands[1] and "--no-index" in commands[1]
    assert "--no-deps" in commands[2] and "--no-index" in commands[2]
    assert commands[3][-1] == "check"
    assert result["private_installation"] == private_mode["mode"].plan_binding(bundle)
    cfg = (runtime.environment_python(bundle).parent.parent / "pyvenv.cfg").read_bytes()
    assert cfg == b"authored base configuration"
    assert runtime.installation_state(bundle, release) == "installed"
    assert (operation / "offline-inputs" / "input-verification.json").is_file()
    assert (bundle / "program-ownership.json").is_file()


@pytest.mark.parametrize("failure", ["pip", "material", "runtime"])
def test_private_installation_failure_keeps_environment_and_never_probes_or_succeeds(
    private_mode, tmp_path, monkeypatch, failure
):
    controller, bundle, release, operation, calls = installer_fixture(
        private_mode, tmp_path, monkeypatch, failure
    )
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        controller.install(bundle, release, operation)
    assert "probe" not in calls
    assert (bundle / ".venv").is_dir()
    assert (bundle / "manager-install-failure.json").is_file()
    assert not (bundle / "installation.json").exists()
    assert not (bundle / "program-ownership.json").exists()
    assert (operation / "offline-inputs").is_dir()
    receipt = json.loads((bundle / "manager-install-failure.json").read_bytes())
    assert receipt["failed_environment_retained"] is True
    assert (
        receipt["private_installation_phase"]
        == {
            "pip": "dependency_installation",
            "material": "post_install_input_verification",
            "runtime": "post_install_runtime_verification",
        }[failure]
    )


def test_pre_venv_failure_records_only_the_phase_and_directory_that_actually_exist(
    private_mode, tmp_path, monkeypatch
):
    controller, bundle, release, operation, calls = installer_fixture(
        private_mode, tmp_path, monkeypatch, "venv"
    )
    with pytest.raises(subprocess.CalledProcessError):
        controller.install(bundle, release, operation)
    assert len(calls) == 1 and "venv" in calls[0][0]
    assert not (bundle / ".venv").exists()
    assert not (operation / "offline-inputs").exists()
    assert not (bundle / "installation.json").exists()
    assert not (bundle / "program-ownership.json").exists()
    assert (bundle / "program-installation-claim.json").is_file()
    receipt = json.loads((bundle / "manager-install-failure.json").read_bytes())
    assert receipt["private_installation_phase"] == "environment_creation"
    assert receipt["failed_environment_retained"] is False
    assert receipt["ready_for_user_acceptance"] is False


@pytest.mark.parametrize("failure", ["missing", "changed"])
def test_bad_offline_materials_fail_before_claim_or_venv_without_online_fallback(
    private_mode, tmp_path, monkeypatch, failure
):
    controller, bundle, release, operation, calls = installer_fixture(
        private_mode, tmp_path, monkeypatch
    )
    selected = next((private_mode["source"].root / "wheels").glob("*.whl"))
    if failure == "missing":
        selected.unlink()
    else:
        selected.write_bytes(selected.read_bytes() + b"changed")
    with pytest.raises((ValueError, OSError)):
        controller.install(bundle, release, operation)
    assert not calls
    assert not (bundle / ".venv").exists()
    assert not (bundle / "program-installation-claim.json").exists()
    assert not (bundle / "installation.json").exists()


def test_private_installer_uses_existing_strict_base_selector(private_mode, tmp_path, monkeypatch):
    controller = runtime.RuntimeController(
        tmp_path / "controller", private_installation=private_mode["mode"]
    )
    intended = tmp_path / "environment" / "Scripts" / "python.exe"
    seen = []

    def select(python, environment):
        assert python == intended
        assert "PIP_INDEX_URL" not in environment
        environment["__PYVENV_LAUNCHER__"] = str(intended)
        seen.append("strict_selector")
        return private_mode["mode"].runtime.python

    def run(argv, **kwargs):
        assert seen == ["strict_selector"]
        assert argv[0] == str(private_mode["mode"].runtime.python)
        assert kwargs["env"]["__PYVENV_LAUNCHER__"] == str(intended)
        assert kwargs["check"] is True
        seen.append("actual_base_command")

    monkeypatch.setattr(runtime, "_windows_python_launch", select)
    monkeypatch.setattr(runtime.subprocess, "run", run)
    with (tmp_path / "actual-command.log").open("xb") as log:
        controller._run_install_command(
            [str(intended), "-I", "-B", "-X", "utf8", "-m", "pip", "--isolated", "check"],
            tmp_path,
            log,
        )
    assert seen == ["strict_selector", "actual_base_command"]


def test_confirmed_plan_binds_private_runtime_and_exact_dependency_source(
    private_mode, tmp_path, monkeypatch
):
    source_zip = tmp_path / "authored-full-bundle.zip"
    with zipfile.ZipFile(source_zip, "w") as archive:
        for path in sorted(private_mode["bundle"].rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(private_mode["bundle"]).as_posix())
    service = manager.VersionManager(
        tmp_path / "manager", private_installation=private_mode["mode"]
    )
    try:
        plan = service.plan_import(source_zip)
        assert (
            plan["private_installation"]["dependency_manifest_sha256"]
            == private_mode["source"].manifest_sha256
        )
        monkeypatch.setattr(service.runtime, "install", lambda *a: pytest.fail("must not install"))
        selected = next((private_mode["source"].root / "wheels").glob("*.whl"))
        selected.unlink()
        with pytest.raises(ValueError, match="extra or missing"):
            service.install_and_switch(plan["token"], plan["expected_revision"])
        assert service.storage.state()["release_id"] is None
        assert service.storage.list_workspaces() == []
        assert service._events()[-1]["kind"] == "plan_prepared"
    finally:
        service.close()
