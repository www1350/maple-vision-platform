"""Input-boundary counterexamples; these do not claim native installation."""

import copy
import importlib.util
import io
import os
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urljoin
from urllib.request import pathname2url

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


collector = load_script("collect_player_wheelhouse")
preparer = load_script("prepare_private_player_runtime")


@pytest.fixture
def resolution(tmp_path):
    bundle = tmp_path / "真实 包"
    bundle.mkdir()
    wheel = bundle / "app-0.16.0-py3-none-any.whl"
    wheel.write_bytes(b"authored resolver-report fixture; not an installable wheel")
    digest = collector.sha(wheel.read_bytes())
    binding = {
        "application_wheel": {"path": wheel.name, "sha256": digest},
        "package": {"version": "0.16.0"},
    }
    environment = collector.WindowsCP312Target("3.12.16").as_dict()["marker_environment"]
    app = {
        "download_info": {
            "url": urljoin("file:", pathname2url(str(wheel.absolute()))),
            "archive_info": {"hashes": {"sha256": digest}},
        },
        "metadata": {"name": "maple-vision-platform", "version": "0.16.0"},
        "is_direct": True,
        "is_yanked": False,
        "requested": True,
        "requested_extras": ["workbench"],
    }
    dependency = {
        "download_info": {
            "url": "https://files.pythonhosted.org/packages/aa/bb/fixture-1.0-py3-none-any.whl",
            "archive_info": {"hashes": {"sha256": "b" * 64}},
        },
        "metadata": {"name": "fixture", "version": "1.0"},
        "is_direct": False,
        "is_yanked": False,
        "requested": False,
    }
    return (
        bundle,
        binding,
        {
            "version": "1",
            "pip_version": "25.0.1",
            "environment": environment,
            "install": [app, dependency],
        },
    )


def test_resolution_requires_real_target_and_distinguishes_exact_local_application(resolution):
    bundle, binding, report = resolution
    records = collector.report_records(report, bundle=bundle, binding=binding)
    assert len(records) == 1
    assert records[0]["source_url"] == report["install"][1]["download_info"]["url"]
    assert records[0]["sha256"] == "b" * 64
    assert records[0]["bytes"] == 1  # A pending download, never a success material lock.


@pytest.mark.parametrize(
    "field,value",
    [("python_full_version", "3.12.10"), ("os_name", "posix"), ("platform_machine", "ARM64")],
)
def test_resolution_rejects_other_actual_target(resolution, field, value):
    bundle, binding, report = resolution
    report["environment"][field] = value
    with pytest.raises(ValueError, match="declared private Windows target"):
        collector.report_records(report, bundle=bundle, binding=binding)


@pytest.mark.parametrize(
    "change",
    [
        "other_local_file",
        "different_hash",
        "missing_extra",
        "not_direct",
        "yanked",
        "source_directory",
    ],
)
def test_resolved_application_cannot_substitute_another_input(resolution, change):
    bundle, binding, report = resolution
    app = report["install"][0]
    if change == "other_local_file":
        app["download_info"]["url"] = bundle.joinpath("other.whl").as_uri()
    elif change == "different_hash":
        app["download_info"]["archive_info"]["hashes"]["sha256"] = "c" * 64
    elif change == "missing_extra":
        app.pop("requested_extras")
    elif change == "not_direct":
        app["is_direct"] = False
    elif change == "yanked":
        app["is_yanked"] = True
    else:
        app["download_info"]["dir_info"] = {}
    with pytest.raises(ValueError):
        collector.report_records(report, bundle=bundle, binding=binding)


@pytest.mark.parametrize(
    "change",
    [
        "other_host",
        "source_archive",
        "direct_url",
        "missing_hash",
        "duplicate_package",
        "wrong_pip",
    ],
)
def test_dependency_acquisition_cannot_silently_widen_its_sources(resolution, change):
    bundle, binding, report = resolution
    dependency = report["install"][1]
    if change == "other_host":
        dependency["download_info"]["url"] = "https://example.invalid/fixture-1.0-py3-none-any.whl"
    elif change == "source_archive":
        dependency["download_info"]["url"] = (
            "https://files.pythonhosted.org/packages/aa/fixture-1.0.tar.gz"
        )
    elif change == "direct_url":
        dependency["is_direct"] = True
    elif change == "missing_hash":
        dependency["download_info"]["archive_info"] = {}
    elif change == "duplicate_package":
        report["install"].append(copy.deepcopy(dependency))
    else:
        report["pip_version"] = "25.1"
    with pytest.raises(ValueError):
        collector.report_records(report, bundle=bundle, binding=binding)


@pytest.mark.skipif(os.name != "nt", reason="requires actual Windows drive-path rules")
def test_lowercase_windows_drive_uses_fixed_pip_url_normalization(resolution):
    bundle, binding, report = resolution
    bundle = Path(str(bundle)[0].lower() + str(bundle)[1:])
    assert collector.report_records(report, bundle=bundle, binding=binding)


def archive_bytes(names):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name in names:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, b"authored material boundary fixture")
    return stream.getvalue()


@pytest.mark.parametrize(
    "names", [["../outside"], ["/outside"], ["A", "a"], ["directory\\outside"], ["C:outside"]]
)
def test_preparer_rejects_unportable_archive_before_extraction(names):
    with zipfile.ZipFile(io.BytesIO(archive_bytes(names))) as archive:
        with pytest.raises(ValueError):
            preparer.checked_archive(archive, maximum_files=10)


def test_preparer_parent_traversal_does_not_create_a_source_child(tmp_path):
    source = tmp_path / "source"
    other = tmp_path / "other"
    source.mkdir()
    other.mkdir()
    candidate = other / ".." / "source" / "never-created"
    with pytest.raises(ValueError, match="parent traversal"):
        preparer.plain_path(candidate, missing=True)
    assert list(source.iterdir()) == []


def test_changed_artifact_is_rejected_before_extracting_any_payload(tmp_path):
    raw = archive_bytes(["untrusted-member"])
    path = tmp_path / "artifact.zip"
    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    output = tmp_path / "output"
    output.mkdir()
    lock = {"artifact": {"bytes": len(raw), "sha256": preparer.sha(raw)}}
    with pytest.raises(ValueError, match="approved source component"):
        preparer.prepare(path, lock, output)
    assert list(output.iterdir()) == []


def _stat_view(info, **changes):
    values = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
    values.update(changes)
    return SimpleNamespace(**values)


@pytest.mark.parametrize("filename", ["downloaded-material.bin", "python.exe"])
def test_preparer_reads_an_actual_file_rewritten_after_creation(tmp_path, filename):
    path = tmp_path / filename
    path.write_bytes(b"initial bytes")
    time.sleep(0.02)
    path.write_bytes(b"completed approved bytes")
    assert preparer.read(path, 100) == b"completed approved bytes"


def test_preparer_keeps_path_and_descriptor_change_times_in_their_own_domains(
    tmp_path, monkeypatch
):
    path = tmp_path / "material.bin"
    path.write_bytes(b"unchanged")
    fstat = os.fstat

    def different_change_time(fd):
        info = fstat(fd)
        return _stat_view(info, st_ctime_ns=info.st_ctime_ns + 123)

    # Authored Windows metadata semantics, not a simulated Windows execution.
    monkeypatch.setattr(preparer.os, "fstat", different_change_time)
    assert preparer.read(path, 100) == b"unchanged"


def test_preparer_still_rejects_descriptor_change_time_during_read(tmp_path, monkeypatch):
    path = tmp_path / "material.bin"
    path.write_bytes(b"unchanged content")
    fstat = os.fstat
    calls = 0

    def changed_descriptor(fd):
        nonlocal calls
        calls += 1
        info = fstat(fd)
        return _stat_view(info, st_ctime_ns=info.st_ctime_ns + (1 if calls > 1 else 0))

    monkeypatch.setattr(preparer.os, "fstat", changed_descriptor)
    with pytest.raises(ValueError, match="changed while reading"):
        preparer.read(path, 100)


def test_preparer_still_rejects_path_metadata_change_while_opening(tmp_path, monkeypatch):
    path = tmp_path / "material.bin"
    path.write_bytes(b"unchanged content")
    original_stat = Path.stat
    original_open = Path.open
    opened = False

    def observe_open(item, *args, **kwargs):
        nonlocal opened
        stream = original_open(item, *args, **kwargs)
        if item == path:
            opened = True
        return stream

    def changed_path(item, *args, **kwargs):
        info = original_stat(item, *args, **kwargs)
        if item == path and opened:
            return _stat_view(info, st_ctime_ns=info.st_ctime_ns + 1)
        return info

    monkeypatch.setattr(Path, "open", observe_open)
    monkeypatch.setattr(Path, "stat", changed_path)
    with pytest.raises(ValueError, match="input changed"):
        preparer.read(path, 100)


@pytest.mark.parametrize("field", ["st_dev", "st_ino", "st_size", "st_mtime_ns"])
def test_preparer_rejects_different_opened_file_identity(tmp_path, monkeypatch, field):
    path = tmp_path / "material.bin"
    path.write_bytes(b"unchanged")
    fstat = os.fstat

    def different_identity(fd):
        info = fstat(fd)
        return _stat_view(info, **{field: getattr(info, field) + 1})

    monkeypatch.setattr(preparer.os, "fstat", different_identity)
    with pytest.raises(ValueError, match="identity changed before reading"):
        preparer.read(path, 100)


def _authored_windows_modes(monkeypatch, path, *, platform_name="nt", fd_change=None):
    original_stat = Path.stat
    original_fstat = os.fstat
    calls = 0

    def path_mode(item, *args, **kwargs):
        info = original_stat(item, *args, **kwargs)
        return _stat_view(info, st_mode=info.st_mode | 0o111) if item == path else info

    def descriptor_mode(fd):
        nonlocal calls
        calls += 1
        info = original_fstat(fd)
        if fd_change is not None:
            return _stat_view(info, st_mode=fd_change(info.st_mode, calls))
        return info

    # Replace this module's OS facade, never the process-wide os.name.
    monkeypatch.setattr(preparer, "os", SimpleNamespace(name=platform_name, fstat=descriptor_mode))
    monkeypatch.setattr(Path, "stat", path_mode)


@pytest.mark.parametrize(
    "filename",
    ["material.exe", "material.EXE", "material.bat", "material.cmd", "material.com", ".exe"],
)
def test_preparer_accepts_only_documented_windows_path_execute_bits(
    tmp_path, monkeypatch, filename
):
    path = tmp_path / filename
    path.write_bytes(b"same approved executable material")
    _authored_windows_modes(monkeypatch, path)
    assert preparer.read(path, 100) == b"same approved executable material"


@pytest.mark.parametrize("platform_name,suffix", [("posix", ".exe"), ("nt", ".dll")])
def test_preparer_does_not_normalize_other_platforms_or_extensions(
    tmp_path, monkeypatch, platform_name, suffix
):
    path = tmp_path / ("material" + suffix)
    path.write_bytes(b"same bytes")
    _authored_windows_modes(monkeypatch, path, platform_name=platform_name)
    with pytest.raises(ValueError, match="identity changed before reading"):
        preparer.read(path, 100)


@pytest.mark.parametrize("change", ["write_permission", "file_type"])
def test_preparer_retains_windows_cross_api_permission_and_type_checks(
    tmp_path, monkeypatch, change
):
    path = tmp_path / "python.exe"
    path.write_bytes(b"same bytes")

    def different_mode(mode, _calls):
        if change == "write_permission":
            return mode & ~stat.S_IWUSR
        return stat.S_IFDIR | stat.S_IMODE(mode)

    _authored_windows_modes(monkeypatch, path, fd_change=different_mode)
    with pytest.raises(ValueError, match="identity changed before reading"):
        preparer.read(path, 100)


def test_preparer_retains_complete_descriptor_mode_change_check(tmp_path, monkeypatch):
    path = tmp_path / "python.exe"
    path.write_bytes(b"same bytes")
    _authored_windows_modes(
        monkeypatch, path, fd_change=lambda mode, calls: mode | (0o111 if calls > 1 else 0)
    )
    with pytest.raises(ValueError, match="changed while reading"):
        preparer.read(path, 100)


def test_component_lock_keeps_the_reviewed_runtime_separate_from_application_qualification():
    lock = preparer.strict_json(
        (ROOT / "engineering/private-player-runtime-reuse-v1.json").read_bytes()
    )
    preparer.validate_lock(lock)
    assert lock["original_component_qualified"] is True
    assert lock["application_installation_qualified"] is False
    assert lock["clean_machine_qualified"] is False
    assert lock["ready_for_user_acceptance"] is False


def test_actual_isolated_native_driver_import_does_not_add_engineering_code_to_app_path():
    script = """
import importlib.util, json, pathlib, sys
before = list(sys.path)
path = pathlib.Path(sys.argv[1])
spec = importlib.util.spec_from_file_location('private_install_gate', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
assert sys.path == before, (before, sys.path)
print(json.dumps({'isolated': sys.flags.isolated, 'unchanged': True}))
"""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            script,
            str(ROOT / "scripts/verify_private_player_installation.py"),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    assert '"isolated": 1' in result.stdout and '"unchanged": true' in result.stdout


def test_native_gate_releases_held_child_even_if_failure_evidence_cannot_be_written(
    tmp_path, monkeypatch
):
    driver = load_script("verify_private_player_installation")
    stopped = []

    def fail_handshake(_event):
        raise RuntimeError("authored handshake failure")

    def fail_evidence(*_args):
        raise OSError("authored evidence storage failure")

    owner = SimpleNamespace(
        events=[],
        process=SimpleNamespace(poll=lambda: None),
        wait_event=fail_handshake,
        abort_failed_start=lambda: stopped.append(True),
    )
    monkeypatch.setattr(driver, "write", fail_evidence)
    with pytest.raises(OSError, match="evidence storage"):
        driver.verify_dependencies(
            SimpleNamespace(OwnedProcess=lambda *_args, **_kwargs: owner),
            python=tmp_path / "never-executed",
            runtime=tmp_path,
            output=tmp_path / "probe",
            expected={},
            forbidden=tmp_path,
            material_binding={},
        )
    assert stopped == [True]
