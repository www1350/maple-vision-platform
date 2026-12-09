"""Real passive material/lease counterexamples; no Windows launcher claim."""

import argparse
import hashlib
import importlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_player_manager_dependencies import PARSER, build, wheel_bytes
from test_player_manager_dependencies import material_fixture as dependency_fixture
from test_private_player_material_acquisition import runtime_materials as runtime_fixture

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/private_player_carrier.py"
BUILDER = ROOT / "scripts/build_private_player_carrier.py"


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


carrier = load(SCRIPT, "authored_carrier_test")
common = load(ROOT / "scripts/player_preview/preview_common.py", "authored_carrier_contract")
# The imported dependency fixture has already loaded its canonical dependency
# module; this pure source declaration is never a mocked native qualification.
private = importlib.import_module("manager_private_installation")


def zip_bytes(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, raw in files.items():
            info = zipfile.ZipInfo(name)
            info.filename = info.orig_filename = name
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, raw)
    return stream.getvalue()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def invoke(arguments, *, cwd, timeout=90):
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", *map(str, arguments)],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )


@pytest.fixture(scope="module")
def authored(tmp_path_factory):
    root = tmp_path_factory.mktemp("authored-carrier-materials")
    inputs = dependency_fixture.__wrapped__(root)
    bundle = inputs["bundle"]
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    (bundle / manifest["package"]["wheel"]).unlink()
    filename, wheel = wheel_bytes(
        "maple-vision-platform",
        "0.16.0",
        extras=("workbench",),
        requires=(
            "numpy>=1",
            "Pillow>=1",
            'fastapi>=1; extra == "workbench"',
            'uvicorn>=1; extra == "workbench"',
        ),
    )
    wheel_path = str(Path(manifest["package"]["wheel"]).parent / filename).replace("\\", "/")
    (bundle / wheel_path).write_bytes(wheel)
    manifest["package"].update(
        version="0.16.0", wheel=wheel_path, wheel_sha256=hashlib.sha256(wheel).hexdigest()
    )
    manifest.update(
        version_manager=common.VERSION_MANAGER_CONTRACT,
        version_maintenance=common.VERSION_MAINTENANCE_CONTRACT,
        legacy_preview_import=common.LEGACY_PREVIEW_IMPORT_CONTRACT,
        private_offline_installation=common.PRIVATE_INSTALLATION_CONTRACT,
    )
    for name in (*carrier.HELPERS, "manage", "managed_server"):
        (bundle / (name + ".py")).write_bytes(
            (ROOT / "scripts/player_preview" / (name + ".py")).read_bytes()
        )
    (bundle / "Manage-Versions.cmd").write_bytes(b"Authored inert wrapper, never executed.\n")
    manifest["files"] = [
        {
            "path": path.relative_to(bundle).as_posix(),
            "bytes": path.stat().st_size,
            "sha256": digest(path),
        }
        for path in sorted(bundle.rglob("*"))
        if path.is_file() and path != bundle / "manifest.json"
    ]
    (bundle / "manifest.json").write_bytes(carrier.canonical(manifest) + b"\n")
    common.verify_bundle(bundle)
    source = build(inputs)
    application = root / "authored-application.zip"
    application.write_bytes(
        zip_bytes(
            {
                path.relative_to(bundle).as_posix(): path.read_bytes()
                for path in bundle.rglob("*")
                if path.is_file()
            }
        )
    )
    runtime = runtime_fixture.__wrapped__(root)
    runtime_manifest = json.loads(runtime.entries["runtime-manifest.json"])
    files = {
        name: ("Authored non-executable runtime: " + name).encode() for name in private._REQUIRED
    }
    files["Lib/ensurepip/_bundled/" + private.PIP_FILENAME] = PARSER.read_bytes()
    identities = {
        name: {
            "size": len(raw),
            "sha256": carrier.record(raw)["sha256"],
            "git_blob": carrier.record(raw)["git_blob"],
        }
        for name, raw in files.items()
    }
    runtime_manifest["runtime"] = {
        "files": identities,
        "count": len(files),
        "bytes": sum(map(len, files.values())),
        "files_sha256": hashlib.sha256(carrier.canonical(identities)).hexdigest(),
    }
    manifest_raw = carrier.canonical(runtime_manifest) + b"\n"
    entries = dict(runtime.entries)
    entries["runtime-manifest.json"] = manifest_raw
    entries["private-python-3.12.16-windows-amd64-candidate.zip"] = zip_bytes(
        {
            "runtime-manifest.json": manifest_raw,
            **{"python/" + name: raw for name, raw in files.items()},
        }
    )
    runtime.artifact.write_bytes(zip_bytes(entries))
    lock = dict(runtime.lock)
    lock["artifact"] = {
        "id": 456,
        "bytes": runtime.artifact.stat().st_size,
        "sha256": digest(runtime.artifact),
    }
    lock["members"] = [
        {"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        for name, raw in entries.items()
    ]
    lock_path = root / "authored-runtime-reuse.json"
    lock_path.write_bytes(carrier.canonical(lock) + b"\n")
    args = [
        BUILDER,
        "--application-zip",
        application,
        "--application-sha256",
        digest(application),
        "--application-manifest-sha256",
        digest(bundle / "manifest.json"),
        "--wheelhouse",
        source.root,
        "--wheelhouse-manifest-sha256",
        source.manifest_sha256,
        "--runtime-artifact",
        runtime.artifact,
        "--runtime-reuse-lock",
        lock_path,
        "--runtime-reuse-lock-sha256",
        digest(lock_path),
        "--runtime-source-lock",
        runtime.source,
    ]
    result = invoke([*args, "--output", root / "assembled"], cwd=root)
    assert result.returncode == 0, (result.stdout, result.stderr)
    report = json.loads(result.stdout)
    assert report["passed"] is True
    return SimpleNamespace(
        root=root,
        args=args,
        report=report,
        result=result,
        application=application,
        carrier=Path(report["carrier_root"]),
        digest=report["carrier_manifest"]["sha256"],
    )


def test_actual_passive_builder_preserves_complete_originals_without_native_claim(authored):
    report = authored.report
    assert report["original_application_zip_preserved"]
    assert report["original_inputs_unchanged"]
    assert report["application_wheel_or_windows_runtime_executed"] is False
    assert report["manager_started"] is False
    assert report["outer_native_launcher_verified"] is False
    assert report["ready_for_user_acceptance"] is False
    assert (authored.carrier / carrier.APP_ZIP).read_bytes() == authored.application.read_bytes()
    manifest, payload = carrier.verify_carrier(authored.carrier, authored.digest)
    assert set(payload) == {
        path.relative_to(authored.carrier / carrier.APP).as_posix()
        for path in (authored.carrier / carrier.APP).rglob("*")
        if path.is_file()
    }
    assert manifest["components"]["application_zip"]["sha256"] == digest(authored.application)
    with zipfile.ZipFile(report["zip"]["path"]) as archive:
        assert archive.testzip() is None
        assert len(archive.infolist()) == report["zip"]["members"]
        for item in archive.infolist():
            relative = item.filename.removeprefix(authored.carrier.name + "/")
            assert archive.read(item) == (authored.carrier / relative).read_bytes()


@pytest.mark.parametrize(
    "flag",
    [
        "--application-sha256",
        "--application-manifest-sha256",
        "--wheelhouse-manifest-sha256",
        "--runtime-reuse-lock-sha256",
    ],
)
def test_caller_approval_cannot_be_replaced_by_self_reported_passed(authored, tmp_path, flag):
    args = list(authored.args)
    args[args.index(flag) + 1] = "0" * 64
    target = tmp_path / "never-created"
    result = invoke([*args, "--output", target], cwd=tmp_path)
    assert result.returncode == 1
    assert json.loads(result.stdout)["passed"] is False
    assert not target.exists()


def test_output_cannot_overlap_or_overwrite_original_material(authored, tmp_path):
    before = authored.application.read_bytes()
    for path in (authored.application, authored.carrier / carrier.WHEELHOUSE / "nested-output"):
        args = list(authored.args)
        if path.name == "nested-output":
            args[args.index("--wheelhouse") + 1] = authored.carrier / carrier.WHEELHOUSE
        result = invoke([*args, "--output", path], cwd=tmp_path)
        assert result.returncode == 1
        assert json.loads(result.stdout)["passed"] is False
    assert authored.application.read_bytes() == before
    assert not (authored.carrier / carrier.WHEELHOUSE / "nested-output").exists()


@pytest.mark.parametrize(
    "mutation",
    [
        "changed_runtime",
        "missing_app",
        "extra_file",
        "extra_directory",
        "case_alias",
        "changed_command",
        "symlink",
        "hardlink",
        "location_directory",
    ],
)
def test_complete_carrier_refuses_changed_missing_extra_or_linked_material(
    authored, tmp_path, mutation
):
    root = tmp_path / "副本 carrier"
    shutil.copytree(authored.carrier, root)
    if mutation == "changed_runtime":
        (root / "runtime/python.exe").write_bytes(b"different inert bytes")
    elif mutation == "missing_app":
        (root / "application/manager_ui.py").unlink()
    elif mutation == "extra_file":
        (root / "unlisted.txt").write_bytes(b"extra")
    elif mutation == "extra_directory":
        (root / "unlisted-empty").mkdir()
    elif mutation == "case_alias":
        try:
            (root / "APPLICATION").mkdir()
        except FileExistsError:
            pytest.skip("case-insensitive filesystem cannot create an actual case alias")
    elif mutation == "changed_command":
        (root / carrier.ENTRY).write_bytes(b"python launch.py")
    elif mutation == "location_directory":
        (root / carrier.LOCATION).mkdir()
    else:
        path = root / "说明.txt"
        path.unlink()
        if mutation == "symlink":
            try:
                path.symlink_to(authored.carrier / "说明.txt")
            except OSError as error:
                pytest.skip("actual symlink creation unavailable: " + str(error))
        else:
            os.link(root / "application/README.txt", path)
    with pytest.raises(ValueError):
        carrier.verify_carrier(root, authored.digest)
    assert not (root / "manager").exists()


def test_original_zip_cannot_be_repacked_between_inventory_and_payload_read(
    authored, tmp_path, monkeypatch
):
    root = tmp_path / "repacked-race"
    shutil.copytree(authored.carrier, root)
    original = carrier.inventory

    def replace(path, **kwargs):
        result = original(path, **kwargs)
        if path == root:
            with zipfile.ZipFile(root / carrier.APP_ZIP, "a") as archive:
                archive.comment = b"Same payload, different unapproved original ZIP bytes"
        return result

    monkeypatch.setattr(carrier, "inventory", replace)
    with pytest.raises(ValueError, match="ZIP 在完整核验后已改变"):
        carrier.verify_carrier(root, authored.digest)


def test_output_zip_receipt_rejects_real_replacement_between_read_and_baseline(
    tmp_path, monkeypatch
):
    builder = load(BUILDER, "authored_output_zip_identity_race")
    files = {"candidate/inert.txt": b"authored unchanged member bytes"}
    path = tmp_path / "candidate.zip"
    original = zip_bytes(files)
    path.write_bytes(original)
    replacement = tmp_path / "replacement.zip"
    replacement.write_bytes(original)
    with zipfile.ZipFile(replacement, "a") as archive:
        archive.comment = b"different original ZIP identity, identical payload"
    changed = False
    read = builder.carrier.read

    def replace(selected, *args):
        nonlocal changed
        raw = read(selected, *args)
        if selected == path and not changed:
            os.replace(replacement, path)
            changed = True
        return raw

    monkeypatch.setattr(builder.carrier, "read", replace)
    with pytest.raises(ValueError, match="替换|改变"):
        builder.verify_output_zip(path, {name: carrier.record(raw) for name, raw in files.items()})
    assert changed and path.read_bytes() != original


@pytest.mark.parametrize("member", ["runtime/python.exe", "materials/application.zip"])
def test_builder_does_not_bless_staged_replacement_with_a_new_manifest(
    authored, tmp_path, monkeypatch, member
):
    _empty_modules(monkeypatch)
    builder = load(BUILDER, "authored_carrier_builder_race")
    arguments = {
        str(flag)[2:].replace("-", "_"): value
        for flag, value in zip(authored.args[1::2], authored.args[2::2], strict=True)
    }
    arguments["output"] = tmp_path / "partial-output"
    original = builder.carrier.inventory
    changed = False

    def replace(path, **kwargs):
        nonlocal changed
        if (
            path.name == "MapleVision-Private-Preview"
            and (path / "launch.py").exists()
            and not changed
        ):
            changed = True
            if member.endswith("application.zip"):
                with zipfile.ZipFile(path / member, "a") as archive:
                    archive.comment = b"unapproved repack after successful component validation"
            else:
                (path / member).write_bytes(b"unapproved inert replacement after validation")
        return original(path, **kwargs)

    monkeypatch.setattr(builder.carrier, "inventory", replace)
    report = {"passed": False}
    with pytest.raises(ValueError, match="最终载体"):
        builder.build(argparse.Namespace(**arguments), report)
    assert changed and report["passed"] is False
    assert not (arguments["output"] / "MapleVision-Private-Preview.zip").exists()
    assert (arguments["output"] / "MapleVision-Private-Preview" / member).exists()


@pytest.mark.parametrize(
    "names",
    [
        ["safe\0hidden"],
        ["a\\b"],
        ["a", "A"],
        ["a/x", "A/y"],
        ["CON.txt"],
        ["../outside"],
        ["."],
        ["COM¹.txt"],
        ["COM².txt"],
        ["COM³.txt"],
        ["folder/LPT¹.log"],
        ["folder/lpt².log"],
        ["LPT³"],
        ["CONIN$"],
        ["folder/CONOUT$.txt"],
        ["CON .txt"],
    ],
)
def test_zip_literal_names_and_implicit_directory_aliases_are_rejected(names):
    raw = zip_bytes({name: b"inert adversarial member" for name in names})
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        assert [item.orig_filename for item in archive.infolist()] == names
    with pytest.raises(ValueError):
        carrier.archive_members(raw, maximum_files=10, maximum_bytes=1024)


def _empty_modules(monkeypatch):
    for name in carrier.HELPERS:
        monkeypatch.delitem(sys.modules, name, raising=False)


def test_verified_memory_helpers_ignore_path_shadow_and_keep_late_class_identity(
    authored, tmp_path, monkeypatch
):
    _empty_modules(monkeypatch)
    _, payload = carrier.verify_carrier(authored.carrier, authored.digest)
    shadow = tmp_path / "shadows"
    shadow.mkdir()
    (shadow / "manager_private_installation.py").write_text(
        "raise RuntimeError('shadow executed')\n"
    )
    monkeypatch.syspath_prepend(str(shadow))
    before_path, before_meta = list(sys.path), list(sys.meta_path)
    with carrier.manager_modules(authored.carrier / carrier.APP, payload) as modules:
        assert (
            sys.modules["manager_private_installation"] is modules["manager_private_installation"]
        )
        late = modules["version_manager"].VersionManager.__init__.__globals__
        assert late["RuntimeController"] is modules["manager_runtime"].RuntimeController
        assert (
            importlib.import_module("manager_private_installation").PrivateInstallation
            is modules["manager_private_installation"].PrivateInstallation
        )
        assert Path(modules["manager_ui"].__file__).parent == authored.carrier / carrier.APP
    assert sys.path == before_path and sys.meta_path == before_meta
    assert all(name not in sys.modules for name in carrier.HELPERS)


def test_preloaded_helper_and_failed_import_cannot_leave_replacement_modules(authored, monkeypatch):
    _empty_modules(monkeypatch)
    sentinel = SimpleNamespace(marker="must not execute or replace")
    monkeypatch.setitem(sys.modules, "preview_common", sentinel)
    _, payload = carrier.verify_carrier(authored.carrier, authored.digest)
    with pytest.raises(ValueError, match="已被加载"):
        with carrier.manager_modules(authored.carrier / carrier.APP, payload):
            pass
    assert sys.modules["preview_common"] is sentinel
    monkeypatch.delitem(sys.modules, "preview_common")
    payload["manager_ui.py"] = b"raise RuntimeError('authored import failure')\n"
    before_path, before_meta = list(sys.path), list(sys.meta_path)
    with pytest.raises(RuntimeError, match="authored import failure"):
        with carrier.manager_modules(authored.carrier / carrier.APP, payload):
            pass
    assert all(name not in sys.modules for name in carrier.HELPERS)
    assert sys.path == before_path and sys.meta_path == before_meta


@pytest.fixture
def location(tmp_path):
    root, local = tmp_path / "固定 载体", tmp_path / "local"
    (root / carrier.RUNTIME).mkdir(parents=True)
    local.mkdir()
    state, lock = carrier.state_paths(root, "a" * 64, str(local))
    lock.parent.mkdir(parents=True)
    return root, state, lock


def test_location_pair_binds_before_venv_and_reopen_does_not_rewrite(location):
    root, state, _ = location
    first = carrier.bind_location(root, state, "a" * 64)
    before = [
        (path.read_bytes(), carrier._stamp(path.stat()))
        for path in (root / carrier.LOCATION, state / carrier.LOCATION)
    ]
    assert carrier.bind_location(root, state, "a" * 64) == first
    assert [
        (path.read_bytes(), carrier._stamp(path.stat()))
        for path in (root / carrier.LOCATION, state / carrier.LOCATION)
    ] == before
    assert not (state / "manager").exists()


@pytest.mark.parametrize(
    "change",
    [
        "move",
        "copy_and_new_state",
        "missing_carrier",
        "missing_state",
        "typed_alias",
        "existing_unowned",
        "different_runtime",
    ],
)
def test_location_move_partial_receipt_or_unknown_state_is_not_adopted(location, tmp_path, change):
    root, state, _ = location
    if change == "existing_unowned":
        state.mkdir()
        (state / "legacy.txt").write_bytes(b"original data")
    else:
        carrier.bind_location(root, state, "a" * 64)
        if change == "move":
            moved = tmp_path / "moved"
            root.rename(moved)
            root = moved
        elif change == "copy_and_new_state":
            copied = tmp_path / "copied"
            shutil.copytree(root, copied)
            root, state = copied, tmp_path / "new-state"
        elif change == "missing_carrier":
            (root / carrier.LOCATION).unlink()
        elif change == "missing_state":
            (state / carrier.LOCATION).unlink()
        elif change == "typed_alias":
            value = json.loads((root / carrier.LOCATION).read_bytes())
            value["schema_version"] = True
            raw = carrier.canonical(value)
            (root / carrier.LOCATION).write_bytes(raw)
            (state / carrier.LOCATION).write_bytes(raw)
        else:
            (root / carrier.RUNTIME).rename(root / "old-runtime")
            (root / carrier.RUNTIME).mkdir()
    with pytest.raises((ValueError, FileNotFoundError)):
        carrier.bind_location(root, state, "a" * 64)
    assert not (state / "manager").exists()
    if change == "existing_unowned":
        assert (state / "legacy.txt").read_bytes() == b"original data"


def test_location_second_write_failure_is_preserved_and_never_completed_on_reopen(
    location, monkeypatch
):
    root, state, _ = location
    original = carrier.write_new

    def fail(path, raw):
        if path == root / carrier.LOCATION:
            raise OSError("authored second-write failure")
        original(path, raw)

    with monkeypatch.context() as context:
        context.setattr(carrier, "write_new", fail)
        with pytest.raises(OSError, match="second-write"):
            carrier.bind_location(root, state, "a" * 64)
    kept = (state / carrier.LOCATION).read_bytes()
    with pytest.raises(ValueError, match="不完整"):
        carrier.bind_location(root, state, "a" * 64)
    assert (state / carrier.LOCATION).read_bytes() == kept
    assert not (root / carrier.LOCATION).exists()


def test_location_pair_is_not_rebased_if_both_receipts_change_during_read(location, monkeypatch):
    root, state, _ = location
    carrier.bind_location(root, state, "a" * 64)
    original = carrier.read
    changed = False

    def replace(path, *args):
        nonlocal changed
        raw = original(path, *args)
        if path == root / carrier.LOCATION and not changed:
            changed = True
            value = json.loads(raw)
            value["schema_version"] = True
            (root / carrier.LOCATION).write_bytes(carrier.canonical(value))
            (state / carrier.LOCATION).write_bytes(carrier.canonical(value))
        return raw

    monkeypatch.setattr(carrier, "read", replace)
    with pytest.raises(ValueError, match="绑定已改变"):
        carrier.check_location(root, state, "a" * 64)


@pytest.mark.parametrize("kind", ["missing", "relative", "traversal", "overlap"])
def test_invalid_data_roots_fail_before_creating_any_state(tmp_path, kind):
    root = tmp_path / "carrier"
    root.mkdir()
    local = {
        "missing": None,
        "relative": "relative",
        "traversal": str(tmp_path / "else" / ".." / "local"),
        "overlap": str(root),
    }[kind]
    with pytest.raises(ValueError):
        carrier.state_paths(root, "a" * 64, local)
    assert list(root.iterdir()) == []


def test_real_cross_process_launch_lease_rejects_duplicate_without_pid_adoption(location, tmp_path):
    _, _, lock = location
    code = """import importlib.util,sys
from pathlib import Path
s=importlib.util.spec_from_file_location('authored_child_carrier',sys.argv[1])
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
try:
    with m.held_launch_lock(Path(sys.argv[2])):
        print('held only this file descriptor')
except (ValueError, OSError) as error:
    print(str(error))
    raise SystemExit(23)
"""
    with carrier.held_launch_lock(lock):
        blocked = invoke(["-c", code, SCRIPT, lock], cwd=tmp_path)
        assert blocked.returncode == 23, (blocked.stdout, blocked.stderr)
        assert "启动锁" in blocked.stdout
    reopened = invoke(["-c", code, SCRIPT, lock], cwd=tmp_path)
    assert reopened.returncode == 0, reopened.stderr
    assert lock.read_bytes() == b"1"


def test_cleanup_joins_actual_owned_worker_and_retains_original_close_error(monkeypatch):
    _empty_modules(monkeypatch)
    source = {
        name + ".py": (ROOT / "scripts/player_preview" / (name + ".py")).read_bytes()
        for name in carrier.HELPERS
    }
    with carrier.manager_modules(ROOT / "scripts/player_preview", source) as modules:
        tasks = modules["manager_ui"].SerialTasks()
        completed = threading.Event()

        def operation():
            completed.set()
            return modules["manager_ui"].Completion(0, "refresh", value={})

        tasks.submit("refresh", operation)
        controller = SimpleNamespace(busy=True, tasks=tasks)
        view = SimpleNamespace(controller=controller)

        def close():
            assert completed.is_set()
            assert tasks.pending is None
            raise OSError("authored normal-close failure")

        original = RuntimeError("original UI startup failure")
        carrier._cleanup_startup(None, SimpleNamespace(close=close), view, original)
        assert str(original) == "original UI startup failure"
        assert "normal-close failure" in original.__notes__[0]
        assert all(not thread.is_alive() for thread in tasks._pool._threads)


def test_carrier_passes_builtin_material_to_window_without_replacing_controls(
    location, monkeypatch
):
    """Authored UI/service seams check configuration wiring, not native material qualification."""
    import tkinter as tk
    from tkinter import ttk

    root, state, _lock = location
    manifest = {
        "components": {
            "runtime_manifest": {"sha256": "b" * 64},
            "wheelhouse_manifest": {"sha256": "c" * 64},
        }
    }
    raw = carrier.canonical(manifest)
    (root / carrier.MANIFEST).write_bytes(raw)
    manifest_sha = hashlib.sha256(raw).hexdigest()
    configured = []
    runtime, dependencies, mode, service = object(), object(), object(), object()
    fake_root = SimpleNamespace(
        withdraw=lambda: None,
        title=lambda _title: None,
        deiconify=lambda: None,
        mainloop=lambda: None,
    )

    class Window:
        # No choose_button: the carrier must configure the supported constructor,
        # not replace a widget callback behind the window's own source guidance.
        def __init__(self, actual_root, actual_service, *, builtin_package):
            configured.append((actual_root, actual_service, builtin_package))
            self.controller = SimpleNamespace(closed=True, busy=False)
            self._disposed = True

    monkeypatch.setattr(tk, "Tk", lambda: fake_root)
    monkeypatch.setattr(
        ttk, "Label", lambda *_args, **_kwargs: SimpleNamespace(grid=lambda **_: None)
    )
    monkeypatch.setattr(carrier, "open_manager_service", lambda *_args: service)
    modules = {
        "manager_private_installation": SimpleNamespace(
            bind_private_runtime=lambda *_args, **_kwargs: runtime,
            PrivateInstallation=lambda **_kwargs: mode,
        ),
        "manager_dependencies": SimpleNamespace(
            verify_dependency_source=lambda *_args, **_kwargs: dependencies,
            WindowsCP312Target=lambda version: version,
        ),
        "manager_ui": SimpleNamespace(VersionManagerWindow=Window),
    }
    carrier.open_manager(root, state, manifest, modules, manifest_sha)
    assert configured == [(fake_root, service, root / carrier.APP_ZIP)]
    assert (root / carrier.LOCATION).read_bytes() == (state / carrier.LOCATION).read_bytes()


@pytest.mark.skipif(
    os.name == "nt", reason="this assertion is the real unsupported Linux-host boundary"
)
def test_actual_isolated_entry_from_other_cwd_rejects_linux_without_touching_state(
    authored, tmp_path
):
    result = invoke(
        [authored.carrier / carrier.LAUNCHER, "--manifest-sha256", authored.digest], cwd=tmp_path
    )
    assert result.returncode == 1
    assert "只支持 Windows" in result.stderr
    assert not (authored.carrier / carrier.LOCATION).exists()
    assert list(tmp_path.iterdir()) == []


def test_command_and_environment_never_choose_path_python_or_injected_tcl(tmp_path):
    command = carrier.command_bytes("a" * 64).decode("utf-8")
    assert '"%~dp0runtime\\python.exe" -I -B -X utf8 "%~dp0launch.py"' in command
    assert "%*" not in command and "py.exe" not in command and "python launch" not in command
    environment = carrier.restricted_environment(
        {
            "SystemRoot": str(tmp_path),
            "PATH": "unsafe",
            "PYTHONPATH": "unsafe",
            "TCL_LIBRARY": "unsafe",
            "TK_LIBRARY": "unsafe",
            "TOKEN": "secret",
            "LOCALAPPDATA": str(tmp_path),
        }
    )
    assert environment["PATH"] == str(tmp_path / "System32") + os.pathsep + str(tmp_path)
    assert not {"TOKEN", "TCL_LIBRARY", "TK_LIBRARY", "PYTHONPATH"} & environment.keys()


@pytest.mark.skipif(
    os.name == "nt",
    reason="requires POSIX replacement of an actually open file",
)
def test_bootstrap_reader_rejects_actual_same_length_path_replacement(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    path.write_bytes(b"original")
    original = Path.open

    class Reading:
        def __enter__(self):
            self.stream = original(path, "rb")
            return self

        def fileno(self):
            return self.stream.fileno()

        def read(self, count):
            raw = self.stream.read(count)
            replacement = path.with_name("replacement")
            replacement.write_bytes(raw)
            os.utime(replacement, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns))
            os.replace(replacement, path)
            return raw

        def __exit__(self, *args):
            self.stream.close()

    monkeypatch.setattr(
        Path,
        "open",
        lambda self, *args, **kwargs: (
            Reading() if self == path and args == ("rb",) else original(self, *args, **kwargs)
        ),
    )
    with pytest.raises(ValueError, match="改变"):
        carrier.read(path)
