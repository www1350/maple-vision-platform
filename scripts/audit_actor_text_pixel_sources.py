#!/usr/bin/env python3
"""Execute the frozen actor-text pixel/source contract exactly once."""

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

from PIL import Image

PROTOCOL = "engineering/actor-text-pixel-source-contract-v1.json"
READER = "src/maple_vision/actor_text_pixel_source.py"
RUNNER = "scripts/audit_actor_text_pixel_sources.py"
TEST = "tests/test_actor_text_pixel_source.py"
RUNNER_TEST = "tests/test_actor_text_pixel_source_runner.py"
FROZEN_FILES = (PROTOCOL, READER, RUNNER, TEST, RUNNER_TEST)
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_PACKAGE_BYTES = 16 * 1024 * 1024
MAX_FREEZE_BYTES = 128 * 1024
MAX_RESULT_BYTES = 16 * 1024 * 1024
MAX_PRIVATE_OUTPUT_BYTES = 256 * 1024 * 1024
_SHA = re.compile(r"[0-9a-f]{64}\Z")


class PixelAuditRunFailure(RuntimeError):
    pass


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in values:
        if key in result:
            raise ValueError("duplicate freeze JSON key")
        result[key] = value
    return result


def _invalid(value: str) -> None:
    raise ValueError("nonfinite freeze JSON number")


def _json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_invalid)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("invalid freeze JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("freeze JSON must be an object")
    return value


def _json_bytes(value: object) -> bytes:
    return (
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        + "\n"
    ).encode("utf-8")


def _no_links(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    for item in (*reversed(path.parents), path):
        try:
            state = item.lstat()
        except OSError as exc:
            raise ValueError("required local path unavailable") from exc
        if (
            stat.S_ISLNK(state.st_mode)
            or item.is_junction()
            or getattr(state, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("symlink, junction or reparse point is outside pixel audit scope")
    return path


def _identity(state: os.stat_result, *, platform: str = os.name) -> tuple[int, int, int, int, int]:
    ctime_ns = 0 if platform == "nt" else state.st_ctime_ns
    return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, ctime_ns


def _capture(path: Path, maximum: int) -> tuple[bytes, tuple[int, int, int, int, int]]:
    path = _no_links(path)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= maximum:
            raise ValueError("bounded regular input required")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            raw = stream.read(maximum + 1)
        after = os.fstat(descriptor)
        final = _no_links(path).stat()
        if (
            len(raw) != before.st_size
            or _identity(before) != _identity(after)
            or _identity(before) != _identity(final)
        ):
            raise ValueError("input changed while being captured")
        return raw, _identity(before)
    finally:
        os.close(descriptor)


def _file_binding(path: Path) -> dict[str, Any]:
    path = _no_links(path)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    digest = hashlib.sha256()
    length = 0
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= 2 * 1024 * 1024 * 1024:
            raise ValueError("source is not a bounded regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            while block := stream.read(1024 * 1024):
                length += len(block)
                digest.update(block)
        after = os.fstat(descriptor)
        final = _no_links(path).stat()
        if (
            length != before.st_size
            or _identity(before) != _identity(after)
            or _identity(before) != _identity(final)
        ):
            raise ValueError("source changed while being hashed")
        return {
            "path": str(path),
            "sha256": digest.hexdigest(),
            "bytes": length,
            "identity": _identity(before),
        }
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
    FORBIDDEN_IMPORTS = {
        "cv2",
        "onnx",
        "onnxruntime",
        "pytesseract",
        "requests",
        "socket",
        "subprocess",
        "tesserocr",
        "torch",
        "torchvision",
    }
    FORBIDDEN_MAPLE = {
        "actor_text_evidence",
        "actor_flow",
        "actor_cue",
        "owned_live_route",
        "owned_route_execution",
        "recording_actor_text",
        "recording_tracking",
        "state_estimation",
        "workbench",
    }

    def __init__(self) -> None:
        self.active = False
        self.blocked = 0
        self.original_import = builtins.__import__

    def _deny(self) -> None:
        self.blocked += 1
        raise RuntimeError("passive pixel audit operation blocked")

    def _audit(self, event: str, args: tuple[Any, ...]) -> None:
        if self.active and (
            event.startswith(("subprocess.", "socket."))
            or event
            in {"os.system", "os.fork", "os.forkpty", "os.exec", "os.posix_spawn", "os.spawn"}
        ):
            self._deny()

    def _import(self, name: str, *args: Any, **kwargs: Any) -> Any:
        root = name.split(".")[0]
        parts = name.split(".")
        if self.active and (
            root in self.FORBIDDEN_IMPORTS
            or (root == "maple_vision" and any(part in self.FORBIDDEN_MAPLE for part in parts[1:]))
        ):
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
        or freeze.get("kind") != "actor_text_pixel_source_implementation_freeze"
    ):
        raise ValueError("unsupported pixel audit implementation freeze")
    for key in ("independent_review_completed", "authored_tests_passed", "remotely_published"):
        if freeze.get(key) is not True:
            raise ValueError("pixel audit freeze gate is incomplete")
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
            raise ValueError("pixel audit freeze identity is invalid")
    expected = freeze.get("source_files_sha256")
    if not isinstance(expected, dict) or set(expected) != set(FROZEN_FILES):
        raise ValueError("pixel audit frozen source inventory differs")
    if any(expected[name] != _sha(raw) for name, raw in captures.items()):
        raise ValueError("pixel audit source differs from reviewed freeze")
    if freeze.get("protocol_sha256") != _sha(captures[PROTOCOL]):
        raise ValueError("pixel audit protocol differs from freeze")
    source_files = freeze.get("authorized_source_files")
    if not isinstance(source_files, list) or not 1 <= len(source_files) <= 2:
        raise ValueError("pixel audit source-file freeze is invalid")
    for row in source_files:
        if (
            not isinstance(row, dict)
            or set(row) != {"path", "sha256", "bytes"}
            or not isinstance(row["path"], str)
            or not _SHA.fullmatch(row["sha256"])
            or type(row["bytes"]) is not int
            or row["bytes"] <= 0
        ):
            raise ValueError("pixel audit source-file binding is invalid")


def run_pixel_audit(
    *,
    source_root: Path,
    package_path: Path,
    source_paths: list[Path],
    freeze_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    """Validate the freeze, claim the run, and preserve one final outcome."""
    root = _no_links(source_root)
    frozen_sources = {name: _capture(root / name, MAX_SOURCE_BYTES) for name in FROZEN_FILES}
    captures = {name: value[0] for name, value in frozen_sources.items()}
    freeze_raw, freeze_identity = _capture(freeze_path, MAX_FREEZE_BYTES)
    freeze = _json(freeze_raw)
    _validate_freeze(freeze, captures)
    if _capture(Path(__file__), MAX_SOURCE_BYTES)[0] != captures[RUNNER]:
        raise ValueError("executed pixel audit runner differs from frozen runner")
    package_raw, package_identity = _capture(package_path, MAX_PACKAGE_BYTES)
    parent = freeze.get("parent_private_package")
    if not isinstance(parent, dict) or parent != {
        "path": str(_no_links(package_path)),
        "sha256": _sha(package_raw),
        "bytes": len(package_raw),
    }:
        raise ValueError("parent private package differs from freeze")
    source_bindings = [_file_binding(path) for path in source_paths]
    actual_sources = [
        {key: row[key] for key in ("path", "sha256", "bytes")} for row in source_bindings
    ]
    if actual_sources != freeze["authorized_source_files"]:
        raise ValueError("authorized source files differ from freeze")
    if len({row["sha256"] for row in source_bindings}) != len(source_bindings):
        raise ValueError("authorized source file digest is duplicated")
    output = Path(os.path.abspath(output_dir))
    _no_links(output.parent)
    if freeze.get("output_directory") != str(output):
        raise ValueError("pixel audit output differs from freeze")
    claim_value = freeze.get("run_claim_path")
    if not isinstance(claim_value, str) or len(claim_value) > 4096:
        raise ValueError("missing frozen pixel audit run claim")
    claim = Path(os.path.abspath(claim_value))
    if str(claim) != claim_value or claim == output or output in claim.parents:
        raise ValueError("pixel audit claim must be absolute and outside output")
    _no_links(claim.parent)
    if output.exists() or output.is_symlink():
        raise ValueError("single frozen pixel audit output already exists")
    started = {
        "schema_version": 1,
        "kind": "actor_text_pixel_source_execution",
        "status": "started",
        "actual_private_executions": 1,
        "started_utc": datetime.now(UTC).isoformat(),
        "parent_private_package_sha256": _sha(package_raw),
        "parent_private_package_bytes": len(package_raw),
        "implementation_freeze_sha256": _sha(freeze_raw),
        "implementation_commit": freeze["implementation_commit"],
        "implementation_tree": freeze["implementation_tree"],
        "protocol_sha256": freeze["protocol_sha256"],
        "source_files_sha256": freeze["source_files_sha256"],
        "authorized_sources": [
            {"sha256": row["sha256"], "bytes": row["bytes"]} for row in source_bindings
        ],
    }
    _write_new(claim, _json_bytes({**started, "status": "run_claimed_no_retry"}))
    output.mkdir(mode=0o700, exist_ok=False)
    _write_new(output / "run-started.json", _json_bytes(started))
    _write_new(output / "implementation-freeze.json", freeze_raw)
    guard = _PassiveGuard()
    stage = "passive_runtime_preinitialization"
    try:
        # Pillow's harmless plugin registration imports JpegImagePlugin, whose module
        # imports subprocess without executing it.  Register the built-in codecs before
        # the active guard so an import side effect is not confused with a forbidden
        # subprocess operation.  The audit hook below still blocks every actual spawn.
        Image.preinit()
        stage = "parent_binding"
        with guard:
            reader = types.ModuleType("frozen_actor_text_pixel_source")
            reader.__file__ = "frozen/" + READER
            sys.modules[reader.__name__] = reader
            try:
                exec(compile(captures[READER], reader.__file__, "exec"), reader.__dict__)
            finally:
                sys.modules.pop(reader.__name__, None)
            protocol_raw = captures[PROTOCOL]
            protocol = reader._object(
                reader.strict_json_bytes(protocol_raw, maximum=128 * 1024), "invalid_protocol"
            )
            diagnostic_raw, parent_receipt = reader.load_parent_diagnostic(package_raw, protocol)
            stage = "pixel_reconstruction"
            source_map = {row["sha256"]: Path(row["path"]) for row in source_bindings}
            result = reader.audit_actor_text_pixel_sources(diagnostic_raw, protocol_raw, source_map)
            private_raw = reader.canonical_json_bytes(result["private_diagnostic"])
            public_raw = reader.canonical_json_bytes(result["public_summary"])
            overlays = result["overlays"]
            if (
                len(private_raw) > MAX_RESULT_BYTES
                or len(public_raw) > 65536
                or sum(len(raw) for raw in overlays.values()) > MAX_PRIVATE_OUTPUT_BYTES
            ):
                raise ValueError("pixel audit result exceeds output budget")
            if guard.blocked:
                raise RuntimeError("passive pixel audit attempted a forbidden operation")
        stage = "post_capture_binding"
        if _capture(package_path, MAX_PACKAGE_BYTES) != (package_raw, package_identity):
            raise ValueError("parent package changed during pixel audit")
        if _capture(freeze_path, MAX_FREEZE_BYTES) != (freeze_raw, freeze_identity):
            raise ValueError("freeze changed during pixel audit")
        if any(
            _capture(root / name, MAX_SOURCE_BYTES) != frozen_sources[name] for name in FROZEN_FILES
        ):
            raise ValueError("frozen source changed during pixel audit")
        rebound = [_file_binding(Path(row["path"])) for row in source_bindings]
        if any(
            {key: row[key] for key in ("path", "sha256", "bytes", "identity")}
            != {key: original[key] for key in ("path", "sha256", "bytes", "identity")}
            for row, original in zip(rebound, source_bindings, strict=True)
        ):
            raise ValueError("authorized source changed during pixel audit")
        stage = "create_only_publication"
        (output / "overlays").mkdir(mode=0o700)
        payloads = {
            "private-diagnostic.json": private_raw,
            "public-summary.json": public_raw,
        }
        for name, raw in payloads.items():
            _write_new(output / name, raw)
        for name, raw in sorted(overlays.items()):
            if not re.fullmatch(r"(?:primary|oracle)-[0-9]{4}\.png", name):
                raise ValueError("unsafe pixel audit overlay name")
            _write_new(output / "overlays" / name, raw)
        receipt = {
            **started,
            "status": result["public_summary"]["status"],
            "completed_utc": datetime.now(UTC).isoformat(),
            "parent_private_diagnostic_sha256": _sha(diagnostic_raw),
            "parent_execution_receipt_sha256": protocol["parent_scope"]["execution_receipt_sha256"],
            "runtime_guard_blocked_operations": guard.blocked,
            "diagnostic_calls": result["public_summary"]["diagnostic_calls"],
            "input_bytes_and_identity_unchanged_before_after": True,
            "frozen_source_bytes_and_identity_unchanged_before_after": True,
            "outputs": {
                name: {"sha256": _sha(raw), "bytes": len(raw)} for name, raw in payloads.items()
            },
            "overlay_count": len(overlays),
            "overlay_bytes": sum(len(raw) for raw in overlays.values()),
        }
        _write_new(output / "execution-receipt.json", _json_bytes(receipt))
        return receipt
    except BaseException as exc:
        code = getattr(exc, "code", "pixel_source_execution_validation_failed")
        failure = {
            **started,
            "status": "blocked_and_stopped",
            "completed_utc": datetime.now(UTC).isoformat(),
            "failure_stage": stage,
            "failure_reason": code,
            "runtime_guard_blocked_operations": guard.blocked,
            "automatic_retry_authorized": False,
            "private_exception_text_exported": False,
        }
        try:
            _write_new(output / "failure-receipt.json", _json_bytes(failure))
        except BaseException:
            pass
        raise PixelAuditRunFailure(
            "pixel audit blocked and stopped; inspect failure receipt"
        ) from exc


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--parent-package", type=Path, required=True)
    parser.add_argument("--source", type=Path, action="append", required=True)
    parser.add_argument("--freeze", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    receipt = run_pixel_audit(
        source_root=args.source_root,
        package_path=args.parent_package,
        source_paths=args.source,
        freeze_path=args.freeze,
        output_dir=args.output,
    )
    print(json.dumps(receipt, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
