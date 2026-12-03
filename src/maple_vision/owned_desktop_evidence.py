"""Create-only evidence for the owned native desktop visual-loop prefix.

Verification reads saved bytes only.  In particular it does not import the
desktop transport, simulator, renderer, perception, estimator, or task runtime.
The child oracle is inspected only after checking the saved held-process exit
receipt.  It can corroborate an execution prefix; it never upgrades an unknown
live acknowledgement or a visual skill effect into a success.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image

from .local_files import publish_new

PRODUCER = "project_owned_native_desktop_visual_loop"
PROTOCOL = "owned-desktop-fixture-v1"
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_DOCUMENT_BYTES = 8 * 1024 * 1024
MAX_PNG_BYTES = 2 * 1024 * 1024
MAX_FRAME_AGE_NS = 250_000_000
MAX_RUN_NS = 10_000_000_000
MAX_FRAMES = 60
MAX_COMMANDS = 41
_MAX_CLOCK = 2**63 - 1
_HEX32 = re.compile(r"[0-9a-f]{32}\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_FRAME = re.compile(r"frames/[0-9]{6}\.png\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}\Z")
_REASON = re.compile(r"[a-z][a-z0-9_:.-]{0,159}\Z")
_REQUIRED = {
    "configuration.json",
    "source_identity.json",
    "commands.jsonl",
    "responses.jsonl",
    "stderr.log",
    "trace.jsonl",
    "summary.json",
}
_OPTIONAL_FILES = {"start.json", "oracle.json"}
_SUMMARY_REQUIRED = {
    "schema_version",
    "producer",
    "run_id",
    "real_client_result",
    "ready_for_user_acceptance",
    "status",
    "reason",
    "move_count",
    "cast_count",
    "capture_count",
    "unconfirmed_count",
    "child_exit",
    "effect_verifications",
    "frames",
    "steps",
}
_SUMMARY_OPTIONAL = {
    "configuration_sha256",
    "source_unchanged",
    "stop_requested_ns",
    "started_ns",
    "closed_ns",
    "capture_attempt_count",
    "runtime_config",
    "runtime_snapshot",
    "desktop_events",
    "errors",
}
_STEP_REQUIRED = {
    "sequence",
    "intent",
    "command",
    "receipt",
    "disposition",
    "effect",
    "before_frame",
    "after_frame",
    "write_attempted",
    "written",
}
_STEP_OPTIONAL = {
    "decision",
    "dispatch",
    "input_dispatch",
    "receipt_received_ns",
    "failure_reason",
}


def _encoded(value: object) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, RecursionError, UnicodeError) as exc:
        raise ValueError("owned desktop evidence is not bounded JSON") from exc


def _same(actual: object, expected: object) -> bool:
    return _encoded(actual) == _encoded(expected)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(raw: bytes, label: str) -> Any:
    def pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for name, value in values:
            if name in result:
                raise ValueError(f"duplicate {label} field")
            result[name] = value
        return result

    def constant(_: str) -> None:
        raise ValueError(f"non-finite {label} number")

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"invalid {label} JSON") from exc


def _object(
    value: object, required: set[str], label: str, optional: set[str] | None = None
) -> dict[str, Any]:
    if type(value) is not dict or not required <= set(value) <= required | (optional or set()):
        raise ValueError(f"invalid {label} fields")
    return value


def _integer(value: object, label: str, low: int = 0, high: int = _MAX_CLOCK) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"invalid {label}")
    return value


def _flag(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"invalid {label}")
    return value


def _text(value: object, label: str, limit: int = 240) -> str:
    if type(value) is not str or not value or len(value) > limit or not value.isprintable():
        raise ValueError(f"invalid {label}")
    return value


def _hash(value: object, label: str) -> str:
    if type(value) is not str or _HEX64.fullmatch(value) is None:
        raise ValueError(f"invalid {label}")
    return value


def _list(value: object, label: str, maximum: int) -> list[Any]:
    if type(value) is not list or len(value) > maximum:
        raise ValueError(f"invalid {label}")
    return value


def _redirected(path: Path) -> bool:
    junction = getattr(path, "is_junction", None)
    return path.is_symlink() or (callable(junction) and bool(junction()))


def _root(output: Path) -> Path:
    path = Path(output).absolute()
    if not path.is_dir() or any(_redirected(parent) for parent in (path, *path.parents)):
        raise ValueError("owned desktop evidence requires an unlinked directory")
    return path


def _members(root: Path, *, sealed: bool) -> dict[str, Path]:
    result: dict[str, Path] = {}
    pending = [root]
    while pending:
        directory = pending.pop()
        if _redirected(directory):
            raise ValueError("owned desktop evidence contains a redirected directory")
        for path in directory.iterdir():
            name = path.relative_to(root).as_posix()
            if _redirected(path):
                raise ValueError("owned desktop evidence contains a symlink or junction")
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                if name != "frames":
                    raise ValueError("owned desktop evidence contains an unknown directory")
                pending.append(path)
                continue
            allowed = name in _REQUIRED | _OPTIONAL_FILES or _FRAME.fullmatch(name) is not None
            if name == "manifest.json":
                allowed = sealed
            if not allowed or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("owned desktop evidence contains an unknown or shared member")
            result[name] = path
            if len(result) > MAX_FRAMES + len(_REQUIRED | _OPTIONAL_FILES) + 1:
                raise ValueError("owned desktop evidence exceeds its member count")
    return dict(sorted(result.items()))


def _read(path: Path, limit: int) -> bytes:
    before = path.lstat()
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or opened.st_size > limit
            or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
        ):
            raise ValueError("owned desktop evidence member changed or exceeds its limit")
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    current = path.lstat()

    def identity(s: os.stat_result) -> tuple[int, int, int, int, int]:
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_nlink

    if (
        len(raw) > limit
        or len(raw) != opened.st_size
        or identity(opened) != identity(after)
        or identity(after) != identity(current)
        or _redirected(path)
    ):
        raise ValueError("owned desktop evidence member changed while being read")
    return raw


def _capture(root: Path, *, sealed: bool, exit_receipt: object = None) -> dict[str, bytes]:
    members = _members(root, sealed=sealed)
    result: dict[str, bytes] = {}
    total = 0
    if "oracle.json" in members:
        if exit_receipt is None:
            if "summary.json" not in members:
                raise ValueError("oracle cannot be read without an actual saved child exit")
            raw = _read(members["summary.json"], MAX_DOCUMENT_BYTES)
            summary = _json(raw, "summary")
            if type(summary) is not dict:
                raise ValueError("oracle has no actual saved child exit")
            exit_receipt = summary.get("child_exit")
            result["summary.json"] = raw
            total += len(raw)
        child = _child_exit(exit_receipt)
        if not child["started"] or type(child["returncode"]) is not int:
            raise ValueError("oracle cannot be read before the held child actually exited")
    for name, path in members.items():
        if name in result:
            continue
        raw = _read(path, MAX_PNG_BYTES if _FRAME.fullmatch(name) else MAX_DOCUMENT_BYTES)
        total += len(raw)
        if total > MAX_TOTAL_BYTES:
            raise ValueError("owned desktop evidence exceeds its total byte limit")
        result[name] = raw
    if set(_members(root, sealed=sealed)) != set(members):
        raise ValueError("owned desktop evidence inventory changed while being read")
    return result


def _identity(value: object) -> dict[str, Any]:
    identity = _object(
        value,
        {
            "handle",
            "process_id",
            "thread_id",
            "process_started_100ns",
            "class_name",
            "title",
            "client_bounds",
            "dpi",
        },
        "window identity",
    )
    for key in ("handle", "process_id", "thread_id", "process_started_100ns", "dpi"):
        _integer(identity[key], f"window {key}", 1)
    _text(identity["class_name"], "window class")
    _text(identity["title"], "window title")
    bounds = _list(identity["client_bounds"], "client bounds", 4)
    if len(bounds) != 4:
        raise ValueError("invalid client bounds")
    for coordinate in bounds:
        _integer(coordinate, "client coordinate", -(2**31), 2**31 - 1)
    if (bounds[2] - bounds[0], bounds[3] - bounds[1]) != (320, 192):
        raise ValueError("owned desktop frame must remain 320x192")
    return identity


def _configuration(files: dict[str, bytes], summary: dict[str, Any]) -> dict[str, Any]:
    config = _object(
        _json(files["configuration.json"], "configuration"),
        {
            "schema_version",
            "run_id",
            "nonce",
            "generation",
            "map_pack",
            "class_package",
            "input_confirmation",
        },
        "configuration",
    )
    _integer(config["schema_version"], "configuration schema", 1, 1)
    _integer(config["generation"], "configuration generation", 1, 1)
    _hash(config["nonce"], "configuration nonce")
    if config["run_id"] != summary["run_id"]:
        raise ValueError("configuration run identity mismatch")
    for key in ("map_pack", "class_package"):
        manifest = _object(
            config[key],
            {"schema_version", "content", "content_sha256"},
            key,
            {"compiler_version"} if key == "class_package" else set(),
        )
        _integer(manifest["schema_version"], key + " schema", 1, 1)
        _hash(manifest["content_sha256"], key + " content hash")
        # Existing content manifests use catalog.canonical_json, with compact
        # separators and ensure_ascii=False.
        content_raw = json.dumps(
            manifest["content"],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        if _digest(content_raw) != manifest["content_sha256"]:
            raise ValueError("configuration content hash mismatch")
    package = config["class_package"]["content"]
    if (
        type(package) is not dict
        or package.get("class_id") != "throwing_star"
        or type(package.get("bindings")) is not dict
        or package["bindings"].get("airborne") is not None
        or package["bindings"].get("combat") != "standing_throw"
    ):
        raise ValueError("configuration is not the declared ground-only fixture")
    confirmation = config["input_confirmation"]
    if (
        type(confirmation) is not dict
        or confirmation.get("scope") != "self_authored_fixture_control"
        or confirmation.get("real_user_confirmation") is not False
        or confirmation.get("key") != "J"
        or confirmation.get("skill") != "lucky_seven"
    ):
        raise ValueError("configuration invents a user input confirmation")
    digest = _digest(_encoded(config))
    if "configuration_sha256" in summary and summary["configuration_sha256"] != digest:
        raise ValueError("summary configuration hash mismatch")
    return config


def _source_identity(files: dict[str, bytes]) -> dict[str, str]:
    source = _object(
        _json(files["source_identity.json"], "source identity"),
        {"schema_version", "files"},
        "source identity",
    )
    _integer(source["schema_version"], "source identity schema", 1, 1)
    result: dict[str, str] = {}
    for item in _list(source["files"], "source members", 1024):
        row = _object(item, {"path", "bytes", "sha256"}, "source member")
        name = _text(row["path"], "source member path")
        path = PurePosixPath(name)
        if (
            not name.startswith("maple_vision/")
            or "\\" in name
            or path.as_posix() != name
            or ".." in path.parts
            or name in result
            or path.suffix not in {".py", ".json"}
        ):
            raise ValueError("invalid source identity member path")
        _integer(row["bytes"], "source member bytes", 0, MAX_DOCUMENT_BYTES)
        result[name] = _hash(row["sha256"], "source member hash")
    if "maple_vision/owned_desktop_child.py" not in result:
        raise ValueError("source identity does not bind the actual child module")
    return result


def _child_exit(value: object) -> dict[str, Any]:
    child = _object(
        value,
        {
            "pid",
            "parent_pid",
            "returncode",
            "normal_exit",
            "forced_termination",
            "reader_alive",
            "started",
            "stop_sent",
            "errors",
        },
        "child exit",
    )
    _integer(child["parent_pid"], "parent PID", 1)
    for key in ("normal_exit", "forced_termination", "reader_alive", "started", "stop_sent"):
        _flag(child[key], "child " + key)
    for error in _list(child["errors"], "child close errors", 32):
        _text(error, "child close error", 1000)
    if child["reader_alive"]:
        raise ValueError("cannot seal while the actual protocol reader is alive")
    if child["started"]:
        _integer(child["pid"], "owned child PID", 1)
        _integer(child["returncode"], "held child exit code", -(2**31), 2**32 - 1)
        if child["pid"] == child["parent_pid"]:
            raise ValueError("owned simulator must be a distinct held child process")
    elif child["pid"] is not None or child["returncode"] is not None:
        raise ValueError("unstarted child cannot claim a process or exit code")
    expected_normal = (
        child["started"] and child["returncode"] == 0 and not child["forced_termination"]
    )
    if child["normal_exit"] is not expected_normal:
        raise ValueError("normal exit disagrees with actual held-process facts")
    return child


def _protocol_identity(row: dict[str, Any], config: dict[str, Any]) -> None:
    if not _same(
        [row.get(key) for key in ("run_id", "nonce", "generation")],
        [config[key] for key in ("run_id", "nonce", "generation")],
    ):
        raise ValueError("protocol identity does not match the owned configuration")


def _action(value: object) -> dict[str, Any]:
    action = _object(value, {"kind", "direction", "skill", "target"}, "action")
    _integer(action["direction"], "action direction", -1, 1)
    if (
        action["direction"] == 0
        or action["target"] != ""
        or not (
            (action["kind"] == "move" and action["skill"] == "basic")
            or (action["kind"] == "cast" and action["skill"] == "lucky_seven")
        )
    ):
        raise ValueError("action is outside the bounded owned fixture")
    return action


def _command(value: object, config: dict[str, Any]) -> dict[str, Any]:
    row = _object(
        value,
        {
            "operation",
            "run_id",
            "nonce",
            "generation",
            "sequence",
            "intent_id",
            "frame_sequence",
            "frame_rgb_sha256",
            "capture_started_ns",
            "deadline_ns",
            "action",
        },
        "action command",
    )
    _protocol_identity(row, config)
    if row["operation"] != "action":
        raise ValueError("invalid action operation")
    _integer(row["sequence"], "command sequence", 1, MAX_COMMANDS)
    _integer(row["frame_sequence"], "command frame sequence", 0, MAX_FRAMES - 1)
    if type(row["intent_id"]) is not str or _IDENTIFIER.fullmatch(row["intent_id"]) is None:
        raise ValueError("invalid command intent identity")
    _hash(row["frame_rgb_sha256"], "command RGB hash")
    start = _integer(row["capture_started_ns"], "command capture start")
    _integer(row["deadline_ns"], "command deadline", start + 1, start + MAX_FRAME_AGE_NS)
    _action(row["action"])
    return row


def _receipt(value: object, config: dict[str, Any]) -> dict[str, Any]:
    row = _object(
        value,
        {
            "protocol",
            "event",
            "run_id",
            "nonce",
            "generation",
            "sequence",
            "intent_id",
            "frame_sequence",
            "frame_rgb_sha256",
            "disposition",
            "reason",
            "execution_ns",
        },
        "execution receipt",
    )
    _protocol_identity(row, config)
    if row["protocol"] != PROTOCOL or row["event"] != "receipt":
        raise ValueError("invalid execution receipt protocol")
    if row["disposition"] not in {"applied", "rejected"}:
        raise ValueError("invalid receipt disposition")
    _integer(row["sequence"], "receipt sequence", 1, MAX_COMMANDS)
    _integer(row["frame_sequence"], "receipt frame", 0, MAX_FRAMES - 1)
    _integer(row["execution_ns"], "receipt execution clock")
    _hash(row["frame_rgb_sha256"], "receipt frame hash")
    _text(row["intent_id"], "receipt intent", 120)
    reason = _text(row["reason"], "receipt reason", 96)
    if _REASON.fullmatch(reason) is None or (row["disposition"] == "applied") != (
        reason == "applied"
    ):
        raise ValueError("receipt disposition and machine reason disagree")
    return row


def _ready(value: object, config: dict[str, Any], source: dict[str, str]) -> dict[str, Any]:
    ready = _object(
        value,
        {
            "protocol",
            "event",
            "run_id",
            "nonce",
            "generation",
            "pid",
            "identity",
            "width",
            "height",
            "configuration_sha256",
            "child_source_sha256",
            "ready_ns",
        },
        "child ready",
    )
    _protocol_identity(ready, config)
    if ready["protocol"] != PROTOCOL or ready["event"] != "ready":
        raise ValueError("invalid child ready protocol")
    _integer(ready["pid"], "ready child PID", 1)
    _integer(ready["ready_ns"], "child ready clock")
    _integer(ready["width"], "ready width", 320, 320)
    _integer(ready["height"], "ready height", 192, 192)
    if (
        ready["configuration_sha256"] != _digest(_encoded(config))
        or ready["child_source_sha256"] != source["maple_vision/owned_desktop_child.py"]
        or _identity(ready["identity"])["process_id"] != ready["pid"]
    ):
        raise ValueError("child readiness disagrees with source or native identity")
    return ready


def _lines(
    raw: bytes, label: str, maximum: int, *, permit_invalid: bool = False
) -> tuple[list[Any], bool]:
    lines = raw.splitlines(keepends=True)
    if len(lines) > maximum:
        raise ValueError(f"{label} exceeds its record count")
    values: list[Any] = []
    valid = True
    for line in lines:
        try:
            if not line.endswith(b"\n"):
                raise ValueError("incomplete protocol line")
            values.append(_json(line, label))
        except ValueError:
            if not permit_invalid:
                raise
            valid = False
    return values, valid


def _protocol_logs(
    files: dict[str, bytes], config: dict[str, Any], source: dict[str, str], failed: bool
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None, bool]:
    commands_raw, commands_valid = _lines(files["commands.jsonl"], "commands", 43)
    commands: list[dict[str, Any]] = []
    stopped = False
    for value in commands_raw:
        if type(value) is not dict:
            raise ValueError("command log contains a non-object")
        if value.get("operation") == "stop":
            row = _object(value, {"operation", "run_id", "nonce", "generation", "reason"}, "stop")
            _protocol_identity(row, config)
            if (
                stopped
                or type(row["reason"]) is not str
                or _REASON.fullmatch(row["reason"]) is None
            ):
                raise ValueError("invalid or repeated terminal stop command")
            stopped = True
        else:
            row = _command(value, config)
            if stopped or row["sequence"] != len(commands) + 1:
                raise ValueError("command log is not a unique ordered prefix")
            commands.append(row)
        if len(_encoded(value)) + 1 > 8192:
            raise ValueError("protocol command exceeds its line bound")
    if sum(c["action"]["kind"] == "move" for c in commands) > 40:
        raise ValueError("move command budget exceeded")
    if sum(c["action"]["kind"] == "cast" for c in commands) > 1:
        raise ValueError("cast command budget exceeded")
    if len({c["intent_id"] for c in commands}) != len(commands):
        raise ValueError("command log reuses an intent")
    raw_responses, valid = _lines(files["responses.jsonl"], "responses", 45, permit_invalid=failed)
    responses: list[dict[str, Any]] = []
    ready: dict[str, Any] | None = None
    stopped = False
    for value in raw_responses:
        try:
            if type(value) is not dict or len(_encoded(value)) + 1 > 8192 or stopped:
                raise ValueError("invalid response log member")
            if value.get("event") == "ready":
                if ready is not None or responses:
                    raise ValueError("duplicate or late readiness response")
                ready = _ready(value, config, source)
            elif value.get("event") == "receipt":
                if ready is None:
                    raise ValueError("receipt precedes readiness")
                row = _receipt(value, config)
                if any(prior["sequence"] == row["sequence"] for prior in responses):
                    raise ValueError("repeated receipt sequence")
                matching = [c for c in commands if c["sequence"] == row["sequence"]]
                if len(matching) != 1 or any(
                    row[key] != matching[0][key]
                    for key in ("intent_id", "frame_sequence", "frame_rgb_sha256")
                ):
                    raise ValueError("receipt has no matching recorded command")
                responses.append(row)
            elif value.get("event") == "stopped":
                row = _object(
                    value,
                    {"protocol", "event", "run_id", "nonce", "generation", "reason", "stopped_ns"},
                    "stopped response",
                )
                _protocol_identity(row, config)
                if row["protocol"] != PROTOCOL or ready is None:
                    raise ValueError("invalid stopped response")
                _text(row["reason"], "stopped reason", 160)
                _integer(row["stopped_ns"], "stopped clock", ready["ready_ns"])
                stopped = True
            else:
                raise ValueError("unknown child response")
        except ValueError:
            if not failed:
                raise
            valid = False
    if "start.json" in files:
        if ready is None or not _same(_json(files["start.json"], "start"), ready):
            raise ValueError("start receipt disagrees with actual ready response")
    elif ready is not None:
        raise ValueError("ready child has no saved start receipt")
    return commands, responses, ready, commands_valid and valid


def _frames(
    files: dict[str, bytes], summary: dict[str, Any], ready: dict[str, Any] | None
) -> dict[int, dict[str, Any]]:
    frames: dict[int, dict[str, Any]] = {}
    last_finished = -1
    for item in _list(summary["frames"], "saved frames", MAX_FRAMES):
        row = _object(
            item,
            {
                "sequence",
                "capture_started_ns",
                "captured_monotonic_ns",
                "rgb_sha256",
                "width",
                "height",
                "identity",
                "path",
                "png_sha256",
            },
            "saved frame",
        )
        sequence = _integer(row["sequence"], "saved frame sequence", 0, MAX_FRAMES - 1)
        if sequence != len(frames) or row["path"] != f"frames/{sequence:06d}.png":
            raise ValueError("saved frames are not an exact ordered prefix")
        # Consecutive observations can share a monotonic clock tick on
        # Windows. Sequence IDs order captures; their clock may stay equal,
        # but must never move backwards.
        started = _integer(row["capture_started_ns"], "capture start", max(0, last_finished))
        finished = _integer(row["captured_monotonic_ns"], "capture completion", started)
        last_finished = finished
        _integer(row["width"], "frame width", 320, 320)
        _integer(row["height"], "frame height", 192, 192)
        _identity(row["identity"])
        if (
            ready is None
            or not _same(row["identity"], ready["identity"])
            or started < ready["ready_ns"]
            or started - ready["ready_ns"] >= MAX_RUN_NS
        ):
            raise ValueError("saved frame is not from the ready owned window")
        raw = files.get(row["path"])
        if raw is None or _digest(raw) != _hash(row["png_sha256"], "saved PNG hash"):
            raise ValueError("saved frame PNG is missing or changed")
        try:
            with Image.open(io.BytesIO(raw)) as image:
                if image.format != "PNG" or image.size != (320, 192) or image.mode != "RGB":
                    raise ValueError("saved frame is not the native RGB PNG")
                image.load()
                rgb_hash = _digest(image.tobytes())
        except (OSError, Image.DecompressionBombError) as exc:
            raise ValueError("invalid saved frame image") from exc
        if rgb_hash != _hash(row["rgb_sha256"], "saved RGB hash"):
            raise ValueError("saved RGB bytes do not match their frame identity")
        frames[sequence] = row
    if {name for name in files if _FRAME.fullmatch(name)} != {f["path"] for f in frames.values()}:
        raise ValueError("saved frame inventory disagrees with the summary")
    if _integer(summary["capture_count"], "capture count", 0, MAX_FRAMES) != len(frames):
        raise ValueError("capture count disagrees with saved frames")
    return frames


def _effect(
    value: object, step: dict[str, Any], before: dict[str, Any], after: dict[str, Any] | None
) -> dict[str, Any]:
    row = _object(
        value,
        {
            "action_kind",
            "status",
            "reason",
            "before_sequence",
            "after_sequence",
            "intent_id",
            "timestamp_ms",
        },
        "visual effect",
    )
    intent = step["intent"]
    if type(intent) is not dict or row["intent_id"] != intent["intent_id"]:
        raise ValueError("effect intent identity mismatch")
    if row["action_kind"] != intent["action"]["kind"]:
        raise ValueError("effect action identity mismatch")
    _integer(row["before_sequence"], "effect source sequence", 0, MAX_FRAMES - 1)
    if row["before_sequence"] != before["sequence"]:
        raise ValueError("effect source frame mismatch")
    if row["after_sequence"] is not None:
        _integer(row["after_sequence"], "effect following sequence", 0, MAX_FRAMES - 1)
    if row["after_sequence"] != (None if after is None else after["sequence"]):
        raise ValueError("effect following frame mismatch")
    _text(row["reason"], "effect reason", 240)
    _integer(row["timestamp_ms"], "effect clock")
    if row["status"] not in {"SUCCESS", "LIKELY_SUCCESS", "UNKNOWN", "FAILED", "TIMEOUT"}:
        raise ValueError("invalid effect status")
    if row["action_kind"] == "cast" and row["status"] in {"SUCCESS", "LIKELY_SUCCESS"}:
        raise ValueError("cast effect cannot be promoted from the independent oracle")
    if row["status"] in {"SUCCESS", "LIKELY_SUCCESS"}:
        receipt = step["receipt"]
        if (
            step["disposition"] != "applied"
            or after is None
            or type(receipt) is not dict
            or after["capture_started_ns"] < receipt["execution_ns"]
            or after["captured_monotonic_ns"] - after["capture_started_ns"] >= MAX_FRAME_AGE_NS
            or row["timestamp_ms"] < after["captured_monotonic_ns"] // 1_000_000
            or row["timestamp_ms"] * 1_000_000 - after["capture_started_ns"] >= MAX_FRAME_AGE_NS
        ):
            raise ValueError("positive effect lacks a fresh post-execution observation")
    return row


def _pipeline(step: dict[str, Any], intent: dict[str, Any], command: dict[str, Any]) -> None:
    decision = _object(
        step.get("decision"),
        {"schema_version", "action", "intent", "task", "state", "reason", "evidence"},
        "runtime decision",
    )
    _integer(decision["schema_version"], "decision schema", 1, 1)
    if (
        decision["state"] != "running"
        or not _same(decision["intent"], intent)
        or not _same(decision["action"], command["action"])
        or type(decision["evidence"]) is not dict
    ):
        raise ValueError("command was not the saved running task decision")
    dispatch = _object(
        step.get("dispatch"),
        {"intent_id", "accepted", "reason", "action", "timestamp_ms"},
        "scheduler dispatch",
    )
    dispatched = _integer(dispatch["timestamp_ms"], "scheduler dispatch clock")
    if (
        dispatch["accepted"] is not True
        or dispatch["intent_id"] != intent["intent_id"]
        or not _same(dispatch["action"], command["action"])
        or not intent["created_at_ms"] <= dispatched < intent["deadline_ms"]
    ):
        raise ValueError("command lacks the actual scheduler authorization")
    expected_locks = (
        ["movement"] if command["action"]["kind"] == "move" else ["combat", "resource", "skill"]
    )
    if not _same(intent["locks"], expected_locks):
        raise ValueError("intent does not retain its declared resource locks")
    if command["action"]["kind"] == "cast":
        binding = _object(
            step.get("input_dispatch"),
            {
                "schema_version",
                "profile_id",
                "scope",
                "action_skill",
                "key",
                "normalized_key",
                "configured_skill",
                "accepted",
                "reason",
            },
            "fixture input dispatch",
        )
        _integer(binding["schema_version"], "input dispatch schema", 1, 1)
        if (
            binding["accepted"] is not True
            or binding["scope"] != "offline_simulated_skill_dispatch"
            or binding["profile_id"] != "owned-desktop-fixture"
            or binding["key"] != "J"
            or binding["normalized_key"] != "j"
            or binding["action_skill"] != "lucky_seven"
            or binding["configured_skill"] != "lucky_seven"
            or binding["reason"] != "bound_skill"
        ):
            raise ValueError("cast lacks its exact authored fixture binding")


def _steps(
    files: dict[str, bytes],
    summary: dict[str, Any],
    config: dict[str, Any],
    frames: dict[int, dict[str, Any]],
    commands: list[dict[str, Any]],
    responses: list[dict[str, Any]],
    ready: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    steps = _list(summary["steps"], "steps", MAX_FRAMES)
    trace, _ = _lines(files["trace.jsonl"], "trace", MAX_FRAMES)
    if not _same(trace, steps):
        raise ValueError("trace bytes disagree with the summary step prefix")
    used_commands: list[dict[str, Any]] = []
    effects: list[dict[str, Any]] = []
    last_frame = -1
    uncertain = False
    moves = casts = unconfirmed = 0
    for index, value in enumerate(steps):
        step = _object(value, _STEP_REQUIRED, "step", _STEP_OPTIONAL)
        if _integer(step["sequence"], "step sequence", 0, MAX_FRAMES - 1) != index:
            raise ValueError("step sequence is not contiguous")
        before_id = _integer(step["before_frame"], "step source frame", 0, MAX_FRAMES - 1)
        if before_id not in frames or before_id <= last_frame:
            raise ValueError("step reuses or invents a source frame")
        before = frames[before_id]
        last_frame = before_id
        after: dict[str, Any] | None = None
        if step["after_frame"] is not None:
            after_id = _integer(
                step["after_frame"], "following frame", before_id + 1, MAX_FRAMES - 1
            )
            if after_id not in frames:
                raise ValueError("step references a missing following frame")
            after = frames[after_id]
        write_attempted = _flag(step["write_attempted"], "write attempted")
        written = _flag(step["written"], "command written")
        if written and not write_attempted:
            raise ValueError("written command has no write attempt")
        disposition = step["disposition"]
        if disposition not in {"applied", "rejected", "unconfirmed", "not_dispatched"}:
            raise ValueError("invalid step disposition")
        if disposition == "not_dispatched":
            if write_attempted or written or step["receipt"] is not None:
                raise ValueError("undispatched step claims a write or execution")
            if step["command"] is not None:
                planned = _command(step["command"], config)
                if planned["frame_sequence"] != before_id:
                    raise ValueError("undispatched planned command has a wrong source frame")
        else:
            if uncertain:
                raise ValueError("a later command follows an unconfirmed execution")
            command = _command(step["command"], config)
            if len(used_commands) >= len(commands) or not _same(
                command, commands[len(used_commands)]
            ):
                raise ValueError("step is not bound to the raw command prefix")
            used_commands.append(command)
            if (
                command["frame_sequence"] != before_id
                or command["frame_rgb_sha256"] != before["rgb_sha256"]
                or command["capture_started_ns"] != before["capture_started_ns"]
            ):
                raise ValueError("command source disagrees with saved desktop bytes")
            intent = _object(
                step["intent"],
                {
                    "schema_version",
                    "intent_id",
                    "plan_id",
                    "task_id",
                    "generation",
                    "step_index",
                    "source_sequence",
                    "source_timestamp_ms",
                    "source_map",
                    "created_at_ms",
                    "deadline_ms",
                    "action",
                    "locks",
                },
                "intent",
            )
            _integer(intent["schema_version"], "intent schema", 1, 1)
            for field in (
                "generation",
                "step_index",
                "source_sequence",
                "source_timestamp_ms",
                "created_at_ms",
                "deadline_ms",
            ):
                _integer(intent[field], "intent " + field)
            if (
                intent["intent_id"] != command["intent_id"]
                or intent["source_sequence"] != before_id
                or intent["source_timestamp_ms"] != before["capture_started_ns"] // 1_000_000
                or intent["source_map"] != "drill_forest_1"
                or not _same(intent["action"], command["action"])
                or command["deadline_ns"] > intent["deadline_ms"] * 1_000_000
                or intent["created_at_ms"] < intent["source_timestamp_ms"]
                or intent["created_at_ms"] < before["captured_monotonic_ns"] // 1_000_000
                or intent["deadline_ms"] <= intent["created_at_ms"]
            ):
                raise ValueError("command does not bind the actual current intent")
            _pipeline(step, intent, command)
            if not write_attempted:
                raise ValueError("dispatched command has no attempted write")
            if disposition in {"applied", "rejected"}:
                receipt = _receipt(step["receipt"], config)
                if (
                    not written
                    or receipt["disposition"] != disposition
                    or not any(_same(receipt, original) for original in responses)
                    or any(
                        receipt[k] != command[k]
                        for k in ("sequence", "intent_id", "frame_sequence", "frame_rgb_sha256")
                    )
                ):
                    raise ValueError("step receipt does not match the raw child acknowledgement")
                received = _integer(step.get("receipt_received_ns"), "receipt arrival clock")
                if received < receipt["execution_ns"]:
                    raise ValueError("receipt arrived before its execution clock")
                if disposition == "applied":
                    if (
                        ready is None
                        or not before["captured_monotonic_ns"]
                        <= receipt["execution_ns"]
                        < command["deadline_ns"]
                        or receipt["execution_ns"] - ready["ready_ns"] >= MAX_RUN_NS
                        or received >= command["deadline_ns"] + 500_000_000
                    ):
                        raise ValueError("applied command used stale or future desktop evidence")
                    moves += int(command["action"]["kind"] == "move")
                    casts += int(command["action"]["kind"] == "cast")
            else:
                unconfirmed += 1
                uncertain = True
        if step["effect"] is not None:
            effects.append(_effect(step["effect"], step, before, after))
    if not _same(used_commands, commands):
        raise ValueError("raw commands have no corresponding retained step")
    if not _same(effects, summary["effect_verifications"]):
        raise ValueError("effect summary differs from its saved steps")
    for key, expected in (
        ("move_count", moves),
        ("cast_count", casts),
        ("unconfirmed_count", unconfirmed),
    ):
        if _integer(summary[key], key, 0, MAX_COMMANDS) != expected:
            raise ValueError("summary action counts disagree with acknowledged steps")
    return steps, effects


def _saved_matches_snapshot(saved: dict[str, Any], snapshot: dict[str, Any]) -> None:
    """Compare common saved facts, without reconstructing physics or rendering."""
    for key in ("sequence", "map_id", "events", "dialogue"):
        if not _same(saved.get(key), snapshot.get(key)):
            raise ValueError("oracle saved state disagrees with its execution snapshot")
    player = snapshot.get("player")
    saved_player = saved.get("player")
    if type(player) is not dict or type(saved_player) is not dict:
        raise ValueError("oracle player state is missing")
    for key in (
        "x",
        "y",
        "vx",
        "vy",
        "hp",
        "mp",
        "ammo",
        "grounded",
        "facing",
        "coins",
        "hp_potions",
        "mp_potions",
    ):
        if not _same(saved_player.get(key), player.get(key)):
            raise ValueError("oracle player changed outside the admitted execution prefix")
    worlds = saved.get("maps")
    if type(worlds) is not dict or type(worlds.get(saved["map_id"])) is not dict:
        raise ValueError("oracle saved map state is missing")
    world = worlds[saved["map_id"]]
    for name, common in (
        ("monsters", ("id", "x", "hp", "max_hp")),
        ("drops", ("id", "x", "y", "item", "quantity")),
    ):
        projected = []
        for item in _list(world.get(name), "oracle saved " + name, 128):
            if type(item) is not dict or not set(common) <= item.keys():
                raise ValueError("oracle saved entity lacks its common fields")
            if name == "monsters":
                _integer(item["max_hp"], "oracle monster maximum HP", 1, 100_000)
                hp = _integer(item["hp"], "oracle monster HP", 0, item["max_hp"])
                if hp == 0:
                    continue
            projected.append({key: item[key] for key in common})
        observed = []
        for item in _list(snapshot.get(name), "oracle snapshot " + name, 128):
            if type(item) is not dict or not set(common) <= item.keys():
                raise ValueError("oracle snapshot entity lacks its common fields")
            observed.append({key: item[key] for key in common})
        if not _same(projected, observed):
            raise ValueError("oracle saved entities changed outside the execution prefix")


def _oracle(
    files: dict[str, bytes],
    summary: dict[str, Any],
    config: dict[str, Any],
    ready: dict[str, Any] | None,
    source: dict[str, str],
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    child = summary["child_exit"]
    if "oracle.json" not in files:
        if child["normal_exit"]:
            raise ValueError("normal owned child exit requires its saved oracle")
        return {"verified": False, "reason": "oracle_not_available", "attempt_count": 0}
    if not child["started"] or type(child["returncode"]) is not int or child["reader_alive"]:
        raise ValueError("oracle cannot be inspected before actual held-child exit")
    oracle = _object(
        _json(files["oracle.json"], "oracle"),
        {
            "schema_version",
            "scope",
            "run_id",
            "pid",
            "configuration_sha256",
            "child_source_sha256",
            "ready_ns",
            "terminal_reason",
            "initial",
            "attempts",
            "final",
            "real_client_result",
            "ready_for_user_acceptance",
        },
        "oracle",
    )
    _integer(oracle["schema_version"], "oracle schema", 1, 1)
    _integer(oracle["pid"], "oracle PID", 1)
    if (
        oracle["scope"] != "project_owned_desktop_synthetic_oracle"
        or oracle["run_id"] != summary["run_id"]
        or oracle["pid"] != child["pid"]
        or oracle["configuration_sha256"] != _digest(_encoded(config))
        or oracle["child_source_sha256"] != source["maple_vision/owned_desktop_child.py"]
        or oracle["real_client_result"] is not False
        or oracle["ready_for_user_acceptance"] is not False
        or oracle["ready_ns"] != (None if ready is None else ready["ready_ns"])
    ):
        raise ValueError("oracle belongs to a different process, source, configuration or scope")
    initial, final = oracle["initial"], oracle["final"]
    if type(initial) is not dict or type(final) is not dict:
        raise ValueError("oracle state is missing")
    if _integer(initial.get("sequence"), "initial oracle sequence") != 0:
        raise ValueError("owned loop must start at the original fixture state")
    for state in (initial, final):
        if (
            state.get("map_id") != "drill_forest_1"
            or state.get("job") != "throwing_star"
            or not _same(state.get("map_pack"), config["map_pack"])
            or not _same(state.get("class_package"), config["class_package"])
            or type(state.get("step_ms")) is not int
            or state["step_ms"] != 50
        ):
            raise ValueError("oracle changed the fixed fixture or step clock")
    previous: dict[str, Any] | None = None
    matched: set[int] = set()
    complete = True
    hits = 0
    attempts = _list(oracle["attempts"], "oracle attempts", MAX_COMMANDS)
    last_command = 0
    for index, value in enumerate(attempts):
        attempt = _object(
            value,
            {"command", "before", "attempted_ns", "outcome"},
            "oracle attempt",
            {"accepted", "reason", "events", "after", "returned_ns"},
        )
        command = _command(attempt["command"], config)
        candidates = [s for s in steps if s["command"] is not None and _same(s["command"], command)]
        if len(candidates) != 1 or command["sequence"] <= last_command:
            raise ValueError("oracle action is not in the recorded unique command prefix")
        step = candidates[0]
        last_command = command["sequence"]
        matched.add(step["sequence"])
        before = attempt["before"]
        if (
            type(before) is not dict
            or _integer(before.get("sequence"), "oracle before sequence") != index
        ):
            raise ValueError("oracle execution sequence is not contiguous")
        if before.get("map_id") != "drill_forest_1":
            raise ValueError("oracle left the fixed owned map")
        _integer(before.get("timestamp_ms"), "oracle source simulator time", index * 50, index * 50)
        if index == 0:
            _saved_matches_snapshot(initial, before)
        if previous is not None and not _same(previous, before):
            raise ValueError("oracle state changed outside an admitted command")
        attempted = _integer(attempt["attempted_ns"], "oracle execution time")
        if (
            not command["capture_started_ns"] <= attempted < command["deadline_ns"]
            or ready is None
            or not 0 <= attempted - ready["ready_ns"] < MAX_RUN_NS
        ):
            raise ValueError("oracle action executed after its source-frame deadline")
        if attempt["outcome"] == "unconfirmed":
            if index != len(attempts) - 1 or step["disposition"] != "unconfirmed":
                raise ValueError("unconfirmed oracle work cannot have a subsequent execution")
            complete = False
            continue
        if attempt["outcome"] != "returned":
            raise ValueError("invalid oracle outcome")
        accepted = _flag(attempt.get("accepted"), "oracle accepted")
        _text(attempt.get("reason"), "oracle reason", 160)
        _integer(attempt.get("returned_ns"), "oracle return time", attempted)
        after = attempt.get("after")
        if (
            type(after) is not dict
            or _integer(after.get("sequence"), "oracle after sequence") != index + 1
        ):
            raise ValueError("oracle action did not advance exactly one simulator step")
        if after.get("timestamp_ms") != before.get("timestamp_ms", -50) + 50:
            raise ValueError("oracle simulator clock did not advance exactly 50ms")
        if step["disposition"] != "unconfirmed":
            if step["disposition"] != ("applied" if accepted else "rejected"):
                raise ValueError("oracle acceptance disagrees with the actual child receipt")
            receipt = step["receipt"]
            if receipt["execution_ns"] != attempted or (
                not accepted and receipt["reason"] != "simulator_rejected"
            ):
                raise ValueError("oracle execution and acknowledgement disagree")
        events = _list(attempt.get("events"), "oracle events", 128)
        for event in events:
            _text(event, "oracle event", 160)
        if command["action"]["kind"] == "cast":
            hits += events.count("attack_hit")
        previous = after
    for step in steps:
        if step["disposition"] == "applied" and step["sequence"] not in matched:
            raise ValueError("acknowledged application is absent from the independent oracle")
    final_sequence = _integer(final.get("sequence"), "final oracle sequence")
    if complete and final_sequence != len(attempts):
        raise ValueError("oracle final sequence includes unrecorded actions")
    if previous is not None and complete:
        _saved_matches_snapshot(final, previous)
        for map_id, state in initial["maps"].items():
            if map_id != "drill_forest_1" and not _same(state, final["maps"].get(map_id)):
                raise ValueError("oracle changed another map outside the fixed execution")
    if not attempts and not _same(initial, final):
        raise ValueError("zero-action oracle changed its simulator state")
    return {
        "verified": True,
        "attempt_count": len(attempts),
        "complete_execution_prefix": complete,
        "final_sequence": final_sequence,
        "cast_hit_segments": hits,
        "scope": "post_exit_independent_synthetic_oracle",
        "changes_live_acknowledgements": False,
        "changes_visual_effects": False,
    }


def _validate(files: dict[str, bytes]) -> dict[str, Any]:
    if not _REQUIRED <= files.keys():
        raise ValueError("owned desktop evidence is missing a required member")
    summary = _object(
        _json(files["summary.json"], "summary"), _SUMMARY_REQUIRED, "summary", _SUMMARY_OPTIONAL
    )
    _integer(summary["schema_version"], "summary schema", 1, 1)
    if type(summary["run_id"]) is not str or _HEX32.fullmatch(summary["run_id"]) is None:
        raise ValueError("invalid owned desktop run identity")
    if (
        summary["producer"] != PRODUCER
        or summary["real_client_result"] is not False
        or summary["ready_for_user_acceptance"] is not False
        or summary["status"] not in {"prefix_saved", "stopped", "failed"}
    ):
        raise ValueError("invalid owned desktop summary scope or status")
    _text(summary["reason"], "summary reason", 240)
    child = _child_exit(summary["child_exit"])
    for name in ("started_ns", "closed_ns", "stop_requested_ns"):
        if name in summary and summary[name] is not None:
            _integer(summary[name], name)
    if "source_unchanged" in summary:
        _flag(summary["source_unchanged"], "source unchanged")
    if "capture_attempt_count" in summary:
        _integer(
            summary["capture_attempt_count"],
            "capture attempt count",
            summary["capture_count"],
            MAX_FRAMES,
        )
    config = _configuration(files, summary)
    source = _source_identity(files)
    commands, responses, ready, protocol_valid = _protocol_logs(
        files, config, source, summary["status"] == "failed"
    )
    if ready is not None and (ready["pid"] != child["pid"] or not child["started"]):
        raise ValueError("ready response is not from the actual held child")
    if child["normal_exit"] and ready is None:
        raise ValueError("normal loop exit has no actual child readiness")
    frames = _frames(files, summary, ready)
    steps, effects = _steps(files, summary, config, frames, commands, responses, ready)
    oracle = _oracle(files, summary, config, ready, source, steps)
    if summary["status"] == "prefix_saved":
        if (
            not child["normal_exit"]
            or summary.get("source_unchanged") is not True
            or summary["cast_count"] != 1
            or summary["move_count"] < 1
            or summary["unconfirmed_count"] != 0
            or not protocol_valid
            or not oracle["verified"]
            or not oracle.get("complete_execution_prefix")
        ):
            raise ValueError("completed prefix lacks its actual qualification facts")
        if not any(e["action_kind"] == "move" and e["status"] == "SUCCESS" for e in effects):
            raise ValueError("saved prefix has no positively observed directional movement")
        cast_steps = [
            s
            for s in steps
            if s["disposition"] == "applied" and s["command"]["action"]["kind"] == "cast"
        ]
        cast = cast_steps[0]
        after = frames.get(cast["after_frame"])
        if (
            after is None
            or after["capture_started_ns"] < cast["receipt"]["execution_ns"]
            or after["captured_monotonic_ns"] - after["capture_started_ns"] >= MAX_FRAME_AGE_NS
            or cast["effect"] is None
            or cast["effect"]["status"] != "UNKNOWN"
        ):
            raise ValueError("saved cast prefix requires a fresh frame and truthful unknown effect")
    return {
        "verified": True,
        "producer": PRODUCER,
        "run_id": summary["run_id"],
        "status": summary["status"],
        "reason": summary["reason"],
        "move_count": summary["move_count"],
        "cast_count": summary["cast_count"],
        "capture_count": summary["capture_count"],
        "unconfirmed_count": summary["unconfirmed_count"],
        "child_exit": child,
        "protocol_verified": protocol_valid,
        "execution_prefix_verified": bool(
            protocol_valid
            and oracle["verified"]
            and oracle.get("complete_execution_prefix")
            and summary["unconfirmed_count"] == 0
            and child["normal_exit"]
            and summary.get("source_unchanged") is True
        ),
        "oracle": oracle,
        "cast_effect_statuses": [e["status"] for e in effects if e["action_kind"] == "cast"],
        "visual_effects_recomputed": False,
        "real_client_result": False,
        "ready_for_user_acceptance": False,
        "operations": {
            "captures": 0,
            "model_calls": 0,
            "state_updates": 0,
            "task_decisions": 0,
            "simulator_steps": 0,
            "replays": 0,
            "inputs": 0,
        },
    }


def seal_owned_desktop_loop(output: Path, summary: dict[str, Any]) -> dict[str, Any]:
    """Bind the exact completed bytes, preserving any failed partial publication.

    The caller must hold the actual child Popen handle and wait for its exit
    before invoking this function.  The saved receipt is checked here; it is
    evidence of the producer's observation, not a fresh adoption of any PID.
    """
    root = _root(output)
    if any(
        (root / name).exists() or (root / name).is_symlink()
        for name in ("summary.json", "manifest.json")
    ):
        raise FileExistsError("owned desktop evidence already has a summary or seal")
    encoded = _encoded(summary) + b"\n"
    if len(encoded) > MAX_DOCUMENT_BYTES:
        raise ValueError("owned desktop summary exceeds its byte limit")
    _child_exit(summary.get("child_exit"))
    files = _capture(root, sealed=False, exit_receipt=summary["child_exit"])
    files["summary.json"] = encoded
    result = _validate(files)
    inventory: list[dict[str, Any]] = [
        {"path": name, "bytes": len(raw), "sha256": _digest(raw)}
        for name, raw in sorted(files.items())
    ]
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "producer": PRODUCER,
        "run_id": summary["run_id"],
        "files": inventory,
        "file_count": len(inventory),
        "total_bytes": sum(row["bytes"] for row in inventory),
    }
    manifest_raw = _encoded(manifest) + b"\n"
    if manifest["total_bytes"] + len(manifest_raw) > MAX_TOTAL_BYTES:
        raise ValueError("owned desktop seal exceeds its total byte limit")
    publish_new(root / "summary.json", encoded, MAX_DOCUMENT_BYTES, "owned desktop summary")
    publish_new(root / "manifest.json", manifest_raw, MAX_DOCUMENT_BYTES, "owned desktop manifest")
    # A mutation between capture and publication leaves a rejected, preserved
    # seal.  Never rewrite it into agreement with the changed producer bytes.
    verified = verify_owned_desktop_loop(output)
    if not _same(result, verified):
        raise ValueError("owned desktop evidence changed while being sealed")
    result_summary: dict[str, Any] = _json(encoded, "summary")
    return result_summary


def read_verified_owned_desktop_loop(
    output: Path,
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Return the receipt and the same captured bytes that it actually verified.

    The byte inventory includes the manifest. It is private evidence, not a
    public UI projection; callers must select the fields they expose. No file
    is reopened after validation to supply this snapshot.
    """
    files = _capture(_root(output), sealed=True)
    if "manifest.json" not in files:
        raise ValueError("owned desktop evidence has no completed seal")
    manifest_raw = files.pop("manifest.json")
    manifest = _object(
        _json(manifest_raw, "manifest"),
        {"schema_version", "producer", "run_id", "files", "file_count", "total_bytes"},
        "manifest",
    )
    _integer(manifest["schema_version"], "manifest schema", 1, 1)
    expected: list[dict[str, Any]] = []
    for item in _list(
        manifest["files"], "manifest members", MAX_FRAMES + len(_REQUIRED | _OPTIONAL_FILES)
    ):
        row = _object(item, {"path", "bytes", "sha256"}, "manifest member")
        _text(row["path"], "manifest path")
        _integer(row["bytes"], "manifest member bytes", 0, MAX_DOCUMENT_BYTES)
        _hash(row["sha256"], "manifest member hash")
        expected.append(row)
    actual: list[dict[str, Any]] = [
        {"path": name, "bytes": len(raw), "sha256": _digest(raw)}
        for name, raw in sorted(files.items())
    ]
    if (
        not _same(expected, actual)
        or _integer(manifest["file_count"], "manifest file count") != len(actual)
        or _integer(manifest["total_bytes"], "manifest byte count")
        != sum(row["bytes"] for row in actual)
    ):
        raise ValueError("owned desktop saved bytes or inventory changed after sealing")
    result = _validate(files)
    if manifest["producer"] != result["producer"] or manifest["run_id"] != result["run_id"]:
        raise ValueError("manifest producer identity mismatch")
    return result, {**files, "manifest.json": manifest_raw}


def verify_owned_desktop_loop(output: Path) -> dict[str, Any]:
    """Check exact saved members and causal prefix without executing the producer."""
    result, _ = read_verified_owned_desktop_loop(output)
    return result


# Spell out the evidence suffix for callers that keep several independent
# producer verifiers next to each other.
verify_owned_desktop_loop_evidence = verify_owned_desktop_loop
