"""Input-boundary counterexamples; these do not claim native installation."""

import copy
import hashlib
import importlib.util
import io
import json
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
            # Keep the literal adversarial name in both ZIP headers. ZipInfo's
            # constructor normalizes backslashes on Windows and truncates NUL.
            info = zipfile.ZipInfo()
            info.filename = info.orig_filename = name
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, b"authored material boundary fixture")
    return stream.getvalue()


@pytest.mark.parametrize(
    "names",
    [
        ["../outside"],
        ["/outside"],
        ["A", "a"],
        ["directory\\outside"],
        ["C:outside"],
        ["safe\x00outside"],
    ],
)
def test_preparer_rejects_unportable_archive_before_extraction(names):
    with zipfile.ZipFile(io.BytesIO(archive_bytes(names))) as archive:
        assert [item.orig_filename for item in archive.infolist()] == names
        with pytest.raises(ValueError):
            preparer.checked_archive(archive, maximum_files=10)


@pytest.mark.parametrize("separator,alternate", [("/", None), ("\\", "/")])
@pytest.mark.parametrize("name", ["directory\\outside", "safe\x00outside"])
def test_preparer_rejects_literal_zip_names_before_platform_normalization(
    monkeypatch, separator, alternate, name
):
    # Exercise the real ZIP reader with both separator views. Replace only the
    # zipfile module's os reference; the shared os module/pathlib stay unchanged.
    platform = SimpleNamespace(**{**vars(os), "sep": separator, "altsep": alternate})
    with monkeypatch.context() as context:
        context.setattr(zipfile, "os", platform)
        with zipfile.ZipFile(io.BytesIO(archive_bytes([name]))) as archive:
            item = archive.infolist()[0]
            assert item.orig_filename == name
            if "\x00" in name or separator == "\\":
                assert item.filename != item.orig_filename
            with pytest.raises(ValueError, match="unsafe or non-file path"):
                preparer.checked_archive(archive, maximum_files=1)


@pytest.mark.parametrize("separator,alternate", [("/", None), ("\\", "/")])
def test_preparer_keeps_exact_portable_zip_names(monkeypatch, separator, alternate):
    names = ["Python/python.exe", "Python/中文资料.txt"]
    platform = SimpleNamespace(**{**vars(os), "sep": separator, "altsep": alternate})
    with monkeypatch.context() as context:
        context.setattr(zipfile, "os", platform)
        with zipfile.ZipFile(io.BytesIO(archive_bytes(names))) as archive:
            members = preparer.checked_archive(archive, maximum_files=2)
            assert list(members) == names
            for name, item in members.items():
                assert item.orig_filename == item.filename == name
                assert archive.read(item) == b"authored material boundary fixture"


def test_preparer_parent_traversal_does_not_create_a_source_child(tmp_path):
    source = tmp_path / "source"
    other = tmp_path / "other"
    source.mkdir()
    other.mkdir()
    candidate = other / ".." / "source" / "never-created"
    with pytest.raises(ValueError, match="parent traversal"):
        preparer.plain_path(candidate, missing=True)
    assert list(source.iterdir()) == []


def test_changed_artifact_is_rejected_before_extracting_any_payload(tmp_path, runtime_materials):
    raw = runtime_materials.artifact.read_bytes()
    path = runtime_materials.artifact
    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    output = tmp_path / "output"
    output.mkdir()
    with pytest.raises(ValueError, match="approved source component"):
        preparer.prepare(
            path,
            runtime_materials.lock,
            output,
            runtime_source_lock=runtime_materials.source,
        )
    assert list(output.iterdir()) == []


def _raw_git_blob(raw):
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


def _material_zip(entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, raw in entries.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, raw)
    return stream.getvalue()


@pytest.fixture
def runtime_materials(tmp_path):
    # Entirely authored, tiny, non-executable inputs; never reconstructed producer bytes.
    source_raw = b'{\n  "authored": "source-lock boundary fixture, never executed"\n}\n'
    source = tmp_path / "actual-source-lock.json"
    source.write_bytes(source_raw)
    canonical = json.dumps(json.loads(source_raw), sort_keys=True, separators=(",", ":")).encode()
    canonical += b"\n"
    source_identity = {
        "bytes": len(source_raw),
        "sha256": preparer.sha(source_raw),
        "git_blob": _raw_git_blob(source_raw),
        "source_path": "engineering/private-python-runtime-v1.json",
        "source_head": "a" * 40,
        "source_tree": "b" * 40,
        "source_git_blob": _raw_git_blob(source_raw),
    }
    provenance = {"commit": "a" * 40, "tree": "b" * 40}
    ci = {
        "GITHUB_SHA": "a" * 40,
        "GITHUB_REPOSITORY": "www1350/maple-vision-platform",
        "GITHUB_RUN_ID": "123",
    }
    payload = b"authored fixture only, not an executable\n"
    manifest = {
        "schema_version": 1,
        "scope": "engineering_runtime_candidate_only",
        "candidate_id": "private-cpython-3.12.16-windows-amd64-v1",
        "ready_for_user_acceptance": False,
        "qualification_report_is_external": True,
        "materials_lock_sha256": preparer.sha(source_raw),
        "source": provenance,
        "ci": ci,
        "runtime": {
            "files": {
                "python.exe": {
                    "size": len(payload),
                    "sha256": preparer.sha(payload),
                    "git_blob": _raw_git_blob(payload),
                }
            }
        },
    }
    build = {
        "passed": True,
        "source": provenance,
        "ci": ci,
        "lock": {
            "size": len(source_raw),
            "sha256": preparer.sha(source_raw),
            "git_blob": _raw_git_blob(source_raw),
        },
    }

    def assemble(*, manifest_change=None, build_change=None, canonical_raw=canonical):
        current_manifest, current_build = copy.deepcopy(manifest), copy.deepcopy(build)
        if manifest_change:
            manifest_change(current_manifest)
        if build_change:
            build_change(current_build)
        manifest_raw = preparer.json_bytes(current_manifest)
        inner = _material_zip({"runtime-manifest.json": manifest_raw, "python/python.exe": payload})
        entries = {
            "private-python-3.12.16-windows-amd64-candidate.zip": inner,
            "runtime-manifest.json": manifest_raw,
            "material-lock.json": canonical_raw,
            "build-report.json": preparer.json_bytes(current_build),
            "probe/probe-report.json": b'{"authored_fixture":true}\n',
        }
        outer = _material_zip(entries)
        artifact = tmp_path / "authored-artifact.zip"
        artifact.write_bytes(outer)
        lock = {
            "schema_version": 1,
            "scope": "explicit_runtime_component_reuse",
            "repository": "www1350/maple-vision-platform",
            "head": "a" * 40,
            "tree": "b" * 40,
            "run_id": 123,
            "artifact": {"id": 456, "bytes": len(outer), "sha256": preparer.sha(outer)},
            "members": [
                {"path": name, "bytes": len(raw), "sha256": preparer.sha(raw)}
                for name, raw in entries.items()
            ],
            "runtime_source_lock": copy.deepcopy(source_identity),
            "ready_for_user_acceptance": False,
        }
        return SimpleNamespace(
            artifact=artifact,
            lock=lock,
            source=source,
            source_raw=source_raw,
            canonical=canonical_raw,
            entries=entries,
            assemble=assemble,
        )

    return assemble()


def test_preparer_requires_explicit_raw_source_lock_before_runtime_publication(
    tmp_path, runtime_materials
):
    output = tmp_path / "prepared"
    output.mkdir()
    with pytest.raises(TypeError, match="runtime_source_lock"):
        preparer.prepare(runtime_materials.artifact, runtime_materials.lock, output)
    assert list(output.iterdir()) == []


def test_preparer_hands_off_actual_raw_input_and_preserves_canonical_original(
    tmp_path, runtime_materials
):
    output = tmp_path / "prepared"
    output.mkdir()
    artifact_before = runtime_materials.artifact.read_bytes()
    result = preparer.prepare(
        runtime_materials.artifact,
        runtime_materials.lock,
        output,
        runtime_source_lock=runtime_materials.source,
    )
    copied = output / "component-materials/runtime-source-lock.json"
    assert result["runtime_source_lock_path"] == str(copied.absolute())
    assert copied.read_bytes() == runtime_materials.source_raw
    assert (output / "component-materials/material-lock.json").read_bytes() == (
        runtime_materials.canonical
    )
    assert runtime_materials.canonical != runtime_materials.source_raw
    assert runtime_materials.artifact.read_bytes() == artifact_before
    assert runtime_materials.source.read_bytes() == runtime_materials.source_raw
    record = result["runtime_source_lock"]
    assert {key: record[key] for key in runtime_materials.lock["runtime_source_lock"]} == (
        runtime_materials.lock["runtime_source_lock"]
    )
    assert record["input_path"] == str(runtime_materials.source.absolute())
    assert record["origin"] == "explicit_checkout_input_matching_original_producer_bytes"
    assert record["producer_raw_artifact_recovered"] is False


def test_preparer_rejects_canonical_json_as_raw_source_even_with_equal_values(
    tmp_path, runtime_materials
):
    runtime_materials.source.write_bytes(runtime_materials.canonical)
    output = tmp_path / "prepared"
    output.mkdir()
    with pytest.raises(ValueError, match="runtime source-lock.*identity"):
        preparer.prepare(
            runtime_materials.artifact,
            runtime_materials.lock,
            output,
            runtime_source_lock=runtime_materials.source,
        )
    assert list(output.iterdir()) == []


@pytest.mark.parametrize("change", ["missing", "stale", "corrupt"])
def test_source_lock_rejection_precedes_download_and_keeps_failure_receipt(
    tmp_path, runtime_materials, monkeypatch, change
):
    if change == "missing":
        runtime_materials.source.unlink()
    elif change == "stale":
        runtime_materials.source.write_bytes(b'{"authored":"older input"}\n')
    else:
        runtime_materials.source.write_bytes(
            runtime_materials.source_raw.replace(b"boundary", b"modified")
        )
    lock_path = tmp_path / "reuse-lock.json"
    lock_path.write_bytes(preparer.json_bytes(runtime_materials.lock))
    downloads = []
    monkeypatch.setattr(preparer, "download_artifact", lambda *_args: downloads.append(True))
    output = tmp_path / "prepared"
    assert (
        preparer.main(
            [
                "--lock",
                str(lock_path),
                "--output",
                str(output),
                "--runtime-source-lock",
                str(runtime_materials.source),
            ]
        )
        == 1
    )
    assert downloads == []
    assert {item.name for item in output.iterdir()} == {"preparation-report.json"}
    report = preparer.strict_json((output / "preparation-report.json").read_bytes())
    assert report["passed"] is False
    assert report["runtime_executed"] is False and report["application_installed"] is False
    assert report["error_type"] == "ValueError"
    assert "runtime_source_lock_path" not in report


@pytest.mark.parametrize("field", ["source_head", "source_tree", "source_path"])
def test_source_lock_record_cannot_claim_another_component_provenance(runtime_materials, field):
    record = runtime_materials.lock["runtime_source_lock"]
    record[field] = "another/path.json" if field == "source_path" else "c" * 40
    with pytest.raises(ValueError, match="provenance"):
        preparer.validate_lock(runtime_materials.lock)


@pytest.mark.parametrize(
    "change",
    [
        "build_hash",
        "build_size",
        "build_blob",
        "manifest_hash",
        "source_head",
        "source_tree",
        "ci_run",
        "canonical",
    ],
)
def test_source_lock_must_bind_original_producer_materials_before_runtime(
    tmp_path, runtime_materials, change
):
    def alter_build(value):
        if change == "build_hash":
            value["lock"]["sha256"] = "f" * 64
        elif change == "build_size":
            value["lock"]["size"] += 1
        elif change == "build_blob":
            value["lock"]["git_blob"] = "f" * 40
        elif change == "source_head":
            value["source"]["commit"] = "c" * 40
        elif change == "ci_run":
            value["ci"]["GITHUB_RUN_ID"] = "124"

    def alter_manifest(value):
        if change == "manifest_hash":
            value["materials_lock_sha256"] = "e" * 64
        elif change == "source_tree":
            value["source"]["tree"] = "c" * 40

    fixture = runtime_materials.assemble(
        build_change=alter_build,
        manifest_change=alter_manifest,
        canonical_raw=b'{"authored":"different material"}\n'
        if change == "canonical"
        else runtime_materials.canonical,
    )
    original = fixture.artifact.read_bytes()
    output = tmp_path / "prepared"
    output.mkdir()
    with pytest.raises(ValueError, match="bind|provenance|content"):
        preparer.prepare(fixture.artifact, fixture.lock, output, runtime_source_lock=fixture.source)
    assert not (output / "Maple 私有 Python").exists()
    assert not (output / "component-materials/runtime-source-lock.json").exists()
    assert (output / "component-materials/material-lock.json").read_bytes() == fixture.canonical
    assert fixture.source.read_bytes() == fixture.source_raw
    assert fixture.artifact.read_bytes() == original


def test_source_lock_changed_while_copying_materials_cannot_publish_runtime(
    tmp_path, runtime_materials, monkeypatch
):
    write = preparer.write

    def change_source(path, raw):
        write(path, raw)
        if path.name == "material-lock.json":
            runtime_materials.source.write_bytes(b'{"authored":"changed during preparation"}\n')

    monkeypatch.setattr(preparer, "write", change_source)
    output = tmp_path / "prepared"
    output.mkdir()
    with pytest.raises(ValueError, match="runtime source-lock.*identity"):
        preparer.prepare(
            runtime_materials.artifact,
            runtime_materials.lock,
            output,
            runtime_source_lock=runtime_materials.source,
        )
    assert not (output / "Maple 私有 Python").exists()
    assert not (output / "component-materials/runtime-source-lock.json").exists()
    assert (
        output / "component-materials/material-lock.json"
    ).read_bytes() == runtime_materials.canonical


def test_source_lock_copy_changed_during_runtime_extraction_remains_failed(
    tmp_path, runtime_materials, monkeypatch
):
    output = tmp_path / "prepared"
    lock_path = tmp_path / "reuse-lock.json"
    lock_raw = preparer.json_bytes(runtime_materials.lock)
    lock_path.write_bytes(lock_raw)
    write = preparer.write

    def change_copy(path, raw):
        write(path, raw)
        if path.name == "python.exe":
            (output / "component-materials/runtime-source-lock.json").write_bytes(b"changed copy")

    monkeypatch.setattr(preparer, "write", change_copy)
    assert (
        preparer.main(
            [
                "--lock",
                str(lock_path),
                "--output",
                str(output),
                "--artifact",
                str(runtime_materials.artifact),
                "--runtime-source-lock",
                str(runtime_materials.source),
            ]
        )
        == 1
    )
    report = preparer.strict_json((output / "preparation-report.json").read_bytes())
    assert report["passed"] is False
    assert "input or copy changed" in report["error_detail"]
    assert report["runtime_executed"] is False
    assert (
        output / "Maple 私有 Python/python.exe"
    ).is_file()  # Preserve the failed partial output.
    assert (output / "component-materials/runtime-source-lock.json").read_bytes() == b"changed copy"
    assert runtime_materials.source.read_bytes() == runtime_materials.source_raw
    assert lock_path.read_bytes() == lock_raw


def test_preparation_receipt_keeps_reuse_lock_and_runtime_source_lock_distinct(
    tmp_path, runtime_materials
):
    output = tmp_path / "prepared"
    lock_path = tmp_path / "reuse-lock.json"
    lock_raw = preparer.json_bytes(runtime_materials.lock)
    lock_path.write_bytes(lock_raw)
    assert (
        preparer.main(
            [
                "--lock",
                str(lock_path),
                "--output",
                str(output),
                "--artifact",
                str(runtime_materials.artifact),
                "--runtime-source-lock",
                str(runtime_materials.source),
            ]
        )
        == 0
    )
    report = preparer.strict_json((output / "preparation-report.json").read_bytes())
    assert report["passed"] is True and report["runtime_executed"] is False
    assert report["source_lock_sha256"] == preparer.sha(lock_raw)
    assert report["runtime_source_lock"]["sha256"] == preparer.sha(runtime_materials.source_raw)
    assert report["source_lock_sha256"] != report["runtime_source_lock"]["sha256"]
    assert report["runtime_source_lock"]["producer_raw_artifact_recovered"] is False


def test_cli_requires_source_lock_and_rejects_output_containing_the_input(
    tmp_path, runtime_materials
):
    output = tmp_path / "prepared"
    lock_path = tmp_path / "reuse-lock.json"
    lock_path.write_bytes(preparer.json_bytes(runtime_materials.lock))
    arguments = ["--lock", str(lock_path), "--output", str(output)]
    with pytest.raises(SystemExit) as error:
        preparer.main(arguments)
    assert error.value.code == 2 and not output.exists()
    with pytest.raises(ValueError, match="overlaps original inputs"):
        preparer.main([*arguments, "--runtime-source-lock", str(output / "source.json")])
    assert not output.exists()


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
