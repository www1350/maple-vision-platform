"""Causal explicit-start checks; authored queue faults are not native qualification."""

import json
import os
import subprocess
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from maple_vision import task_start as starts
from maple_vision import workbench as workbench_module
from maple_vision.input_bindings import InputBindingProfile, confirm_input_profile
from maple_vision.mission_program import MissionProgram, MissionStage
from maple_vision.task_start import TaskStartError, TaskStartStore
from maple_vision.workbench import Workbench
from maple_vision.workbench_api import RunInput, create_app

REPOSITORY = Path(__file__).resolve().parents[1]
EXAMPLES = REPOSITORY / "examples"


class HeldExecutor:
    def __init__(self):
        self.calls = []

    def submit(self, operation, identity):
        self.calls.append((operation, identity))
        return Future()

    def shutdown(self, **_):
        pass


def config(**changes):
    return {
        "kind": "run",
        "job": "assassin",
        "map_id": "builtin",
        "seed": 7,
        "max_steps": 1,
        "model": "pixel",
        "fault": "none",
        "mission": "standard",
        "input_profile": None,
        "input_confirmation": None,
        **changes,
    }


def validator(value):
    return RunInput.model_validate(value).model_dump()


def forbid(*_, **__):
    raise AssertionError("historical read or pure preview called an effect")


def files(directory):
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in directory.rglob("*")
        if p.is_file()
    }


def command(store, number=1, *, data=None, role=None):
    data = config() if data is None else data
    preview = store.preview({"config": data, "role_label": role})
    assert preview["ready"], preview
    return {
        "request_id": f"{number:032x}",
        "expected_preview_sha256": preview["preview_sha256"],
        "config": data,
        "role_label": role,
        "confirmed": True,
    }


@pytest.fixture
def service(tmp_path):
    manager = Workbench(tmp_path, EXAMPLES)
    manager.executor.shutdown(wait=True)
    manager.executor = HeldExecutor()
    store = TaskStartStore(tmp_path, manager, validate_config=validator)
    try:
        yield manager, store
    finally:
        manager.close()


def test_preview_is_stable_detached_and_has_no_submission_effect(service, monkeypatch):
    manager, store = service
    original = config()
    before = files(manager.root)
    monkeypatch.setattr(workbench_module, "uuid4", forbid)
    monkeypatch.setattr(starts, "uuid4", forbid)
    monkeypatch.setattr(manager, "detector", forbid)
    monkeypatch.setattr(workbench_module.Simulator, "__init__", forbid)
    first = store.preview({"config": original, "role_label": None})
    prepared = manager.prepare_run(original)
    prepared.config["_map_pack"] = "changed"
    prepared.preview["class_definition"]["definition"]["max_hp"] = 999
    second = store.preview({"config": original, "role_label": None})
    assert first == second
    assert first["preview_sha256"] == prepared.preview_sha256
    assert first["preview"]["class_definition"]["definition"]["max_hp"] == 100
    assert first["preview"]["initial_state"] == {
        "scope": "static_synthetic_fixture",
        "map_id": "meadow",
        "x": 24.0,
        "y": 146.0,
        "hp": 100,
        "mp": 60,
        "ammo": 200,
        "current_game_resources": "not_read",
    }
    assert prepared.config["_map_pack"] is None
    assert original == config()
    assert manager.entries() == []
    assert manager.executor.calls == []
    assert files(manager.root) == before
    assert not store.directory.exists()


@pytest.mark.parametrize(
    ("map_id", "mission_id", "schema"),
    [
        ("builtin", "standard", 1),
        ("dead-forest-drill", "dead-forest-layered-hunt", 2),
        ("branch-grove", "conditional-grove", 3),
    ],
)
def test_preview_uses_actual_mission_stages_and_conditional_edges(
    service, map_id, mission_id, schema
):
    manager, store = service
    value = store.preview({"config": config(map_id=map_id, mission=mission_id), "role_label": None})
    assert value["ready"], value
    mission = value["preview"]["mission"]
    assert mission["schema_version"] == schema
    assert mission["conditional"] is (schema == 3)
    if mission_id == "standard":
        assert [row["phases"] for row in mission["stages"]] == [["fight", "collect", "talk"]] * 2
    else:
        actual = manager.missions[mission_id]
        assert mission["stages"] == [stage.to_dict(schema_version=3) for stage in actual.stages]
        assert mission["content_sha256"] == actual.content_sha256
        if schema == 3:
            assert len(mission["stages"][0]["transitions"]) == 2


def test_preview_binds_complete_external_class_and_static_resources(service):
    manager, store = service
    package = manager.classes["throwing_star"]
    value = store.preview({"config": config(job="throwing_star"), "role_label": None})["preview"]
    assert value["class_definition"]["definition"] == package.to_dict()
    assert value["class_definition"]["content_sha256"] == package.content_sha256
    assert value["initial_state"]["ammo"] == package.resources.initial_ammo
    assert value["parameters"]["model_file_qualification"] == "not_checked"


@pytest.mark.parametrize("missing", ["input_profile", "input_confirmation", "both"])
def test_selected_role_cannot_preview_without_both_confirmed_fields(service, missing):
    _, store = service
    profile = InputBindingProfile.from_key_map("角色甲", {"J": "普通攻击"})
    body = config(
        input_profile=profile.manifest(),
        input_confirmation=confirm_input_profile(profile, "live_window_manual_comparison"),
    )
    for name in ("input_profile", "input_confirmation"):
        if missing in {name, "both"}:
            body[name] = None
    result = store.preview({"config": body, "role_label": "角色甲"})
    assert not result["ready"]
    assert result["preview"] is result["preview_sha256"] is None
    assert result["problems"][0]["code"] == "role_confirmation_required"
    assert not store.directory.exists()


def test_valid_role_bad_parameter_is_not_misreported_as_role_mismatch(service):
    _, store = service
    profile = InputBindingProfile.from_key_map("角色甲", {"J": "普通攻击"})
    data = config(
        input_profile=profile.manifest(),
        input_confirmation=confirm_input_profile(profile, "live_window_manual_comparison"),
    )
    cmd = command(store, data=data, role="角色甲")
    cmd["config"]["seed"] = -1
    assert (
        store.preview({"config": cmd["config"], "role_label": "角色甲"})["problems"][0]["code"]
        == "invalid_configuration"
    )
    record, created = store.start(cmd)
    assert created and record["result"]["code"] == "invalid_configuration"
    assert record["result"]["precheck"] == "rejected"
    assert record["result"]["job_id"] is None


def test_raw_valid_envelope_is_durable_before_business_validation(service):
    manager, store = service
    cmd = command(store)
    cmd["config"]["seed"] = "not an integer"
    observed = []

    def reject(value):
        raw = next(store.directory.glob("*.request.json")).read_bytes()
        envelope = json.loads(raw)
        assert envelope["command"] == cmd
        assert len(envelope["job_id"]) == 32
        assert manager.entries() == []
        observed.append(value)
        raise ValueError("actual config rejection")

    store._validate_config = reject
    record, created = store.start(cmd)
    assert created and observed == [cmd["config"]]
    assert record["record_state"] == "complete"
    assert record["result"]["precheck"] == "rejected"
    assert record["result"]["dispatch"] == "not_attempted"
    assert record["projection"] == {"job_binding": "absent", "job": None}
    assert manager.saved_run_catalog()["attempt_denominator"] == 0


def test_stale_content_rejection_and_same_request_retry_never_recheck(service, monkeypatch):
    manager, store = service
    cmd = command(store)
    manager.missions["standard"] = MissionProgram((MissionStage("meadow", ("talk", "fight")),))
    record, created = store.start(cmd)
    assert created and record["result"]["code"] == "stale_preview"
    assert record["result"]["preview_sha256"] != cmd["expected_preview_sha256"]
    assert record["expected_preview_sha256"] == cmd["expected_preview_sha256"]
    assert record["result"]["job_id"] is None
    before = files(store.directory)
    monkeypatch.setattr(store, "_prepare", forbid)
    monkeypatch.setattr(starts, "MAX_REQUESTS", 0)
    again, created = store.start(cmd)
    assert not created and again == record
    assert files(store.directory) == before and manager.entries() == []


def test_successful_start_binds_same_persisted_intent_and_never_counts_queued_attempt(service):
    manager, store = service
    cmd = command(store)
    record, created = store.start(cmd)
    job_id = record["result"]["job_id"]
    assert created and record["result"]["dispatch"] == "accepted"
    assert record["projection"]["job"]["id"] == job_id
    raw = json.loads(next(store.directory.glob("*.request.json")).read_bytes())
    assert raw["job_id"] == job_id
    assert manager.job(job_id)["config"]["_task_start_intent"] == {
        "schema_version": 1,
        "request_id": cmd["request_id"],
        "command_sha256": record["command_sha256"],
        "preview_sha256": cmd["expected_preview_sha256"],
    }
    assert manager.saved_run_catalog()["attempt_denominator"] == 0
    before = files(store.directory)
    manager.cancel(job_id)
    later = store.get(cmd["request_id"])
    assert later["result"] == record["result"]
    assert later["projection"]["job"]["state"] == "cancelled"
    assert files(store.directory) == before


def test_concurrent_same_request_and_detached_instances_submit_once(service):
    manager, store = service
    second = TaskStartStore(manager.root, manager, validate_config=validator)
    cmd = command(store)
    with ThreadPoolExecutor(max_workers=8) as pool:
        values = list(pool.map(lambda i: (store if i % 2 else second).start(cmd), range(8)))
    assert sum(created for _, created in values) == 1
    assert len({record["result"]["job_id"] for record, _ in values}) == 1
    assert len(manager.executor.calls) == len(manager.entries()) == 1
    changed = deepcopy(cmd)
    changed["config"]["seed"] += 1
    with pytest.raises(TaskStartError) as error:
        store.start(changed)
    assert error.value.code == "request_conflict"


def test_queue_capacity_rejection_keeps_request_without_new_job(service):
    manager, store = service
    for _ in range(4):
        manager.submit("run", config())
    record, _ = store.start(command(store))
    assert record["result"]["code"] == "queue_full"
    assert record["result"]["job_id"] is None
    assert record["result"]["dispatch"] == "not_attempted"
    assert len(manager.entries()) == 4
    assert manager.saved_run_catalog()["attempt_denominator"] == 0


@pytest.mark.parametrize("execute_first", [False, True])
def test_executor_failure_after_commit_preserves_actual_job_and_unknown_dispatch(
    service, execute_first
):
    manager, store = service

    def raise_after_commit(operation, identity):
        assert manager.job(identity)["state"] == "queued"
        if execute_first:
            operation(identity)
        raise RuntimeError("executor failure after the durable insert")

    manager.executor.submit = raise_after_commit
    cmd = command(store)
    record, created = store.start(cmd)
    assert created and record["result"]["dispatch"] == "unknown"
    assert record["result"]["code"] == "dispatch_unknown"
    assert record["result"]["job_id"] == record["projection"]["job"]["id"]
    assert record["projection"]["job"]["state"] == ("finished" if execute_first else "queued")
    assert manager.saved_run_catalog()["attempt_denominator"] == int(execute_first)
    store._prepare = forbid
    assert store.start(cmd)[0]["result"] == record["result"]


def test_foreign_job_id_is_not_adopted_or_overwritten(service, monkeypatch):
    manager, store = service
    foreign = manager.submit("run", config())
    before = manager.job(foreign)
    monkeypatch.setattr(starts, "uuid4", lambda: SimpleNamespace(hex=foreign))
    record, _ = store.start(command(store))
    assert record["result"]["code"] == "job_id_conflict"
    assert record["result"]["job_id"] is None
    assert record["projection"] == {"job_binding": "mismatch", "job": None}
    assert manager.job(foreign) == before and len(manager.executor.calls) == 1


def test_read_only_projection_rejects_boolean_alias_in_internal_binding(service):
    manager, store = service
    cmd = command(store)
    record, _ = store.start(cmd)
    identity = record["result"]["job_id"]
    job = manager.job(identity)
    job["config"]["_task_start_intent"]["schema_version"] = True
    with manager.db() as db:
        db.execute("UPDATE jobs SET config=? WHERE id=?", (json.dumps(job["config"]), identity))
    actual = store.get(cmd["request_id"])
    assert actual["result"] == record["result"]
    assert actual["projection"] == {"job_binding": "mismatch", "job": None}


def test_new_start_executes_the_previewed_class_after_queue_catalog_changes(service):
    manager, store = service
    original = manager.classes["throwing_star"]
    cmd = command(store, data=config(job="throwing_star"))
    record, _ = store.start(cmd)
    identity = record["result"]["job_id"]
    changed = replace(
        original, resources=replace(original.resources, max_hp=original.resources.max_hp + 37)
    )
    manager.classes["throwing_star"] = changed
    assert manager.classes["throwing_star"].resources.max_hp != original.resources.max_hp
    manager.execute(identity)
    assert manager.job(identity)["state"] == "finished"
    initial = json.loads((manager.root / identity / "run/initial-state.json").read_bytes())
    package = json.loads((manager.root / identity / "run/class-package.json").read_bytes())
    assert package == original.manifest()
    assert initial["player"]["hp"] == original.resources.max_hp
    assert manager.saved_run_catalog()["attempt_denominator"] == 1
    assert store.get(cmd["request_id"])["result"] == record["result"]


def test_old_submit_ignores_injected_internal_start_fields_and_creates_no_intent(service):
    manager, store = service
    data = config(_task_start_intent={"request_id": "f" * 32}, _task_start_class={"kind": "forged"})
    identity = manager.submit("run", data)
    saved = manager.job(identity)["config"]
    assert "_task_start_intent" not in saved and "_task_start_class" not in saved
    assert not store.directory.exists()


def test_unknown_and_partial_files_remain_in_inventory_and_cannot_replay(service):
    manager, store = service
    cmd = command(store)
    store.directory.mkdir()
    (store.directory / f"start-{cmd['request_id']}.request.json.pending").write_bytes(
        b'{"partial":'
    )
    (store.directory / "unattributed-residue").write_bytes(b"original bytes")
    before = files(store.directory)
    result, created = store.start(cmd)
    assert not created and result["record_state"] == "incomplete"
    assert result["result"] is None and result["projection"]["job_binding"] == "unavailable"
    catalog = store.catalog()
    assert catalog["inventory"] == {
        "known_requests": 1,
        "request_slots": 2,
        "complete": 0,
        "incomplete": 1,
        "unknown_entries": 1,
        "total_bytes": sum(map(len, before.values())),
    }
    assert len(catalog["records"]) == 1 and manager.entries() == []
    assert files(store.directory) == before


@pytest.mark.parametrize("phase", ["request", "job_commit", "result", "commit"])
def test_actual_process_interruption_never_replays_a_saved_start(tmp_path, phase):
    workspace = tmp_path / "workspace"
    script = r"""
import os,sys,json
from pathlib import Path
from concurrent.futures import Future
from maple_vision.workbench import Workbench
from maple_vision.workbench_api import RunInput
from maple_vision.task_start import TaskStartStore
root,phase=Path(sys.argv[1]),sys.argv[2]
m=Workbench(root);m.executor.shutdown(wait=True)
class Held:
 def submit(self,op,identity):
  if phase=='job_commit':os._exit(37)
  return Future()
 def shutdown(self,**kwargs):pass
m.executor=Held()
s=TaskStartStore(root,m,validate_config=lambda v:RunInput.model_validate(v).model_dump())
c={'kind':'run','job':'assassin','map_id':'builtin','seed':1,'max_steps':1,'model':'pixel','fault':'none','mission':'standard','input_profile':None,'input_confirmation':None}
command={'request_id':'3'*32,'expected_preview_sha256':s.preview({'config':c,'role_label':None})['preview_sha256'],'config':c,'role_label':None,'confirmed':True}
(root.parent/'command.json').write_text(json.dumps(command))
original=s._write
def write(access,name,raw):
 original(access,name,raw)
 suffix={'request':'.request.json','result':'.result.json','commit':'.committed.json'}.get(phase)
 if suffix and name.endswith(suffix):os._exit(37)
s._write=write
s.start(command)
raise AssertionError('fault boundary was not reached')
"""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(REPOSITORY / "src")
    process = subprocess.run(
        [sys.executable, "-c", script, str(workspace), phase],
        env=environment,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert process.returncode == 37, process.stdout + process.stderr
    cmd = json.loads((tmp_path / "command.json").read_text())
    before = files(workspace / "task-starts")
    reader = TaskStartStore(workspace, owner_check=forbid)
    record = reader.get(cmd["request_id"])
    assert record["record_state"] == ("complete" if phase == "commit" else "incomplete")
    assert record["projection"]["job_binding"] == ("absent" if phase == "request" else "matched")
    assert (
        record["result"] is None
        if phase != "commit"
        else record["result"]["dispatch"] == "accepted"
    )
    manager = Workbench(workspace)
    manager.executor.shutdown(wait=True)
    manager.executor = HeldExecutor()
    reopened = TaskStartStore(workspace, manager, validate_config=forbid)
    try:
        result, created = reopened.start(cmd)
        assert not created and result["result"] == record["result"]
        assert manager.executor.calls == []
        assert files(workspace / "task-starts") == before
    finally:
        manager.close()


def test_http_keeps_business_rejection_but_rejects_bad_envelopes_before_storage(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1") as http:
        preview = http.post("/api/task-preview", json={"config": config(), "role_label": None})
        assert preview.status_code == 200 and preview.json()["ready"]
        cmd = {
            "request_id": "5" * 32,
            "expected_preview_sha256": preview.json()["preview_sha256"],
            "config": config(seed="invalid"),
            "role_label": None,
            "confirmed": True,
        }
        for changed in ({**cmd, "confirmed": False}, {**cmd, "config": []}, {**cmd, "extra": 0}):
            assert http.post("/api/task-starts", json=changed).status_code == 422
        assert (
            http.post(
                "/api/task-starts", content=b'{"bad":', headers={"content-type": "application/json"}
            ).status_code
            == 422
        )
        assert not (tmp_path / "task-starts").exists()
        response = http.post("/api/task-starts", json=cmd)
        assert response.status_code == 201
        record = response.json()
        assert record["record_state"] == "complete"
        assert record["result"]["code"] == "invalid_configuration"
        assert http.get("/api/jobs").json() == []
        assert http.post("/api/task-starts", json=cmd).status_code == 200
        assert http.get("/api/task-starts/" + cmd["request_id"]).json() == record
        catalog = http.get("/api/task-starts").json()
        assert catalog["inventory"]["known_requests"] == 1
        assert "config" not in catalog["records"][0]
        assert "preview" not in catalog["records"][0]["result"]


def test_actual_http_run_finishes_with_original_attempt_denominator(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1") as http:
        value = http.post("/api/task-preview", json={"config": config(), "role_label": None}).json()
        cmd = {
            "request_id": "8" * 32,
            "expected_preview_sha256": value["preview_sha256"],
            "config": config(),
            "role_label": None,
            "confirmed": True,
        }
        response = http.post("/api/task-starts", json=cmd)
        assert response.status_code == 201
        result = response.json()["result"]
        app.state.manager.executor.shutdown(wait=True)
        record = http.get("/api/task-starts/" + cmd["request_id"]).json()
        assert record["projection"]["job"]["state"] == "finished"
        assert record["result"] == result
        assert app.state.manager.saved_run_catalog()["attempt_denominator"] == 1
        assert http.post("/api/task-starts", json=cmd).status_code == 200
        assert len(http.get("/api/jobs").json()) == 1
