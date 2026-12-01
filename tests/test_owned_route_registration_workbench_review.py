"""Independent regressions for registration/UI-service state, using authored bytes.

The original counterexamples were confirmed against the unmodified review
snapshot; their assertions remain in place after the production fixes. Producer
capture is stubbed only for state/concurrency isolation. The offline retry test
uses actual authored bundle bytes. No route, model, OCR or replay is executed.
"""

import base64
import copy
import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import maple_vision.acceptance_workbench as acceptance_module
import maple_vision.feedback_bundle as feedback_module
import maple_vision.workbench as workbench_module
from maple_vision.acceptance_workbench import AcceptanceWorkbench
from maple_vision.catalog import canonical_json
from maple_vision.feedback_bundle import FeedbackConflict
from maple_vision.saved_run_evidence import SavedRunEvidenceConflict
from maple_vision.workbench import Workbench
from maple_vision.workbench_api import create_app

OWNED_ID = "a" * 32
OFFLINE_ID = "b" * 32
ORIGIN = "http://127.0.0.1"


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def producer(owned):
    if owned:
        return {
            "kind": "owned_live_route_execution",
            "scope": "project_owned_live_synthetic_route",
            "surface": "project_owned_window_or_headless_test",
            "real_client_result": False,
        }
    return {
        "kind": "workbench_offline_run",
        "scope": "project_owned_synthetic_fixture",
        "real_client_result": False,
    }


@pytest.fixture
def captured_route(tmp_path, monkeypatch):
    source = tmp_path / "authored-original"
    source.mkdir()
    files = {
        "summary.json": encoded({"status": "taken_over", "attempt_id": OWNED_ID}),
        "evidence-manifest.json": encoded({"kind": "authored_registry_test_envelope"}),
    }
    for name, raw in files.items():
        (source / name).write_bytes(raw)
    receipt = {
        "attempt_id": OWNED_ID,
        "producer": producer(True),
        "source_manifest": {"sha256": sha(files["evidence-manifest.json"])},
        "registration_sha256": "c" * 64,
        "result": {"status": "taken_over", "real_client_result": False},
        "trace": {"rows": 2},
        "screenshots": {"saved_interval": None, "available_sequences": []},
    }

    def capture(path):
        assert Path(path) == source
        return SimpleNamespace(
            receipt=copy.deepcopy(receipt),
            receipt_json=encoded(receipt).decode(),
            files=dict(files),
        )

    def validate(root, actual):
        assert actual == receipt
        for name, raw in files.items():
            if (root / name).read_bytes() != raw:
                raise ValueError("authored registered copy changed")

    monkeypatch.setattr(workbench_module, "capture_owned_route", capture)
    monkeypatch.setattr(workbench_module, "validate_owned_route_registration", validate)
    return source, receipt, validate


def projection_assets(identity, *, trace_offset=0, trace_limit=16, frame_sequences=()):
    owned = identity == OWNED_ID
    assert owned or identity == OFFLINE_ID
    saved = {
        "summary.json": encoded({"status": "taken_over" if owned else "finished"}),
        "source-manifest.json": encoded({"authored": True, "attempt_id": identity}),
    }
    return {
        "kind": "owned_live_route_projection" if owned else "saved_workbench_run_projection",
        "attempt_id": identity,
        "registration_sha256": ("c" if owned else "d") * 64,
        "producer": producer(owned),
        "source_manifest": {"sha256": sha(saved["source-manifest.json"])},
        "result": {"status": "taken_over" if owned else "finished"},
        "trace": {
            "rows": [{"sequence": trace_offset}],
            "requested_offset": trace_offset,
            "requested_limit": trace_limit,
            "omitted_before": trace_offset,
            "omitted_after": 0,
        },
        "screenshots": [
            {"sequence": number, "available": False, "reason": "not_saved"}
            for number in frame_sequences
        ],
        "scope": "read_only_saved_bytes_no_replay_or_reinference",
        "ready_for_user_acceptance": False,
    }, saved


def service_and_ledger(tmp_path):
    service = AcceptanceWorkbench(
        tmp_path / "acceptance", saved_run_projection_assets_provider=projection_assets
    )
    ledger = service.create()["ledger"]
    return service, ledger


def create_projection(service, ledger, attempt_id=OWNED_ID, offset=0):
    return service.create_saved_run_projection(
        ledger["ledger_id"],
        attempt_id=attempt_id,
        expected_revision=ledger["revision"],
        trace_offset=offset,
        trace_limit=2,
        frame_sequences=[],
    )


@pytest.mark.parametrize(
    ("field_path", "replacement"),
    [
        (("schema_version",), True),
        (("producer", "real_client_result"), 0),
        (("source_manifest", "schema_version"), 2.0),
    ],
)
def test_registered_offline_retry_rejects_receipt_type_aliases(tmp_path, field_path, replacement):
    manager = Workbench(tmp_path / "workbench")
    try:
        run = manager.root / OFFLINE_ID / "run"
        run.mkdir(parents=True)
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        files = {
            "initial-state.json": encoded({"authored_fixture": True, "sequence": 0}),
            "final-state.json": encoded({"authored_fixture": True, "sequence": 1}),
            "summary.json": encoded({"status": "completed", "reason": "authored_fixture"}),
            "trace.jsonl": encoded({"authored_fixture": True, "sequence": 0}),
            "final.png": png,
        }
        for name, raw in files.items():
            (run / name).write_bytes(raw)
        (run / "manifest.json").write_bytes(
            encoded(
                {
                    "schema_version": 2,
                    "kind": "offline-run-bundle",
                    "files": {name: sha(raw) for name, raw in files.items()},
                }
            )
        )
        with manager.db() as db:
            db.execute(
                "INSERT INTO jobs (id,kind,state,created,config,outcome) "
                "VALUES (?, 'run', 'finished', '2026-12-01T00:00:00Z', '{}', 'completed')",
                (OFFLINE_ID,),
            )
        original = manager.register_run_evidence(OFFLINE_ID)
        assert manager.register_run_evidence(OFFLINE_ID) == original
        changed = copy.deepcopy(original["receipt"])
        target = changed
        for field in field_path[:-1]:
            target = target[field]
        target[field_path[-1]] = replacement
        assert changed == original["receipt"]
        assert canonical_json(changed) != canonical_json(original["receipt"])
        with manager.db() as db:
            db.execute(
                "UPDATE run_evidence_registrations SET receipt=? WHERE job_id=?",
                (canonical_json(changed), OFFLINE_ID),
            )
        with pytest.raises(SavedRunEvidenceConflict, match="receipt changed"):
            manager.register_run_evidence(OFFLINE_ID)
        registration = manager.evidence_registration(OFFLINE_ID)
        assert registration["state"] == "registered" and registration["attempts"] == 1
        assert manager.job(OFFLINE_ID)["outcome"] == "completed"
        assert all((run / name).read_bytes() == raw for name, raw in files.items())
    finally:
        manager.close()


def test_concurrent_registration_and_retry_keep_one_attempt_and_source_terminal_state(
    tmp_path, monkeypatch, captured_route
):
    source, receipt, validate = captured_route
    before = {path.name: path.read_bytes() for path in source.iterdir()}
    manager = Workbench(tmp_path / "workbench")
    count = 0

    def fail_first(root, actual):
        nonlocal count
        count += 1
        if count == 1:
            raise OSError("authored publication failure")
        return validate(root, actual)

    monkeypatch.setattr(workbench_module, "validate_owned_route_registration", fail_first)
    try:
        with pytest.raises(OSError, match="authored publication"):
            manager.register_owned_route_evidence(source)
        failed = manager.owned_route_evidence_registration(OWNED_ID)
        assert (failed["state"], failed["attempts"]) == ("error", 1)
        assert manager.saved_run_catalog()["attempt_denominator"] == 1
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(
                pool.map(lambda _: manager.register_owned_route_evidence(source), range(3))
            )
        assert all(row["state"] == "registered" and row["attempts"] == 2 for row in results)
        assert all(row["receipt"] == receipt for row in results)
        assert manager.saved_run_catalog()["attempt_denominator"] == 1
        assert manager.saved_run_catalog()["registered_attempts"] == 1
        assert {path.name: path.read_bytes() for path in source.iterdir()} == before
        assert json.loads(before["summary.json"])["status"] == "taken_over"
    finally:
        manager.close()


def test_catalog_denominator_and_rows_are_one_snapshot_during_import(
    tmp_path, monkeypatch, captured_route
):
    source, _, _ = captured_route
    manager = Workbench(tmp_path / "workbench")
    with manager.db() as db:
        db.execute("PRAGMA journal_mode=WAL")
    original_db = manager.db
    triggered = False
    completed = threading.Event()
    future = None
    pool = ThreadPoolExecutor(max_workers=1)

    def importing():
        try:
            return manager.register_owned_route_evidence(source)
        finally:
            completed.set()

    class Cursor:
        def __init__(self, cursor):
            self.cursor = cursor

        def fetchone(self):
            nonlocal future
            result = self.cursor.fetchone()
            future = pool.submit(importing)
            completed.wait(2)
            return result

    class Connection:
        def __init__(self, db):
            self.db = db

        def execute(self, sql, *args):
            nonlocal triggered
            cursor = self.db.execute(sql, *args)
            if (
                not triggered
                and "COUNT(*) AS attempts" in sql
                and "FROM owned_route_evidence_registrations" in sql
            ):
                triggered = True
                return Cursor(cursor)
            return cursor

        def __getattr__(self, name):
            return getattr(self.db, name)

    @contextmanager
    def interleaved_db():
        with original_db() as db:
            yield Connection(db)

    monkeypatch.setattr(manager, "db", interleaved_db)
    try:
        catalog = manager.saved_run_catalog()
        assert future is not None
        future.result(timeout=5)
        assert catalog["attempt_denominator"] == len(catalog["runs"]), catalog
        assert catalog["registered_attempts"] == sum(
            row["state"] == "registered" for row in catalog["runs"]
        )
    finally:
        pool.shutdown(wait=True)
        manager.close()


def test_schema1_legacy_and_schema2_owned_projections_remain_separate_and_read_only(tmp_path):
    service, ledger = service_and_ledger(tmp_path)
    old = create_projection(service, ledger, OFFLINE_ID)
    owned = create_projection(service, ledger)
    assert old["schema_version"] == 1 and "producer" not in old
    assert owned["schema_version"] == 2 and owned["producer"] == producer(True)
    assert old["projection_id"] != owned["projection_id"]
    assert create_projection(service, ledger) == owned
    inventory = service.feedback_inventory(ledger["ledger_id"])
    assert set(inventory["saved_run_projection_ids"]) == {
        old["projection_id"],
        owned["projection_id"],
    }
    assert service.ledger.get(ledger["ledger_id"]) == ledger
    assert inventory["ready_for_user_acceptance"] is False


def test_schema2_producer_mutation_is_rejected_without_rebinding(tmp_path):
    service, ledger = service_and_ledger(tmp_path)
    receipt = create_projection(service, ledger)
    path = (
        service.root
        / "saved-run-projections"
        / ledger["ledger_id"]
        / receipt["projection_id"]
        / "receipt.json"
    )
    changed = copy.deepcopy(receipt)
    changed["producer"]["real_client_result"] = True
    path.write_bytes(encoded(changed))
    with pytest.raises(FeedbackConflict, match="身份发生变化"):
        service.feedback_inventory(ledger["ledger_id"])


@pytest.mark.parametrize(
    ("attempt_id", "invalid_version"),
    [(OFFLINE_ID, True), (OFFLINE_ID, 1.0), (OWNED_ID, 2.0)],
)
def test_projection_schema_version_rejects_boolean_and_float_aliases(
    tmp_path, attempt_id, invalid_version
):
    service, ledger = service_and_ledger(tmp_path)
    receipt = create_projection(service, ledger, attempt_id)
    path = (
        service.root
        / "saved-run-projections"
        / ledger["ledger_id"]
        / receipt["projection_id"]
        / "receipt.json"
    )
    changed = copy.deepcopy(receipt)
    changed["schema_version"] = invalid_version
    path.write_bytes(encoded(changed))
    with pytest.raises(FeedbackConflict):
        service.feedback_inventory(ledger["ledger_id"])


def test_projection_creation_rejects_limit_before_disabling_existing_inventory(
    tmp_path, monkeypatch
):
    service, ledger = service_and_ledger(tmp_path)
    monkeypatch.setattr(acceptance_module, "MAX_SAVED_RUN_PROJECTIONS", 2)
    first = create_projection(service, ledger, offset=0)
    second = create_projection(service, ledger, offset=1)
    assert create_projection(service, ledger, offset=0) == first
    with pytest.raises(FeedbackConflict):
        create_projection(service, ledger, offset=2)
    assert create_projection(service, ledger, offset=1) == second
    assert set(service.feedback_inventory(ledger["ledger_id"])["saved_run_projection_ids"]) == {
        first["projection_id"],
        second["projection_id"],
    }


def test_projection_creation_preflights_combined_feedback_source_count(tmp_path):
    service, ledger = service_and_ledger(tmp_path)
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )

    def with_saved_frames(identity, **kwargs):
        projection, assets = projection_assets(identity, **kwargs)
        projection["screenshots"] = []
        for number in range(16):
            projection["screenshots"].append(
                {"sequence": number, "available": True, "sha256": sha(png), "bytes": len(png)}
            )
            assets[f"frame-{number:06d}.png"] = png
        return projection, assets

    service._saved_run_projection_assets_provider = with_saved_frames

    def create_with_frames(offset):
        return service.create_saved_run_projection(
            ledger["ledger_id"],
            attempt_id=OWNED_ID,
            expected_revision=ledger["revision"],
            trace_offset=offset,
            trace_limit=2,
            frame_sequences=list(range(16)),
        )

    first = create_with_frames(0)
    for offset in range(1, 6):
        create_with_frames(offset)
    before = service.feedback_inventory(ledger["ledger_id"])
    assert len(before["sources"]) == 120 < feedback_module.MAX_SOURCES == 128
    assert create_with_frames(0) == first
    with pytest.raises(ValueError, match="source inventory exceeds its limit"):
        create_with_frames(6)
    assert service.feedback_inventory(ledger["ledger_id"]) == before
    assert not list((service.root / "saved-run-projections").glob("projection-*"))


def test_projection_creation_preflights_combined_feedback_byte_limit(tmp_path, monkeypatch):
    service, ledger = service_and_ledger(tmp_path)
    first = create_projection(service, ledger, offset=0)
    total = sum(row["bytes"] for row in first["files"])
    # A smaller test budget exercises the real inventory accumulator at an
    # exact inclusive boundary without writing 64 MiB of duplicate fixture data.
    monkeypatch.setattr(feedback_module, "MAX_TOTAL_BYTES", 2 * total)
    second = create_projection(service, ledger, offset=1)
    assert sum(row["bytes"] for row in second["files"]) == total
    before = service.feedback_inventory(ledger["ledger_id"])
    assert sum(row["bytes"] for row in before["sources"]) == feedback_module.MAX_TOTAL_BYTES
    assert create_projection(service, ledger, offset=0) == first
    with pytest.raises(ValueError, match="total byte limit"):
        create_projection(service, ledger, offset=2)
    assert service.feedback_inventory(ledger["ledger_id"]) == before
    assert not list((service.root / "saved-run-projections").glob("projection-*"))


def test_projection_creation_preflights_feedback_single_text_limit(tmp_path):
    service, ledger = service_and_ledger(tmp_path)
    create_projection(service, ledger, offset=0)
    before = service.feedback_inventory(ledger["ledger_id"])

    def with_large_text(identity, **kwargs):
        projection, assets = projection_assets(identity, **kwargs)
        assets["summary.json"] = encoded({"authored_padding": "x" * feedback_module.MAX_TEXT_BYTES})
        assert (
            feedback_module.MAX_TEXT_BYTES
            < len(assets["summary.json"])
            < acceptance_module.MAX_SAVED_RUN_PROJECTION_BYTES
        )
        return projection, assets

    service._saved_run_projection_assets_provider = with_large_text
    with pytest.raises(ValueError, match="bounded regular file"):
        create_projection(service, ledger, offset=1)
    assert service.feedback_inventory(ledger["ledger_id"]) == before
    assert not list((service.root / "saved-run-projections").glob("projection-*"))


def test_projection_creation_includes_ordinary_ledger_evidence_in_feedback_budget(
    tmp_path, monkeypatch
):
    service, ledger = service_and_ledger(tmp_path)
    proof = service.root / "ordinary-proof.txt"
    proof.write_bytes(b"Authored ordinary ledger evidence, not an acceptance verdict.")
    ledger = service.ledger.record_developer_result(
        ledger["ledger_id"], "G07", "passed", expected_revision=0, evidence=[proof.name]
    )
    create_projection(service, ledger, offset=0)
    before = service.feedback_inventory(ledger["ledger_id"])
    assert len(before["sources"]) == 5
    # Two four-file projections would fit alone, but the registered ordinary
    # evidence is part of this same allowlist and consumes the ninth slot.
    monkeypatch.setattr(feedback_module, "MAX_SOURCES", 8)
    before = service.feedback_inventory(ledger["ledger_id"])
    with pytest.raises(ValueError, match="source inventory exceeds its limit"):
        create_projection(service, ledger, offset=1)
    assert service.feedback_inventory(ledger["ledger_id"]) == before
    assert proof.read_bytes() == b"Authored ordinary ledger evidence, not an acceptance verdict."
    assert not list((service.root / "saved-run-projections").glob("projection-*"))


def test_projection_preflight_binds_actual_staged_bytes_before_publication(tmp_path, monkeypatch):
    service, ledger = service_and_ledger(tmp_path)
    create_projection(service, ledger, offset=0)
    before = service.feedback_inventory(ledger["ledger_id"])
    publish = acceptance_module.publish_new

    def replace_after_publish(path, raw, *args):
        publish(path, raw, *args)
        if path.name == "summary.json":
            path.write_bytes(b"!" + raw[1:])

    monkeypatch.setattr(acceptance_module, "publish_new", replace_after_publish)
    with pytest.raises(FeedbackConflict, match="已登记的证据不同"):
        create_projection(service, ledger, offset=1)
    assert service.feedback_inventory(ledger["ledger_id"]) == before
    assert not list((service.root / "saved-run-projections").glob("projection-*"))


def test_inventory_does_not_observe_an_incomplete_new_projection(tmp_path, monkeypatch):
    service, ledger = service_and_ledger(tmp_path)
    publishing = threading.Event()
    release = threading.Event()
    original_publish = acceptance_module.publish_new

    def paused_publish(path, *args, **kwargs):
        if path.name == "projection.json":
            publishing.set()
            assert release.wait(5), "test release missing"
        return original_publish(path, *args, **kwargs)

    monkeypatch.setattr(acceptance_module, "publish_new", paused_publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(create_projection, service, ledger)
        assert publishing.wait(5)
        reader = pool.submit(service.feedback_inventory, ledger["ledger_id"])
        try:
            wait([reader], timeout=0.1)
        finally:
            release.set()
        created = writer.result(timeout=5)
        inventory = reader.result(timeout=5)
    assert set(inventory["saved_run_projection_ids"]) in (set(), {created["projection_id"]})


def test_concurrent_new_projections_share_the_locked_quota(tmp_path, monkeypatch):
    service, ledger = service_and_ledger(tmp_path)
    monkeypatch.setattr(acceptance_module, "MAX_SAVED_RUN_PROJECTIONS", 2)
    first = create_projection(service, ledger, offset=0)

    def create_or_conflict(offset):
        try:
            return create_projection(service, ledger, offset=offset)
        except FeedbackConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create_or_conflict, (1, 2)))
    assert sum(result is not None for result in results) == 1
    ids = service.feedback_inventory(ledger["ledger_id"])["saved_run_projection_ids"]
    assert len(ids) == 2 and first["projection_id"] in ids


def test_failed_projection_cleans_only_its_staging_and_preserves_published_data(
    tmp_path, monkeypatch
):
    service, ledger = service_and_ledger(tmp_path)
    first = create_projection(service, ledger)
    parent = service.root / "saved-run-projections" / ledger["ledger_id"]
    old_files = {path: path.read_bytes() for path in (parent / first["projection_id"]).iterdir()}
    unrelated = parent.parent / "projection-unrelated"
    unrelated.mkdir()
    sentinel = unrelated / "keep.txt"
    sentinel.write_bytes(b"another request's saved staging data")
    old_parent_entries = set(parent.parent.iterdir())
    original_publish = acceptance_module.publish_new

    def failed_publish(path, *args, **kwargs):
        if path.name == "trace.jsonl":
            raise OSError("authored staging write failure")
        return original_publish(path, *args, **kwargs)

    monkeypatch.setattr(acceptance_module, "publish_new", failed_publish)
    with pytest.raises(OSError, match="authored staging"):
        create_projection(service, ledger, offset=1)
    assert set(parent.parent.iterdir()) == old_parent_entries
    assert sentinel.read_bytes() == b"another request's saved staging data"
    assert {path: path.read_bytes() for path in old_files} == old_files
    assert service.feedback_inventory(ledger["ledger_id"])["saved_run_projection_ids"] == [
        first["projection_id"]
    ]


def test_inventory_projection_details_reuse_verified_receipts_and_preserve_missing_frames(
    tmp_path, monkeypatch
):
    service, ledger = service_and_ledger(tmp_path)
    old = create_projection(service, ledger, OFFLINE_ID)
    owned = service.create_saved_run_projection(
        ledger["ledger_id"],
        attempt_id=OWNED_ID,
        expected_revision=ledger["revision"],
        trace_offset=1,
        trace_limit=2,
        frame_sequences=[17],
    )
    counts = {}
    read = acceptance_module.read_regular

    def counted(path, *args, **kwargs):
        if path.name == "receipt.json" and "saved-run-projections" in path.parts:
            counts[path] = counts.get(path, 0) + 1
            assert counts[path] == 1, "a receipt was read again outside its verified capture"
        return read(path, *args, **kwargs)

    monkeypatch.setattr(acceptance_module, "read_regular", counted)
    inventory = service.feedback_inventory(ledger["ledger_id"])
    assert len(counts) == 2 and set(counts.values()) == {1}
    assert [row["projection_id"] for row in inventory["saved_run_projections"]] == inventory[
        "saved_run_projection_ids"
    ]
    details = {row["projection_id"]: row for row in inventory["saved_run_projections"]}
    assert details[old["projection_id"]]["producer"] == producer(False)
    assert details[owned["projection_id"]] == {
        "projection_id": owned["projection_id"],
        "attempt_id": OWNED_ID,
        "producer": producer(True),
        "trace": {key: value for key, value in owned["trace"].items() if key != "rows"},
        "screenshots": [{"sequence": 17, "available": False, "reason": "not_saved"}],
        "ready_for_user_acceptance": False,
    }
    assert all("rows" not in row["trace"] for row in details.values())
    assert service.ledger.get(ledger["ledger_id"]) == ledger


def test_http_import_is_not_execution_and_body_cannot_supply_producer(tmp_path, captured_route):
    source, _, _ = captured_route
    app = create_app(tmp_path / "workbench")
    with TestClient(app, base_url=ORIGIN) as http:
        rejected = http.post(
            "/api/owned-route-evidence/import",
            json={"route_path": str(source), "producer": producer(True)},
        )
        assert rejected.status_code == 422
        first = http.post("/api/owned-route-evidence/import", json={"route_path": str(source)})
        assert first.status_code == 201, first.text
        again = http.post("/api/owned-route-evidence/import", json={"route_path": str(source)})
        assert again.status_code == 201 and again.json() == first.json()
        assert http.get("/api/jobs").json() == []
        assert http.get("/api/owned-route-evidence/" + OWNED_ID).status_code == 200
        catalog = http.get("/api/saved-run-evidence").json()
        assert catalog["attempt_denominator"] == 1
        assert catalog["producer_counts"]["owned_live_route_execution"] == {
            "attempts": 1,
            "registered": 1,
        }
        assert catalog["ready_for_user_acceptance"] is False
