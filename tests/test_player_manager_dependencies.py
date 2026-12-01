"""Real isolated metadata parsing of authored wheels; no native-install claim."""

import base64
import csv
import hashlib
import importlib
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

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPERS = ROOT / "scripts/player_preview"
sys.path.insert(0, str(HELPERS))
dependencies = importlib.import_module("manager_dependencies")
PARSER = ROOT / "tests/fixtures/dependencies" / dependencies.PIP_FILENAME
TARGET = dependencies.WindowsCP312Target("3.12.16")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def wheel_bytes(
    name,
    version="1.0.0",
    *,
    tag="py3-none-any",
    requires=(),
    extras=(),
    requires_python=">=3.12",
    metadata_version="2.4",
    metadata_extra="",
    wheel_tag=None,
    members=None,
):
    distribution = name.replace("-", "_")
    filename = f"{distribution}-{version}-{tag}.whl"
    info = f"{distribution}-{version}.dist-info"
    metadata = (
        f"Metadata-Version: {metadata_version}\nName: {name}\nVersion: {version}\n"
        + (f"Requires-Python: {requires_python}\n" if requires_python else "")
        + "".join(f"Requires-Dist: {value}\n" for value in requires)
        + "".join(f"Provides-Extra: {value}\n" for value in extras)
        + metadata_extra
        + "\nAuthored material fixture; never application evidence.\n"
    ).encode()
    module_name = "maple_vision" if name == "maple-vision-platform" else distribution
    files = {
        f"{module_name}/__init__.py": b"raise RuntimeError('wheel code must never be imported')\n",
        info + "/METADATA": metadata,
        info + "/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: authored-fixture\nRoot-Is-Purelib: "
            + ("true" if tag.endswith("-none-any") else "false")
            + f"\nTag: {wheel_tag or tag}\n"
        ).encode(),
        **(members or {}),
    }
    record = io.StringIO(newline="")
    writer = csv.writer(record, lineterminator="\n")
    for path, raw in files.items():
        writer.writerow(
            [
                path,
                "sha256="
                + base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b"=").decode(),
                len(raw),
            ]
        )
    writer.writerow([info + "/RECORD", "", ""])
    files[info + "/RECORD"] = record.getvalue().encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, raw in files.items():
            archive.writestr(path, raw)
    return filename, output.getvalue()


def write_wheel(directory, name, **kwargs):
    filename, raw = wheel_bytes(name, **kwargs)
    (directory / filename).write_bytes(raw)
    return filename


@pytest.mark.parametrize(
    "extra,names,namespaces",
    [
        ("", None, None),
        ("Import-Name:\n", [], None),
        (
            "Import-Name: zope.interface\nImport-Name: _internal ; private\n"
            "Import-Namespace: zope\n",
            [{"name": "zope.interface", "private": False}, {"name": "_internal", "private": True}],
            [{"name": "zope", "private": False}],
        ),
        (
            "Import-Name: spam\nImport-Namespace: spam.bacon\n",
            [{"name": "spam", "private": False}],
            [{"name": "spam.bacon", "private": False}],
        ),
    ],
)
def test_metadata25_preserves_explicit_import_claims_without_inference(extra, names, namespaces):
    filename, raw = wheel_bytes(
        "authored-unknown-name", metadata_version="2.5", metadata_extra=extra
    )
    result = dependencies._wheel_metadata(raw, filename)
    assert result["core_metadata_version"] == "2.5"
    assert result["import_names"] == names
    assert result["import_namespaces"] == namespaces
    assert result["record_sha256"] and result["metadata_sha256"]


@pytest.mark.parametrize("version", ["2.6", "3.0"])
def test_unsupported_metadata_version_identifies_actual_project_and_format(version):
    filename, raw = wheel_bytes("specific-project", "4.5.6", metadata_version=version)
    with pytest.raises(
        ValueError, match=rf"unsupported core metadata version {version}.*specific-project==4.5.6"
    ):
        dependencies._wheel_metadata(raw, filename)


@pytest.mark.parametrize("metadata_version", ["2.1", "2.2", "2.3", "2.4"])
def test_metadata25_support_preserves_older_receipt_shape(metadata_version):
    filename, raw = wheel_bytes("legacy-project", metadata_version=metadata_version)
    result = dependencies._wheel_metadata(raw, filename)
    assert not {"core_metadata_version", "import_names", "import_namespaces"} & result.keys()


@pytest.mark.parametrize(
    "extra",
    [
        "Import-Name: invalid-name\n",
        "Import-Name: parent..child\n",
        "Import-Name: .leading\n",
        "Import-Name: trailing.\n",
        "Import-Name: valid; python_version < '3.13'\n",
        "Import-Name: valid; PRIVATE\n",
        "Import-Name: valid; private; private\n",
        "Import-Name: ; private\n",
        "Import-Namespace:\n",
        "Import-Name:\nImport-Name: actual\n",
        "Import-Name:\nImport-Namespace: actual\n",
        "Import-Name: repeated\nImport-Name: repeated ; private\n",
        "Import-Namespace: repeated\nImport-Namespace: repeated\n",
        "Import-Name: ambiguous\nImport-Namespace: ambiguous ; private\n",
    ],
)
def test_metadata25_rejects_invalid_or_ambiguous_import_claims(extra):
    filename, raw = wheel_bytes("example", metadata_version="2.5", metadata_extra=extra)
    with pytest.raises(ValueError, match="declared import|empty Import-Name|ambiguous name"):
        dependencies._wheel_metadata(raw, filename)


def test_metadata25_accepts_valid_unicode_identifiers_and_private_whitespace():
    filename, raw = wheel_bytes(
        "example",
        metadata_version="2.5",
        metadata_extra="Import-Name: pép.example\nImport-Namespace: pép \t ; \tprivate\n",
    )
    result = dependencies._wheel_metadata(raw, filename)
    assert result["import_names"] == [{"name": "pép.example", "private": False}]
    assert result["import_namespaces"] == [{"name": "pép", "private": True}]


@pytest.mark.parametrize("field", ["Import-Name", "Import-Namespace"])
def test_metadata25_fields_cannot_silently_change_an_older_format(field):
    filename, raw = wheel_bytes("example", metadata_extra=f"{field}: declared\n")
    with pytest.raises(ValueError, match="require core metadata version 2.5"):
        dependencies._wheel_metadata(raw, filename)


def write_input_lock(wheels, path):
    records = []
    for file in sorted(wheels.iterdir()):
        raw = file.read_bytes()
        records.append(
            {
                "filename": file.name,
                "bytes": len(raw),
                "sha256": sha(raw),
                "source_url": "https://files.pythonhosted.org/packages/authored/" + file.name,
            }
        )
    path.write_text(
        json.dumps({"schema_version": 1, "kind": "maple_player_wheel_inputs", "wheels": records})
    )


def rewrite_bundle_manifest(bundle):
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    for record in manifest["files"]:
        raw = (bundle / record["path"]).read_bytes()
        record.update(bytes=len(raw), sha256=sha(raw))
    manifest["package"]["wheel_sha256"] = sha((bundle / manifest["package"]["wheel"]).read_bytes())
    (bundle / "manifest.json").write_text(json.dumps(manifest))


@pytest.fixture
def material_fixture(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    with zipfile.ZipFile(ROOT / "tests/fixtures/releases/MapleVision-0.13.0-A.zip") as archive:
        manifest = json.loads(archive.read("manifest.json"))
    # Keep required manifest shapes, but label identities as authored and create
    # tiny inert payload bytes. No fixture is represented as the original ZIP.
    manifest["source_checkout"] = {"commit": "a" * 40, "tree": "b" * 40, "tracked_dirty": False}
    for record in manifest["files"]:
        destination = bundle / record["path"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"Authored inert fixture payload.\n")
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    application_filename, application = wheel_bytes(
        "maple-vision-platform",
        "0.13.0",
        extras=("workbench",),
        requires=(
            "numpy>=1",
            "Pillow>=1",
            'fastapi>=1; extra == "workbench"',
            'uvicorn>=1; extra == "workbench"',
        ),
    )
    assert application_filename == Path(manifest["package"]["wheel"]).name
    (bundle / manifest["package"]["wheel"]).write_bytes(application)
    (bundle / "requirements-player.txt").write_text(
        "-r requirements-runtime.txt\n-r requirements-workbench.txt\ntyping_extensions==1.0.0\n"
    )
    (bundle / "requirements-runtime.txt").write_text("numpy==1.0.0\nPillow==1.0.0\n")
    (bundle / "requirements-workbench.txt").write_text("fastapi==1.0.0\nuvicorn==1.0.0\n")
    rewrite_bundle_manifest(bundle)
    wheels = tmp_path / "inputs"
    wheels.mkdir()
    for name in ("numpy", "pillow", "fastapi", "uvicorn", "typing-extensions"):
        write_wheel(wheels, name)
    lock = tmp_path / "input-lock.json"
    write_input_lock(wheels, lock)
    return {
        "bundle": bundle,
        "wheels": wheels,
        "input_lock": lock,
        "pip_wheel": PARSER,
        "output": tmp_path / "wheelhouse",
        "target": TARGET,
    }


def build(fixture):
    return dependencies.build_dependency_source(**fixture)


def replace_input(fixture, name, **kwargs):
    for path in fixture["wheels"].glob(name.replace("-", "_") + "-*.whl"):
        path.unlink()
    write_wheel(fixture["wheels"], name, **kwargs)
    write_input_lock(fixture["wheels"], fixture["input_lock"])


def test_metadata25_shared_namespace_is_valid_in_real_bounded_dependency_analysis(
    material_fixture,
):
    for project in ("numpy", "pillow"):
        replace_input(
            material_fixture,
            project,
            metadata_version="2.5",
            metadata_extra=f"Import-Name: shared.{project}\nImport-Namespace: shared\n",
        )
    source = build(material_fixture)
    manifest = json.loads((source.root / "wheelhouse.json").read_bytes())
    records = {item["metadata"]["name"]: item["metadata"] for item in manifest["wheels"]}
    assert records["numpy"]["import_namespaces"] == [{"name": "shared", "private": False}]
    assert records["pillow"]["import_namespaces"] == [{"name": "shared", "private": False}]
    assert manifest["parser"]["packaging_version"] == "24.2"
    assert len(manifest["closure"]["packages"]) == 5
    source.revalidate(bundle=material_fixture["bundle"])


@pytest.mark.parametrize(
    "first,second",
    [
        ("Import-Name", "Import-Name"),
        ("Import-Name", "Import-Namespace"),
        ("Import-Namespace", "Import-Name"),
    ],
)
def test_metadata25_rejects_cross_project_exact_exclusive_conflicts(
    material_fixture, first, second
):
    replace_input(
        material_fixture,
        "numpy",
        metadata_version="2.5",
        metadata_extra=f"{first}: shared ; private\n",
    )
    replace_input(
        material_fixture, "pillow", metadata_version="2.5", metadata_extra=f"{second}: shared\n"
    )
    with pytest.raises(ValueError, match="conflicting declared import name.*shared"):
        build(material_fixture)
    assert not (material_fixture["output"] / "wheelhouse.json").exists()


def test_metadata25_cross_project_check_includes_the_actual_application_wheel(material_fixture):
    bundle = material_fixture["bundle"]
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    wheel = bundle / manifest["package"]["wheel"]
    original = dependencies._wheel_metadata(wheel.read_bytes(), wheel.name)
    _, raw = wheel_bytes(
        original["name"],
        original["version"],
        requires=original["requires_dist"],
        extras=original["provides_extra"],
        metadata_version="2.5",
        metadata_extra="Import-Name: shared\n",
    )
    wheel.write_bytes(raw)
    rewrite_bundle_manifest(bundle)
    replace_input(
        material_fixture,
        "numpy",
        metadata_version="2.5",
        metadata_extra="Import-Namespace: shared\n",
    )
    with pytest.raises(ValueError, match="conflicting declared import name.*shared"):
        build(material_fixture)


def test_metadata25_does_not_infer_an_unknown_legacy_import_name_from_project_name(
    material_fixture,
):
    # The older numpy metadata has no import declarations; its project name is
    # not evidence of an exclusive import. This does not prove runtime safety.
    replace_input(
        material_fixture, "pillow", metadata_version="2.5", metadata_extra="Import-Name: numpy\n"
    )
    source = build(material_fixture)
    manifest = json.loads((source.root / "wheelhouse.json").read_bytes())
    records = {item["metadata"]["name"]: item["metadata"] for item in manifest["wheels"]}
    assert "import_names" not in records["numpy"]
    assert records["pillow"]["import_names"] == [{"name": "numpy", "private": False}]


def test_real_isolated_parser_binds_complete_authored_closure_without_importing_wheels(
    material_fixture,
):
    assert PARSER.stat().st_size == dependencies.PIP_BYTES
    assert sha(PARSER.read_bytes()) == dependencies.PIP_SHA256
    source = build(material_fixture)
    manifest = json.loads((source.root / "wheelhouse.json").read_bytes())
    assert source.summary["wheel_count"] == 5
    assert manifest["parser"]["packaging_version"] == "24.2"
    assert manifest["parser"]["executes_dependency_code"] is False
    assert manifest["target"]["marker_environment"]["sys_platform"] == "win32"
    assert manifest["native_runtime_verified"] is False
    assert len(manifest["closure"]["packages"]) == 5
    assert len((source.root / "requirements-lock.txt").read_text().splitlines()) == 5
    detached = source.summary
    detached["target"]["platform"] = "host-linux"
    assert source.summary["target"]["platform"] == "win_amd64"
    source.revalidate(bundle=material_fixture["bundle"])


def test_target_markers_use_windows_and_full_patch_not_parser_host(material_fixture):
    replace_input(
        material_fixture,
        "fastapi",
        requires=(
            'windows-only>=1; sys_platform == "win32" and python_full_version >= "3.12.16"',
            'linux-only>=1; sys_platform == "linux"',
        ),
    )
    write_wheel(material_fixture["wheels"], "windows-only", tag="cp312-cp312-win_amd64")
    write_input_lock(material_fixture["wheels"], material_fixture["input_lock"])
    source = build(material_fixture)
    edges = json.loads((source.root / "wheelhouse.json").read_bytes())["closure"]["edges"]
    assert next(row for row in edges if "windows-only" in row["requirement"])["active"] is True
    assert next(row for row in edges if "linux-only" in row["requirement"])["active"] is False


def test_extras_reach_fixed_point_and_bind_transitive_hashes(material_fixture):
    replace_input(material_fixture, "fastapi", requires=("transport[tls]>=1",))
    write_wheel(
        material_fixture["wheels"],
        "transport",
        extras=("tls",),
        requires=('certificate>=1; extra == "tls"',),
    )
    write_wheel(material_fixture["wheels"], "certificate")
    write_input_lock(material_fixture["wheels"], material_fixture["input_lock"])
    source = build(material_fixture)
    manifest = json.loads((source.root / "wheelhouse.json").read_bytes())
    packages = {item["name"]: item for item in manifest["closure"]["packages"]}
    assert packages["transport"]["requested_extras"] == ["tls"]
    assert "certificate" in packages
    assert (
        b"certificate==1.0.0 --hash=sha256:" in (source.root / "requirements-lock.txt").read_bytes()
    )


@pytest.mark.parametrize(
    "requirements,expected",
    [
        (("missing>=1",), "transitive.*missing"),
        (("pillow>=2",), "version conflict"),
        (("pillow[unadvertised]>=1",), "extra is not declared"),
        (("pillow @ https://example.invalid/untrusted.whl",), "URL dependencies"),
        (('pillow>=1; platform_release == "10"',), "unsupported target marker"),
        (('pillow>=1; unknown_marker == "x"',), "Expected a marker"),
        (("pillow===1.0.0",), "arbitrary-equality"),
    ],
)
def test_rejects_unclosed_or_unsupported_metadata(material_fixture, requirements, expected):
    replace_input(material_fixture, "fastapi", requires=requirements)
    with pytest.raises(ValueError, match=expected):
        build(material_fixture)
    assert material_fixture["output"].exists()
    assert not (material_fixture["output"] / "wheelhouse.json").exists()


@pytest.mark.parametrize(
    "tag",
    [
        "cp312-cp312-manylinux_2_28_x86_64",
        "cp313-cp313-win_amd64",
        "cp312-cp312-win32",
        "cp312-cp312-win_arm64",
    ],
)
def test_rejects_wrong_target_tags(material_fixture, tag):
    replace_input(material_fixture, "numpy", tag=tag)
    with pytest.raises(ValueError, match="incompatible with Windows"):
        build(material_fixture)


def test_accepts_compatible_older_abi3_and_pure_python_tags(material_fixture):
    replace_input(material_fixture, "numpy", tag="cp38-abi3-win_amd64")
    assert build(material_fixture).summary["wheel_count"] == 5


@pytest.mark.parametrize(
    "mutation,expected",
    [
        ({"wheel_tag": "cp311-cp311-win_amd64"}, "WHEEL and filename tags differ"),
        ({"requires_python": ">=3.13"}, "Requires-Python excludes"),
        ({"version": "1.0"}, "exact pinned and wheel versions differ"),
        ({"metadata_extra": "Name: other-package\n"}, "duplicate wheel header"),
    ],
)
def test_filename_metadata_version_and_requires_python_are_independent_checks(
    material_fixture, mutation, expected
):
    replace_input(material_fixture, "numpy", **mutation)
    with pytest.raises(ValueError, match=expected):
        build(material_fixture)


def test_unreachable_extra_wheel_is_not_silently_installed(material_fixture):
    write_wheel(material_fixture["wheels"], "unrequested")
    write_input_lock(material_fixture["wheels"], material_fixture["input_lock"])
    with pytest.raises(ValueError, match="unreachable extra packages"):
        build(material_fixture)


@pytest.mark.parametrize("kind", ["extra", "missing", "changed"])
def test_input_lock_is_not_rebuilt_to_accept_changed_materials(material_fixture, kind):
    first = next(material_fixture["wheels"].glob("*.whl"))
    if kind == "extra":
        (material_fixture["wheels"] / "unlisted.whl").write_bytes(b"extra")
    elif kind == "missing":
        first.unlink()
    else:
        first.write_bytes(first.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="locked.*list|locked source wheel changed"):
        build(material_fixture)


def test_same_pip_version_with_other_bytes_is_rejected_before_parser_execution(
    material_fixture, monkeypatch
):
    changed = material_fixture["input_lock"].parent / "same-version-parser.whl"
    raw = PARSER.read_bytes()
    changed.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    material_fixture["pip_wheel"] = changed
    monkeypatch.setattr(dependencies.subprocess, "run", lambda *a, **k: pytest.fail("must not run"))
    with pytest.raises(ValueError, match="official pip parser wheel bytes differ"):
        build(material_fixture)


@pytest.mark.parametrize("metadata_version", ["2.4", "2.5"])
def test_actual_wheel_record_covers_and_hashes_every_member(metadata_version):
    filename, raw = wheel_bytes("example", metadata_version=metadata_version)
    source = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as before, zipfile.ZipFile(source, "w") as after:
        for name in before.namelist():
            payload = before.read(name)
            if name.endswith("/__init__.py"):
                payload = b"changed after RECORD was written\n"
            after.writestr(name, payload)
    with pytest.raises(ValueError, match="RECORD size|RECORD digest"):
        dependencies._wheel_metadata(source.getvalue(), filename)


@pytest.mark.parametrize(
    "name", ["../escape.txt", "external.pth", "package/CON.txt", "package/a:stream"]
)
def test_wheel_paths_cannot_escape_or_add_startup_hooks(name):
    filename, raw = wheel_bytes("example", members={name: b"data"})
    with pytest.raises(ValueError, match="portable|hooks"):
        dependencies._wheel_metadata(raw, filename)


@pytest.mark.parametrize("mutation", ["manifest", "wheel", "lock", "extra", "missing"])
def test_verified_source_rejects_changes_after_initial_review(material_fixture, mutation):
    source = build(material_fixture)
    if mutation == "manifest":
        path = source.root / "wheelhouse.json"
        path.write_bytes(path.read_bytes() + b" ")
    elif mutation == "wheel":
        path = next((source.root / "wheels").iterdir())
        path.write_bytes(path.read_bytes() + b"changed")
    elif mutation == "lock":
        (source.root / "requirements-lock.txt").write_text(
            "--extra-index-url https://example.invalid\n"
        )
    elif mutation == "extra":
        (source.root / "unregistered.txt").write_bytes(b"unknown")
    else:
        next((source.root / "wheels").iterdir()).unlink()
    with pytest.raises((ValueError, OSError)):
        source.revalidate(bundle=material_fixture["bundle"])


def test_review_is_bound_to_exact_requirement_bytes_even_when_semantics_match(material_fixture):
    source = build(material_fixture)
    path = material_fixture["bundle"] / "requirements-player.txt"
    path.write_bytes(path.read_bytes() + b"# changed review bytes\n")
    rewrite_bundle_manifest(material_fixture["bundle"])
    with pytest.raises(ValueError, match="actual bundle"):
        source.revalidate(bundle=material_fixture["bundle"])


def test_declared_target_cannot_be_changed_by_manifest_claim(material_fixture):
    source = build(material_fixture)
    with pytest.raises(ValueError, match="actual bundle, target"):
        dependencies.verify_dependency_source(
            source.root,
            bundle=material_fixture["bundle"],
            target=dependencies.WindowsCP312Target("3.12.15"),
            expected_manifest_sha256=source.manifest_sha256,
        )


def test_actual_filesystem_links_are_rejected(material_fixture, tmp_path):
    selected = next(material_fixture["wheels"].iterdir())
    outside = tmp_path / "outside.whl"
    selected.rename(outside)
    try:
        selected.symlink_to(outside)
    except OSError:
        pytest.skip("OS does not allow an authored file symlink")
    with pytest.raises(ValueError, match="links|reparse"):
        build(material_fixture)


def test_environment_disables_all_pip_configs_and_inherited_options():
    env = dependencies.offline_environment(
        {
            "PIP_INDEX_URL": "https://example.invalid",
            "pip_target": "outside",
            "PIP_CONFIG_FILE": "host.ini",
            "PYTHONPATH": "host",
            "pythonhome": "host",
            "TCL_LIBRARY": "host",
            "TK_LIBRARY": "host",
            "__PYVENV_LAUNCHER__": "host",
            "SystemRoot": "C:\\Windows",
            "PATH": "os-path",
        }
    )
    assert {key: value for key, value in env.items() if key.upper().startswith("PIP_")} == {
        "PIP_CONFIG_FILE": os.devnull,
    }
    assert env["SystemRoot"] == "C:\\Windows"
    assert "PYTHONPATH" not in env and "__PYVENV_LAUNCHER__" not in env


def fake_python(tmp_path):
    python = tmp_path / "new-environment" / "python.exe"
    python.parent.mkdir()
    python.write_bytes(b"Authored path placeholder; never executed.\n")
    return python


def test_adapter_prepares_exact_offline_command_without_installing(material_fixture, tmp_path):
    source = build(material_fixture)
    stage = tmp_path / "installation-inputs"
    with source.installation(
        bundle=material_fixture["bundle"],
        python=fake_python(tmp_path),
        staging=stage,
        environ={"PIP_TARGET": "outside"},
    ) as command:
        assert command.args[1:8] == ("-I", "-B", "-X", "utf8", "-m", "pip", "--isolated")
        assert {"--no-index", "--only-binary=:all:", "--require-hashes", "--no-cache-dir"} <= set(
            command.args
        )
        assert "--extra-index-url" not in command.args
        assert command.environment["PIP_CONFIG_FILE"] == os.devnull
        assert list((stage / "wheels").glob("pip-*.whl")) == []
        with pytest.raises(TypeError):
            command.environment["PIP_TARGET"] = "changed"
    receipt = json.loads((stage / "input-verification.json").read_bytes())
    assert receipt["inputs_unchanged"] is True
    assert receipt["installation_success_claimed"] is False


def test_caller_failure_is_preserved_and_staging_retained(material_fixture, tmp_path):
    source = build(material_fixture)
    stage = tmp_path / "failed-installation"
    with pytest.raises(RuntimeError, match="authored pip failure"):
        with source.installation(
            bundle=material_fixture["bundle"], python=fake_python(tmp_path), staging=stage
        ):
            raise RuntimeError("authored pip failure")
    failure = json.loads((stage / "failure.json").read_bytes())
    assert failure["phase"] == "caller_dependency_installation"
    assert list((stage / "wheels").glob("*.whl"))
    assert not (stage / "input-verification.json").exists()


def test_context_checks_materials_again_before_caller_can_activate(material_fixture, tmp_path):
    source = build(material_fixture)
    stage = tmp_path / "changed-during-installation"
    with pytest.raises(ValueError, match="staged dependency inputs changed"):
        with source.installation(
            bundle=material_fixture["bundle"], python=fake_python(tmp_path), staging=stage
        ):
            selected = next((stage / "wheels").glob("*.whl"))
            selected.write_bytes(selected.read_bytes() + b"changed")
    assert (
        json.loads((stage / "failure.json").read_bytes())["phase"]
        == "post_install_input_verification"
    )


def test_existing_stage_is_not_reused_or_deleted(material_fixture, tmp_path):
    source = build(material_fixture)
    stage = tmp_path / "already-used"
    stage.mkdir()
    sentinel = stage / "history.txt"
    sentinel.write_bytes(b"existing history")
    with pytest.raises(FileExistsError):
        with source.installation(
            bundle=material_fixture["bundle"], python=fake_python(tmp_path), staging=stage
        ):
            pytest.fail("cannot prepare")
    assert sentinel.read_bytes() == b"existing history"


def test_builder_cli_writes_truthful_success_and_failure_receipts(material_fixture, tmp_path):
    report = tmp_path / "build-report.json"
    command = [
        sys.executable,
        "-I",
        "-B",
        str(ROOT / "scripts/build_player_wheelhouse.py"),
        "--bundle",
        str(material_fixture["bundle"]),
        "--wheels",
        str(material_fixture["wheels"]),
        "--input-lock",
        str(material_fixture["input_lock"]),
        "--parser-wheel",
        str(PARSER),
        "--python-full-version",
        "3.12.16",
        "--output",
        str(material_fixture["output"]),
        "--report",
        str(report),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr + result.stdout
    value = json.loads(report.read_bytes())
    assert value["passed"] is True and value["application_installed"] is False
    failure_report = tmp_path / "failed-build-report.json"
    command[-1] = str(failure_report)
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert "FileExistsError" in json.loads(failure_report.read_bytes())["error"]
    assert json.loads(report.read_bytes()) == value


def test_parser_does_not_import_host_packaging_or_write_source(
    material_fixture, tmp_path, monkeypatch
):
    host = tmp_path / "host"
    host.mkdir()
    (host / "packaging.py").write_text("raise RuntimeError('host packaging must not load')\n")
    monkeypatch.setenv("PYTHONPATH", str(host))
    before = sha(PARSER.read_bytes())
    source = build(material_fixture)
    assert source.summary["wheel_count"] == 5
    assert sha(PARSER.read_bytes()) == before
    assert not (source.root / "parser" / "__pycache__").exists()


def test_empty_extra_input_directory_is_rejected(material_fixture):
    (material_fixture["wheels"] / "parser").mkdir()
    with pytest.raises(ValueError, match="unregistered material directory"):
        build(material_fixture)


def test_preparation_receipt_is_also_bound_during_caller_installation(material_fixture, tmp_path):
    source = build(material_fixture)
    stage = tmp_path / "changed-preparation"
    with pytest.raises(ValueError, match="staged dependency inputs changed"):
        with source.installation(
            bundle=material_fixture["bundle"], python=fake_python(tmp_path), staging=stage
        ):
            path = stage / "preparation.json"
            receipt = json.loads(path.read_bytes())
            receipt["installation_executed_by_this_layer"] = True
            path.write_text(json.dumps(receipt))
    assert (stage / "failure.json").exists()


def test_builder_cannot_add_an_output_directory_to_the_original_inputs(material_fixture):
    material_fixture["output"] = material_fixture["wheels"] / "output"
    with pytest.raises(ValueError, match="separate from every original source"):
        build(material_fixture)
    assert not material_fixture["output"].exists()


def test_implicit_wheel_directory_case_aliases_are_rejected():
    filename, raw = wheel_bytes("example", members={"folder/a.txt": b"a", "Folder/b.txt": b"b"})
    with pytest.raises(ValueError, match="case-alias wheel directory"):
        dependencies._wheel_metadata(raw, filename)


def test_actual_fixed_pip_isolated_alone_reads_global_config_but_devnull_disables_it(tmp_path):
    global_config = tmp_path / "global-pip.ini"
    site_config = tmp_path / "site-pip.ini"
    global_config.write_text("[global]\nindex-url = https://poisoned.invalid/simple\n")
    site_config.write_text("[install]\ntarget = outside-owned-environment\n")
    script = r"""
import hashlib, json, os, pathlib, sys
wheel = pathlib.Path(sys.argv[1])
assert hashlib.sha256(wheel.read_bytes()).hexdigest() == (
    "c46efd13b6aa8279f33f2864459c8ce587ea6a1a59ee20de055868d8f7688f7f"
)
sys.path.insert(0, str(wheel))
from pip._internal import configuration
configuration.get_configuration_files = lambda: {
    configuration.kinds.GLOBAL: [sys.argv[2]],
    configuration.kinds.USER: [],
    configuration.kinds.SITE: [sys.argv[3]],
}
os.environ.pop("PIP_CONFIG_FILE", None)
baseline = configuration.Configuration(isolated=True)
baseline.load()
os.environ["PIP_CONFIG_FILE"] = os.devnull
controlled = configuration.Configuration(isolated=True)
controlled.load()
print(json.dumps({"isolated_only": dict(baseline.items()),
                  "isolated_and_devnull": dict(controlled.items())}, sort_keys=True))
"""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            script,
            str(PARSER),
            str(global_config),
            str(site_config),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
        env=dependencies.offline_environment(),
    )
    assert result.returncode == 0, result.stderr
    actual = json.loads(result.stdout)
    assert actual["isolated_only"] == {
        "global.index-url": "https://poisoned.invalid/simple",
        "install.target": "outside-owned-environment",
    }
    assert actual["isolated_and_devnull"] == {}
    print(
        json.dumps(
            {
                "scope": "actual_fixed_pip_configuration_control",
                "parser_wheel_sha256": dependencies.PIP_SHA256,
                "native_installation_executed": False,
                **actual,
            },
            sort_keys=True,
        )
    )


@pytest.mark.parametrize("mutation", ["wheel", "extra", "bundle"])
def test_verification_checks_materials_after_the_real_parser_returns(
    material_fixture, monkeypatch, mutation
):
    source = build(material_fixture)
    original = dependencies._parser_batch

    def change_after_parse(*args, **kwargs):
        result = original(*args, **kwargs)
        if mutation == "wheel":
            selected = next((source.root / "wheels").glob("*.whl"))
            selected.write_bytes(selected.read_bytes() + b"changed while parsing")
        elif mutation == "extra":
            (source.root / "added-while-parsing.txt").write_bytes(b"new")
        else:
            path = material_fixture["bundle"] / "requirements-runtime.txt"
            path.write_bytes(path.read_bytes() + b"# changed while parsing\n")
            rewrite_bundle_manifest(material_fixture["bundle"])
        return result

    monkeypatch.setattr(dependencies, "_parser_batch", change_after_parse)
    with pytest.raises(ValueError, match="changed during metadata parsing"):
        source.revalidate(bundle=material_fixture["bundle"])


def test_actual_unchanged_original_a_metadata_and_requirement_bytes_are_readable(tmp_path):
    source = ROOT / "tests/fixtures/releases/MapleVision-0.13.0-A.zip"
    original = source.read_bytes()
    assert sha(original) == "6b7ffbc59af9410f1207221fa6493f5a8ae3444182ddce2b063cf6bc1c0e4ea4"
    bundle = tmp_path / "actual-original-a"
    with zipfile.ZipFile(io.BytesIO(original)) as archive:
        archive.extractall(bundle)
    binding, pins, application = dependencies._bundle_review(bundle)
    assert application["name"] == "maple-vision-platform"
    assert application["version"] == "0.13.0"
    assert "workbench" in application["provides_extra"]
    assert len(pins) == 16
    assert binding["application_wheel"]["sha256"] == binding["package"]["wheel_sha256"]
    assert source.read_bytes() == original


def material_tree_identity(root):
    return {
        path.relative_to(root).as_posix(): sha(path.read_bytes()) if path.is_file() else None
        for path in root.rglob("*")
    }


def test_output_parent_traversal_cannot_write_into_original_wheel_inputs(
    material_fixture, tmp_path
):
    sibling = tmp_path / "other"
    sibling.mkdir()
    original = material_tree_identity(material_fixture["wheels"])
    material_fixture["output"] = sibling / ".." / material_fixture["wheels"].name / "new"
    failure = None
    try:
        build(material_fixture)
    except ValueError as error:
        failure = str(error)
    assert material_tree_identity(material_fixture["wheels"]) == original, (
        "parent traversal wrote new material into the original wheel inputs"
    )
    assert failure is not None and "parent traversal" in failure


def test_staging_parent_traversal_cannot_write_into_verified_source(material_fixture, tmp_path):
    source = build(material_fixture)
    sibling = tmp_path / "other"
    sibling.mkdir()
    original = material_tree_identity(source.root)
    alias = sibling / ".." / source.root.name / "new"
    failure = None
    try:
        with source.installation(
            bundle=material_fixture["bundle"], python=fake_python(tmp_path), staging=alias
        ):
            pass
    except ValueError as error:
        failure = str(error)
    assert material_tree_identity(source.root) == original, (
        "parent traversal wrote staging and failure receipts into the verified source"
    )
    assert failure is not None and "parent traversal" in failure


def test_offline_invocation_flags_really_enable_utf8_with_python_environment_ignored(
    material_fixture, tmp_path
):
    source = build(material_fixture)
    with source.installation(
        bundle=material_fixture["bundle"],
        python=fake_python(tmp_path),
        staging=tmp_path / "utf8-command-probe",
    ) as invocation:
        prefix = invocation.args[1 : invocation.args.index("-m")]
        result = subprocess.run(
            [
                sys.executable,
                *prefix,
                "-c",
                "import json,sys; print(json.dumps({'utf8':sys.flags.utf8_mode,"
                "'isolated':sys.flags.isolated,'no_bytecode':sys.flags.dont_write_bytecode})); "
                "print('中文安装输出')",
            ],
            env={**invocation.environment, "PYTHONUTF8": "0", "LC_ALL": "C.UTF-8"},
            capture_output=True,
            check=False,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr
        lines = result.stdout.decode("utf-8").splitlines()
        assert json.loads(lines[0]) == {"utf8": 1, "isolated": 1, "no_bytecode": 1}
        assert lines[1] == "中文安装输出"


def test_material_read_real_rewritten_file_preserves_exact_bytes(tmp_path):
    path = tmp_path / "改写后的材料.bin"
    path.write_bytes(b"created bytes")
    identity = path.stat()
    # On Windows the overwrite can advance ChangeTime while birthtime stays
    # fixed. Exercise actual filesystem APIs, without authored stat overrides.
    time.sleep(0.02)
    raw = b"rewritten, closed, stable material bytes"
    with path.open("wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    assert os.path.samestat(identity, path.stat())
    assert dependencies._read(path, len(raw)) == raw


def authored_material_stat_views(
    monkeypatch, path, *, birthtime_on="both", changed_api=None, wrong_birthtime=False
):
    """Actual file/descriptor, with explicitly authored Windows time semantics."""
    real_lstat = Path.lstat
    real_fstat = os.fstat
    path_ctime = real_lstat(path).st_ctime_ns
    fd_calls = 0

    def view(info, api):
        attributes = {
            name: getattr(info, name)
            for name in (
                "st_dev",
                "st_ino",
                "st_mode",
                "st_nlink",
                "st_size",
                "st_mtime_ns",
                "st_ctime_ns",
                "st_file_attributes",
            )
            if hasattr(info, name)
        }
        # Each API is stable, but the descriptor reports metadata change time
        # while the path reports birthtime. No inode/size/mtime is relaxed.
        attributes["st_ctime_ns"] = path_ctime + (1_000_000_000 if api == "fd" else 0)
        if api == changed_api and fd_calls >= 2:
            attributes["st_ctime_ns"] += 1
        if birthtime_on in {"both", api}:
            attributes["st_birthtime_ns"] = 123_000_000_000
            attributes["st_birthtime"] = 123.0
            if wrong_birthtime and api == "fd":
                attributes["st_birthtime_ns"] += 1
        return SimpleNamespace(**attributes)

    def by_path(selected):
        info = real_lstat(selected)
        return view(info, "path") if selected == path else info

    def by_fd(descriptor):
        nonlocal fd_calls
        fd_calls += 1
        return view(real_fstat(descriptor), "fd")

    monkeypatch.setattr(Path, "lstat", by_path)
    monkeypatch.setattr(os, "fstat", by_fd)


@pytest.mark.parametrize("birthtime_on", ["both", "path", "fd", "neither"])
def test_material_read_accepts_authored_path_vs_fd_ctime_difference(
    tmp_path, monkeypatch, birthtime_on
):
    path = tmp_path / "stable-material.bin"
    raw = b"same held file, stable through both APIs"
    path.write_bytes(raw)
    authored_material_stat_views(monkeypatch, path, birthtime_on=birthtime_on)
    assert dependencies._read(path, len(raw)) == raw


@pytest.mark.parametrize(
    "changed_api,message",
    [("fd", "file changed while reading"), ("path", "path or bytes changed while reading")],
)
def test_material_read_rejects_same_api_ctime_change_even_with_stable_size_and_mtime(
    tmp_path, monkeypatch, changed_api, message
):
    path = tmp_path / "changing-metadata.bin"
    path.write_bytes(b"unchanged payload")
    authored_material_stat_views(monkeypatch, path, changed_api=changed_api)
    with pytest.raises(ValueError, match=message):
        dependencies._read(path, 1024)


def test_material_read_rejects_different_available_birthtime(tmp_path, monkeypatch):
    path = tmp_path / "birthtime-mismatch.bin"
    path.write_bytes(b"same ordinary identity fields")
    authored_material_stat_views(monkeypatch, path, wrong_birthtime=True)
    with pytest.raises(ValueError, match="identity changed before reading"):
        dependencies._read(path, 1024)


def test_material_read_rejects_another_real_fd_with_the_same_bytes_and_mtime(tmp_path, monkeypatch):
    path, other = tmp_path / "expected.bin", tmp_path / "other.bin"
    path.write_bytes(b"same payload")
    other.write_bytes(path.read_bytes())
    initial = path.stat()
    os.utime(other, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    assert not os.path.samestat(initial, other.stat())
    real_open = Path.open

    def replaced_open(selected, *args, **kwargs):
        return real_open(other if selected == path else selected, *args, **kwargs)

    monkeypatch.setattr(Path, "open", replaced_open)
    with pytest.raises(ValueError, match="identity changed before reading"):
        dependencies._read(path, 1024)


def test_material_read_rejects_real_path_replacement_after_descriptor_close(tmp_path, monkeypatch):
    path, replacement = tmp_path / "expected.bin", tmp_path / "replacement.bin"
    path.write_bytes(b"same payload")
    replacement.write_bytes(path.read_bytes())
    initial = path.stat()
    os.utime(replacement, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    assert not os.path.samestat(initial, replacement.stat())
    real_guard = dependencies._no_links
    checks = 0

    def replace_after_close(selected):
        nonlocal checks
        if selected == path:
            checks += 1
            if checks == 2:
                path.unlink()
                replacement.rename(path)
        return real_guard(selected)

    monkeypatch.setattr(dependencies, "_no_links", replace_after_close)
    with pytest.raises(ValueError, match="path or bytes changed while reading"):
        dependencies._read(path, 1024)
    assert checks == 2
    assert not os.path.samestat(initial, path.stat())


def test_material_read_real_rewritten_executable_preserves_exact_bytes(tmp_path):
    path = tmp_path / "改写后的运行时材料.exe"
    path.write_bytes(b"created inert bytes; never executable code")
    initial = path.stat()
    time.sleep(0.02)
    raw = b"rewritten and closed inert executable-suffix material"
    with path.open("wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    with path.open("rb") as stream:
        by_path, by_fd = path.lstat(), os.fstat(stream.fileno())
    assert os.path.samestat(initial, by_path)
    assert os.path.samestat(by_path, by_fd)
    if os.name == "nt":
        assert by_fd.st_mode & 0o111 == 0
        assert by_path.st_mode == by_fd.st_mode | 0o111
    assert dependencies._read(path, len(raw)) == raw


def authored_executable_stat_views(
    monkeypatch, path, *, platform="nt", path_mode=None, fd_mode=None, changed_api=None
):
    """Model CPython's Windows mode split without changing shared os.name."""
    real_lstat, real_fstat = Path.lstat, os.fstat
    path_mode = stat.S_IFREG | 0o777 if path_mode is None else path_mode
    fd_mode = stat.S_IFREG | 0o666 if fd_mode is None else fd_mode
    fd_calls = 0

    def view(info, api):
        fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
        fields["st_mode"] = path_mode if api == "path" else fd_mode
        if api == changed_api and fd_calls >= 2:
            # Even changes only in the executable bits must remain visible to
            # before/after checks from the same API.
            fields["st_mode"] ^= 0o100
        return SimpleNamespace(**fields)

    def by_path(selected):
        info = real_lstat(selected)
        return view(info, "path") if selected == path else info

    def by_fd(descriptor):
        nonlocal fd_calls
        fd_calls += 1
        return view(real_fstat(descriptor), "fd")

    monkeypatch.setattr(Path, "lstat", by_path)
    # This replaces only the reader module's reference. pathlib, pytest and
    # the process-wide os module continue to observe the real host platform.
    monkeypatch.setattr(dependencies, "os", SimpleNamespace(name=platform, fstat=by_fd))


@pytest.mark.parametrize(
    "filename",
    [
        "payload.exe",
        "payload.bat",
        "payload.cmd",
        "payload.com",
        "payload.EXE",
        "payload.BAT",
        "payload.CMD",
        "payload.COM",
        ".eXe",
    ],
)
def test_material_read_accepts_only_authored_windows_path_executable_bits(
    tmp_path, monkeypatch, filename
):
    path = tmp_path / filename
    raw = b"same real file, authored Windows extension-derived mode"
    path.write_bytes(raw)
    original_platform = os.name
    authored_executable_stat_views(monkeypatch, path)
    assert os.name == original_platform
    assert dependencies._read(path, len(raw)) == raw


def test_material_read_windows_readonly_executable_keeps_readonly_permissions(
    tmp_path, monkeypatch
):
    path = tmp_path / "readonly.EXE"
    raw = b"readonly material contract"
    path.write_bytes(raw)
    authored_executable_stat_views(
        monkeypatch, path, path_mode=stat.S_IFREG | 0o555, fd_mode=stat.S_IFREG | 0o444
    )
    assert dependencies._read(path, len(raw)) == raw


@pytest.mark.parametrize(
    "platform,filename",
    [
        ("posix", "payload.exe"),
        ("nt", "payload.dll"),
        ("nt", "payload.exe.backup"),
        ("nt", "no-extension"),
    ],
)
def test_material_read_never_masks_other_platform_or_other_suffix_modes(
    tmp_path, monkeypatch, platform, filename
):
    path = tmp_path / filename
    path.write_bytes(b"unexplained mode difference")
    authored_executable_stat_views(monkeypatch, path, platform=platform)
    with pytest.raises(ValueError, match="identity changed before reading"):
        dependencies._read(path, 1024)


@pytest.mark.parametrize(
    "path_mode,fd_mode",
    [
        (stat.S_IFREG | 0o777, stat.S_IFREG | 0o444),
        (stat.S_IFREG | 0o555, stat.S_IFREG | 0o666),
        (stat.S_IFREG | 0o777, stat.S_IFDIR | 0o666),
        (stat.S_IFREG | 0o766, stat.S_IFREG | 0o666),
        (stat.S_IFREG | 0o666, stat.S_IFREG | 0o777),
    ],
)
def test_material_read_keeps_type_rw_and_unexplained_execute_differences_strict(
    tmp_path, monkeypatch, path_mode, fd_mode
):
    path = tmp_path / "strict.EXE"
    path.write_bytes(b"unexplained mode difference")
    authored_executable_stat_views(monkeypatch, path, path_mode=path_mode, fd_mode=fd_mode)
    with pytest.raises(ValueError, match="identity changed before reading"):
        dependencies._read(path, 1024)


@pytest.mark.parametrize(
    "changed_api,message",
    [("fd", "file changed while reading"), ("path", "path or bytes changed while reading")],
)
def test_material_read_keeps_full_same_api_mode_before_and_after(
    tmp_path, monkeypatch, changed_api, message
):
    path = tmp_path / "changing.EXE"
    path.write_bytes(b"stable bytes and all other fields")
    authored_executable_stat_views(monkeypatch, path, changed_api=changed_api)
    with pytest.raises(ValueError, match=message):
        dependencies._read(path, 1024)


def test_material_read_rejects_actual_write_permission_change_on_held_executable(
    tmp_path, monkeypatch
):
    path = tmp_path / "actual-permission-change.exe"
    path.write_bytes(b"real ordinary file; never executed")
    original_mode = stat.S_IMODE(path.stat().st_mode)
    assert original_mode & 0o222
    real_fstat = os.fstat
    calls = 0

    def change_before_second_stat(descriptor):
        nonlocal calls
        calls += 1
        if calls == 2:
            path.chmod(original_mode & ~0o222)
        return real_fstat(descriptor)

    monkeypatch.setattr(
        dependencies, "os", SimpleNamespace(name=os.name, fstat=change_before_second_stat)
    )
    try:
        with pytest.raises(ValueError, match="file changed while reading"):
            dependencies._read(path, 1024)
        assert calls == 2
        assert path.stat().st_mode & 0o222 == 0
    finally:
        path.chmod(original_mode)
