"""One create-only saved-record audit after a reviewed, remotely published freeze.

This runner never invokes a native OCR executable, model, selector or replay.
It executes the captured reader bytes whose hashes are in the freeze receipt.
Failure receipts use fixed reason codes and never copy private exception text.
"""

from __future__ import annotations

import argparse
import builtins
import hashlib
import json
import os
import re
import stat
import sys
import types
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

READER = "src/maple_vision/saved_text_geometry.py"
RUNNER = "scripts/audit_saved_actor_text_geometry.py"
PROTOCOL = "engineering/actor-text-saved-geometry-audit-v1.json"
PARENT_PROTOCOL = "engineering/actor-text-evidence-v1.json"
FROZEN_FILES = (
    READER,
    RUNNER,
    PROTOCOL,
    PARENT_PROTOCOL,
    "tests/test_saved_text_geometry.py",
    "tests/test_saved_text_geometry_native.py",
    "tests/test_saved_text_geometry_runner.py",
)
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_RESULT_BYTES = 64 * 1024 * 1024


class AuditRunFailure(RuntimeError):
    """The single started run failed; its create-only receipt is retained."""


class PassiveOperationBlocked(RuntimeError):
    """A forbidden runtime operation was blocked before execution."""


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json_bytes(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode()


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate freeze field")
        result[key] = value
    return result


def _invalid(value: str) -> None:
    raise ValueError("invalid freeze number")


def _json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_invalid)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("invalid freeze JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("freeze must be an object")
    return value


def _no_links(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    for item in (*reversed(path.parents), path):
        try:
            state = item.lstat()
        except OSError as exc:
            raise ValueError("required local file or directory unavailable") from exc
        if (
            stat.S_ISLNK(state.st_mode)
            or item.is_junction()
            or getattr(state, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("symlink, junction or reparse point is outside saved-audit scope")
    return path


def _identity(state: os.stat_result, *, platform: str = os.name) -> tuple[int, int, int, int, int]:
    # Windows exposes creation/change-time semantics through st_ctime_ns depending on
    # the Python/filesystem combination.  Hosted NTFS can update that value on the
    # first read of a freshly materialized file, so it is not a stable capture
    # identity there.  Device/file ID, size and mtime still bind the open descriptor
    # to the path before and after the bounded read.  POSIX keeps the stronger ctime
    # check used by the completed saved-data audit.
    ctime_ns = 0 if platform == "nt" else state.st_ctime_ns
    return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, ctime_ns


def _capture(path: Path, limit: int) -> tuple[bytes, tuple[int, int, int, int, int]]:
    path = _no_links(path)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError("saved audit input is not a bounded regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            raw = stream.read(limit + 1)
        after = os.fstat(descriptor)
        final = _no_links(path).stat()
        if (
            len(raw) != before.st_size
            or _identity(before) != _identity(after)
            or _identity(before) != _identity(final)
        ):
            raise ValueError("saved audit input changed while being captured")
        return raw, _identity(before)
    finally:
        os.close(descriptor)


def _write_new(path: Path, raw: bytes) -> None:
    _no_links(path.parent)
    descriptor = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600
    )
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


class _PassiveGuard:
    def __init__(self) -> None:
        self.active = False
        self.blocked = 0
        self.original_import = builtins.__import__

    def _deny(self) -> None:
        self.blocked += 1
        raise PassiveOperationBlocked("passive audit operation blocked")

    def _audit(self, event: str, args: tuple[Any, ...]) -> None:
        if self.active and (
            event.startswith(("subprocess.", "socket.", "ctypes."))
            or event
            in {"os.system", "os.fork", "os.forkpty", "os.exec", "os.posix_spawn", "os.spawn"}
        ):
            self._deny()

    def _import(self, name: str, *args: Any, **kwargs: Any) -> Any:
        if self.active and name.split(".")[0] in {
            "maple_vision",
            "onnxruntime",
            "onnx",
            "torch",
            "torchvision",
            "cv2",
            "pytesseract",
            "tesserocr",
            "subprocess",
            "socket",
            "requests",
            "httpx",
            "urllib3",
        }:
            self._deny()
        return self.original_import(name, *args, **kwargs)

    def __enter__(self) -> _PassiveGuard:
        sys.addaudithook(self._audit)
        builtins.__import__ = self._import
        self.active = True
        return self

    def __exit__(self, *args: Any) -> None:
        self.active = False
        builtins.__import__ = self.original_import


def _validate_freeze(freeze: dict[str, Any], captures: dict[str, bytes]) -> None:
    if (
        freeze.get("schema_version") != 1
        or freeze.get("kind") != "saved_actor_text_geometry_implementation_freeze"
    ):
        raise ValueError("unsupported implementation freeze")
    for key in ("independent_review_completed", "authored_tests_passed", "remotely_published"):
        if freeze.get(key) is not True:
            raise ValueError("implementation freeze gate is incomplete")
    for key in (
        "implementation_commit",
        "implementation_tree",
        "protocol_local_registration_commit",
        "protocol_remote_commit",
        "protocol_tree",
    ):
        if (
            not isinstance(freeze.get(key), str)
            or re.fullmatch(r"[0-9a-f]{40}", freeze[key]) is None
        ):
            raise ValueError("implementation freeze identity is invalid")
    expected = freeze.get("source_files_sha256")
    if not isinstance(expected, dict) or set(expected) != set(FROZEN_FILES):
        raise ValueError("implementation freeze source inventory differs")
    if any(expected[name] != _sha(raw) for name, raw in captures.items()):
        raise ValueError("implementation source differs from reviewed freeze")
    if freeze.get("protocol_sha256") != _sha(captures[PROTOCOL]) or freeze.get(
        "parent_protocol_sha256"
    ) != _sha(captures[PARENT_PROTOCOL]):
        raise ValueError("implementation freeze protocol differs")


def run_saved_audit(
    *, source_root: Path, archive_path: Path, freeze_path: Path, output_dir: Path
) -> dict[str, Any]:
    """Validate a concrete freeze, claim one output directory, audit exactly once."""
    root = _no_links(source_root)
    frozen_sources = {name: _capture(root / name, MAX_SOURCE_BYTES) for name in FROZEN_FILES}
    captures = {name: value[0] for name, value in frozen_sources.items()}
    freeze_raw, freeze_identity = _capture(freeze_path, 65536)
    freeze = _json(freeze_raw)
    _validate_freeze(freeze, captures)
    if _capture(Path(__file__), MAX_SOURCE_BYTES)[0] != captures[RUNNER]:
        raise ValueError("executed runner differs from the frozen runner")
    protocol = _json(captures[PROTOCOL])
    archive_raw, archive_identity = _capture(archive_path, MAX_ARCHIVE_BYTES)
    if protocol["input_archive"]["sha256"] != _sha(archive_raw) or protocol["input_archive"][
        "bytes"
    ] != len(archive_raw):
        raise ValueError("archive differs from registered input")
    output = Path(os.path.abspath(output_dir))
    _no_links(output.parent)
    if freeze.get("output_directory") != str(output):
        raise ValueError("output directory differs from the single frozen destination")
    claim_value = freeze.get("run_claim_path")
    if not isinstance(claim_value, str) or len(claim_value) > 4096:
        raise ValueError("missing frozen durable run claim")
    claim = Path(os.path.abspath(claim_value))
    if str(claim) != claim_value or claim == output or output in claim.parents:
        raise ValueError("durable run claim must be outside the output directory")
    _no_links(claim.parent)
    if output.exists() or output.is_symlink():
        raise ValueError("single frozen output directory already exists")
    started = {
        "schema_version": 1,
        "kind": "saved_actor_text_geometry_audit_execution",
        "status": "started",
        "actual_saved_data_audit_runs": 1,
        "started_utc": datetime.now(UTC).isoformat(),
        "archive_sha256": _sha(archive_raw),
        "archive_bytes": len(archive_raw),
        "implementation_freeze_sha256": _sha(freeze_raw),
        "implementation_commit": freeze["implementation_commit"],
        "implementation_tree": freeze["implementation_tree"],
        "protocol_sha256": freeze["protocol_sha256"],
        "source_files_sha256": freeze["source_files_sha256"],
    }
    _write_new(claim, _json_bytes({**started, "status": "run_claimed_no_retry"}))
    output.mkdir(mode=0o700, exist_ok=False)
    _write_new(output / "run-started.json", _json_bytes(started))
    _write_new(output / "implementation-freeze.json", freeze_raw)
    guard = _PassiveGuard()
    stage = "reader_validation"
    try:
        with guard:
            reader = types.ModuleType("frozen_saved_text_geometry")
            reader.__file__ = "frozen/" + READER
            exec(compile(captures[READER], reader.__file__, "exec"), reader.__dict__)
            result = reader.audit_saved_actor_text_archive(
                archive_raw, protocol, captures[PARENT_PROTOCOL]
            )
            private_raw = _json_bytes(result["private_diagnostic"])
            public_raw = _json_bytes(result["public_summary"])
            if len(private_raw) > MAX_RESULT_BYTES or len(public_raw) > 65536:
                raise ValueError("saved audit result exceeds output budget")
            if guard.blocked:
                raise PassiveOperationBlocked("passive audit attempted a forbidden operation")
        stage = "post_capture_binding"
        if _capture(archive_path, MAX_ARCHIVE_BYTES) != (archive_raw, archive_identity):
            raise ValueError("archive changed during saved audit")
        if _capture(freeze_path, 65536) != (freeze_raw, freeze_identity):
            raise ValueError("freeze changed during saved audit")
        if any(
            _capture(root / name, MAX_SOURCE_BYTES) != frozen_sources[name] for name in FROZEN_FILES
        ):
            raise ValueError("source changed during saved audit")
        stage = "create_only_publication"
        payloads = {"private-diagnostic.json": private_raw, "public-summary.json": public_raw}
        for name, raw in payloads.items():
            _write_new(output / name, raw)
        receipt = {
            **started,
            "status": "completed",
            "completed_utc": datetime.now(UTC).isoformat(),
            "reader_status": result["public_summary"]["status"],
            "runtime_guard_blocked_operations": guard.blocked,
            "input_bytes_and_identity_unchanged_before_after": True,
            "frozen_source_bytes_and_identity_unchanged_before_after": True,
            "diagnostic_calls": result["public_summary"]["diagnostic_calls"],
            "outputs": {
                name: {"sha256": _sha(raw), "bytes": len(raw)} for name, raw in payloads.items()
            },
        }
        _write_new(output / "execution-receipt.json", _json_bytes(receipt))
        return receipt
    except BaseException as exc:
        failure = {
            **started,
            "status": "failed_and_stopped",
            "completed_utc": datetime.now(UTC).isoformat(),
            "failure_stage": stage,
            "failure_reason": "passive_operation_blocked"
            if isinstance(exc, PassiveOperationBlocked)
            else "saved_input_or_execution_validation_failed",
            "runtime_guard_blocked_operations": guard.blocked,
            "automatic_retry_authorized": False,
            "private_exception_text_exported": False,
        }
        _write_new(output / "failure-receipt.json", _json_bytes(failure))
        raise AuditRunFailure("saved audit failed and stopped; receipt preserved") from None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--input-archive", required=True, type=Path)
    parser.add_argument("--freeze-receipt", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    arguments = parser.parse_args()
    try:
        receipt = run_saved_audit(
            source_root=arguments.source_root,
            archive_path=arguments.input_archive,
            freeze_path=arguments.freeze_receipt,
            output_dir=arguments.output_dir,
        )
    except AuditRunFailure:
        print('{"status":"failed_and_stopped","automatic_retry_authorized":false}')
        return 1
    except Exception:
        print('{"status":"not_started","reason":"freeze_or_input_validation_failed"}')
        return 2
    print(
        json.dumps(
            {
                "status": receipt["status"],
                "implementation_commit": receipt["implementation_commit"],
                "reader_status": receipt["reader_status"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
