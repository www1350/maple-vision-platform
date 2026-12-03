"""Strict, finite protocol for a newly launched project-owned desktop fixture.

This module contains static configuration and message validation only. It never
imports the simulator, renderer, desktop backend or execution process. The
fixture's letter binding is authored engineering data, not a user confirmation.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .class_package import ClassPackage, compile_class_package, load_class_package
from .input_bindings import InputBindingProfile
from .map_pack import MapPack, load_map_pack
from .sim_types import SimAction

PROTOCOL = "owned-desktop-fixture-v1"
SCOPE = "project_owned_native_desktop_visual_loop"
MAX_FRAME_AGE_NS = 250_000_000
MAX_RUN_NS = 10_000_000_000
MAX_MOVES = 40
MAX_CASTS = 1
MAX_CAPTURES = 60
MAX_LINE_BYTES = 8192
MAX_CONFIGURATION_BYTES = 192 * 1024
_HEX32 = re.compile(r"[0-9a-f]{32}\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}\Z")
_REASON = re.compile(r"[a-z][a-z0-9_:.-]{0,95}\Z")
_RESOURCES = Path(__file__).with_name("resources") / "practice"


def canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def strict_json(raw: bytes) -> Any:
    def pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for name, value in values:
            if name in result:
                raise ValueError("duplicate protocol field")
            result[name] = value
        return result

    def constant(_: str) -> None:
        raise ValueError("non-finite protocol number")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def _object(value: object, names: set[str], label: str) -> dict[str, Any]:
    if type(value) is not dict or set(value) != names:
        raise ValueError(f"invalid {label} fields")
    return value


def _integer(value: object, label: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"invalid {label}")
    return value


def _text(value: object, pattern: re.Pattern[str], label: str) -> str:
    if type(value) is not str or pattern.fullmatch(value) is None:
        raise ValueError(f"invalid {label}")
    return value


def fixture_confirmation() -> dict[str, Any]:
    return {
        "scope": "self_authored_fixture_control",
        "profile": InputBindingProfile.from_key_map(
            "owned-desktop-fixture", {"J": "lucky_seven"}
        ).manifest(),
        "skill": "lucky_seven",
        "key": "J",
        "real_user_confirmation": False,
    }


def make_configuration(run_id: str, nonce: str) -> dict[str, Any]:
    return validate_configuration(
        {
            "schema_version": 1,
            "run_id": run_id,
            "nonce": nonce,
            "generation": 1,
            "map_pack": load_map_pack(_RESOURCES / "maps/dead-forest-drill.json").manifest(),
            "class_package": load_class_package(
                _RESOURCES / "owned-desktop/throwing_star_ground.json"
            ).manifest(),
            "input_confirmation": fixture_confirmation(),
        }
    )


def validate_configuration(value: object) -> dict[str, Any]:
    raw = _object(
        value,
        {
            "schema_version",
            "run_id",
            "nonce",
            "generation",
            "map_pack",
            "class_package",
            "input_confirmation",
        },
        "owned desktop configuration",
    )
    _integer(raw["schema_version"], "configuration schema", 1, 1)
    _integer(raw["generation"], "generation", 1, 1)
    _text(raw["run_id"], _HEX32, "run ID")
    _text(raw["nonce"], _HEX64, "nonce")
    package = ClassPackage.from_manifest(raw["class_package"])
    maps = MapPack.from_manifest(raw["map_pack"])
    compiled = compile_class_package(package)
    expected_package = load_class_package(_RESOURCES / "owned-desktop/throwing_star_ground.json")
    expected_maps = load_map_pack(_RESOURCES / "maps/dead-forest-drill.json")
    if (
        canonical(package.manifest()) != canonical(expected_package.manifest())
        or canonical(maps.manifest()) != canonical(expected_maps.manifest())
        or compiled.class_id != "throwing_star"
        or package.bindings.airborne is not None
        or package.bindings.combat != "standing_throw"
        or maps.entry_map != "drill_forest_1"
        or canonical(raw["input_confirmation"]) != canonical(fixture_confirmation())
    ):
        raise ValueError("configuration is outside the fixed authored fixture")
    encoded = canonical(raw)
    if len(encoded) > MAX_CONFIGURATION_BYTES:
        raise ValueError("owned configuration exceeds its bound")
    result: dict[str, Any] = strict_json(encoded)
    return result


def configuration_sha256(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def _identity(raw: dict[str, Any], config: dict[str, Any]) -> None:
    _text(raw["run_id"], _HEX32, "run ID")
    _text(raw["nonce"], _HEX64, "nonce")
    _integer(raw["generation"], "generation", 1, 1)
    if any(raw[name] != config[name] for name in ("run_id", "nonce", "generation")):
        raise ValueError("command belongs to another owned run")


def validate_action_command(value: object, config: dict[str, Any]) -> dict[str, Any]:
    raw = _object(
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
        "owned action",
    )
    if raw["operation"] != "action":
        raise ValueError("expected an owned action")
    _identity(raw, config)
    _integer(raw["sequence"], "command sequence", 1, MAX_MOVES + MAX_CASTS)
    _integer(raw["frame_sequence"], "frame sequence", 0, MAX_CAPTURES - 1)
    _text(raw["intent_id"], _IDENTIFIER, "intent ID")
    _text(raw["frame_rgb_sha256"], _HEX64, "frame RGB hash")
    started = _integer(raw["capture_started_ns"], "capture start", 0, 2**63 - 1)
    _integer(raw["deadline_ns"], "action deadline", started + 1, started + MAX_FRAME_AGE_NS)
    action_raw = _object(raw["action"], {"kind", "direction", "skill", "target"}, "action")
    action = SimAction(**action_raw)
    if not (
        action.direction in (-1, 1)
        and action.target == ""
        and (
            (action.kind == "move" and action.skill == "basic")
            or (action.kind == "cast" and action.skill == "lucky_seven")
        )
    ):
        raise ValueError("action is outside the finite owned fixture")
    if len(canonical(raw)) + 1 > MAX_LINE_BYTES:
        raise ValueError("owned action exceeds the line bound")
    result: dict[str, Any] = strict_json(canonical(raw))
    return result


def validate_stop_command(value: object, config: dict[str, Any]) -> dict[str, Any]:
    raw = _object(value, {"operation", "run_id", "nonce", "generation", "reason"}, "owned stop")
    if raw["operation"] != "stop":
        raise ValueError("expected an owned stop")
    _identity(raw, config)
    _text(raw["reason"], _REASON, "stop reason")
    return dict(raw)
