"""Immutable manual key-profile references, separate from any execution permission.

The owning Workbench lease excludes other application writers. This store adds
an in-process lock, create-only requests and checked publication. It has no
database, background worker, current-role detector or authorization token.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import threading
import weakref
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

from PIL import Image

from .catalog import canonical_json, strict_json
from .desktop_observation_workbench import _encoded as window_bytes
from .desktop_observation_workbench import _http_window
from .input_bindings import MAX_INPUT_CONFIRMATION_BYTES, verify_input_profile_confirmation
from .workspace_maps import (
    _DirectoryAccess,
    _hold_windows_directory,
    _identity,
    _not_link,
    _regular,
    _same_file_across_apis,
    _stamp,
)

MAX_SOURCES = 32
MAX_PROFILES = 32
MAX_VERSIONS = 128
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_REQUEST_BYTES = 192 * 1024
MAX_METADATA_BYTES = 16 * 1024
MAX_PATHS = 2048
_ID = re.compile(r"[0-9a-f]{32}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_MEMBER = re.compile(r"(source|version)-([0-9a-f]{32})\.(.+)\Z")
_SOURCE_MEMBERS = {"request.json", "source.json", "png", "committed.json"}
_VERSION_MEMBERS = {"request.json", "version.json", "confirmation.json", "committed.json"}
_MESSAGES = {
    "invalid_request": "键位档案请求的字段、类型或确认内容无效。",
    "not_found": "找不到指定的键位档案或参考画面。",
    "request_conflict": "此请求编号已用于不同内容，原记录未改动。",
    "revision_conflict": "键位档案已有其他版本，请重新查看后再保存。",
    "source_unavailable": "所选预览没有可保存的已完成参考画面。",
    "source_mismatch": "参考画面与所选窗口、图片或确认凭证不一致。",
    "operation_incomplete": "此保存请求尚无可核验的完成记录，原现场已保留，不会重放。",
    "history_invalid": "该历史记录缺失、改变或未通过核验，原文件已保留。",
    "storage_full": "键位档案容量已满，原件和未完成现场均已保留。",
    "storage_unavailable": "键位档案目录不可核验或已关闭，原文件已保留。",
}

SnapshotReader = Callable[[str, str, str], tuple[dict[str, Any], bytes]]
_LOCK_POOL: weakref.WeakValueDictionary[tuple[int, int], Any] = weakref.WeakValueDictionary()
_LOCK_POOL_GUARD = threading.Lock()


class KeyProfileError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        self.status = 422 if code == "invalid_request" else 404 if code == "not_found" else 409
        super().__init__(_MESSAGES[code])


def _fail(code: str = "invalid_request") -> NoReturn:
    raise KeyProfileError(code)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(value: object) -> bytes:
    try:
        return canonical_json(value).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise KeyProfileError("invalid_request") from exc


def _document(raw: bytes) -> dict[str, Any]:
    try:
        value = strict_json(raw.decode("utf-8"))
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise KeyProfileError("invalid_request") from exc
    if not isinstance(value, dict):
        _fail()
    return value


def _object(value: object, fields: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        _fail()
    return value


def _match(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _int(value: object, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _text(value: object, maximum: int = 100) -> bool:
    return isinstance(value, str) and 1 <= len(value.strip()) <= maximum and len(value) <= maximum


def _utc(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.utcoffset() == UTC.utcoffset(parsed)
    except ValueError:
        return False


def source_command(value: object) -> dict[str, Any]:
    value = _object(
        value,
        {"request_id", "preview_id", "expected_window_sha256", "expected_png_sha256", "confirmed"},
    )
    if (
        not all(_match(value[key], _ID) for key in ("request_id", "preview_id"))
        or not all(
            _match(value[key], _SHA) for key in ("expected_window_sha256", "expected_png_sha256")
        )
        or value["confirmed"] is not True
    ):
        _fail()
    return _document(_canonical(value))


def version_command(value: object) -> dict[str, Any]:
    value = _object(
        value,
        {
            "request_id",
            "profile_id",
            "parent_revision",
            "source_id",
            "expected_source_sha256",
            "confirmation",
            "context",
            "confirmed",
        },
    )
    if (
        not _match(value["request_id"], _ID)
        or not _int(value["parent_revision"], 0, MAX_VERSIONS - 1)
        or (value["profile_id"] is None) != (value["parent_revision"] == 0)
        or (value["profile_id"] is not None and not _match(value["profile_id"], _ID))
        or (value["source_id"] is None) != (value["expected_source_sha256"] is None)
        or (value["source_id"] is not None and not _match(value["source_id"], _ID))
        or (
            value["expected_source_sha256"] is not None
            and not _match(value["expected_source_sha256"], _SHA)
        )
        or value["confirmed"] is not True
    ):
        _fail()
    context = _object(value["context"], {"role_label", "client_version", "layout_version"})
    if not _text(context["role_label"]) or any(
        context[key] is not None and not _text(context[key])
        for key in ("client_version", "layout_version")
    ):
        _fail()
    raw = _canonical(value["confirmation"])
    if len(raw) > MAX_INPUT_CONFIRMATION_BYTES:
        _fail()
    try:
        profile, receipt = verify_input_profile_confirmation(_document(raw))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise KeyProfileError("invalid_request") from exc
    if profile.profile_id != context["role_label"]:
        _fail()
    frozen = {**value, "confirmation": receipt}
    encoded = _canonical(frozen)
    if len(encoded) > MAX_REQUEST_BYTES:
        _fail()
    return _document(encoded)


def _validate_source(value: object, raw: bytes) -> dict[str, Any]:
    value = _object(
        value,
        {
            "schema_version",
            "id",
            "kind",
            "created_at_utc",
            "preview_id",
            "preview_state_at_save",
            "captured_at_utc",
            "capture_elapsed_ms",
            "window",
            "window_sha256",
            "image",
        },
    )
    window = _object(
        value["window"],
        {
            "handle",
            "process_id",
            "process_started_100ns",
            "thread_id",
            "class_name",
            "title",
            "client_bounds",
            "dpi",
        },
    )
    image = _object(value["image"], {"png_sha256", "rgb_sha256", "bytes", "width", "height"})
    bounds = window["client_bounds"]
    if (
        type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["kind"] != "desktop_preview_reference"
        or not all(_match(value[key], _ID) for key in ("id", "preview_id"))
        or not isinstance(value["preview_state_at_save"], str)
        or value["preview_state_at_save"] not in {"ready", "expired", "consumed"}
        or not all(_utc(value[key]) for key in ("created_at_utc", "captured_at_utc"))
        or not _int(value["capture_elapsed_ms"], 0, 500)
        or not all(_int(window[key], 1, 2**64 - 1) for key in ("handle", "process_id", "thread_id"))
        or not _int(window["process_started_100ns"], 0, 2**64 - 1)
        or not _int(window["dpi"], 1, 65535)
        or not isinstance(window["title"], str)
        or not isinstance(window["class_name"], str)
        or not isinstance(bounds, list)
        or len(bounds) != 4
        or not all(_int(part, -(2**31), 2**31 - 1) for part in bounds)
        or len(window_bytes(window)) > 1024
        or value["window_sha256"] != _sha(window_bytes(window))
        or not all(_match(image[key], _SHA) for key in ("png_sha256", "rgb_sha256"))
        or not _int(image["bytes"], 1, MAX_SOURCE_BYTES)
        or not _int(image["width"], 1, 1920)
        or not _int(image["height"], 1, 1080)
        or bounds[2] - bounds[0] != image["width"]
        or bounds[3] - bounds[1] != image["height"]
        or type(raw) is not bytes
        or len(raw) != image["bytes"]
        or _sha(raw) != image["png_sha256"]
    ):
        _fail()
    # Reject oversized/changed IHDR before Pillow may allocate or raise its bomb exception.
    if (
        len(raw) < 33
        or raw[:8] != b"\x89PNG\r\n\x1a\n"
        or raw[12:16] != b"IHDR"
        or int.from_bytes(raw[16:20], "big") != image["width"]
        or int.from_bytes(raw[20:24], "big") != image["height"]
    ):
        _fail()
    try:
        with Image.open(io.BytesIO(raw)) as picture:
            if (
                picture.format != "PNG"
                or picture.mode != "RGB"
                or picture.size != (image["width"], image["height"])
            ):
                _fail()
            if _sha(picture.tobytes()) != image["rgb_sha256"]:
                _fail()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise KeyProfileError("invalid_request") from exc
    return value


def _source_matches_confirmation(source: dict[str, Any], confirmation: dict[str, Any]) -> None:
    image = source["image"]
    expected = {
        "sha256": image["png_sha256"],
        "bytes": image["bytes"],
        "media_type": "image/png",
        "width": image["width"],
        "height": image["height"],
    }
    recorded = confirmation["source_image"]
    # The legacy receipt also retains digest_origin and image_bytes_uploaded.
    # Those fields keep their old meaning; the archive independently binds PNG.
    if not isinstance(recorded, dict) or _canonical(
        {key: recorded.get(key) for key in expected}
    ) != _canonical(expected):
        _fail("source_mismatch")


class KeyProfileHistory:
    def __init__(self, workspace: Path, *, owner_check: Callable[[], None] | None = None) -> None:
        self.workspace = workspace.absolute()
        self.directory = self.workspace / "key-profile-library"
        self._workspace_identity = _identity(self.workspace.lstat())
        self._directory_identity: tuple[int, int] | None = None
        self._owner_check = owner_check
        with _LOCK_POOL_GUARD:
            shared = _LOCK_POOL.get(self._workspace_identity)
            if shared is None:
                shared = threading.RLock()
                _LOCK_POOL[self._workspace_identity] = shared
            self._lock = shared
        self._closed = False

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def _guard(self, *, create: bool = False) -> bool:
        info = self.workspace.lstat()
        if (
            not _not_link(info)
            or not stat.S_ISDIR(info.st_mode)
            or _identity(info) != self._workspace_identity
            or self.workspace.resolve(strict=True) != self.workspace
        ):
            _fail("storage_unavailable")
        try:
            info = self.directory.lstat()
        except FileNotFoundError:
            if self._directory_identity is not None:
                _fail("storage_unavailable")
            if not create:
                return False
            self.directory.mkdir()
            info = self.directory.lstat()
        if not _not_link(info) or not stat.S_ISDIR(info.st_mode):
            _fail("storage_unavailable")
        identity = _identity(info)
        if self._directory_identity is not None and identity != self._directory_identity:
            _fail("storage_unavailable")
        self._directory_identity = identity
        return True

    @contextmanager
    def _access(self, *, create: bool = False) -> Iterator[_DirectoryAccess]:
        with ExitStack() as held:
            if os.name == "nt":
                for path in (*reversed(self.workspace.parents), self.workspace):
                    held.enter_context(_hold_windows_directory(path))
                self._guard(create=create)
                held.enter_context(_hold_windows_directory(self.directory))
                self._guard()
                yield _DirectoryAccess(self.directory, None)
            else:
                flags = os.O_RDONLY | getattr(os, "O_DIRECTORY") | getattr(os, "O_NOFOLLOW")
                root = os.open(self.workspace, flags)
                held.callback(os.close, root)
                if _identity(os.fstat(root)) != self._workspace_identity:
                    _fail("storage_unavailable")
                if not self._guard():
                    if not create:
                        _fail("not_found")
                    os.mkdir("key-profile-library", 0o700, dir_fd=root)
                directory = os.open("key-profile-library", flags, dir_fd=root)
                held.callback(os.close, directory)
                self._guard()
                if _identity(os.fstat(directory)) != self._directory_identity:
                    _fail("storage_unavailable")
                yield _DirectoryAccess(self.directory, directory)

    def _inventory(self) -> dict[str, os.stat_result]:
        if not self._guard():
            return {}
        result: dict[str, os.stat_result] = {}
        total = 0
        folded: set[str] = set()
        for path in self.directory.iterdir():
            info = path.lstat()
            if not _regular(info) or path.name.casefold() in folded:
                _fail("storage_unavailable")
            if info.st_size > MAX_SOURCE_BYTES:
                _fail("storage_full")
            folded.add(path.name.casefold())
            result[path.name] = info
            total += info.st_size
            if len(result) > MAX_PATHS or total > MAX_TOTAL_BYTES:
                _fail("storage_full")
        self._guard()
        return result

    def _read(self, name: str, inventory: dict[str, os.stat_result], maximum: int) -> bytes:
        expected = inventory.get(name)
        if expected is None or not _regular(expected) or expected.st_size > maximum:
            _fail("history_invalid")
        with self._access() as access:
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            path: str | Path = name if access.descriptor is not None else self.directory / name
            fd = os.open(path, flags, dir_fd=access.descriptor)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(stream.fileno())
                if not _regular(before) or not _same_file_across_apis(expected, before):
                    _fail("storage_unavailable")
                raw = stream.read(maximum + 1)
                after = os.fstat(stream.fileno())
            current = access.stat(name)
            self._guard()
            if (
                len(raw) != expected.st_size
                or not _regular(current)
                or _stamp(before) != _stamp(after)
                or _stamp(expected) != _stamp(current)
            ):
                _fail("storage_unavailable")
            return raw

    def _write(self, access: _DirectoryAccess, name: str, raw: bytes) -> None:
        self._guard()
        descriptor, staged = access.create_stage()
        with os.fdopen(descriptor, "wb") as stream:
            identity = _identity(os.fstat(stream.fileno()))
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        info = access.stat(staged)
        if _identity(info) != identity or self._read(staged, {staged: info}, len(raw)) != raw:
            _fail("storage_unavailable")
        self._guard()
        access.rename(staged, name)
        info = access.stat(name)
        if _identity(info) != identity or self._read(name, {name: info}, len(raw)) != raw:
            _fail("storage_unavailable")

    @staticmethod
    def _name(kind: str, identity: str, member: str) -> str:
        return f"{kind}-{identity}.{member}"

    def _bound(
        self, kind: str, identity: str, inventory: dict[str, os.stat_result]
    ) -> dict[str, bytes]:
        expected = _SOURCE_MEMBERS if kind == "source" else _VERSION_MEMBERS
        prefix = f"{kind}-{identity}."
        if {name.removeprefix(prefix) for name in inventory if name.startswith(prefix)} != expected:
            _fail("history_invalid")
        commit_raw = self._read(
            self._name(kind, identity, "committed.json"), inventory, MAX_METADATA_BYTES
        )
        commit = _object(_document(commit_raw), {"schema_version", "kind", "id", "files"})
        members = expected - {"committed.json"}
        if (
            type(commit["schema_version"]) is not int
            or commit["schema_version"] != 1
            or commit["kind"] != kind
            or commit["id"] != identity
            or not isinstance(commit["files"], dict)
            or set(commit["files"]) != members
            or commit_raw != _canonical(commit)
        ):
            _fail("history_invalid")
        result = {}
        for member in sorted(members):
            maximum = (
                MAX_SOURCE_BYTES
                if member == "png"
                else MAX_REQUEST_BYTES
                if member == "request.json"
                else MAX_INPUT_CONFIRMATION_BYTES
                if member == "confirmation.json"
                else MAX_METADATA_BYTES
            )
            raw = self._read(self._name(kind, identity, member), inventory, maximum)
            if _canonical(commit["files"][member]) != _canonical(
                {"bytes": len(raw), "sha256": _sha(raw)}
            ):
                _fail("history_invalid")
            result[member] = raw
        return result

    def _load_source(
        self, identity: str, inventory: dict[str, os.stat_result]
    ) -> tuple[dict[str, Any], bytes]:
        files = self._bound("source", identity, inventory)
        command = source_command(_document(files["request.json"]))
        source = _validate_source(_document(files["source.json"]), files["png"])
        if (
            files["request.json"] != _canonical(command)
            or files["source.json"] != _canonical(source)
            or source["id"] != identity
            or command["request_id"] != identity
            or source["preview_id"] != command["preview_id"]
            or source["window_sha256"] != command["expected_window_sha256"]
            or source["image"]["png_sha256"] != command["expected_png_sha256"]
        ):
            _fail("history_invalid")
        return {
            **source,
            "source_sha256": _sha(files["source.json"]),
            "reference_only": True,
            "execution_authorized": False,
        }, files["png"]

    @staticmethod
    def _public_source(value: dict[str, Any]) -> dict[str, Any]:
        return _document(_canonical({**value, "window": _http_window(value["window"])}))

    def _load_version(
        self,
        identity: str,
        inventory: dict[str, os.stat_result],
        sources: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        files = self._bound("version", identity, inventory)
        command = version_command(_document(files["request.json"]))
        metadata = _object(
            _document(files["version.json"]),
            {
                "schema_version",
                "id",
                "profile_id",
                "revision",
                "parent_revision",
                "parent_version_id",
                "parent_version_sha256",
                "created_at_utc",
                "source_id",
                "source_sha256",
                "source_bytes_saved",
                "context",
                "context_provenance",
                "confirmation_sha256",
                "confirmation_bytes",
            },
        )
        if (
            files["request.json"] != _canonical(command)
            or command["request_id"] != identity
            or files["confirmation.json"] != _canonical(command["confirmation"])
            or not _utc(metadata["created_at_utc"])
        ):
            _fail("history_invalid")
        parent = command["parent_revision"]
        if parent == 0:
            if (
                metadata["parent_version_id"] is not None
                or metadata["parent_version_sha256"] is not None
            ):
                _fail("history_invalid")
        elif not _match(metadata["parent_version_id"], _ID) or not _match(
            metadata["parent_version_sha256"], _SHA
        ):
            _fail("history_invalid")
        expected = {
            "schema_version": 1,
            "id": identity,
            "profile_id": identity if command["profile_id"] is None else command["profile_id"],
            "revision": parent + 1,
            "parent_revision": parent,
            "parent_version_id": metadata["parent_version_id"],
            "parent_version_sha256": metadata["parent_version_sha256"],
            "created_at_utc": metadata["created_at_utc"],
            "source_id": command["source_id"],
            "source_sha256": command["expected_source_sha256"],
            "source_bytes_saved": command["source_id"] is not None,
            "context": command["context"],
            "context_provenance": "user_declared",
            "confirmation_sha256": _sha(files["confirmation.json"]),
            "confirmation_bytes": len(files["confirmation.json"]),
        }
        if files["version.json"] != _canonical(expected):
            _fail("history_invalid")
        source_id = command["source_id"]
        if source_id is not None:
            source = sources.get(source_id)
            if source is None or source["source_sha256"] != command["expected_source_sha256"]:
                _fail("history_invalid")
            _source_matches_confirmation(source, command["confirmation"])
        return {
            **expected,
            "confirmation": command["confirmation"],
            "version_sha256": _sha(files["version.json"]),
            "reference_only": True,
            "execution_authorized": False,
        }

    def _scan(self, inventory: dict[str, os.stat_result] | None = None) -> dict[str, Any]:
        inventory = self._inventory() if inventory is None else inventory
        groups: dict[str, set[str]] = {"source": set(), "version": set()}
        unknown = 0
        for name in inventory:
            matched = _MEMBER.fullmatch(name)
            if matched is None:
                unknown += 1
            else:
                groups[matched[1]].add(matched[2])
        sources: dict[str, dict[str, Any]] = {}
        versions: dict[str, dict[str, Any]] = {}
        blocked: set[str] = set()
        occupied_profiles: set[str] = set()
        unidentified_profiles = 0
        for identity in sorted(groups["source"]):
            try:
                sources[identity], _ = self._load_source(identity, inventory)
            except KeyProfileError as exc:
                if exc.code == "storage_unavailable":
                    raise
        for identity in sorted(groups["version"]):
            try:
                item = self._load_version(identity, inventory, sources)
                versions[identity] = item
                occupied_profiles.add(item["profile_id"])
            except KeyProfileError as exc:
                if exc.code == "storage_unavailable":
                    raise
                # An unfinished version must not be silently skipped to grant
                # a new successor of the same profile on restart.
                try:
                    command = version_command(
                        _document(
                            self._read(
                                self._name("version", identity, "request.json"),
                                inventory,
                                MAX_REQUEST_BYTES,
                            )
                        )
                    )
                    profile = command["profile_id"] or identity
                    blocked.add(profile)
                    occupied_profiles.add(profile)
                except KeyProfileError as damaged:
                    if damaged.code == "storage_unavailable":
                        raise
                    blocked.add("*")
                    unidentified_profiles += 1
        profiles = []
        accepted: dict[str, dict[str, Any]] = {}
        for profile in sorted({item["profile_id"] for item in versions.values()}):
            members = [item for item in versions.values() if item["profile_id"] == profile]
            prior: dict[str, Any] | None = None
            history = []
            for revision in range(1, len(members) + 1):
                candidates = [item for item in members if item["revision"] == revision]
                if len(candidates) != 1:
                    break
                item = candidates[0]
                if prior is None:
                    if item["id"] != profile:
                        break
                elif (
                    item["parent_version_id"] != prior["id"]
                    or item["parent_version_sha256"] != prior["version_sha256"]
                    or item["context"]["role_label"] != prior["context"]["role_label"]
                ):
                    break
                accepted[item["id"]] = item
                history.append(
                    {
                        key: item[key]
                        for key in (
                            "id",
                            "revision",
                            "parent_revision",
                            "created_at_utc",
                            "source_id",
                            "source_bytes_saved",
                            "version_sha256",
                        )
                    }
                )
                prior = item
            if len(history) != len(members):
                blocked.add(profile)
            if prior is not None:
                profiles.append(
                    {
                        "id": profile,
                        "role_label": prior["context"]["role_label"],
                        "latest_revision": prior["revision"],
                        "latest_version_id": prior["id"],
                        "latest_version_sha256": prior["version_sha256"],
                        "versions": history,
                    }
                )
        counts = {
            "source_slots": len(groups["source"]) + unknown,
            "version_slots": len(groups["version"]) + unknown,
            "profile_count": len(occupied_profiles) + unidentified_profiles + unknown,
            "total_bytes": sum(info.st_size for info in inventory.values()),
            "unknown_entries": unknown
            + len(groups["source"])
            - len(sources)
            + len(groups["version"])
            - len(accepted),
        }
        self._guard()
        return {
            "files": inventory,
            "sources": sources,
            "versions": accepted,
            "profiles": profiles,
            "inventory": counts,
            "blocked_profiles": blocked,
        }

    @staticmethod
    def limits() -> dict[str, int]:
        return {
            "max_sources": MAX_SOURCES,
            "max_profiles": MAX_PROFILES,
            "max_versions": MAX_VERSIONS,
            "max_source_bytes": MAX_SOURCE_BYTES,
            "max_total_bytes": MAX_TOTAL_BYTES,
            "max_confirmation_bytes": MAX_INPUT_CONFIRMATION_BYTES,
            "max_request_bytes": MAX_REQUEST_BYTES,
        }

    @contextmanager
    def _operation(self, *, write: bool = False) -> Iterator[None]:
        with self._lock:
            try:
                if write:
                    if self._closed:
                        _fail("storage_unavailable")
                    if self._owner_check is not None:
                        try:
                            self._owner_check()
                        except Exception as exc:
                            raise KeyProfileError("storage_unavailable") from exc
                yield
            except KeyProfileError:
                raise
            except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
                raise KeyProfileError("storage_unavailable") from exc

    def catalog(self) -> dict[str, Any]:
        with self._operation():
            snapshot = self._scan()
            return _document(
                _canonical(
                    {
                        "schema_version": 1,
                        "scope": "local_manual_key_profile_history",
                        "available": True,
                        "limits": self.limits(),
                        "inventory": snapshot["inventory"],
                        "sources": [
                            self._public_source(item) for item in snapshot["sources"].values()
                        ],
                        "profiles": snapshot["profiles"],
                        "reference_only": True,
                        "execution_authorized": False,
                    }
                )
            )

    def source(self, identity: str) -> dict[str, Any]:
        with self._operation():
            inventory = self._identity_inventory("source", identity)
            source, _ = self._load_source(identity, inventory)
            return self._public_source(source)

    def source_image(self, identity: str) -> bytes:
        with self._operation():
            inventory = self._identity_inventory("source", identity)
            _, raw = self._load_source(identity, inventory)
            return raw

    def version(self, identity: str) -> dict[str, Any]:
        with self._operation():
            snapshot = self._scan(self._identity_inventory("version", identity))
            if identity not in snapshot["versions"]:
                _fail("history_invalid")
            return _document(_canonical(snapshot["versions"][identity]))

    def confirmation(self, identity: str) -> bytes:
        with self._operation():
            # Verify the chain/source and return the bytes actually bound by the
            # checked version, rather than reopening an unchecked FileResponse.
            version = self.version(identity)
            inventory = self._identity_inventory("version", identity)
            files = self._bound("version", identity, inventory)
            raw = files["confirmation.json"]
            if (
                _sha(raw) != version["confirmation_sha256"]
                or len(raw) != version["confirmation_bytes"]
            ):
                _fail("history_invalid")
            return raw

    def _identity_inventory(self, kind: str, identity: str) -> dict[str, os.stat_result]:
        if not _match(identity, _ID):
            _fail("not_found")
        inventory = self._inventory()
        if not any(name.startswith(f"{kind}-{identity}.") for name in inventory):
            _fail("not_found")
        return inventory

    def _existing(
        self, kind: str, command: dict[str, Any], inventory: dict[str, os.stat_result]
    ) -> dict[str, Any] | None:
        identity = command["request_id"]
        if not any(name.startswith(f"{kind}-{identity}.") for name in inventory):
            return None
        request = self._name(kind, identity, "request.json")
        if request not in inventory:
            _fail("operation_incomplete")
        if self._read(request, inventory, MAX_REQUEST_BYTES) != _canonical(command):
            _fail("request_conflict")
        if self._name(kind, identity, "committed.json") not in inventory:
            _fail("operation_incomplete")
        if kind == "source":
            result, _ = self._load_source(identity, inventory)
            return self._public_source(result)
        result = self._scan(inventory)["versions"].get(identity)
        if result is None:
            _fail("history_invalid")
        return _document(_canonical(result))

    def _reserve(
        self, snapshot: dict[str, Any], kind: str, size: int, *, new_profile: bool = False
    ) -> None:
        counts = snapshot["inventory"]
        if (
            counts["source_slots" if kind == "source" else "version_slots"]
            >= (MAX_SOURCES if kind == "source" else MAX_VERSIONS)
            or (new_profile and counts["profile_count"] >= MAX_PROFILES)
            or counts["total_bytes"] + size > MAX_TOTAL_BYTES
            or len(snapshot["files"]) + 8 > MAX_PATHS
        ):
            _fail("storage_full")

    def _commit(
        self, access: _DirectoryAccess, kind: str, identity: str, files: dict[str, bytes]
    ) -> None:
        manifest = {
            "schema_version": 1,
            "kind": kind,
            "id": identity,
            "files": {
                name: {"bytes": len(raw), "sha256": _sha(raw)} for name, raw in files.items()
            },
        }
        raw = _canonical(manifest)
        if len(raw) > MAX_METADATA_BYTES:
            _fail("storage_full")
        self._write(access, self._name(kind, identity, "committed.json"), raw)

    def save_source(
        self, value: object, snapshot_reader: SnapshotReader
    ) -> tuple[dict[str, Any], bool]:
        command = source_command(value)
        with self._operation(write=True):
            inventory = self._inventory()
            existing = self._existing("source", command, inventory)
            if existing is not None:
                return existing, False
            snapshot = self._scan(inventory)
            self._reserve(snapshot, "source", MAX_SOURCE_BYTES + 3 * MAX_METADATA_BYTES)
            identity = command["request_id"]
            request_raw = _canonical(command)
            with self._access(create=True) as access:
                self._write(access, self._name("source", identity, "request.json"), request_raw)
                try:
                    source, png = snapshot_reader(
                        command["preview_id"],
                        command["expected_window_sha256"],
                        command["expected_png_sha256"],
                    )
                except (OSError, ValueError, KeyError) as exc:
                    raise KeyProfileError("source_unavailable") from exc
                try:
                    source = _object(
                        source,
                        {
                            "preview_id",
                            "preview_state_at_save",
                            "captured_at_utc",
                            "capture_elapsed_ms",
                            "window",
                            "window_sha256",
                            "image",
                        },
                    )
                    metadata = _validate_source(
                        {
                            "schema_version": 1,
                            "id": identity,
                            "kind": "desktop_preview_reference",
                            "created_at_utc": datetime.now(UTC).isoformat(),
                            **source,
                        },
                        png,
                    )
                    if (
                        metadata["preview_id"] != command["preview_id"]
                        or metadata["window_sha256"] != command["expected_window_sha256"]
                        or metadata["image"]["png_sha256"] != command["expected_png_sha256"]
                    ):
                        _fail("source_mismatch")
                    metadata_raw = _canonical(metadata)
                    if len(metadata_raw) > MAX_METADATA_BYTES:
                        _fail("source_mismatch")
                except (ValueError, TypeError, KeyError) as exc:
                    raise KeyProfileError("source_mismatch") from exc
                files = {"request.json": request_raw, "source.json": metadata_raw, "png": png}
                try:
                    self._write(access, self._name("source", identity, "png"), png)
                    self._write(access, self._name("source", identity, "source.json"), metadata_raw)
                    self._commit(access, "source", identity, files)
                    result = self.source(identity)
                except (OSError, ValueError) as exc:
                    raise KeyProfileError("operation_incomplete") from exc
                return result, True

    def save_version(self, value: object) -> tuple[dict[str, Any], bool]:
        command = version_command(value)
        with self._operation(write=True):
            inventory = self._inventory()
            existing = self._existing("version", command, inventory)
            if existing is not None:
                return existing, False
            snapshot = self._scan(inventory)
            profile = command["profile_id"]
            if "*" in snapshot["blocked_profiles"] or profile in snapshot["blocked_profiles"]:
                _fail("history_invalid")
            prior = None
            if profile is not None:
                matches = [item for item in snapshot["profiles"] if item["id"] == profile]
                if len(matches) != 1 or matches[0]["latest_revision"] != command["parent_revision"]:
                    _fail("revision_conflict")
                prior = snapshot["versions"][matches[0]["latest_version_id"]]
                if prior["context"]["role_label"] != command["context"]["role_label"]:
                    _fail("revision_conflict")
            source_id = command["source_id"]
            if source_id is not None:
                source = snapshot["sources"].get(source_id)
                if source is None:
                    _fail("source_unavailable")
                if source["source_sha256"] != command["expected_source_sha256"]:
                    _fail("source_mismatch")
                _source_matches_confirmation(source, command["confirmation"])
            request_raw = _canonical(command)
            confirmation_raw = _canonical(command["confirmation"])
            self._reserve(
                snapshot,
                "version",
                len(request_raw) + len(confirmation_raw) + 2 * MAX_METADATA_BYTES,
                new_profile=profile is None,
            )
            identity = command["request_id"]
            metadata = {
                "schema_version": 1,
                "id": identity,
                "profile_id": profile or identity,
                "revision": command["parent_revision"] + 1,
                "parent_revision": command["parent_revision"],
                "parent_version_id": None if prior is None else prior["id"],
                "parent_version_sha256": None if prior is None else prior["version_sha256"],
                "created_at_utc": datetime.now(UTC).isoformat(),
                "source_id": source_id,
                "source_sha256": command["expected_source_sha256"],
                "source_bytes_saved": source_id is not None,
                "context": command["context"],
                "context_provenance": "user_declared",
                "confirmation_sha256": _sha(confirmation_raw),
                "confirmation_bytes": len(confirmation_raw),
            }
            metadata_raw = _canonical(metadata)
            if len(metadata_raw) > MAX_METADATA_BYTES:
                _fail()
            files = {
                "request.json": request_raw,
                "version.json": metadata_raw,
                "confirmation.json": confirmation_raw,
            }
            with self._access(create=True) as access:
                self._write(access, self._name("version", identity, "request.json"), request_raw)
                try:
                    self._write(
                        access,
                        self._name("version", identity, "confirmation.json"),
                        confirmation_raw,
                    )
                    self._write(
                        access, self._name("version", identity, "version.json"), metadata_raw
                    )
                    self._commit(access, "version", identity, files)
                    result = self.version(identity)
                except (OSError, ValueError) as exc:
                    raise KeyProfileError("operation_incomplete") from exc
                return result, True
