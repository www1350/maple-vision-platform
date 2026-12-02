"""Exercise the native driver's single authored legacy marker on real filesystems."""

import errno
import importlib
import os
import tempfile
from pathlib import Path

import pytest

from scripts import verify_player_version_manager_native as driver


@pytest.fixture
def programs(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/player_preview"))
    return importlib.import_module("manager_programs")


def test_retain_marker_across_real_volumes(tmp_path, programs):
    candidates = [
        Path(os.environ[name])
        for name in ("LOCALAPPDATA", "GITHUB_WORKSPACE", "RUNNER_TEMP")
        if os.environ.get(name)
    ]
    candidates.extend([Path("/dev/shm"), Path(__file__).resolve().parents[1]])
    for directory in candidates:
        if directory.is_dir() and directory.stat().st_dev != tmp_path.stat().st_dev:
            with tempfile.TemporaryDirectory(dir=directory) as temporary:
                target = Path(temporary) / "retained-source-change-marker.txt"
                marker = tmp_path / driver.LEGACY_CHANGE_MARKER
                claim = driver.create_legacy_change_marker(tmp_path, programs)
                with pytest.raises(OSError) as previous:
                    marker.rename(target)
                assert (
                    previous.value.errno == errno.EXDEV
                    or getattr(previous.value, "winerror", None) == 17
                )
                driver.retain_legacy_change_marker(tmp_path, target.parent, claim, programs)
                assert target.read_bytes() == driver.LEGACY_CHANGE_BYTES and not marker.exists()
                assert list(tmp_path.iterdir()) == []
                return
    pytest.skip("two writable filesystems are required for the observed cross-volume move")


def test_marker_and_retained_evidence_each_require_new_paths(tmp_path, programs):
    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    output.mkdir()
    marker = source / driver.LEGACY_CHANGE_MARKER
    marker.write_bytes(b"preexisting source")
    with pytest.raises(FileExistsError):
        driver.create_legacy_change_marker(source, programs)
    assert marker.read_bytes() == b"preexisting source"
    marker.unlink()
    claim = driver.create_legacy_change_marker(source, programs)
    target = output / "retained-source-change-marker.txt"
    target.write_bytes(b"preexisting evidence")
    with pytest.raises(FileExistsError):
        driver.retain_legacy_change_marker(source, output, claim, programs)
    assert marker.read_bytes() == driver.LEGACY_CHANGE_BYTES
    assert target.read_bytes() == b"preexisting evidence"


@pytest.mark.parametrize("replacement", [b"changed before retention", driver.LEGACY_CHANGE_BYTES])
def test_refuse_changed_source_or_same_bytes_on_different_object(tmp_path, programs, replacement):
    output = tmp_path / "output"
    output.mkdir()
    claim = driver.create_legacy_change_marker(tmp_path, programs)
    other = tmp_path / "unowned"
    other.write_bytes(replacement)
    marker = tmp_path / driver.LEGACY_CHANGE_MARKER
    other.replace(marker)
    with pytest.raises(AssertionError, match="marker changed"):
        driver.retain_legacy_change_marker(tmp_path, output, claim, programs)
    assert marker.read_bytes() == replacement and not list(output.iterdir())


def test_replacement_after_evidence_readback_preserves_both_files(tmp_path, programs, monkeypatch):
    output = tmp_path / "output"
    output.mkdir()
    marker = tmp_path / driver.LEGACY_CHANGE_MARKER
    target = output / "retained-source-change-marker.txt"
    claim = driver.create_legacy_change_marker(tmp_path, programs)
    remove = programs._remove_entry
    replacement = tmp_path / "unowned"
    replacement.write_bytes(b"new source content")

    def swap_then_remove(*args):
        assert target.stat().st_size == len(driver.LEGACY_CHANGE_BYTES)
        replacement.replace(marker)
        return remove(*args)

    monkeypatch.setattr(programs, "_remove_entry", swap_then_remove)
    with pytest.raises(programs.ProgramOwnershipConflict):
        driver.retain_legacy_change_marker(tmp_path, output, claim, programs)
    assert marker.read_bytes() == b"new source content"
    assert target.read_bytes() == driver.LEGACY_CHANGE_BYTES
