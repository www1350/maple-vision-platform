"""Validate the versioned input shared by CI, the installer builder and its embedded engine."""

from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path

if __package__:
    from . import private_player_carrier as carrier
else:
    import private_player_carrier as carrier

LOCK = Path(__file__).parent / "private_outer_installer" / "engine" / "material-v1.json"


def read_lock() -> tuple[bytes, dict]:
    raw = carrier.read(LOCK, 4096)
    lock = carrier.json_object(raw)
    require = carrier.require
    require(
        set(lock) == {"schema_version", "artifact", "carrier"}
        and type(lock["schema_version"]) is int
        and lock["schema_version"] == 1,
        "安装器材料锁版本或字段无效。",
    )
    artifact, payload = lock["artifact"], lock["carrier"]
    require(
        isinstance(artifact, dict)
        and set(artifact)
        == {"repository_id", "run_id", "id", "name", "head_sha", "bytes", "sha256"}
        and isinstance(payload, dict)
        and set(payload)
        == {"zip_sha256", "manifest_sha256", "zip_bytes", "members", "expanded_bytes"},
        "安装器材料锁身份字段无效。",
    )
    for source, key, maximum in (
        (artifact, "repository_id", 2**63 - 1),
        (artifact, "run_id", 2**63 - 1),
        (artifact, "id", 2**63 - 1),
        (artifact, "bytes", 2**63 - 1),
        (payload, "zip_bytes", carrier.MAX_FILE),
        (payload, "members", carrier.MAX_FILES),
        (payload, "expanded_bytes", carrier.MAX_TOTAL),
    ):
        require(type(source[key]) is int and 1 <= source[key] <= maximum, "安装器材料锁数值越界。")
    for value, pattern in (
        (artifact["name"], r"private-carrier-entry-windows-attempt-[1-9][0-9]*"),
        (artifact["head_sha"], r"[0-9a-f]{40}"),
        (artifact["sha256"], r"[0-9a-f]{64}"),
        (payload["zip_sha256"], r"[0-9a-f]{64}"),
        (payload["manifest_sha256"], r"[0-9a-f]{64}"),
    ):
        require(
            isinstance(value, str) and re.fullmatch(pattern, value), "安装器材料锁来源或摘要无效。"
        )
    return raw, lock


def verify_artifact(lock: dict, actual: dict) -> None:
    approved = lock["artifact"]
    run = actual.get("workflow_run")
    carrier.require(isinstance(run, dict), "载体产物缺少工作流身份。")
    for key, expected in {
        "id": approved["id"],
        "name": approved["name"],
        "size_in_bytes": approved["bytes"],
        "digest": "sha256:" + approved["sha256"],
        "expired": False,
    }.items():
        carrier.require(
            type(actual.get(key)) is type(expected) and actual[key] == expected,
            "载体产物身份不匹配：" + key,
        )
    for key, expected in {
        "id": approved["run_id"],
        "head_sha": approved["head_sha"],
        "repository_id": approved["repository_id"],
        "head_repository_id": approved["repository_id"],
    }.items():
        carrier.require(
            type(run.get(key)) is type(expected) and run[key] == expected,
            "载体工作流身份不匹配：" + key,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-artifact", type=Path)
    args = parser.parse_args()
    raw, approval = read_lock()
    if args.verify_artifact is not None:
        verify_artifact(
            approval, carrier.json_object(carrier.read(args.verify_artifact, 64 * 1024))
        )
    else:
        print(f"run_id={approval['artifact']['run_id']}")
        print(f"artifact_id={approval['artifact']['id']}")
        print(f"lock_sha256={hashlib.sha256(raw).hexdigest()}")
