"""Local D07 records, not a release qualifier or a user invitation.

The complete v1 plan and caller-supplied context are frozen per ledger. Results
are append-only observations with optimistic concurrency; recording a verdict
does not establish its truth. Evidence hashes detect drift, not authorship.
There is deliberately no operation that can set readiness to true.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any
from uuid import uuid4

from .catalog import canonical_json, strict_json
from .local_files import publish_new, read_regular

MAX_PLAN_BYTES = 256 * 1024
MAX_BINDING_BYTES = 256 * 1024
MAX_ENTRY_BYTES = 64 * 1024
MAX_EVIDENCE_BYTES = 16 * 1024 * 1024
MAX_EVIDENCE_TOTAL_BYTES = 64 * 1024 * 1024
MAX_EXPORT_BYTES = 64 * 1024 * 1024
MAX_RECORDS = 10_000
DEVELOPER_STATUSES = frozenset({"not_run", "passed", "failed", "blocked"})
USER_CHOICES = MappingProxyType(
    {"符合": "passed", "不符合": "failed", "无法判断": "unknown", "未执行": "not_run"}
)
_SECTIONS = {"deliveries": "D", "developer_gates": "G", "full_v8_coverage": "V"}
_BINDING_FIELDS = {
    "release_configuration",
    "environment",
    "support_combination",
    "window_identity",
    "key_profile",
}
_ENTRY_FIELDS = {
    "revision",
    "recorded_at_utc",
    "kind",
    "item_id",
    "status",
    "choice",
    "user_confirmed",
    "note",
    "failure",
    "evidence",
    "binding_sha256",
    "previous_sha256",
}
_PLAN_FIELDS = {
    "schema_version",
    "kind",
    "plan_id",
    "language",
    "document",
    "ready_for_user_acceptance",
    "user_action_required_now",
    "implementation_claim",
    "governing_sources",
    "scope",
    "current_blockers",
    "current_evidence_boundary",
    "release_configuration",
    "support_matrix",
    "deliveries",
    "developer_gates",
    "full_v8_coverage",
    "planned_metrics",
    "user_preparation",
    "user_cases",
    "recording_contract",
    "control_contract",
    "blocking_problem_contract",
    "privacy_and_feedback",
    "readiness_contract",
    "developer_qualification_status",
    "first_route_acceptance_status",
    "full_v8_acceptance_status",
    "user_acceptance_outcome",
}
_PLAN_OBJECT_SECTIONS = {
    "implementation_claim",
    "scope",
    "current_evidence_boundary",
    "release_configuration",
    "support_matrix",
    "planned_metrics",
    "user_preparation",
    "recording_contract",
    "control_contract",
    "blocking_problem_contract",
    "privacy_and_feedback",
    "readiness_contract",
}
_ROW_FIELDS = {
    "deliveries": {"acceptance_requirement", "artifact_refs"},
    "developer_gates": {"owner", "pass_conditions"},
    "full_v8_coverage": {"chapters", "required_evidence"},
    "user_cases": {
        "required_for_first_route",
        "applicability",
        "user_action",
        "expected_and_pass",
        "automatic_records",
        "blocking_observations",
        "user_observed_result",
        "user_note",
        "actual_attempt_ids",
        "sample_origin_required",
    },
}
_RELEASE_FIELDS = {
    "release_id",
    "source_commit",
    "package_identity",
    "model_identities",
    "content_identities",
    "runtime_identity",
    "support_matrix_revision",
    "protocol_identity",
    "minimum_supported_windows_environment",
    "dependency_preparation_method",
    "installation_permissions",
    "installation_network_requirement",
    "minimum_free_storage",
    "emergency_takeover_shortcut",
    "emergency_exit_instructions",
    "takeover_gate_close_limit_ms",
    "dispatch_stop_limit_ms",
    "owned_key_release_limit_ms",
    "frame_freshness_limit_ms",
    "task_timeout_limits",
    "recovery_attempt_limits",
    "first_route_starting_conditions",
    "rollback_target",
}


class AcceptanceConflict(ValueError):
    """A record was based on a revision that is no longer current."""


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(label + " must be an object with string keys")
    return value


def _text(value: object, label: str, maximum: int, *, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip()):
        raise ValueError("invalid " + label)
    if "\x00" in value:
        raise ValueError("invalid " + label)
    return value


def _digest(value: object, label: str, length: int = 64) -> str:
    if not isinstance(value, str) or re.fullmatch("[0-9a-f]{" + str(length) + "}", value) is None:
        raise ValueError("invalid " + label)
    return value


def _integer(value: object, label: str, maximum: int, *, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid " + label)
    return value


def _encoded(value: object, limit: int, label: str) -> str:
    raw = canonical_json(value)
    if len(raw.encode("utf-8")) > limit:
        raise ValueError(label + " exceeds its byte limit")
    # Reject non-finite numbers and non-JSON values through the existing strict codec.
    strict_json(raw)
    return raw


def _plan(raw: bytes) -> dict[str, Any]:
    plan = _object(strict_json(raw.decode("utf-8")), "acceptance plan")
    if (
        type(plan.get("schema_version")) is not int
        or plan["schema_version"] != 1
        or plan.get("kind") != "user_acceptance_plan"
        or plan.get("plan_id") != "user-acceptance-v1"
    ):
        raise ValueError("only the existing user-acceptance-v1 plan is supported")
    if set(plan) != _PLAN_FIELDS:
        raise ValueError("acceptance plan has missing or extra v1 sections")
    for section in _PLAN_OBJECT_SECTIONS:
        if not _object(plan[section], "plan " + section):
            raise ValueError("acceptance plan has an empty " + section)
    for section in ("governing_sources", "current_blockers"):
        if not isinstance(plan[section], list) or not plan[section]:
            raise ValueError("acceptance plan has an incomplete " + section)
    for section, prefix in {**_SECTIONS, "user_cases": "UA"}.items():
        rows = plan.get(section)
        count = 15 if prefix == "UA" else 10
        expected = [f"{prefix}{index:02d}" for index in range(1, count + 1)]
        if (
            not isinstance(rows, list)
            or any(not isinstance(row, dict) for row in rows)
            or [row.get("id") for row in rows] != expected
        ):
            raise ValueError("acceptance plan has an incomplete " + section + " inventory")
        fields = {"id", "title", "status", "actual_result", "evidence_refs"} | _ROW_FIELDS[section]
        for row in rows:
            if set(row) != fields:
                raise ValueError("acceptance plan has an incomplete " + section + " item")
            _text(row["title"], "plan item title", 500)
    scope = _object(plan.get("scope"), "plan scope")
    contract = _object(plan.get("readiness_contract"), "readiness contract")
    recording = _object(plan.get("recording_contract"), "recording contract")
    if (
        scope.get("default_invitation_scope") != "full_v8"
        or scope.get("developer_may_independently_choose_smaller_invitation_scope") is not False
        or contract.get("default_invitation_requires_complete_agreed_full_v8_scope") is not True
        or contract.get("first_route_internal_pass_alone_permits_invitation") is not False
        or recording.get("allowed_user_choices") != list(USER_CHOICES)
        or recording.get("default_user_choice") != "未执行"
    ):
        raise ValueError("acceptance plan weakens the agreed scope or user-result contract")
    chapters = [chapter for row in plan["full_v8_coverage"] for chapter in row["chapters"]]
    if sorted(chapters) != list(range(1, 23)):
        raise ValueError("acceptance plan must retain all 22 chapters")
    if set(plan["release_configuration"]) != _RELEASE_FIELDS:
        raise ValueError("acceptance plan has an incomplete v1 release_configuration")
    return plan


def _binding(value: object, plan: dict[str, Any]) -> dict[str, Any]:
    binding = _object(value, "acceptance binding")
    if set(binding) != _BINDING_FIELDS:
        raise ValueError("acceptance binding has missing or extra fields")
    release = _object(binding["release_configuration"], "release configuration")
    if set(release) != set(plan["release_configuration"]):
        raise ValueError("binding must preserve every release_configuration field in the plan")
    if release["release_id"] is not None:
        _text(release["release_id"], "release ID", 160)
    if release["source_commit"] is not None:
        _digest(release["source_commit"], "source commit", 40)
    package = release["package_identity"]
    if package is not None:
        package = _object(package, "package identity")
        if set(package) != {"name", "sha256", "bytes"}:
            raise ValueError("package identity requires name, sha256 and bytes")
        _text(package["name"], "package name", 240)
        _digest(package["sha256"], "package SHA256")
        _integer(package["bytes"], "package bytes", 2**53, minimum=1)
    for key in _BINDING_FIELDS - {"release_configuration"}:
        if binding[key] is not None:
            _object(binding[key], key)
    return _object(strict_json(_encoded(binding, MAX_BINDING_BYTES, "binding")), "binding")


def _relative(value: object) -> str:
    name = _text(value, "evidence path", 512)
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or path.as_posix() != name
        or "\\" in name
        or ":" in name
        or any(part in {"", ".", ".."} for part in path.parts)
        or any(ord(character) < 32 for character in name)
    ):
        raise ValueError("evidence requires a canonical relative workspace path")
    return name


def _failure(value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    failure = _object(value, "failure")
    if set(failure) != {"code", "message", "blocking"} or type(failure["blocking"]) is not bool:
        raise ValueError("failure requires code, message and a boolean blocking flag")
    _text(failure["code"], "failure code", 100)
    _text(failure["message"], "failure message", 2048)
    return failure


def _unresolved(value: object) -> bool:
    if value is None or isinstance(value, (dict, list)) and not value:
        return True
    return isinstance(value, str) and value.strip().lower() in {"", "tbd", "unknown", "待定"}


class AcceptanceLedger:
    """A local record store that never grants release readiness.

    ``root`` is both the database workspace and the base for evidence references.
    It is not a directory of arbitrary paths to be executed or uploaded.
    """

    def __init__(self, root: Path, plan_path: Path, *, read_only: bool = False) -> None:
        root, plan_path = Path(root).absolute(), Path(plan_path).absolute()
        if type(read_only) is not bool:
            raise ValueError("read_only must be a boolean")
        if root.is_symlink() or root.exists() and not root.is_dir():
            raise ValueError("acceptance workspace must be a real directory")
        if read_only and not root.is_dir():
            raise ValueError("read-only acceptance workspace must already exist")
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve()
        self._read_only = read_only
        self.plan_path = plan_path
        self._plan_raw = read_regular(plan_path, MAX_PLAN_BYTES, "acceptance plan")
        self._plan = _plan(self._plan_raw)
        self._plan_sha = _sha(self._plan_raw)
        self.database = self.root / "acceptance.sqlite"
        with self._db(write=not read_only) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if read_only:
                if version != 1:
                    raise ValueError("read-only acceptance database requires an existing schema")
                return
            if version not in {0, 1}:
                raise ValueError("unsupported acceptance database version")
            if (
                version == 0
                and db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone()
            ):
                raise ValueError("acceptance database contains unrelated tables")
            db.execute("""CREATE TABLE IF NOT EXISTS acceptance_ledgers (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, plan_raw TEXT NOT NULL,
                plan_sha256 TEXT NOT NULL, binding_json TEXT NOT NULL,
                binding_sha256 TEXT NOT NULL, identity_sha256 TEXT NOT NULL,
                revision INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS acceptance_results (
                ledger_id TEXT NOT NULL REFERENCES acceptance_ledgers(id),
                revision INTEGER NOT NULL, entry_json TEXT NOT NULL, entry_sha256 TEXT NOT NULL,
                PRIMARY KEY(ledger_id, revision))""")
            db.execute("PRAGMA user_version=1")

    @contextmanager
    def _db(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if self._read_only and write:
            raise ValueError("historical acceptance reader cannot write records")
        if self.database.is_symlink() or self.database.exists() and not self.database.is_file():
            raise ValueError("acceptance database must be a regular local file")
        if self._read_only:
            if not self.database.is_file():
                raise ValueError("read-only acceptance database must already exist")
            db = sqlite3.connect(self.database.as_uri() + "?mode=ro", timeout=10, uri=True)
        else:
            db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _check_plan(self) -> None:
        if read_regular(self.plan_path, MAX_PLAN_BYTES, "acceptance plan") != self._plan_raw:
            raise ValueError("acceptance plan changed; use a separate ledger for the new plan")

    def _evidence_bytes(self, name: str) -> bytes:
        name = _relative(name)
        if name.split("/", 1)[0].startswith("acceptance.sqlite"):
            raise ValueError("the mutable ledger database cannot be its own evidence")
        current = self.root
        for component in PurePosixPath(name).parts:
            current = current / component
            if current.is_symlink():
                raise ValueError("evidence cannot traverse a symlink")
        if not current.resolve(strict=True).is_relative_to(self.root):
            raise ValueError("evidence escapes the acceptance workspace")
        return read_regular(current, MAX_EVIDENCE_BYTES, "acceptance evidence")

    def _capture_evidence(self, evidence: Sequence[str]) -> list[dict[str, Any]]:
        if not isinstance(evidence, (list, tuple)) or len(evidence) > 16:
            raise ValueError("evidence must contain at most 16 relative file names")
        records, names, total = [], set(), 0
        for name in evidence:
            name = _relative(name)
            if name.casefold() in names:
                raise ValueError("duplicate or case-colliding evidence path")
            names.add(name.casefold())
            raw = self._evidence_bytes(name)
            total += len(raw)
            if total > MAX_EVIDENCE_TOTAL_BYTES:
                raise ValueError("evidence exceeds the per-record byte budget")
            records.append({"path": name, "sha256": _sha(raw), "bytes": len(raw)})
        return records

    @staticmethod
    def _identity(header: dict[str, Any]) -> str:
        return _sha(
            canonical_json(
                {key: header[key] for key in ("id", "created_at", "plan_sha256", "binding_sha256")}
            ).encode("utf-8")
        )

    def create(self, binding: dict[str, Any] | None = None) -> dict[str, Any]:
        """Create an unexecuted draft; omitted context preserves the plan's unknowns."""
        self._check_plan()
        if binding is None:
            binding = {key: None for key in _BINDING_FIELDS}
            binding["release_configuration"] = self._plan["release_configuration"]
        bound = _binding(binding, self._plan)
        raw = _encoded(bound, MAX_BINDING_BYTES, "binding")
        header: dict[str, Any] = {
            "id": uuid4().hex,
            "created_at": datetime.now(UTC).isoformat(),
            "plan_sha256": self._plan_sha,
            "binding_sha256": _sha(raw.encode("utf-8")),
        }
        header.update(
            {
                "plan_raw": self._plan_raw.decode("utf-8"),
                "binding": bound,
                "identity_sha256": self._identity(header),
                "revision": 0,
            }
        )
        with self._db(write=True) as db:
            db.execute(
                "INSERT INTO acceptance_ledgers VALUES (?,?,?,?,?,?,?,0)",
                (
                    header["id"],
                    header["created_at"],
                    self._plan_raw.decode("utf-8"),
                    self._plan_sha,
                    raw,
                    header["binding_sha256"],
                    header["identity_sha256"],
                ),
            )
            self._check_plan()
        return self._view(header, [])

    def _validate_entry(self, entry: dict[str, Any], binding: dict[str, Any]) -> None:
        if set(entry) != _ENTRY_FIELDS:
            raise ValueError("invalid acceptance history fields")
        _text(entry["recorded_at_utc"], "recorded time", 80)
        _text(entry["note"], "note", 2048, empty=True)
        _failure(entry["failure"])
        kind, status = entry["kind"], entry["status"]
        if not isinstance(status, str) or not isinstance(entry["item_id"], str):
            raise ValueError("acceptance status and item ID must be strings")
        if kind == "developer":
            allowed = {row["id"] for section in _SECTIONS for row in self._plan[section]}
            if (
                status not in DEVELOPER_STATUSES
                or entry["choice"] is not None
                or entry["user_confirmed"] is not False
            ):
                raise ValueError("developer status cannot stand in for a user observation")
        elif kind == "user":
            allowed = {row["id"] for row in self._plan["user_cases"]}
            choice = entry["choice"]
            if (
                not isinstance(choice, str)
                or choice not in USER_CHOICES
                or status != USER_CHOICES[choice]
            ):
                raise ValueError("user result requires one of the four exact Chinese choices")
            if type(entry["user_confirmed"]) is not bool:
                raise ValueError("user_confirmed must be a boolean")
            if status != "not_run":
                if entry["user_confirmed"] is not True:
                    raise ValueError("an executed user result requires explicit user confirmation")
                release = binding["release_configuration"]
                if any(
                    _unresolved(release[key])
                    for key in ("release_id", "source_commit", "package_identity")
                ) or _unresolved(binding["environment"]):
                    raise ValueError(
                        "user results require release, source, package and environment identities"
                    )
        else:
            raise ValueError("unknown acceptance record kind")
        if entry["item_id"] not in allowed:
            raise ValueError("item is not in the plan's corresponding inventory")
        evidence = entry["evidence"]
        if not isinstance(evidence, list) or len(evidence) > 16:
            raise ValueError("invalid acceptance evidence inventory")
        seen = set()
        for item in evidence:
            item = _object(item, "evidence reference")
            if set(item) != {"path", "sha256", "bytes"}:
                raise ValueError("invalid evidence reference fields")
            name = _relative(item["path"])
            if name.casefold() in seen:
                raise ValueError("duplicate evidence reference")
            seen.add(name.casefold())
            _digest(item["sha256"], "evidence SHA256")
            _integer(item["bytes"], "evidence bytes", MAX_EVIDENCE_BYTES)
        if status == "passed" and not evidence:
            raise ValueError("a recorded pass requires local evidence")
        if status == "passed" and entry["failure"] is not None:
            raise ValueError("a passed result cannot simultaneously declare a failure")
        if (
            status in {"failed", "blocked", "unknown"}
            and not entry["note"].strip()
            and entry["failure"] is None
        ):
            raise ValueError("a negative or unknown result requires an explanation")
        if status == "not_run" and (evidence or entry["failure"] is not None):
            raise ValueError("not_run cannot claim executed evidence or a failure")

    def _load(
        self, db: sqlite3.Connection, ledger_id: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        _digest(ledger_id, "ledger ID", 32)
        row = db.execute("SELECT * FROM acceptance_ledgers WHERE id=?", (ledger_id,)).fetchone()
        if row is None:
            raise KeyError(ledger_id)
        header = dict(row)
        if (
            header["plan_raw"] != self._plan_raw.decode("utf-8")
            or header["plan_sha256"] != self._plan_sha
        ):
            raise ValueError("ledger belongs to a different or changed plan")
        binding_raw = _text(header["binding_json"], "binding JSON", MAX_BINDING_BYTES)
        binding = _binding(strict_json(binding_raw), self._plan)
        if (
            _sha(binding_raw.encode("utf-8")) != header["binding_sha256"]
            or self._identity(header) != header["identity_sha256"]
        ):
            raise ValueError("ledger identity or binding was altered")
        revision = _integer(header["revision"], "ledger revision", MAX_RECORDS)
        rows = db.execute(
            "SELECT * FROM acceptance_results WHERE ledger_id=? ORDER BY revision LIMIT ?",
            (ledger_id, MAX_RECORDS + 1),
        ).fetchall()
        if len(rows) != revision:
            raise ValueError("acceptance history was truncated or extended inconsistently")
        history, previous = [], header["identity_sha256"]
        for index, row in enumerate(rows, 1):
            raw = _text(row["entry_json"], "entry JSON", MAX_ENTRY_BYTES)
            entry = _object(strict_json(raw), "acceptance entry")
            if (
                row["revision"] != index
                or entry.get("revision") != index
                or type(entry.get("revision")) is not int
                or _sha(raw.encode("utf-8")) != row["entry_sha256"]
                or entry.get("previous_sha256") != previous
                or entry.get("binding_sha256") != header["binding_sha256"]
            ):
                raise ValueError("acceptance history integrity mismatch")
            self._validate_entry(entry, binding)
            history.append({**entry, "entry_sha256": row["entry_sha256"]})
            previous = row["entry_sha256"]
        header["binding"] = binding
        return header, history

    def _view(self, header: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
        issues: list[dict[str, Any]] = []
        checked: dict[str, tuple[str, int] | None] = {}
        for entry in history:
            for item in entry["evidence"]:
                name = item["path"]
                if name not in checked:
                    try:
                        raw = self._evidence_bytes(name)
                        checked[name] = (_sha(raw), len(raw))
                    except (OSError, ValueError):
                        checked[name] = None
                if checked[name] != (item["sha256"], item["bytes"]):
                    issues.append(
                        {
                            "revision": entry["revision"],
                            **item,
                            "reason": "missing_or_changed_evidence",
                        }
                    )
        bad_revisions = {item["revision"] for item in issues}
        latest = {(entry["kind"], entry["item_id"]): entry for entry in history}

        def records(section: str, kind: str) -> list[dict[str, Any]]:
            result = []
            for item in self._plan[section]:
                entry = latest.get((kind, item["id"]))
                status = entry["status"] if entry is not None else "not_run"
                valid = entry is None or entry["revision"] not in bad_revisions
                result.append(
                    {
                        "id": item["id"],
                        "title": item["title"],
                        "status": status,
                        "effective_status": status if valid else "evidence_unverified",
                        "choice": entry["choice"]
                        if entry is not None
                        else "未执行"
                        if kind == "user"
                        else None,
                        "user_confirmed": entry["user_confirmed"] if entry is not None else False,
                        "latest_revision": entry["revision"] if entry is not None else None,
                        "evidence_verified": valid if entry and entry["evidence"] else None,
                    }
                )
            return result

        developer = {section: records(section, "developer") for section in _SECTIONS}
        users = records("user_cases", "user")
        incomplete = [
            row["id"]
            for rows in developer.values()
            for row in rows
            if row["effective_status"] != "passed"
        ]
        release = header["binding"]["release_configuration"]
        missing = [
            "release_configuration." + key for key, value in release.items() if _unresolved(value)
        ]
        missing += [
            key
            for key in _BINDING_FIELDS - {"release_configuration"}
            if _unresolved(header["binding"][key])
        ]
        return {
            "schema_version": 1,
            "kind": "acceptance_ledger_snapshot",
            "ledger_id": header["id"],
            "created_at_utc": header["created_at"],
            "revision": header["revision"],
            "plan_sha256": self._plan_sha,
            "plan_raw_json": header["plan_raw"],
            "plan_snapshot": strict_json(header["plan_raw"]),
            "binding": header["binding"],
            "binding_sha256": header["binding_sha256"],
            "identity_sha256": header["identity_sha256"],
            "history": history,
            "developer": developer,
            "user_cases": users,
            "evidence_issues": issues,
            "recorded_failures": [
                {
                    "revision": entry["revision"],
                    "item_id": entry["item_id"],
                    "status": entry["status"],
                    "note": entry["note"],
                    "failure": entry["failure"],
                }
                for entry in history
                if entry["status"] in {"failed", "blocked"} or entry["failure"] is not None
            ],
            "readiness": {
                "ready_for_user_acceptance": False,
                "user_action_required_now": False,
                "release_qualification_validated": False,
                "blockers": ["release_qualification_validator_not_implemented"]
                + (["developer_records_incomplete"] if incomplete else [])
                + (["binding_incomplete"] if missing else [])
                + (["evidence_missing_or_changed"] if issues else []),
                "developer_records_complete": not incomplete,
                "incomplete_developer_items": incomplete,
                "unresolved_binding_fields": sorted(missing),
                "default_invitation_scope": "full_v8",
                "recorded_verdicts_are_not_release_qualification": True,
            },
            "ready_for_user_acceptance": False,
            "user_action_required_now": False,
            "evidence_scope": (
                "local_record_and_file_identity_not_authentication_or_release_admission"
            ),
        }

    def get(self, ledger_id: str) -> dict[str, Any]:
        self._check_plan()
        with self._db() as db:
            header, history = self._load(db, ledger_id)
        return self._view(header, history)

    def plan_snapshot(self) -> dict[str, Any]:
        """Return the complete captured plan without creating a ledger or result."""
        self._check_plan()
        return _object(strict_json(self._plan_raw.decode("utf-8")), "acceptance plan")

    def saved_plan_bytes(self, ledger_id: str) -> bytes:
        """Resolve an original plan for an explicit historical reader.

        This does not relax get/record/export's current-plan contract. The caller
        must use a reader bound to these bytes so normal identity and history
        validation still runs before exposing the saved record.
        """
        self._check_plan()
        _digest(ledger_id, "ledger ID", 32)
        with self._db() as db:
            row = db.execute(
                "SELECT plan_raw, plan_sha256 FROM acceptance_ledgers WHERE id=?", (ledger_id,)
            ).fetchone()
        if row is None:
            raise KeyError(ledger_id)
        raw = _text(row["plan_raw"], "saved plan JSON", MAX_PLAN_BYTES).encode("utf-8")
        if len(raw) > MAX_PLAN_BYTES or _sha(raw) != _digest(row["plan_sha256"], "plan SHA256"):
            raise ValueError("saved acceptance plan differs from its identity")
        _plan(raw)
        return raw

    def binding_preview(self, binding: dict[str, Any] | None = None) -> dict[str, Any]:
        """Validate and detach proposed context without manufacturing any record."""
        self._check_plan()
        if binding is None:
            binding = {key: None for key in _BINDING_FIELDS}
            binding["release_configuration"] = self._plan["release_configuration"]
        return _binding(binding, self._plan)

    def list_summaries(self, *, offset: int = 0, limit: int = 25) -> dict[str, Any]:
        """Page saved identities; a summary does not claim history/evidence validation."""
        self._check_plan()
        _integer(offset, "ledger offset", 1_000_000)
        _integer(limit, "ledger page limit", 100, minimum=1)
        with self._db() as db:
            total = db.execute("SELECT COUNT(*) FROM acceptance_ledgers").fetchone()[0]
            rows = db.execute(
                "SELECT id, created_at, revision, plan_sha256, binding_sha256 "
                "FROM acceptance_ledgers ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        summaries = []
        for row in rows:
            summaries.append(
                {
                    "ledger_id": _digest(row["id"], "ledger ID", 32),
                    "created_at_utc": _text(row["created_at"], "created time", 80),
                    "revision": _integer(row["revision"], "ledger revision", MAX_RECORDS),
                    "plan_sha256": _digest(row["plan_sha256"], "plan SHA256"),
                    "binding_sha256": _digest(row["binding_sha256"], "binding SHA256"),
                    "plan_matches_current": row["plan_sha256"] == self._plan_sha,
                    "integrity_checked": False,
                }
            )
        return {
            "ledgers": summaries,
            "pagination": {"offset": offset, "limit": limit, "total": total},
        }

    def read_evidence(self, name: str) -> bytes:
        """Read a bounded workspace file; callers must bind it to a saved reference."""
        return self._evidence_bytes(name)

    @contextmanager
    def locked_snapshot(
        self, ledger_id: str, *, expected_revision: int
    ) -> Iterator[dict[str, Any]]:
        """Reserve writes while publishing output bound to this revision.

        BEGIN IMMEDIATE also excludes concurrent writers in WAL mode, where a
        read transaction alone would let a newer revision commit during export.
        """
        self._check_plan()
        _integer(expected_revision, "expected_revision", MAX_RECORDS)
        with self._db(write=True) as db:
            header, history = self._load(db, ledger_id)
            if header["revision"] != expected_revision:
                raise AcceptanceConflict("acceptance record changed; prepare a new preview")
            yield self._view(header, history)
            self._check_plan()

    def _record(
        self,
        ledger_id: str,
        *,
        kind: str,
        item_id: str,
        status: str,
        choice: str | None,
        user_confirmed: bool,
        evidence: Sequence[str],
        note: str,
        failure: dict[str, Any] | None,
        expected_revision: int,
        expected_evidence: Sequence[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self._check_plan()
        _integer(expected_revision, "expected_revision", MAX_RECORDS)
        with self._db(write=True) as db:
            header, history = self._load(db, ledger_id)
            if header["revision"] != expected_revision:
                raise AcceptanceConflict("acceptance record changed; reload the current revision")
            if expected_revision == MAX_RECORDS:
                raise ValueError("acceptance history exceeds the record budget")
            entry = {
                "revision": expected_revision + 1,
                "recorded_at_utc": datetime.now(UTC).isoformat(),
                "kind": kind,
                "item_id": item_id,
                "status": status,
                "choice": choice,
                "user_confirmed": user_confirmed,
                "note": note,
                "failure": failure,
                "evidence": self._capture_evidence(evidence),
                "binding_sha256": header["binding_sha256"],
                "previous_sha256": history[-1]["entry_sha256"]
                if history
                else header["identity_sha256"],
            }
            if expected_evidence is not None and entry["evidence"] != list(expected_evidence):
                raise AcceptanceConflict("selected acceptance evidence changed; review it again")
            self._validate_entry(entry, header["binding"])
            raw = _encoded(entry, MAX_ENTRY_BYTES, "acceptance record")
            db.execute(
                "INSERT INTO acceptance_results VALUES (?,?,?,?)",
                (
                    ledger_id,
                    entry["revision"],
                    raw,
                    _sha(raw.encode("utf-8")),
                ),
            )
            db.execute(
                "UPDATE acceptance_ledgers SET revision=? WHERE id=? AND revision=?",
                (
                    entry["revision"],
                    ledger_id,
                    expected_revision,
                ),
            )
            self._check_plan()
            header["revision"] = entry["revision"]
            committed = _object(strict_json(raw), "committed entry")
            history.append({**committed, "entry_sha256": _sha(raw.encode("utf-8"))})
        return self._view(header, history)

    def record_developer_result(
        self,
        ledger_id: str,
        item_id: str,
        status: str,
        *,
        expected_revision: int,
        evidence: Sequence[str] = (),
        note: str = "",
        failure: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record a D/G/V assessment, never a user confirmation or verified admission."""
        return self._record(
            ledger_id,
            kind="developer",
            item_id=item_id,
            status=status,
            choice=None,
            user_confirmed=False,
            evidence=evidence,
            note=note,
            failure=failure,
            expected_revision=expected_revision,
        )

    def record_user_result(
        self,
        ledger_id: str,
        case_id: str,
        choice: str,
        *,
        user_confirmed: bool,
        expected_revision: int,
        evidence: Sequence[str] = (),
        note: str = "",
        failure: dict[str, Any] | None = None,
        expected_evidence: Sequence[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Require explicit user input; no job/CI result is mapped to a user verdict."""
        if not isinstance(choice, str) or choice not in USER_CHOICES:
            raise ValueError("user choice must be 符合, 不符合, 无法判断 or 未执行")
        return self._record(
            ledger_id,
            kind="user",
            item_id=case_id,
            status=USER_CHOICES[choice],
            choice=choice,
            user_confirmed=user_confirmed,
            evidence=evidence,
            note=note,
            failure=failure,
            expected_revision=expected_revision,
            expected_evidence=expected_evidence,
        )

    def export(
        self, ledger_id: str, output: Path, *, expected_revision: int | None = None
    ) -> dict[str, Any]:
        """Atomically create a local JSON snapshot; no evidence bytes or upload included."""
        snapshot = self.get(ledger_id)
        if expected_revision is not None:
            _integer(expected_revision, "expected_revision", MAX_RECORDS)
            if snapshot["revision"] != expected_revision:
                raise AcceptanceConflict("acceptance record changed; reload before export")
        if snapshot["evidence_issues"]:
            raise ValueError("cannot export verified records with missing or changed evidence")
        output = Path(output).absolute()
        if any(path.is_symlink() for path in (output, *output.parents)):
            raise ValueError("acceptance export cannot traverse a symlink")
        body = {
            "schema_version": 1,
            "kind": "acceptance_ledger_export",
            "ledger": snapshot,
            "ledger_sha256": _sha(canonical_json(snapshot).encode("utf-8")),
            "export_scope": "records_and_evidence_manifest_only",
            "evidence_bytes_included": False,
            "external_upload": False,
            "ready_for_user_acceptance": False,
        }
        raw = (_encoded(body, MAX_EXPORT_BYTES - 1, "acceptance export") + "\n").encode("utf-8")
        publish_new(output, raw, MAX_EXPORT_BYTES, "acceptance ledger export")
        return {
            "path": str(output),
            "sha256": _sha(raw),
            "bytes": len(raw),
            "ledger_id": ledger_id,
            "revision": snapshot["revision"],
            "evidence_bytes_included": False,
            "ready_for_user_acceptance": False,
        }
