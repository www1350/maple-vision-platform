"""D07 reports and causally scoped UA12 server operations, never user passes.

The acceptance journal commits before calling the independent practice producer.
Only an existing producer outbox can resolve an interrupted request. Reads never
replay actions. Private commands stay in the local database; public evidence is
an allowlisted projection of actual operation/output identities.
"""

from __future__ import annotations

import hashlib
import sqlite3
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from .acceptance_ledger import (
    MAX_ENTRY_BYTES,
    MAX_RECORDS,
    OBSERVATION_CHOICES,
    OBSERVATION_SCOPE,
    AcceptanceConflict,
    _digest,
    _integer,
    _object,
    _text,
)
from .acceptance_workbench import AcceptanceWorkbench
from .catalog import canonical_json, strict_json
from .feedback_bundle import _directories, _mkdir, _read
from .feedback_practice_workbench import FeedbackPracticeWorkbench, _operation_command
from .local_files import publish_new

MAX_CASE_SESSIONS = 128
MAX_CASE_OPERATIONS = 32
MAX_CASE_EVENTS = 128
MAX_CASE_EVIDENCE_BYTES = 1 << 20
_ADAPTER = "feedback_practice_v1"
_ACTIONS = {"start", "preview", "export", "download"}
_ERRORS = {
    "operation_incomplete",
    "operation_conflict",
    "operation_not_found",
    "operation_invalid",
    "operation_io_error",
    "operation_storage_error",
    "operation_failed",
}
_OUTBOX_ERRORS = {"operation_outbox_missing", "operation_outbox_unverified"}
_EVENT_TYPES = {
    "start": "practice_created",
    "preview": "preview_created",
    "export": "export_created",
    "download": "download_response_prepared",
}


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(value: object, maximum: int = MAX_ENTRY_BYTES) -> str:
    raw = canonical_json(value)
    if len(raw.encode("utf-8")) > maximum:
        raise ValueError("acceptance case record exceeds its byte limit")
    strict_json(raw)
    return raw


def _safe_evidence(value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    item = _object(value, "case producer evidence")
    if (
        set(item)
        != {
            "scope",
            "action",
            "example_id",
            "source_manifest_sha256",
            "capture_sha256",
            "sources",
            "preview",
            "export",
            "is_execution_attempt",
            "real_client_result",
            "ready_for_user_acceptance",
        }
        or item["scope"] != "self_authored_feedback_practice_operation"
        or item["example_id"] != "target-wait-v1"
        or item["action"] not in _ACTIONS
    ):
        raise ValueError("invalid case producer evidence fields")
    if any(
        item[key] is not False
        for key in ("is_execution_attempt", "real_client_result", "ready_for_user_acceptance")
    ):
        raise ValueError("practice operation cannot claim execution or readiness")
    for key in ("source_manifest_sha256", "capture_sha256"):
        _digest(item[key], key)
    if not isinstance(item["sources"], list) or not 1 <= len(item["sources"]) <= 4:
        raise ValueError("invalid case source inventory")
    for source in item["sources"]:
        if (
            not isinstance(source, dict)
            or set(source) != {"asset_id", "source_id", "sha256", "bytes"}
            or source["asset_id"] not in {"start-frame", "wait-frame", "events", "diagnostic"}
        ):
            raise ValueError("invalid case source fields")
        _digest(source["source_id"], "source ID")
        _digest(source["sha256"], "source SHA")
        _integer(source["bytes"], "source bytes", 64 << 20)
    preview = item["preview"]
    if preview is not None:
        if not isinstance(preview, dict) or set(preview) != {
            "preview_id",
            "preview_sha256",
            "files",
        }:
            raise ValueError("invalid case preview fields")
        _digest(preview["preview_id"], "preview ID", 32)
        _digest(preview["preview_sha256"], "preview SHA")
        if not isinstance(preview["files"], list) or not 1 <= len(preview["files"]) <= 4:
            raise ValueError("invalid case preview file inventory")
        for file in preview["files"]:
            if (
                not isinstance(file, dict)
                or set(file) != {"file_id", "source_id", "sha256", "bytes"}
                or file["file_id"] not in {f"file-{number:04d}" for number in range(1, 5)}
            ):
                raise ValueError("invalid case preview file fields")
            _digest(file["source_id"], "preview source")
            _digest(file["sha256"], "preview file SHA")
            _integer(file["bytes"], "preview bytes", 64 << 20)
    exported = item["export"]
    if exported is not None:
        if not isinstance(exported, dict) or set(exported) != {
            "export_id",
            "sha256",
            "bytes",
            "manifest_sha256",
        }:
            raise ValueError("invalid case export fields")
        _digest(exported["export_id"], "export ID", 32)
        _digest(exported["sha256"], "export SHA")
        _digest(exported["manifest_sha256"], "export manifest SHA")
        _integer(exported["bytes"], "export bytes", 64 << 20)
    return _object(strict_json(_json(item)), "case producer evidence")


def _receipt(value: object, operation_id: str, command: dict[str, Any]) -> dict[str, Any]:
    item = _object(value, "case producer receipt")
    if set(item) != {
        "schema_version",
        "operation_id",
        "command_sha256",
        "state",
        "practice_id",
        "result",
        "evidence",
        "error_code",
        "receipt_sha256",
    }:
        raise ValueError("invalid producer receipt fields")
    if (
        type(item["schema_version"]) is not int
        or item["schema_version"] != 1
        or item["operation_id"] != operation_id
        or item["command_sha256"] != _sha(_json(command).encode())
        or item["state"] not in {"completed", "failed", "unknown"}
        or item["receipt_sha256"]
        != _sha(_json({key: val for key, val in item.items() if key != "receipt_sha256"}).encode())
    ):
        raise AcceptanceConflict("producer receipt identity changed")
    if item["practice_id"] is not None:
        _digest(item["practice_id"], "practice ID", 32)
    if item["state"] == "completed":
        if (
            item["error_code"] is not None
            or not isinstance(item["result"], dict)
            or item["evidence"] is None
        ):
            raise ValueError("completed operation needs actual result evidence")
        _safe_evidence(item["evidence"])
        if (
            item["evidence"]["action"] != command["action"]
            or item["practice_id"] is None
            or command["action"] != "start"
            and item["practice_id"] != command["practice_id"]
        ):
            raise AcceptanceConflict("producer receipt belongs to a different operation")
    elif (
        item["result"] is not None
        or item["evidence"] is not None
        or item["error_code"] not in _ERRORS
    ):
        raise ValueError("uncompleted operation cannot claim output evidence")
    if item["state"] == "unknown" and item["error_code"] != "operation_incomplete":
        raise ValueError("unknown operation must preserve incomplete status")
    return _object(strict_json(_json(item)), "case producer receipt")


def _load_case(db: sqlite3.Connection, ledger_id: str, identity: str) -> dict[str, Any]:
    _digest(ledger_id, "ledger ID", 32)
    _digest(identity, "case session ID", 32)
    row = db.execute(
        "SELECT * FROM acceptance_case_sessions WHERE id=? AND ledger_id=?", (identity, ledger_id)
    ).fetchone()
    if row is None:
        raise KeyError("unknown acceptance case session")
    raw = _text(row["header_json"], "case header", MAX_ENTRY_BYTES)
    header = _object(strict_json(raw), "case header")
    keys = {
        "schema_version",
        "case_session_id",
        "ledger_id",
        "case_id",
        "request_id",
        "ledger_revision_at_start",
        "plan_sha256",
        "binding_sha256",
        "ledger_identity_sha256",
        "recorded_at_utc",
        "adapter",
    }
    if (
        set(header) != keys
        or type(header["schema_version"]) is not int
        or header["schema_version"] != 1
        or header["case_session_id"] != identity
        or header["ledger_id"] != ledger_id
        or header["case_id"] != "UA12"
        or row["case_id"] != "UA12"
        or header["adapter"] != _ADAPTER
        or _sha(raw.encode()) != row["header_sha256"]
        or header["request_id"] != row["request_id"]
    ):
        raise AcceptanceConflict("case session header changed")
    for key in ("plan_sha256", "binding_sha256", "ledger_identity_sha256"):
        _digest(header[key], key)
    _digest(header["request_id"], "case request ID", 32)
    _integer(header["ledger_revision_at_start"], "case ledger revision", MAX_RECORDS)
    _text(header["recorded_at_utc"], "case timestamp", 80)
    bound = db.execute(
        "SELECT plan_sha256,binding_sha256,identity_sha256 FROM acceptance_ledgers WHERE id=?",
        (ledger_id,),
    ).fetchone()
    if bound is None or canonical_json(list(bound)) != canonical_json(
        [header["plan_sha256"], header["binding_sha256"], header["ledger_identity_sha256"]]
    ):
        raise AcceptanceConflict("case session belongs to different ledger facts")
    revision = _integer(row["revision"], "case revision", MAX_CASE_EVENTS)
    event_rows = db.execute(
        "SELECT * FROM acceptance_case_events WHERE case_session_id=? ORDER BY revision LIMIT ?",
        (identity, MAX_CASE_EVENTS + 1),
    ).fetchall()
    if len(event_rows) != revision:
        raise AcceptanceConflict("case event history is incomplete")
    events, previous = [], row["header_sha256"]
    for number, event_row in enumerate(event_rows, 1):
        event_raw = _text(event_row["event_json"], "case event", MAX_ENTRY_BYTES)
        event = _object(strict_json(event_raw), "case event")
        if set(event) != {
            "revision",
            "event_type",
            "operation_id",
            "action",
            "state",
            "command_sha256",
            "practice_id",
            "receipt_sha256",
            "error_code",
            "evidence",
            "recorded_at_utc",
            "previous_sha256",
        }:
            raise AcceptanceConflict("case event fields changed")
        if (
            type(event["revision"]) is not int
            or event["revision"] != number
            or event_row["revision"] != number
            or event["previous_sha256"] != previous
            or _sha(event_raw.encode()) != event_row["event_sha256"]
            or event["action"] not in _ACTIONS
            or event["state"] not in {"requested", "completed", "failed", "unknown"}
        ):
            raise AcceptanceConflict("case event identity changed")
        _digest(event["operation_id"], "operation ID", 32)
        _digest(event["command_sha256"], "command SHA")
        _text(event["recorded_at_utc"], "event time", 80)
        if event["receipt_sha256"] is not None:
            _digest(event["receipt_sha256"], "receipt SHA")
        if event["practice_id"] is not None:
            _digest(event["practice_id"], "practice ID", 32)
        expected_type = (
            _EVENT_TYPES[event["action"]]
            if event["state"] == "completed"
            else "operation_" + event["state"]
        )
        if event["event_type"] != expected_type:
            raise AcceptanceConflict("case event meaning changed")
        if event["state"] == "completed":
            if (
                event["error_code"] is not None
                or event["evidence"] is None
                or event["receipt_sha256"] is None
            ):
                raise AcceptanceConflict("case completion evidence is missing")
            _safe_evidence(event["evidence"])
        elif event["evidence"] is not None or (
            event["error_code"] is not None and event["error_code"] not in _ERRORS | _OUTBOX_ERRORS
        ):
            raise AcceptanceConflict("incomplete case operation claims evidence")
        events.append({**event, "event_sha256": event_row["event_sha256"]})
        previous = event_row["event_sha256"]
    if previous != row["head_sha256"]:
        raise AcceptanceConflict("case history head changed")
    operations = []
    op_rows = db.execute(
        "SELECT * FROM acceptance_case_operations WHERE case_session_id=? "
        "ORDER BY requested_revision LIMIT ?",
        (identity, MAX_CASE_OPERATIONS + 1),
    ).fetchall()
    if len(op_rows) > MAX_CASE_OPERATIONS:
        raise AcceptanceConflict("case operation budget exceeded")
    for operation in op_rows:
        operation = dict(operation)
        _digest(operation["operation_id"], "operation ID", 32)
        _digest(operation["request_id"], "request ID", 32)
        command_raw = _text(operation["command_json"], "private case command", MAX_ENTRY_BYTES)
        command = _object(strict_json(command_raw), "private case command")
        _, canonical_command = _operation_command(command)
        if (
            set(command) != {"action", "practice_id", "payload"}
            or command["action"] != operation["action"]
            or canonical_command != command_raw.encode("utf-8")
            or _sha(command_raw.encode()) != operation["command_sha256"]
        ):
            raise AcceptanceConflict("private case command changed")
        matching = [event for event in events if event["operation_id"] == operation["operation_id"]]
        if (
            not matching
            or matching[0]["state"] != "requested"
            or matching[0]["revision"] != operation["requested_revision"]
            or any(
                event["command_sha256"] != operation["command_sha256"]
                or event["action"] != operation["action"]
                for event in matching
            )
        ):
            raise AcceptanceConflict("case operation/event relationship changed")
        if any(
            current["state"] == "requested" or previous_event["state"] in {"completed", "failed"}
            for previous_event, current in zip(matching, matching[1:])
        ):
            raise AcceptanceConflict("case operation state history changed")
        receipt = (
            None
            if operation["receipt_json"] is None
            else _receipt(
                strict_json(_text(operation["receipt_json"], "producer receipt", MAX_ENTRY_BYTES)),
                operation["operation_id"],
                command,
            )
        )
        if receipt is not None and (
            matching[-1]["state"] != receipt["state"]
            or matching[-1]["receipt_sha256"] != receipt["receipt_sha256"]
            or canonical_json(matching[-1]["evidence"])
            != canonical_json(_safe_evidence(receipt["evidence"]))
        ):
            raise AcceptanceConflict("case journal disagrees with producer receipt")
        if receipt is None and matching[-1]["state"] not in {"requested", "unknown"}:
            raise AcceptanceConflict("case operation receipt is missing")
        operations.append(
            {
                **operation,
                "command": command,
                "receipt": receipt,
                "state": matching[-1]["state"],
                "error_code": matching[-1]["error_code"],
            }
        )
    if {event["operation_id"] for event in events} != {
        operation["operation_id"] for operation in operations
    }:
        raise AcceptanceConflict("case journal has an orphan event")
    return {
        "header": header,
        "header_sha256": row["header_sha256"],
        "revision": revision,
        "head_sha256": previous,
        "events": events,
        "operations": operations,
    }


def _association(events: list[dict[str, Any]]) -> str:
    if not events:
        return "observation_only"
    latest = {event["operation_id"]: event for event in events}
    if any(event["state"] != "completed" for event in latest.values()):
        return "partial"
    starts = {event["practice_id"] for event in latest.values() if event["action"] == "start"}
    previews = {
        (event["practice_id"], event["evidence"]["preview"]["preview_id"])
        for event in latest.values()
        if event["action"] == "preview" and event["evidence"]["preview"]
    }
    exports = {
        (event["practice_id"], event["evidence"]["export"]["export_id"])
        for event in latest.values()
        if event["action"] == "export"
        and event["evidence"]["export"]
        and event["evidence"]["preview"]
        and (event["practice_id"], event["evidence"]["preview"]["preview_id"]) in previews
    }
    complete = any(
        event["action"] == "download"
        and event["practice_id"] in starts
        and event["evidence"]["export"]
        and (event["practice_id"], event["evidence"]["export"]["export_id"]) in exports
        for event in latest.values()
    )
    return "linked" if complete else "partial"


def stored_case_snapshot(
    db: sqlite3.Connection, ledger_id: str, case_session_id: str, revision: int
) -> dict[str, Any]:
    case = _load_case(db, ledger_id, case_session_id)
    _integer(revision, "case revision", case["revision"])
    events = case["events"][:revision]
    return {
        "case_session_id": case_session_id,
        "case_id": case["header"]["case_id"],
        "case_revision": revision,
        "case_head_sha256": events[-1]["event_sha256"] if events else case["header_sha256"],
        "association_status": _association(events),
    }


class AcceptanceObservations:
    def __init__(self, acceptance: AcceptanceWorkbench, practice: FeedbackPracticeWorkbench):
        self.acceptance = acceptance
        self.ledger = acceptance.ledger
        self.practice = practice
        self.ledger.case_evidence_verifier = self.verify_case_snapshot

    def _capability(self, ledger_id: str) -> dict[str, Any]:
        detail = self.acceptance.get(ledger_id)
        if not detail["submission"]["can_record_observation"]:
            raise AcceptanceConflict("当前计划、绑定或存储格式不允许记录新的本地观察。")
        return _object(detail["ledger"], "acceptance snapshot")

    def _read(self, ledger_id: str, identity: str) -> dict[str, Any]:
        reader = self.acceptance._reader(ledger_id)
        with reader._db() as db:
            reader._load(db, ledger_id)
            return _load_case(db, ledger_id, identity)

    def _event(
        self,
        db: sqlite3.Connection,
        case: dict[str, Any],
        operation: dict[str, Any],
        receipt: dict[str, Any] | None,
        *,
        requested: bool = False,
        outbox_error: str = "operation_outbox_missing",
    ) -> None:
        revision = case["revision"] + 1
        if revision > MAX_CASE_EVENTS:
            raise ValueError("case event storage is full")
        state = "requested" if requested else "unknown" if receipt is None else receipt["state"]
        event = {
            "revision": revision,
            "event_type": _EVENT_TYPES[operation["action"]]
            if state == "completed"
            else "operation_" + state,
            "operation_id": operation["operation_id"],
            "action": operation["action"],
            "state": state,
            "command_sha256": operation["command_sha256"],
            "practice_id": receipt["practice_id"]
            if receipt
            else operation["command"]["practice_id"],
            "receipt_sha256": receipt["receipt_sha256"] if receipt else None,
            "error_code": None
            if requested
            else outbox_error
            if receipt is None
            else receipt["error_code"],
            "evidence": _safe_evidence(receipt["evidence"]) if receipt else None,
            "recorded_at_utc": datetime.now(UTC).isoformat(),
            "previous_sha256": case["head_sha256"],
        }
        raw = _json(event)
        digest = _sha(raw.encode())
        db.execute(
            "INSERT INTO acceptance_case_events VALUES (?,?,?,?)",
            (case["header"]["case_session_id"], revision, raw, digest),
        )
        db.execute(
            "UPDATE acceptance_case_sessions SET revision=?,head_sha256=? WHERE id=?",
            (revision, digest, case["header"]["case_session_id"]),
        )

    def _complete(
        self,
        ledger_id: str,
        identity: str,
        operation_id: str,
        receipt: dict[str, Any] | None,
        *,
        outbox_error: str = "operation_outbox_missing",
    ) -> None:
        if outbox_error not in _OUTBOX_ERRORS:
            raise ValueError("invalid local outbox verification status")
        with self.ledger._db(write=True) as db:
            case = _load_case(db, ledger_id, identity)
            operation = next(
                row for row in case["operations"] if row["operation_id"] == operation_id
            )
            if receipt is not None:
                receipt = _receipt(receipt, operation_id, operation["command"])
            if operation["state"] in {"completed", "failed"}:
                if canonical_json(operation["receipt"]) != canonical_json(receipt):
                    raise AcceptanceConflict("terminal producer receipt changed")
                return
            if (
                operation["state"] == "unknown"
                and canonical_json(operation["receipt"]) == canonical_json(receipt)
                and (receipt is not None or operation["error_code"] == outbox_error)
            ):
                return
            self._event(db, case, operation, receipt, outbox_error=outbox_error)
            db.execute(
                "UPDATE acceptance_case_operations SET receipt_json=? WHERE operation_id=?",
                (None if receipt is None else _json(receipt), operation_id),
            )

    def _reconcile(self, ledger_id: str, identity: str) -> None:
        if self.ledger.storage_schema_version != 2 or self.ledger._read_only:
            return
        # A read of an old plan/binding is historical. Even passive outbox
        # reconciliation would append to that case's journal, so leave it intact.
        if not self.acceptance.get(ledger_id)["submission"]["can_record_observation"]:
            return
        case = self._read(ledger_id, identity)
        for operation in case["operations"]:
            if operation["state"] in {"requested", "unknown"}:
                try:
                    receipt = self.practice.operation_receipt(
                        operation["operation_id"], operation["command"]
                    )
                except (OSError, ValueError, KeyError, sqlite3.Error):
                    # The acceptance chain/private command were checked before
                    # this call. An unverifiable producer artifact cannot be
                    # promoted to completion or stop a user's problem report.
                    self._complete(
                        ledger_id,
                        identity,
                        operation["operation_id"],
                        None,
                        outbox_error="operation_outbox_unverified",
                    )
                    continue
                self._complete(ledger_id, identity, operation["operation_id"], receipt)

    def _integrity(self, case: dict[str, Any], through: int | None = None) -> bool:
        events = case["events"] if through is None else case["events"][:through]
        latest = {event["operation_id"]: event for event in events}
        for operation in case["operations"]:
            event = latest.get(operation["operation_id"])
            if event is not None and event["error_code"] == "operation_outbox_unverified":
                return False
            if event is None or event["state"] in {"requested", "unknown"}:
                continue
            try:
                receipt = self.practice.operation_receipt(
                    operation["operation_id"], operation["command"]
                )
                if receipt is None:
                    return False
                checked = _receipt(receipt, operation["operation_id"], operation["command"])
                if checked["receipt_sha256"] != event["receipt_sha256"] or canonical_json(
                    _safe_evidence(checked["evidence"])
                ) != canonical_json(event["evidence"]):
                    return False
            except (OSError, ValueError, KeyError, sqlite3.Error):
                return False
        return True

    def verify_case_snapshot(self, ledger_id: str, snapshot: dict[str, Any]) -> bool:
        # Raw reads only: never enter workbench.get/ledger._view recursively.
        with self.ledger._db() as db:
            case = _load_case(db, ledger_id, snapshot["case_session_id"])
            expected = stored_case_snapshot(
                db, ledger_id, snapshot["case_session_id"], snapshot["case_revision"]
            )
        return canonical_json(expected) == canonical_json(snapshot) and self._integrity(
            case, snapshot["case_revision"]
        )

    def _dto(self, case: dict[str, Any]) -> dict[str, Any]:
        header = case["header"]
        starts = [
            operation["receipt"]["practice_id"]
            for operation in case["operations"]
            if operation["action"] == "start" and operation["state"] == "completed"
        ]
        if len(starts) > 1:
            raise AcceptanceConflict("case has more than one practice origin")
        verified = self._integrity(case)
        return {
            **deepcopy(header),
            "revision": case["revision"],
            "head_sha256": case["head_sha256"],
            "state": "attention_required"
            if not verified
            or any(op["state"] in {"failed", "unknown"} for op in case["operations"])
            else "open",
            "practice_id": starts[0] if starts else None,
            "events": deepcopy(case["events"]),
            "operations": [
                {
                    "operation_id": op["operation_id"],
                    "request_id": op["request_id"],
                    "action": op["action"],
                    "state": op["state"],
                    "requested_revision": op["requested_revision"],
                    "command_sha256": op["command_sha256"],
                    "receipt_sha256": op["receipt"]["receipt_sha256"] if op["receipt"] else None,
                    "error_code": op["error_code"],
                }
                for op in case["operations"]
            ],
            "association_status": _association(case["events"]) if verified else "partial",
            "evidence_status": "verified" if verified else "unverified",
            "observation_scope": OBSERVATION_SCOPE,
            "is_execution_attempt": False,
            "attempt_denominator_contribution": 0,
            "ready_for_user_acceptance": False,
        }

    def create_case(
        self, ledger_id: str, *, case_id: str, expected_revision: int, request_id: str
    ) -> dict[str, Any]:
        _digest(request_id, "case request ID", 32)
        _integer(expected_revision, "ledger revision", MAX_RECORDS)
        if case_id != "UA12":
            raise ValueError("automatic evidence adapter is not implemented for this case")
        snapshot = self._capability(ledger_id)
        with self.ledger._db(write=True) as db:
            existing = db.execute(
                "SELECT id FROM acceptance_case_sessions WHERE ledger_id=? AND request_id=?",
                (ledger_id, request_id),
            ).fetchone()
            if existing:
                case = _load_case(db, ledger_id, existing["id"])
                if (
                    case["header"]["ledger_revision_at_start"] != expected_revision
                    or case["header"]["case_id"] != case_id
                ):
                    raise AcceptanceConflict(
                        "case creation request was reused with different parameters"
                    )
                identity = existing["id"]
            else:
                header, _ = self.ledger._load(db, ledger_id)
                if (
                    header["revision"] != expected_revision
                    or snapshot["revision"] != expected_revision
                ):
                    raise AcceptanceConflict("ledger changed before case creation")
                if (
                    db.execute(
                        "SELECT COUNT(*) FROM acceptance_case_sessions WHERE ledger_id=?",
                        (ledger_id,),
                    ).fetchone()[0]
                    >= MAX_CASE_SESSIONS
                ):
                    raise ValueError("acceptance case session storage is full")
                identity = uuid4().hex
                case_header = {
                    "schema_version": 1,
                    "case_session_id": identity,
                    "ledger_id": ledger_id,
                    "case_id": case_id,
                    "request_id": request_id,
                    "ledger_revision_at_start": expected_revision,
                    "plan_sha256": header["plan_sha256"],
                    "binding_sha256": header["binding_sha256"],
                    "ledger_identity_sha256": header["identity_sha256"],
                    "recorded_at_utc": datetime.now(UTC).isoformat(),
                    "adapter": _ADAPTER,
                }
                raw = _json(case_header)
                digest = _sha(raw.encode())
                db.execute(
                    "INSERT INTO acceptance_case_sessions VALUES (?,?,?,?,?,?,0,?)",
                    (identity, ledger_id, case_id, request_id, raw, digest, digest),
                )
        return self.get_case(ledger_id, identity)

    def get_case(self, ledger_id: str, case_session_id: str) -> dict[str, Any]:
        self._reconcile(ledger_id, case_session_id)
        return self._dto(self._read(ledger_id, case_session_id))

    def list_cases(self, ledger_id: str, case_id: str | None = None) -> dict[str, Any]:
        self.acceptance._reader(ledger_id).get(ledger_id)
        if case_id is not None and case_id not in {
            row["id"] for row in self.ledger.plan_snapshot()["user_cases"]
        }:
            raise ValueError("unknown acceptance case")
        if self.ledger.storage_schema_version != 2:
            return {
                "case_sessions": [],
                "observation_scope": OBSERVATION_SCOPE,
                "ready_for_user_acceptance": False,
            }
        with self.ledger._db() as db:
            identities = [
                row[0]
                for row in db.execute(
                    "SELECT id FROM acceptance_case_sessions WHERE ledger_id=? "
                    "AND (? IS NULL OR case_id=?) ORDER BY rowid LIMIT ?",
                    (ledger_id, case_id, case_id, MAX_CASE_SESSIONS + 1),
                )
            ]
        for identity in identities:
            self._reconcile(ledger_id, identity)
        with self.ledger._db() as db:
            rows = db.execute(
                "SELECT id FROM acceptance_case_sessions WHERE ledger_id=? "
                "AND (? IS NULL OR case_id=?) ORDER BY rowid LIMIT ?",
                (ledger_id, case_id, case_id, MAX_CASE_SESSIONS + 1),
            ).fetchall()
            if len(rows) > MAX_CASE_SESSIONS:
                raise ValueError("case catalog exceeds its limit")
            cases = [_load_case(db, ledger_id, row[0]) for row in rows]
        return {
            "case_sessions": [self._dto(case) for case in cases],
            "observation_scope": OBSERVATION_SCOPE,
            "ready_for_user_acceptance": False,
        }

    def _owned(self, case: dict[str, Any], action: str, identity: str) -> dict[str, Any]:
        key = "preview_id" if action == "preview" else "export_id"
        for operation in case["operations"]:
            if (
                operation["action"] == action
                and operation["state"] == "completed"
                and operation["receipt"]["result"].get(key) == identity
            ):
                return _object(operation["receipt"]["result"], "owned case artifact")
        raise AcceptanceConflict("artifact is not from a completed operation in this case session")

    def _practice_id(self, case: dict[str, Any]) -> str:
        starts = [
            op["receipt"]["practice_id"]
            for op in case["operations"]
            if op["action"] == "start" and op["state"] == "completed"
        ]
        if len(starts) != 1:
            raise AcceptanceConflict("case has no unambiguous completed practice creation")
        return str(starts[0])

    def _perform(
        self,
        ledger_id: str,
        case_session_id: str,
        *,
        action: str,
        request_id: str,
        expected_case_revision: int,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if action not in _ACTIONS:
            raise ValueError("unknown case operation")
        _digest(request_id, "operation request ID", 32)
        _integer(expected_case_revision, "case revision", MAX_CASE_EVENTS)
        self._capability(ledger_id)
        self._reconcile(ledger_id, case_session_id)
        case = self._read(ledger_id, case_session_id)
        if action != "download" and not self._integrity(case):
            raise AcceptanceConflict("case producer evidence is unavailable or changed")
        practice_id = None if action == "start" else self._practice_id(case)
        command = {
            "action": action,
            "practice_id": practice_id,
            "payload": deepcopy(_object(payload, "case operation payload")),
        }
        command, raw_command = _operation_command(command)
        command_raw = raw_command.decode("utf-8")
        command_sha = _sha(command_raw.encode())
        if action == "start":
            if (
                set(payload) != {"example_id", "confirmed"}
                or payload["example_id"] != "target-wait-v1"
                or payload["confirmed"] is not True
            ):
                raise ValueError("explicit fixed practice selection is required")
        elif action == "preview":
            if set(payload) != {"selections"} or not isinstance(payload["selections"], list):
                raise ValueError("invalid case preview selection")
        elif action == "export":
            if (
                set(payload) != {"preview_id", "expected_preview_sha256", "confirmed"}
                or payload["confirmed"] is not True
            ):
                raise ValueError("explicit frozen preview confirmation is required")
            preview = self._owned(case, "preview", payload["preview_id"])
            if preview["preview_sha256"] != payload["expected_preview_sha256"]:
                raise AcceptanceConflict("case preview confirmation is stale")
        elif set(payload) != {"export_id"}:
            raise ValueError("invalid case download")
        else:
            self._owned(case, "export", payload["export_id"])
        fresh = False
        with self.ledger._db(write=True) as db:
            current = _load_case(db, ledger_id, case_session_id)
            existing = next(
                (op for op in current["operations"] if op["request_id"] == request_id), None
            )
            if existing is not None:
                if existing["command_json"] != command_raw:
                    raise AcceptanceConflict("case request was reused with different parameters")
                operation_id = existing["operation_id"]
            else:
                if current["revision"] != expected_case_revision:
                    raise AcceptanceConflict("case history changed; inspect it before confirming")
                if len(current["operations"]) >= MAX_CASE_OPERATIONS:
                    raise ValueError("case operation storage is full")
                if action == "start" and any(
                    op["action"] == "start" for op in current["operations"]
                ):
                    raise AcceptanceConflict(
                        "create a new case after an interrupted start; do not replay it"
                    )
                operation_id = _sha(
                    ("case-operation-v1\0" + case_session_id + "\0" + request_id).encode()
                )[:32]
                operation = {
                    "operation_id": operation_id,
                    "action": action,
                    "command_sha256": command_sha,
                    "command": command,
                }
                self._event(db, current, operation, None, requested=True)
                db.execute(
                    "INSERT INTO acceptance_case_operations VALUES (?,?,?,?,?,?,?,NULL)",
                    (
                        operation_id,
                        case_session_id,
                        request_id,
                        action,
                        command_raw,
                        command_sha,
                        current["revision"] + 1,
                    ),
                )
                fresh = True
        if fresh:
            try:
                receipt = self.practice.execute_operation(operation_id, command)
            except Exception:
                # The request remains durable. Only a committed outbox may
                # resolve it; never execute again to repair this boundary.
                self._reconcile(ledger_id, case_session_id)
                raise AcceptanceConflict("操作已登记，但结果未完成；请查看步骤记录。") from None
            self._complete(ledger_id, case_session_id, operation_id, receipt)
        else:
            self._reconcile(ledger_id, case_session_id)
        current = self._read(ledger_id, case_session_id)
        completed = next(op for op in current["operations"] if op["operation_id"] == operation_id)
        if completed["state"] != "completed":
            raise AcceptanceConflict("该操作未正常完成；已有记录保留，不会自动重跑。")
        result = deepcopy(completed["receipt"]["result"])
        if action == "export":
            result["download_url"] = (
                f"/api/acceptance/ledgers/{ledger_id}/case-sessions/{case_session_id}/exports/{result['export_id']}"
            )
        return {"case_session": self._dto(current), "result": result}

    def perform(
        self,
        ledger_id: str,
        case_session_id: str,
        *,
        action: str,
        request_id: str,
        expected_case_revision: int,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if action not in {"start", "preview", "export"}:
            raise ValueError("only explicit case write operations may be performed")
        return self._perform(
            ledger_id,
            case_session_id,
            action=action,
            request_id=request_id,
            expected_case_revision=expected_case_revision,
            payload=payload,
        )

    def practice_detail(self, ledger_id: str, case_session_id: str) -> dict[str, Any]:
        dto = self.get_case(ledger_id, case_session_id)
        case = self._read(ledger_id, case_session_id)
        return {"case_session": dto, "result": self.practice.get(self._practice_id(case))}

    def source_detail(
        self, ledger_id: str, case_session_id: str, source_id: str, expected_sha256: str
    ) -> dict[str, Any]:
        case = self._read(ledger_id, case_session_id)
        return self.practice.source_detail(self._practice_id(case), source_id, expected_sha256)

    def read_source(
        self, ledger_id: str, case_session_id: str, source_id: str, expected_sha256: str
    ) -> tuple[bytes, str]:
        case = self._read(ledger_id, case_session_id)
        return self.practice.read_source(self._practice_id(case), source_id, expected_sha256)

    def get_preview(self, ledger_id: str, case_session_id: str, preview_id: str) -> dict[str, Any]:
        case = self._read(ledger_id, case_session_id)
        self._owned(case, "preview", preview_id)
        return self.practice.get_preview(self._practice_id(case), preview_id)

    def read_preview_asset(
        self, ledger_id: str, case_session_id: str, preview_id: str, file_id: str
    ) -> tuple[bytes, str]:
        case = self._read(ledger_id, case_session_id)
        self._owned(case, "preview", preview_id)
        return self.practice.read_preview_asset(self._practice_id(case), preview_id, file_id)

    def download(self, ledger_id: str, case_session_id: str, export_id: str) -> tuple[bytes, str]:
        _digest(export_id, "case export ID", 32)
        case = self._read(ledger_id, case_session_id)
        exported = self._owned(case, "export", export_id)
        operation = next(
            op
            for op in case["operations"]
            if op["action"] == "export"
            and op["state"] == "completed"
            and op["receipt"]["result"]["export_id"] == export_id
        )
        receipt = self.practice.operation_receipt(operation["operation_id"], operation["command"])
        if receipt is None or canonical_json(receipt) != canonical_json(operation["receipt"]):
            raise AcceptanceConflict("case export receipt is unavailable or changed")
        fixed = self.practice.read_export(self._practice_id(case), export_id)
        if (
            _sha(fixed[0]) != exported["sha256"]
            or len(fixed[0]) != exported["bytes"]
            or fixed[1] != "application/zip"
        ):
            raise AcceptanceConflict("actual ZIP differs from the completed case export")
        if not self.acceptance.get(ledger_id)["submission"]["can_record_observation"]:
            # Historical records retain a verified download without adding a
            # new event to either database under a different plan or binding.
            return fixed
        request_id = _sha(("case-download-v1\0" + case_session_id + "\0" + export_id).encode())[:32]
        result = self._perform(
            ledger_id,
            case_session_id,
            action="download",
            request_id=request_id,
            expected_case_revision=case["revision"],
            payload={"export_id": export_id},
        )
        raw, media_type = self.practice.read_export(
            result["case_session"]["practice_id"], export_id
        )
        if (
            _sha(raw) != result["result"]["sha256"]
            or len(raw) != result["result"]["bytes"]
            or media_type != result["result"]["media_type"]
        ):
            raise AcceptanceConflict("actual prepared download differs from its operation receipt")
        return raw, media_type

    def record_user(
        self,
        ledger_id: str,
        *,
        schema_version: int,
        case_id: str,
        choice: str,
        user_confirmed: bool,
        expected_revision: int,
        note: str = "",
        case_session_id: str | None = None,
        expected_case_revision: int | None = None,
    ) -> dict[str, Any]:
        if type(schema_version) is not int or schema_version != 2:
            raise ValueError("user observation schema must be exactly 2")
        _integer(expected_revision, "ledger revision", MAX_RECORDS)
        if expected_case_revision is not None:
            _integer(expected_case_revision, "case revision", MAX_CASE_EVENTS)
        if user_confirmed is not True:
            raise ValueError("user observation requires explicit confirmation")
        if not isinstance(choice, str) or choice not in OBSERVATION_CHOICES:
            raise ValueError("invalid reported observation choice")
        _text(note, "observation note", 2048, empty=True)
        snapshot = self._capability(ledger_id)
        if snapshot["revision"] != expected_revision:
            raise AcceptanceConflict("ledger changed before user observation")
        if (case_session_id is None) != (expected_case_revision is None):
            raise ValueError("case identity and reviewed revision must be supplied together")
        association, evidence, expected = None, [], []
        if case_session_id is not None:
            if choice == "未执行":
                raise ValueError("not_run cannot include executed case evidence")
            self._reconcile(ledger_id, case_session_id)
            with self.ledger._db() as db:
                case = _load_case(db, ledger_id, case_session_id)
                if (
                    case["header"]["case_id"] != case_id
                    or case["revision"] != expected_case_revision
                ):
                    raise AcceptanceConflict("case or its reviewed event revision changed")
                association = stored_case_snapshot(db, ledger_id, case_session_id, case["revision"])
            # The case journal itself has been checked. Unavailable old output
            # bytes do not prevent reporting a mismatch/unknown; the ledger view
            # separately revalidates those bytes and marks the association bad.
            # This automatic evidence contains only finite event/output facts;
            # it never copies private commands, literals, pointers or results.
            safe = {
                "schema_version": 1,
                "kind": "acceptance_case_server_evidence",
                "observation_scope": OBSERVATION_SCOPE,
                "case_header": case["header"],
                "case_snapshot": association,
                "events": case["events"],
                "ready_for_user_acceptance": False,
            }
            raw = (_json(safe, MAX_CASE_EVIDENCE_BYTES) + "\n").encode()
            relative = f"case-evidence/{ledger_id}/{case_session_id}/{case['head_sha256']}.json"
            path = self.ledger.root / relative
            _mkdir(path.parent)
            parents = _directories(path.parent)
            try:
                publish_new(path, raw, MAX_CASE_EVIDENCE_BYTES, "automatic case evidence")
            except FileExistsError:
                if _read(path, MAX_CASE_EVIDENCE_BYTES) != raw:
                    raise AcceptanceConflict("automatic case evidence already differs") from None
            if _directories(path.parent) != parents:
                raise AcceptanceConflict("automatic case evidence directory changed")
            evidence, expected = (
                [relative],
                [{"path": relative, "sha256": _sha(raw), "bytes": len(raw)}],
            )
        result = self.ledger.record_user_observation(
            ledger_id,
            case_id,
            choice,
            user_confirmed=user_confirmed,
            expected_revision=expected_revision,
            note=note,
            case_snapshot=association,
            evidence=evidence,
            expected_evidence=expected,
        )
        return self.acceptance._detail(result)
