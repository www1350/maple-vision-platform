"""Real allocation and changed-file checks; not Windows timing qualification."""

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HELPERS = Path(__file__).resolve().parents[1] / "scripts/player_preview"
sys.path.insert(0, str(HELPERS))
LIMITS = {
    "manager_dependencies": 128 * 1024 * 1024,
    "manager_storage": 256 * 1024 * 1024,
    "manager_programs": 16 * 1024 * 1024,
}


@pytest.fixture(params=tuple(LIMITS))
def reader(request):
    return importlib.import_module(request.param)


def test_small_file_allocation_does_not_expand_to_the_policy_ceiling(reader, tmp_path):
    path = tmp_path / "tiny-approved-material.bin"
    raw = b"actual small approved file\n"
    path.write_bytes(raw)
    # Isolate tracemalloc from pytest/plugin allocations and exercise the real
    # file open/read implementations in the actual selected interpreter.
    script = (
        "import importlib,json,sys,tracemalloc; from pathlib import Path; "
        "sys.path.insert(0,sys.argv[1]); module=importlib.import_module(sys.argv[2]); "
        "tracemalloc.start(); raw=module._read(Path(sys.argv[3]),int(sys.argv[4])); "
        "current,peak=tracemalloc.get_traced_memory(); tracemalloc.stop(); "
        "print(json.dumps({'bytes':len(raw),'hex':raw.hex(),'peak_bytes':peak}))"
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            script,
            str(HELPERS),
            reader.__name__,
            str(path),
            str(LIMITS[reader.__name__]),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    observed = json.loads(completed.stdout)
    assert observed["bytes"] == len(raw) and bytes.fromhex(observed["hex"]) == raw
    # The existing Windows digest retains its 1 MiB ctypes buffer while
    # buffer.raw makes another 1 MiB bytes object. Allow both and API overhead,
    # not a 16/128/256 MiB policy-sized temporary buffer for this tiny file.
    assert observed["peak_bytes"] < 4 * 1024 * 1024, observed


@pytest.mark.parametrize("mutation", ["grow", "truncate", "rewrite", "replace_after_close"])
def test_actual_file_changes_remain_rejected_with_size_bounded_reads(
    reader, tmp_path, monkeypatch, mutation
):
    path, replacement = tmp_path / "material.bin", tmp_path / "replacement.bin"
    original = b"original real material bytes"
    path.write_bytes(original)
    # An old mtime makes a genuine rewrite's metadata change deterministic; no
    # stat result or content/hash validator is replaced by this test.
    os.utime(path, ns=(1_000_000_000_000, 1_000_000_000_000))
    before = path.stat()
    replacement.write_bytes(original)
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert not os.path.samestat(before, replacement.stat())
    original_open, original_fdopen = Path.open, os.fdopen
    armed = reader.__name__ != "manager_programs"
    changed = False

    def change():
        nonlocal armed, changed
        armed, changed = False, True
        if mutation == "replace_after_close":
            path.unlink()
            replacement.rename(path)
        else:
            payload = {
                "grow": original + b" additional actual bytes beyond the checked size",
                "truncate": original[:3],
                "rewrite": b"X" * len(original),
            }[mutation]
            with original_open(path, "wb") as target:
                target.write(payload)
                target.flush()
                os.fsync(target.fileno())

    class ChangingFile:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            result = self.stream.__exit__(*args)
            if armed and mutation == "replace_after_close":
                change()
            return result

        def fileno(self):
            return self.stream.fileno()

        def read(self, size=-1):
            if armed and mutation != "replace_after_close":
                change()
            return self.stream.read(size)

    if reader.__name__ == "manager_programs":
        original_entry = reader._entry
        entries = 0

        def entry(*args, **kwargs):
            nonlocal entries, armed
            result = original_entry(*args, **kwargs)
            entries += 1
            if entries == 1:
                armed = True
            return result

        # Let the real original ownership digest finish before changing the
        # file during the separate record-byte read under review.
        monkeypatch.setattr(reader, "_entry", entry)

    if reader.__name__ == "manager_dependencies":

        def opened(selected, *args, **kwargs):
            stream = original_open(selected, *args, **kwargs)
            return ChangingFile(stream) if selected == path and args == ("rb",) else stream

        monkeypatch.setattr(Path, "open", opened)
    else:

        def opened_fd(*args, **kwargs):
            return ChangingFile(original_fdopen(*args, **kwargs))

        monkeypatch.setattr(os, "fdopen", opened_fd)

    with pytest.raises(ValueError, match="changed"):
        reader._read(path, 1024)
    assert changed
    if mutation == "replace_after_close":
        assert not os.path.samestat(before, path.stat())
    else:
        assert path.stat().st_mtime_ns != before.st_mtime_ns


@pytest.mark.parametrize("raw", [b"", b"file at the exact byte ceiling"])
def test_empty_and_exact_limit_files_keep_the_original_bytes(reader, tmp_path, raw):
    path = tmp_path / "exact.bin"
    path.write_bytes(raw)
    assert reader._read(path, len(raw)) == raw


def test_an_already_oversized_file_still_exceeds_the_original_policy_limit(reader, tmp_path):
    path = tmp_path / "too-large.bin"
    original = b"actual bytes above the explicit policy limit"
    path.write_bytes(original)
    with pytest.raises(ValueError):
        reader._read(path, len(original) - 1)
    assert path.read_bytes() == original
