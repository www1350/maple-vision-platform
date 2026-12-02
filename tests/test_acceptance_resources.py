"""Installed-plan and installation-identity boundaries, using independent byte fixtures."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from maple_vision import acceptance_resources as resources

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "engineering/user-acceptance-v1.json"


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def put_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


@dataclass
class Installed:
    package: Path
    bundle: Path
    manifest: dict[str, Any]
    receipt: dict[str, Any]
    wheel: Path

    def save(self) -> None:
        put_json(self.bundle / "manifest.json", self.manifest)
        put_json(self.bundle / "installation.json", self.receipt)

    def replace_wheel(self, raw: bytes) -> None:
        self.wheel.write_bytes(raw)
        self.manifest["package"]["wheel_sha256"] = digest(raw)
        self.manifest["files"][0].update(bytes=len(raw), sha256=digest(raw))
        self.receipt["package"] = dict(self.manifest["package"])
        self.save()


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Installed:
    package = tmp_path / "installed/maple_vision"
    (package / "resources/acceptance").mkdir(parents=True)
    contents = {
        "__init__.py": b'"""Independent installation identity fixture."""\n',
        "py.typed": b"",
        "resources/acceptance/user-acceptance-v1.json": PLAN.read_bytes(),
    }
    for name, raw in contents.items():
        (package / name).write_bytes(raw)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as wheel:
        for name, raw in contents.items():
            wheel.writestr("maple_vision/" + name, raw)
        prefix = "maple_vision_platform-0.13.0.dist-info/"
        wheel.writestr(prefix + "METADATA", "Name: maple-vision-platform\nVersion: 0.13.0\n")
        for name in ("WHEEL", "entry_points.txt", "top_level.txt", "RECORD"):
            wheel.writestr(prefix + name, b"")
    raw = buffer.getvalue()
    bundle = tmp_path / "bundle"
    (bundle / "wheel").mkdir(parents=True)
    wheel_path = bundle / "wheel/maple_vision_platform-0.13.0-py3-none-any.whl"
    wheel_path.write_bytes(raw)
    package_identity = {
        "name": "maple-vision-platform",
        "version": "0.13.0",
        "wheel": wheel_path.relative_to(bundle).as_posix(),
        "wheel_sha256": digest(raw),
    }
    source = {"commit": "a" * 40, "tree": "b" * 40, "tracked_dirty": False}
    manifest = {
        "schema_version": 1,
        "kind": "maple_player_preview",
        "scope": "project_owned_synthetic_practice",
        "target_platform": "Windows",
        "real_client_execution": False,
        "package": package_identity,
        "source_checkout": source,
        "files": [{"path": package_identity["wheel"], "bytes": len(raw), "sha256": digest(raw)}],
    }
    receipt = {
        "schema_version": 1,
        "installed": True,
        "scope": manifest["scope"],
        "package": dict(package_identity),
        "source_checkout": dict(source),
    }
    result = Installed(package, bundle, manifest, receipt, wheel_path)
    result.save()
    monkeypatch.setattr(resources, "_package_root", lambda: package)
    monkeypatch.setattr(resources.importlib.metadata, "version", lambda _: "0.13.0")
    return result


def plan() -> dict[str, Any]:
    return json.loads(PLAN.read_bytes())


def test_installed_plan_is_complete_canonical_and_create_only(tmp_path: Path) -> None:
    path = resources.materialize_packaged_plan(tmp_path)
    assert path.read_bytes() == PLAN.read_bytes()
    assert path.name == digest(PLAN.read_bytes()) + ".json"
    assert resources.materialize_packaged_plan(tmp_path) == path
    assert len(list(path.parent.iterdir())) == 1
    original = json.loads(path.read_bytes())
    assert original["plan_id"] == "user-acceptance-v1"
    path.write_bytes(b"tampered existing content")
    with pytest.raises(ValueError, match="differs from its identity"):
        resources.materialize_packaged_plan(tmp_path)
    assert path.read_bytes() == b"tampered existing content"


def test_observation_is_stable_and_does_not_inherit_planned_release(installed: Installed) -> None:
    intended = plan()
    intended["release_configuration"].update(
        release_id="not-observed",
        source_commit="c" * 40,
        package_identity={"name": "not-installed.whl", "sha256": "d" * 64, "bytes": 4},
    )
    first = resources.observed_binding(intended)
    assert first == resources.observed_binding(intended)
    release = first["release_configuration"]
    assert release["release_id"] is release["source_commit"] is release["package_identity"] is None
    assert intended["release_configuration"]["release_id"] == "not-observed"
    environment = first["environment"]
    assert set(environment) == {"observation_scope", "os", "python", "package", "installation"}
    assert environment["installation"] is None
    assert environment["package"]["version"] == "0.13.0"
    assert environment["package"]["file_count"] == 3
    assert all(
        first[key] is None for key in ("support_combination", "window_identity", "key_profile")
    )
    (installed.package / "__init__.py").write_bytes(b"changed installation")
    assert resources.observed_binding(intended)["environment"] != environment


def test_current_environment_card_rechecks_installed_wheel_on_each_read(
    installed: Installed, tmp_path: Path
) -> None:
    from maple_vision.acceptance_workbench import AcceptanceWorkbench

    service = AcceptanceWorkbench(tmp_path / "environment", installed_bundle=installed.bundle)
    actual = service.current_environment()
    assert actual["installed_wheel"]["sha256"] == digest(installed.wheel.read_bytes())
    assert actual["manifest_source_commit"] == installed.manifest["source_checkout"]["commit"]
    assert actual["supported_combination_count"] == 0 and not actual["live_compatibility_checked"]
    installed.wheel.write_bytes(installed.wheel.read_bytes() + b"changed")
    with pytest.raises(ValueError):
        service.current_environment()


def test_verified_local_bundle_binds_bytes_without_qualifying_release(installed: Installed) -> None:
    observed = resources.observed_binding(plan(), bundle_root=installed.bundle)
    release = observed["release_configuration"]
    assert release["release_id"] is None
    assert release["source_commit"] == "a" * 40
    assert release["package_identity"] == {
        "name": installed.wheel.name,
        "sha256": digest(installed.wheel.read_bytes()),
        "bytes": installed.wheel.stat().st_size,
    }
    context = observed["environment"]["installation"]
    assert context["installed_files_match_wheel"] is True
    assert (
        context["publisher_authentication"] == context["release_qualification"] == "not_established"
    )
    assert context["real_client_execution"] is False
    assert context["source_identity_origin"] == "local_manifest_claim_with_package_bytes_bound"


@pytest.mark.parametrize(
    "field,value", [("installed", False), ("schema_version", True), ("schema_version", 2)]
)
def test_invalid_installation_receipt_is_rejected(
    installed: Installed, field: str, value: object
) -> None:
    installed.receipt[field] = value
    installed.save()
    with pytest.raises(ValueError, match="receipt identity differs"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)


def test_plan_and_package_files_are_bound_to_recorded_wheel(installed: Installed) -> None:
    (installed.package / "resources/acceptance/user-acceptance-v1.json").write_bytes(b"changed")
    with pytest.raises(ValueError, match="differs from the recorded wheel"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)


def test_unrecorded_package_code_is_rejected(installed: Installed) -> None:
    (installed.package / "injected.py").write_bytes(b"pass\n")
    with pytest.raises(ValueError, match="inventories differ"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)


@pytest.mark.parametrize("suffix", [".pyd", ".so", ".pth", ".bin", ".pyc", ".pyo"])
def test_unrecognized_installed_package_files_are_not_ignored(
    installed: Installed, suffix: str
) -> None:
    (installed.package / ("unexpected" + suffix)).write_bytes(b"unexpected runtime bytes")
    with pytest.raises(ValueError, match="unrecognized file"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)


def test_normal_generated_cache_does_not_change_source_identity(installed: Installed) -> None:
    before = resources.observed_binding(plan(), bundle_root=installed.bundle)
    cache = installed.package / "__pycache__"
    cache.mkdir()
    (cache / "__init__.cpython-312.pyc").write_bytes(b"independent generated cache fixture")
    after = resources.observed_binding(plan(), bundle_root=installed.bundle)
    assert before == after
    (cache / "orphan.cpython-312.pyc").write_bytes(b"orphan code")
    with pytest.raises(ValueError, match="unexpected bytecode cache"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)


def test_bytecode_cache_symlink_is_not_ignored(installed: Installed, tmp_path: Path) -> None:
    cache = installed.package / "__pycache__"
    cache.mkdir()
    outside = tmp_path / "outside.pyc"
    outside.write_bytes(b"linked cache")
    try:
        (cache / "__init__.cpython-312.pyc").symlink_to(outside)
    except OSError:
        pytest.skip("file symlinks are unavailable in this environment")
    with pytest.raises(ValueError, match="link or junction"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)


def test_wheel_changes_and_invalid_archives_fail_closed(installed: Installed) -> None:
    installed.wheel.write_bytes(b"unrecorded bytes")
    with pytest.raises(ValueError, match="bundle file changed"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)
    installed.replace_wheel(b"recorded but not a ZIP")
    with pytest.raises(ValueError, match="installed wheel is invalid"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)


@pytest.mark.parametrize(
    "name", ["../escape", "/absolute", "C:/absolute", "wheel\\other", "CON", "a/./b", "a//b", "a. "]
)
def test_nonportable_bundle_paths_are_rejected(installed: Installed, name: str) -> None:
    installed.manifest["files"][0]["path"] = name
    installed.save()
    with pytest.raises(ValueError, match="portable relative path"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)


def test_duplicate_inventory_and_budget_excess_are_rejected(
    installed: Installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed.manifest["files"].append(dict(installed.manifest["files"][0]))
    installed.save()
    with pytest.raises(ValueError, match="duplicate"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)
    installed.manifest["files"].pop()
    installed.save()
    monkeypatch.setattr(resources, "MAX_BUNDLE_BYTES", 1)
    with pytest.raises(ValueError, match="file size"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)


def test_change_during_capture_cannot_publish_a_stale_binding(
    installed: Installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = resources._wheel_matches_installation

    def mutate(raw: bytes, version: str, inventory: dict[str, dict[str, Any]]) -> None:
        original(raw, version, inventory)
        installed.receipt["scope"] = "changed during capture"
        installed.save()

    monkeypatch.setattr(resources, "_wheel_matches_installation", mutate)
    with pytest.raises(ValueError, match="context changed while being captured"):
        resources.observed_binding(plan(), bundle_root=installed.bundle)


def test_materialized_plan_cannot_traverse_symlink(tmp_path: Path) -> None:
    external = tmp_path / "outside"
    external.mkdir()
    root = tmp_path / "target"
    root.mkdir()
    try:
        (root / "plans").symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable in this environment")
    with pytest.raises(ValueError, match="links or junctions"):
        resources.materialize_packaged_plan(root)
    assert list(external.iterdir()) == []
