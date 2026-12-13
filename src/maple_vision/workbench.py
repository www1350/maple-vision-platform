"""Persistent local simulator sessions and a single-worker validation queue."""

import base64
import hashlib
import json
import platform
import re
import sqlite3
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from importlib.util import find_spec
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from .catalog import canonical_json, strict_json
from .class_package import ClassPackage, load_class_package
from .failure_bundle import export_failure_bundle, verify_failure_bundle
from .input_bindings import (
    InputBindingProfile,
    normalize_key,
    verify_input_profile_confirmation,
)
from .lab import CapabilityRunConfig, RunConfig, run_episode, verify_perception, verify_run
from .local_files import read_regular
from .map_pack import MapPack, load_map_pack
from .mission_program import MissionProgram, load_mission_program
from .navigation_graph import WorldMapGraph, load_world_graph
from .offline_stop import (
    STOP_REQUEST_FILE,
    OfflineStopController,
    StopPersistenceError,
    StopUnavailable,
    load_stop_evidence,
    read_stop_request,
)
from .onnx_detector import OnnxDetector
from .owned_route_evidence import (
    OwnedRouteEvidenceConflict,
    capture_owned_route,
    collect_owned_route_projection_assets,
    validate_owned_route_registration,
)
from .runtime_pipeline import RuntimeConfig
from .saved_run_events import project_event_catalog, project_event_detail, read_event_frame
from .saved_run_evidence import (
    SavedRunEvidenceConflict,
    capture_saved_run,
    collect_saved_projection_assets,
    project_saved_run,
)
from .scene import SceneRenderer
from .sim_types import CLASS_SPECS, RULESET, SimAction
from .simulation import MAP_IDS, MAP_SPECS, Simulator, _Player
from .vision import PixelPerception
from .workspace_maps import MAP_SELECTION_PREFIX, WorkspaceMaps


class Conflict(ValueError):
    """The requested transition no longer applies."""


class SubmissionRejected(Conflict):
    """A proved rejection before inserting or scheduling a new job."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


@dataclass(frozen=True)
class PreparedRun:
    """Detached immutable preparation; every public read returns a new JSON tree."""

    _config_json: str
    _preview_json: str
    _owner: object

    @property
    def config(self) -> dict[str, Any]:
        result: dict[str, Any] = json.loads(self._config_json)
        return result

    @property
    def preview(self) -> dict[str, Any]:
        result: dict[str, Any] = json.loads(self._preview_json)
        return result

    @property
    def preview_sha256(self) -> str:
        return hashlib.sha256(self._preview_json.encode()).hexdigest()


class Workbench:
    def __init__(self, root: Path, examples: Path | None = None) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "sessions.sqlite"
        self.classes: dict[str, ClassPackage | None] = dict.fromkeys(CLASS_SPECS)
        self._fixed_maps: dict[str, MapPack | None] = {"builtin": None}
        self.world_graphs: dict[str, WorldMapGraph] = {}
        self.models: dict[str, Path | None] = {"pixel": None}
        self.missions: dict[str, MissionProgram | None] = {"standard": None}
        if examples is not None:
            if not examples.is_dir():
                raise ValueError("examples directory does not exist")
            for file in sorted((examples / "classes").glob("*.json")):
                package = load_class_package(file)
                if package.class_id in self.classes:
                    raise ValueError("duplicate class ID")
                self.classes[package.class_id] = package
            for file in sorted((examples / "maps").glob("*.json")):
                if file.stem in self._fixed_maps or file.stem.startswith(MAP_SELECTION_PREFIX):
                    raise ValueError("duplicate map selection")
                self._fixed_maps[file.stem] = load_map_pack(file)
            for file in sorted((examples / "missions").glob("*.json")):
                if file.stem in self.missions:
                    raise ValueError("duplicate mission selection")
                self.missions[file.stem] = load_mission_program(file)
            for filename in ("cms-east-hill.json", "cms-dead-forest.json", "branch-world.json"):
                path = examples / "navigation" / filename
                if path.is_file():
                    graph = load_world_graph(path)
                    if graph.id in self.world_graphs:
                        raise ValueError("duplicate world graph ID")
                    self.world_graphs[graph.id] = graph
            model = examples / "lifecycle-model"
            if (model / "model.onnx").is_file() and (model / "manifest.json").is_file():
                if find_spec("onnxruntime") is not None:
                    self.models["lifecycle-model"] = model.resolve()

        self.guard = sqlite3.connect(self.root / "owner.sqlite", timeout=0, check_same_thread=False)
        try:
            self.guard.execute("BEGIN EXCLUSIVE")
            with self.db() as db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS jobs (
                        id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL,
                        created TEXT NOT NULL, config TEXT NOT NULL, outcome TEXT, error TEXT);
                    CREATE TABLE IF NOT EXISTS key_steps (
                        sim_id TEXT NOT NULL, revision INTEGER NOT NULL, sequence INTEGER NOT NULL,
                        key_name TEXT NOT NULL, skill TEXT, accepted INTEGER NOT NULL,
                        reason TEXT NOT NULL,
                        events TEXT NOT NULL, profile_id TEXT, PRIMARY KEY(sim_id, revision));
                    CREATE TABLE IF NOT EXISTS sims (
                        id TEXT PRIMARY KEY, version INTEGER NOT NULL, initial TEXT NOT NULL,
                        current TEXT NOT NULL, saved TEXT);
                    CREATE TABLE IF NOT EXISTS run_evidence_registrations (
                        job_id TEXT PRIMARY KEY, state TEXT NOT NULL, attempts INTEGER NOT NULL,
                        manifest_sha256 TEXT, receipt TEXT, error TEXT, updated TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS owned_route_evidence_registrations (
                        attempt_id TEXT PRIMARY KEY, state TEXT NOT NULL, attempts INTEGER NOT NULL,
                        manifest_sha256 TEXT, receipt TEXT, error TEXT, updated TEXT NOT NULL);
                """)
                columns = {row["name"] for row in db.execute("PRAGMA table_info(key_steps)")}
                if "profile_id" not in columns:
                    db.execute("ALTER TABLE key_steps ADD COLUMN profile_id TEXT")
                db.execute(
                    "UPDATE jobs SET state='interrupted' WHERE state IN ('queued','running')"
                )
                db.execute(
                    "UPDATE run_evidence_registrations "
                    "SET state='error',error=COALESCE(error,'registration interrupted'),updated=? "
                    "WHERE state='registering'",
                    (datetime.now(UTC).isoformat(),),
                )
                db.execute(
                    "UPDATE owned_route_evidence_registrations "
                    "SET state='error',error=COALESCE(error,'registration interrupted'),updated=? "
                    "WHERE state='registering'",
                    (datetime.now(UTC).isoformat(),),
                )
            self.workspace_maps = WorkspaceMaps(self.root)
        except BaseException:
            self.guard.close()
            raise
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="maple-lab")
        self.lock = threading.RLock()
        self.registration_lock = threading.Lock()
        self._owned_desktop_practice_owner: object | None = None
        self._prepared_owner = object()
        self._task_start_owners: list[Any] = []
        self._closed = False
        self._run_stops: dict[str, OfflineStopController] = {}

    @contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def close(self) -> None:
        with self.lock:
            self._closed = True
        for owner in self._task_start_owners:
            owner.close()
        self._task_start_owners.clear()
        feedback = getattr(self, "_owned_desktop_feedback_owner", None)
        if feedback is not None:
            # This producer uses its own held worker so passive feedback never
            # waits on the native control queue. Direct manager shutdown must
            # still retain the same workspace lease until that worker returns.
            feedback.close(wait=True)
        self.executor.shutdown(wait=True)
        self.guard.close()

    @property
    def maps(self) -> dict[str, MapPack | None]:
        return self.map_catalog()[0]

    def map_catalog(self) -> tuple[dict[str, MapPack | None], dict[str, Any]]:
        snapshot = self.workspace_maps.snapshot()
        return {**self._fixed_maps, **snapshot.packs}, snapshot.public

    def save_map(self, data: bytes) -> dict[str, Any]:
        return self.workspace_maps.save(data)

    def check_selection(self, job: str, map_id: str, model: str) -> MapPack | None:
        if job not in self.classes or model not in self.models:
            raise ValueError("unknown class, map or perception selection")
        if map_id.startswith(MAP_SELECTION_PREFIX):
            return self.workspace_maps.get(map_id)
        if map_id not in self._fixed_maps:
            raise ValueError("unknown class, map or perception selection")
        return self._fixed_maps[map_id]

    def compatible_missions(self, pack: MapPack | None) -> list[str]:
        names = []
        for name, mission in self.missions.items():
            if mission is not None:
                try:
                    mission.bind_map_pack(pack)
                except ValueError:
                    continue
            names.append(name)
        return names

    def entries(self) -> list[dict[str, Any]]:
        with self.db() as db:
            rows = db.execute(
                "SELECT id,kind,state,created,outcome,error FROM jobs ORDER BY rowid DESC LIMIT 200"
            )
            return [dict(row) for row in rows]

    def job(self, identity: str) -> dict[str, Any]:
        with self.db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (identity,)).fetchone()
        if row is None:
            raise KeyError(identity)
        return {**dict(row), "config": json.loads(row["config"])}

    def prepare_run(self, config: dict[str, Any], *, role_label: str | None = None) -> PreparedRun:
        """Normalize actual selected configuration without IDs, sampling or execution."""
        config = json.loads(canonical_json(config))
        config.pop("_submission_context", None)
        config.pop("_task_start_intent", None)
        config.pop("_task_start_class", None)
        pack = self.check_selection(config["job"], config["map_id"], config["model"])
        # Rebuild from the selected immutable bytes, preserving the old submit contract.
        config["_map_pack"] = None if pack is None else pack.manifest()
        if config.get("input_profile") is not None:
            InputBindingProfile.from_manifest(config["input_profile"])
        if config.get("input_confirmation") is not None:
            confirmed, normalized = verify_input_profile_confirmation(config["input_confirmation"])
            task_profile = (
                None
                if config.get("input_profile") is None
                else InputBindingProfile.from_manifest(config["input_profile"])
            )
            if confirmed != task_profile:
                raise ValueError("input confirmation profile disagrees with task profile")
            config["input_confirmation"] = normalized
        if role_label is not None and (
            not isinstance(role_label, str)
            or not role_label.strip()
            or len(role_label) > 100
            or config.get("input_profile") is None
            or config.get("input_confirmation") is None
            or config["input_profile"]["profile_id"] != role_label
        ):
            raise ValueError("selected role requires its matching confirmed input profile")
        mission_id = config.get("mission", "standard")
        if mission_id not in self.missions:
            raise ValueError("unknown mission selection")
        mission = self.missions[mission_id]
        if mission is not None:
            mission.bind_map_pack(pack)
        config["mission_program"] = None if mission is None else mission.to_dict()
        package = self.classes[config["job"]]
        config_type = RunConfig if package is None else CapabilityRunConfig
        config_type(
            seed=config["seed"],
            job=config["job"],
            fault=config["fault"],
            max_steps=config["max_steps"],
        )
        if config["max_steps"] > 2500:
            raise ValueError("workbench accepts up to 2500 steps per episode")
        class_definition = (
            asdict(CLASS_SPECS[config["job"]]) if package is None else package.to_dict()
        )
        map_definition = (
            {
                "ruleset": RULESET,
                "route": list(MAP_IDS),
                "maps": [asdict(MAP_SPECS[m]) for m in MAP_IDS],
            }
            if pack is None
            else pack.to_dict()
        )
        route = MAP_IDS if pack is None else pack.map_ids
        entry_map = MAP_IDS[0] if pack is None else pack.entry_map
        stages = (
            [
                {
                    "map_id": map_id,
                    "phases": ["fight", "collect", "talk"],
                    "navigation": None,
                    "transitions": [],
                }
                for map_id in route
            ]
            if mission is None
            else [
                {"navigation": None, "transitions": [], **stage.to_dict(schema_version=3)}
                for stage in mission.stages
            ]
        )
        resources = CLASS_SPECS[config["job"]] if package is None else package.resources

        def digest(value: object) -> str:
            return hashlib.sha256(canonical_json(value).encode()).hexdigest()

        preview = {
            "schema_version": 1,
            "kind": "run",
            "selection": {
                **{k: config[k] for k in ("job", "map_id", "model")},
                "mission": mission_id,
            },
            "class_definition": {
                "kind": "builtin" if package is None else "package",
                "id": config["job"] if package is None else package.id,
                "version": None if package is None else package.version,
                "definition": class_definition,
                "content_sha256": digest(class_definition),
            },
            "map_definition": {
                "kind": "builtin" if pack is None else "package",
                "id": "builtin" if pack is None else pack.id,
                "version": None if pack is None else pack.version,
                "entry_map": entry_map,
                "definition": map_definition,
                "content_sha256": digest(map_definition),
            },
            "mission": {
                "id": mission_id,
                "schema_version": 1 if mission is None else mission.to_dict()["schema_version"],
                "conditional": False if mission is None else mission.conditional,
                "entry_map": entry_map if mission is None else mission.maps[0],
                "stages": stages,
                "content_sha256": digest(stages) if mission is None else mission.content_sha256,
            },
            "parameters": {
                **{k: config[k] for k in ("seed", "max_steps", "fault", "model")},
                "model_file_qualification": "not_checked",
                "wall_clock_duration": None,
            },
            "input": {
                "role_label": role_label,
                "profile": config.get("input_profile"),
                "confirmation": config.get("input_confirmation"),
                "receipt_sha256": (config.get("input_confirmation") or {}).get("receipt_sha256"),
            },
            "initial_state": {
                "scope": "static_synthetic_fixture",
                "map_id": entry_map,
                "x": _Player.x if pack is None else pack.get(entry_map).spawn_x,
                "y": _Player.y,
                "hp": resources.max_hp,
                "mp": resources.max_mp,
                "ammo": (200 if CLASS_SPECS[config["job"]].ammo_cost else 0)
                if package is None
                else package.resources.initial_ammo,
                "current_game_resources": "not_read",
            },
            "end_conditions": [
                "mission_complete",
                "step_budget_exhausted",
                "supervisor_terminated",
                "operator_stop",
                "execution_error",
            ],
            "cancellation": {"queued": True, "running": True},
            "ready_for_user_acceptance": False,
        }
        return PreparedRun(canonical_json(config), canonical_json(preview), self._prepared_owner)

    def submit(self, kind: str, config: dict[str, Any]) -> str:
        config = dict(config)
        if kind == "run":
            config = self.prepare_run(config).config
        elif kind in {"replay", "reinfer", "export_bundle", "verify_bundle"}:
            source = self.job(config["source"])
            expected = "export_bundle" if kind == "verify_bundle" else "run"
            if source["kind"] != expected or source["state"] != "finished":
                raise Conflict("source evidence is unavailable for this operation")
        else:
            raise ValueError("unknown operation")
        return self._enqueue(kind, config, uuid4().hex)

    def submit_prepared_run(
        self, prepared: PreparedRun, *, identity: str, intent_binding: dict[str, Any]
    ) -> str:
        if (
            type(prepared) is not PreparedRun
            or prepared._owner is not self._prepared_owner
            or not isinstance(identity, str)
            or re.fullmatch(r"[0-9a-f]{32}", identity) is None
            or set(intent_binding)
            != {"schema_version", "request_id", "command_sha256", "preview_sha256"}
            or type(intent_binding["schema_version"]) is not int
            or intent_binding["schema_version"] != 1
            or not isinstance(intent_binding["request_id"], str)
            or re.fullmatch(r"[0-9a-f]{32}", intent_binding["request_id"]) is None
            or not isinstance(intent_binding["command_sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", intent_binding["command_sha256"]) is None
            or intent_binding["preview_sha256"] != prepared.preview_sha256
        ):
            raise ValueError("invalid internal task start binding")
        config = prepared.config
        config["_task_start_intent"] = json.loads(canonical_json(intent_binding))
        config["_task_start_class"] = prepared.preview["class_definition"]
        return self._enqueue("run", config, identity)

    def _enqueue(self, kind: str, config: dict[str, Any], identity: str) -> str:
        config = json.loads(canonical_json(config))
        created = datetime.now(UTC).isoformat()
        if kind == "run":
            config["_submission_context"] = {
                "schema_version": 1,
                "captured_at": created,
                "scope": "local_workbench_submit_time",
                "environment": {
                    "system": platform.system(),
                    "release": platform.release(),
                    "machine": platform.machine(),
                    "python": platform.python_version(),
                    "implementation": platform.python_implementation(),
                },
                "selection": {
                    "job": config["job"],
                    "map_id": config["map_id"],
                    "model": config["model"],
                    "mission": config.get("mission", "standard"),
                },
            }
        with self.lock, self.db() as db:
            if self._closed:
                raise SubmissionRejected("closed", "the workbench is closing")
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM jobs WHERE id=?", (identity,)).fetchone() is not None:
                raise SubmissionRejected("job_id_conflict", "job identity already exists")
            count = db.execute(
                "SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running')"
            ).fetchone()[0]
            if count >= 4:
                raise SubmissionRejected("queue_full", "the workbench queue is full")
            db.execute(
                "INSERT INTO jobs VALUES (?,?, 'queued',?,?,NULL,NULL)",
                (identity, kind, created, json.dumps(config)),
            )
            db.commit()
            self.executor.submit(self.execute, identity)
        return identity

    def cancel(self, identity: str) -> None:
        with self.db() as db:
            if not db.execute(
                "UPDATE jobs SET state='cancelled' WHERE id=? AND state='queued'", (identity,)
            ).rowcount:
                self.job(identity)
                raise Conflict("only queued jobs can be cancelled")

    def detector(self, name: str) -> OnnxDetector | None:
        path = self.models.get(name)
        if name not in self.models:
            raise ValueError("the recorded model is not registered")
        return None if path is None else OnnxDetector(path / "model.onnx", path / "manifest.json")

    def stop_projection(self, identity: str) -> dict[str, Any]:
        """Read this exact job; never recreate a controller or resume execution."""
        with self.lock:
            row = self.job(identity)
            controller = self._run_stops.get(identity)
            closing = self._closed
        active = None if controller is None else controller.snapshot()
        can_request = (
            row["kind"] == "run"
            and row["state"] == "running"
            and not closing
            and active is not None
            and active["can_request_stop"]
        )
        path = self.root / identity / STOP_REQUEST_FILE
        request = None
        request_hash = None
        request_state = "absent"
        stop_state = "not_requested"
        detail = "尚未请求停止。"
        if row["kind"] != "run" or (row["state"] == "running" and controller is None):
            request_state = "unavailable"
            detail = "当前没有可接受停止请求的离线运行控制器。"
        if path.exists() or path.is_symlink():
            can_request = False
            try:
                raw, request = read_stop_request(path, identity)
                request_hash = hashlib.sha256(raw).hexdigest()
                # A complete JSON alone does not prove that flush/fsync returned.
                accepted = (
                    active is not None
                    and active["accepted_raw"] == raw
                    and active["fault"] is None
                    and row["state"] == "running"
                )
                sealed = False
                if (
                    row["kind"] == "run"
                    and row["state"] == "finished"
                    and row["outcome"] == "stopped"
                ):
                    run = path.parent / "run"
                    manifest_raw = read_regular(run / "manifest.json", 1 << 20, "run manifest")
                    summary_raw = read_regular(run / "summary.json", 4 << 20, "run summary")
                    manifest, summary = (
                        strict_json(manifest_raw.decode("utf-8")),
                        strict_json(summary_raw.decode("utf-8")),
                    )
                    if (
                        not isinstance(manifest, dict)
                        or not isinstance(summary, dict)
                        or manifest.get("files", {}).get("summary.json")
                        != hashlib.sha256(summary_raw).hexdigest()
                    ):
                        raise ValueError("stopped run summary does not match its manifest")
                    evidence = load_stop_evidence(run, manifest, summary, attempt_id=identity)
                    sealed = evidence is not None and evidence.request_raw == raw
                    if not sealed:
                        raise ValueError("stopped run does not bind this original stop request")
                if sealed:
                    request_state, stop_state = "recorded", "stopped"
                    detail = "原离线任务已停止，已发生的步骤及停止边界已封存。"
                elif accepted:
                    request_state, stop_state = "recorded", "requested"
                    detail = "已接受停止请求，不再派发后续动作；正在完成当前操作和证据封存。"
                else:
                    request_state, stop_state = "incomplete", "unconfirmed"
                    detail = "保留的请求无法证明已持久接受并完成停止；不会重放该请求。"
            except (OSError, ValueError, UnicodeError, KeyError, TypeError):
                request_state, stop_state = "incomplete", "unconfirmed"
                detail = "停止请求或封存证据不完整；原文件保留，不会自动重写或重放。"
        elif active is not None and (
            active["fault"] is not None or active["accepted_raw"] is not None
        ):
            can_request = False
            request_state, stop_state = "incomplete", "unconfirmed"
            detail = "停止请求的保存结果不确定；动作入口已关闭，尚不能报告已停止。"
        if request_state in {"recorded", "incomplete"} and row["state"] in {"error", "interrupted"}:
            stop_state = row["state"]
            detail = (
                "原任务执行出错；保留请求和已有文件，不将结果改写为已停止。"
                if row["state"] == "error"
                else "原任务已中断；保留请求和已有文件，重开不会恢复或重放执行。"
            )
        return {
            "schema_version": 1,
            "job_id": identity,
            "can_request_stop": bool(can_request),
            "request_state": request_state,
            "request": request,
            "request_sha256": request_hash,
            "job": {key: row[key] for key in ("id", "kind", "state", "outcome", "error")},
            "stop_state": stop_state,
            "detail": detail,
        }

    def request_stop(self, identity: str) -> tuple[bool, dict[str, Any]]:
        with self.lock:
            row = self.job(identity)
            controller = self._run_stops.get(identity)
            closing = self._closed
        if row["kind"] != "run":
            raise Conflict("only ordinary offline runs support a running stop")
        if controller is None or closing or row["state"] != "running":
            projection = self.stop_projection(identity)
            if projection["request_state"] == "recorded":
                return False, projection
            if projection["request_state"] == "incomplete":
                raise StopPersistenceError(
                    "existing stop request is unconfirmed; it will not be rewritten"
                )
            raise Conflict("only an active running offline job can accept a stop request")
        try:
            created = controller.request()
        except StopUnavailable as exc:
            raise Conflict(str(exc)) from exc
        return created, self.stop_projection(identity)

    def execute(self, identity: str) -> None:
        controller = None
        try:
            # Publish the running claim and its live controller together, before
            # model construction. Queued cancellation still races only the SQL
            # conditional claim, and never manufactures a run directory.
            with self.lock, self.db() as db:
                if not db.execute(
                    "UPDATE jobs SET state='running' WHERE id=? AND state='queued'", (identity,)
                ).rowcount:
                    return
                # Keep the successful claim even if mkdir fails. Rolling it
                # back would reopen queued cancellation before the error write.
                db.commit()
                row = db.execute("SELECT * FROM jobs WHERE id=?", (identity,)).fetchone()
                config = json.loads(row["config"])
                location = self.root / identity
                location.mkdir()
                kind = row["kind"]
                if kind == "run":
                    controller = OfflineStopController(identity, location / STOP_REQUEST_FILE)
                    self._run_stops[identity] = controller
            if kind == "run":
                if "_task_start_intent" in config:
                    # New explicit starts execute the class bytes reviewed before queueing.
                    frozen = config["_task_start_class"]
                    definition = frozen["definition"]
                    if (
                        hashlib.sha256(canonical_json(definition).encode()).hexdigest()
                        != frozen["content_sha256"]
                    ):
                        raise ValueError("frozen task class content changed")
                    if frozen["kind"] == "package":
                        package = ClassPackage.from_dict(definition)
                        if (
                            package.class_id != config["job"]
                            or package.id != frozen["id"]
                            or package.version != frozen["version"]
                        ):
                            raise ValueError("frozen task class identity changed")
                    elif frozen["kind"] == "builtin":
                        package = None
                        if canonical_json(asdict(CLASS_SPECS[config["job"]])) != canonical_json(
                            definition
                        ):
                            raise ValueError("frozen builtin class differs from this runtime")
                    else:
                        raise ValueError("unknown frozen task class kind")
                else:
                    package = self.classes[config["job"]]
                factory = RunConfig if package is None else CapabilityRunConfig
                # New submissions bind the map at queue time. The fallback keeps
                # historical task records readable without inventing a snapshot.
                pack = (
                    self.maps[config["map_id"]]
                    if "_map_pack" not in config
                    else None
                    if config["_map_pack"] is None
                    else MapPack.from_manifest(config["_map_pack"])
                )
                result = run_episode(
                    location / "run",
                    factory(config["seed"], config["job"], config["max_steps"], config["fault"], 8),
                    self.detector(config["model"]),
                    map_pack=pack,
                    class_package=package,
                    runtime=RuntimeConfig(
                        mission=MissionProgram.from_dict(config["mission_program"])
                        if config.get("mission_program") is not None
                        else None
                    ),
                    input_profile=InputBindingProfile.from_manifest(config["input_profile"])
                    if config.get("input_profile") is not None
                    else None,
                    input_confirmation=config.get("input_confirmation"),
                    stop_controller=controller,
                )
            else:
                source = self.job(config["source"])
                base = self.root / source["id"]
                if kind == "replay":
                    result = verify_run(base / "run")
                elif kind == "reinfer":
                    result = verify_perception(
                        base / "run", detector=self.detector(source["config"]["model"])
                    )
                elif kind == "export_bundle":
                    result = export_failure_bundle(base / "run", location / "bundle")
                else:
                    result = verify_failure_bundle(base / "bundle")
            (location / "result.json").write_text(
                json.dumps(result, allow_nan=False), encoding="utf-8"
            )
            outcome = str(result["status"]) if kind == "run" else "verified"
            with self.db() as db:
                db.execute(
                    "UPDATE jobs SET state='finished',outcome=? WHERE id=?", (outcome, identity)
                )
            if kind == "run":
                try:
                    self.register_run_evidence(identity)
                except Exception:
                    # Completion and evidence registration are deliberately separate states.
                    pass
        except Exception as exc:
            if controller is not None:
                # Model construction, following-frame inference and sealing run
                # outside the action gate. Select their error terminal under
                # that same gate before publishing it to the job database.
                controller.worker_finished()
            with self.db() as db:
                db.execute(
                    "UPDATE jobs SET state='error',error=? WHERE id=? AND state='running'",
                    (f"{type(exc).__name__}: {exc}"[:1000], identity),
                )
        finally:
            if controller is not None:
                controller.worker_finished()
                with self.lock:
                    self._run_stops.pop(identity, None)

    def register_run_evidence(self, identity: str) -> dict[str, Any]:
        # The owner database lock guarantees one Workbench process. Serialize the
        # remaining worker/HTTP entry points so a stale retry cannot reopen a
        # registration that another caller already made immutable.
        with self.registration_lock:
            return self._register_run_evidence(identity)

    def _register_run_evidence(self, identity: str) -> dict[str, Any]:
        row = self.job(identity)
        if row["kind"] != "run" or row["state"] != "finished":
            raise Conflict("only a completed run can be registered as saved evidence")
        now = datetime.now(UTC).isoformat()
        with self.db() as db:
            existing = db.execute(
                "SELECT * FROM run_evidence_registrations WHERE job_id=?", (identity,)
            ).fetchone()
            if existing is not None and existing["state"] == "registered":
                receipt = json.loads(existing["receipt"])
                captured = capture_saved_run(
                    self.root / identity / "run", identity, row["config"].get("_submission_context")
                )
                if canonical_json(captured.receipt) != canonical_json(receipt):
                    raise SavedRunEvidenceConflict("registered run bytes or receipt changed")
                return self.evidence_registration(identity)
            attempts = 1 if existing is None else existing["attempts"] + 1
            db.execute(
                """
                INSERT INTO run_evidence_registrations
                    (job_id,state,attempts,manifest_sha256,receipt,error,updated)
                VALUES (?, 'registering', ?, NULL, NULL, NULL, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    state='registering', attempts=excluded.attempts,
                    manifest_sha256=NULL, receipt=NULL, error=NULL, updated=excluded.updated
                """,
                (identity, attempts, now),
            )
        try:
            captured = capture_saved_run(
                self.root / identity / "run", identity, row["config"].get("_submission_context")
            )
        except Exception as exc:
            with self.db() as db:
                db.execute(
                    "UPDATE run_evidence_registrations "
                    "SET state='error',error=?,updated=? "
                    "WHERE job_id=? AND state='registering'",
                    (
                        f"{type(exc).__name__}: {exc}"[:1000],
                        datetime.now(UTC).isoformat(),
                        identity,
                    ),
                )
            raise
        with self.db() as db:
            db.execute(
                """UPDATE run_evidence_registrations
                   SET state='registered',manifest_sha256=?,receipt=?,error=NULL,updated=?
                   WHERE job_id=? AND state!='registered'""",
                (
                    captured.receipt["source_manifest"]["sha256"],
                    captured.receipt_json,
                    datetime.now(UTC).isoformat(),
                    identity,
                ),
            )
        return self.evidence_registration(identity)

    def evidence_registration(self, identity: str) -> dict[str, Any]:
        job = self.job(identity)
        source_id = identity
        denominator = 1
        if job["kind"] != "run":
            source_id = job["config"]["source"]
            while self.job(source_id)["kind"] != "run":
                source_id = self.job(source_id)["config"]["source"]
            denominator = 0
        with self.db() as db:
            row = db.execute(
                "SELECT * FROM run_evidence_registrations WHERE job_id=?", (source_id,)
            ).fetchone()
        if row is None:
            return {
                "state": "unregistered",
                "attempt_id": source_id,
                "referenced_by_job_id": identity,
                "attempt_denominator_contribution": denominator,
            }
        result = dict(row)
        result["attempt_id"] = source_id
        result["referenced_by_job_id"] = identity
        result["attempt_denominator_contribution"] = denominator
        if result["receipt"] is not None:
            result["receipt"] = json.loads(result["receipt"])
        return result

    def _owned_route_root(self, attempt_id: str) -> Path:
        return self.root / "owned-route-evidence" / attempt_id

    def register_owned_route_evidence(self, source: Path) -> dict[str, Any]:
        """Import one already-sealed route without executing its producer."""

        captured = capture_owned_route(Path(source))
        attempt_id = captured.receipt["attempt_id"]
        with self.registration_lock:
            with self.db() as db:
                if db.execute("SELECT 1 FROM jobs WHERE id=?", (attempt_id,)).fetchone():
                    raise Conflict("owned route attempt identity conflicts with a Workbench job")
                existing = db.execute(
                    "SELECT * FROM owned_route_evidence_registrations WHERE attempt_id=?",
                    (attempt_id,),
                ).fetchone()
                if existing is not None and existing["state"] == "registered":
                    receipt = json.loads(existing["receipt"])
                    validate_owned_route_registration(self._owned_route_root(attempt_id), receipt)
                    if canonical_json(captured.receipt) != canonical_json(receipt):
                        raise OwnedRouteEvidenceConflict(
                            "owned route attempt identity is already bound to different bytes"
                        )
                    return self.owned_route_evidence_registration(attempt_id)
                attempts = 1 if existing is None else existing["attempts"] + 1
                db.execute(
                    """
                    INSERT INTO owned_route_evidence_registrations
                        (attempt_id,state,attempts,manifest_sha256,receipt,error,updated)
                    VALUES (?, 'registering', ?, NULL, NULL, NULL, ?)
                    ON CONFLICT(attempt_id) DO UPDATE SET
                        state='registering', attempts=excluded.attempts,
                        manifest_sha256=NULL, receipt=NULL, error=NULL, updated=excluded.updated
                    """,
                    (attempt_id, attempts, datetime.now(UTC).isoformat()),
                )
            try:
                parent = self.root / "owned-route-evidence"
                if parent.exists() and (
                    parent.is_symlink() or not parent.is_dir() or parent.resolve() != parent
                ):
                    raise ValueError("owned route evidence storage changed")
                parent.mkdir(parents=True, exist_ok=True)
                target = self._owned_route_root(attempt_id)
                if target.exists():
                    validate_owned_route_registration(target, captured.receipt)
                else:
                    with TemporaryDirectory(prefix="route-registration-", dir=parent) as temporary:
                        stage = Path(temporary)
                        for relative, raw in captured.files.items():
                            path = stage / relative
                            path.parent.mkdir(parents=True, exist_ok=True)
                            path.write_bytes(raw)
                        validate_owned_route_registration(stage, captured.receipt)
                        stage.rename(target)
            except Exception as exc:
                with self.db() as db:
                    db.execute(
                        "UPDATE owned_route_evidence_registrations "
                        "SET state='error',error=?,updated=? "
                        "WHERE attempt_id=? AND state='registering'",
                        (
                            f"{type(exc).__name__}: {exc}"[:1000],
                            datetime.now(UTC).isoformat(),
                            attempt_id,
                        ),
                    )
                raise
            with self.db() as db:
                db.execute(
                    """UPDATE owned_route_evidence_registrations
                       SET state='registered',manifest_sha256=?,receipt=?,error=NULL,updated=?
                       WHERE attempt_id=? AND state='registering'""",
                    (
                        captured.receipt["source_manifest"]["sha256"],
                        captured.receipt_json,
                        datetime.now(UTC).isoformat(),
                        attempt_id,
                    ),
                )
            return self.owned_route_evidence_registration(attempt_id)

    def owned_route_evidence_registration(self, attempt_id: str) -> dict[str, Any]:
        with self.db() as db:
            row = db.execute(
                "SELECT * FROM owned_route_evidence_registrations WHERE attempt_id=?",
                (attempt_id,),
            ).fetchone()
        if row is None:
            raise KeyError(attempt_id)
        result = dict(row)
        result["attempt_denominator_contribution"] = 1
        if result["receipt"] is not None:
            result["receipt"] = json.loads(result["receipt"])
        if result["state"] == "registered":
            try:
                validate_owned_route_registration(
                    self._owned_route_root(attempt_id), result["receipt"]
                )
            except Exception as exc:
                result["evidence_availability"] = "invalid"
                result["evidence_error"] = f"{type(exc).__name__}: {exc}"[:1000]
            else:
                result["evidence_availability"] = "available"
                result["evidence_error"] = None
        else:
            result["evidence_availability"] = "unavailable"
            result["evidence_error"] = result.get("error")
        return result

    def saved_run_catalog(self) -> dict[str, Any]:
        with self.db() as db:
            # sqlite3 does not start a read transaction for these SELECTs by
            # itself. Keep totals and displayed rows on one snapshot, including
            # while another connection commits a registration in WAL mode.
            db.execute("BEGIN")
            counts = db.execute(
                """SELECT COUNT(*) AS attempts,
                          COALESCE(SUM(CASE WHEN reg.state='registered' THEN 1 ELSE 0 END),0)
                              AS registered
                   FROM jobs
                   LEFT JOIN run_evidence_registrations AS reg ON reg.job_id=jobs.id
                   WHERE jobs.kind='run' AND jobs.state='finished'"""
            ).fetchone()
            rows = db.execute(
                """SELECT jobs.id AS job_id,
                          COALESCE(reg.state,'unregistered') AS state,
                          COALESCE(reg.attempts,0) AS attempts,
                          reg.manifest_sha256,reg.receipt,reg.error,reg.updated
                   FROM jobs
                   LEFT JOIN run_evidence_registrations AS reg ON reg.job_id=jobs.id
                   WHERE jobs.kind='run' AND jobs.state='finished'
                   ORDER BY jobs.rowid DESC LIMIT 200"""
            ).fetchall()
            route_counts = db.execute(
                """SELECT COUNT(*) AS attempts,
                          COALESCE(SUM(CASE WHEN state='registered' THEN 1 ELSE 0 END),0)
                              AS registered
                   FROM owned_route_evidence_registrations"""
            ).fetchone()
            route_rows = db.execute(
                """SELECT attempt_id,state,attempts,manifest_sha256,receipt,error,updated
                   FROM owned_route_evidence_registrations
                   ORDER BY rowid DESC LIMIT 200"""
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            receipt = None if item.pop("receipt") is None else json.loads(row["receipt"])
            if receipt is not None:
                item.update(
                    attempt_id=receipt["attempt_id"],
                    producer=receipt["producer"],
                    result=receipt["result"],
                    trace=receipt["trace"],
                    screenshots=receipt["screenshots"],
                    registration_sha256=receipt["registration_sha256"],
                )
            items.append(item)
        for row in route_rows:
            item = dict(row)
            receipt = None if item.pop("receipt") is None else json.loads(row["receipt"])
            if receipt is not None:
                item.update(
                    producer=receipt["producer"],
                    result=receipt["result"],
                    trace=receipt["trace"],
                    screenshots=receipt["screenshots"],
                    registration_sha256=receipt["registration_sha256"],
                )
            if item["state"] == "registered" and receipt is not None:
                try:
                    validate_owned_route_registration(
                        self._owned_route_root(item["attempt_id"]), receipt
                    )
                except Exception as exc:
                    item["evidence_availability"] = "invalid"
                    item["evidence_error"] = f"{type(exc).__name__}: {exc}"[:1000]
                else:
                    item["evidence_availability"] = "available"
                    item["evidence_error"] = None
            else:
                item["evidence_availability"] = "unavailable"
                item["evidence_error"] = item.get("error")
            items.append(item)
        return {
            "schema_version": 1,
            "kind": "saved_workbench_run_evidence_catalog",
            "runs": items,
            "attempt_denominator": counts["attempts"] + route_counts["attempts"],
            "registered_attempts": counts["registered"] + route_counts["registered"],
            "producer_counts": {
                "workbench_offline_run": {
                    "attempts": counts["attempts"],
                    "registered": counts["registered"],
                },
                "owned_live_route_execution": {
                    "attempts": route_counts["attempts"],
                    "registered": route_counts["registered"],
                },
            },
            "derived_jobs_increase_denominator": False,
            "ready_for_user_acceptance": False,
        }

    def _saved_event_source(self, identity: str) -> tuple[Path, dict[str, Any]]:
        job = self.job(identity)
        if job["kind"] != "run" or job["state"] != "finished":
            raise Conflict("event viewing requires a finished ordinary offline run")
        registration = self.evidence_registration(identity)
        if registration["state"] != "registered" or registration["attempt_id"] != identity:
            raise Conflict("saved run event registration is unavailable")
        receipt = registration.get("receipt")
        if (
            not isinstance(receipt, dict)
            or receipt.get("attempt_id") != identity
            or receipt.get("source_job_id") != identity
        ):
            raise Conflict("saved run event receipt differs from the requested job")
        return self.root / identity / "run", receipt

    def saved_run_events(
        self, identity: str, *, offset: int = 0, limit: int = 16, category: str = "all"
    ) -> dict[str, Any]:
        root, receipt = self._saved_event_source(identity)
        return project_event_catalog(root, receipt, offset=offset, limit=limit, category=category)

    def saved_run_event(
        self, identity: str, event_id: str, registration_sha256: str
    ) -> dict[str, Any]:
        root, receipt = self._saved_event_source(identity)
        return project_event_detail(root, receipt, event_id, registration_sha256)

    def saved_run_event_frame(
        self, identity: str, event_id: str, side: str, registration_sha256: str
    ) -> bytes:
        root, receipt = self._saved_event_source(identity)
        return read_event_frame(root, receipt, event_id, side, registration_sha256)

    def saved_run_projection(
        self,
        identity: str,
        *,
        trace_offset: int = 0,
        trace_limit: int = 16,
        frame_sequences: list[int] | tuple[int, ...] = (),
    ) -> dict[str, Any]:
        try:
            registration = self.evidence_registration(identity)
        except KeyError:
            registration = self.owned_route_evidence_registration(identity)
            if registration["state"] != "registered":
                raise Conflict("owned route evidence registration is unavailable")
            projection, _ = collect_owned_route_projection_assets(
                self._owned_route_root(identity),
                registration["receipt"],
                trace_offset=trace_offset,
                trace_limit=trace_limit,
                frame_sequences=frame_sequences,
            )
            return projection
        if registration["state"] != "registered":
            raise Conflict("saved run evidence registration is unavailable")
        source_id = registration["attempt_id"]
        return project_saved_run(
            self.root / source_id / "run",
            registration["receipt"],
            trace_offset=trace_offset,
            trace_limit=trace_limit,
            frame_sequences=frame_sequences,
        )

    def saved_run_projection_assets(
        self,
        identity: str,
        *,
        trace_offset: int = 0,
        trace_limit: int = 16,
        frame_sequences: list[int] | tuple[int, ...] = (),
    ) -> tuple[dict[str, Any], dict[str, bytes]]:
        try:
            registration = self.evidence_registration(identity)
        except KeyError:
            registration = self.owned_route_evidence_registration(identity)
            if registration["state"] != "registered":
                raise Conflict("owned route evidence registration is unavailable")
            return collect_owned_route_projection_assets(
                self._owned_route_root(identity),
                registration["receipt"],
                trace_offset=trace_offset,
                trace_limit=trace_limit,
                frame_sequences=frame_sequences,
            )
        if registration["state"] != "registered":
            raise Conflict("saved run evidence registration is unavailable")
        source_id = registration["attempt_id"]
        return collect_saved_projection_assets(
            self.root / source_id / "run",
            registration["receipt"],
            trace_offset=trace_offset,
            trace_limit=trace_limit,
            frame_sequences=frame_sequences,
        )

    def evidence_dir(self, identity: str) -> Path | None:
        job = self.job(identity)
        if job["state"] != "finished":
            return None
        if job["kind"] == "run":
            return self.root / identity / "run"
        if job["kind"] == "export_bundle":
            return self.root / identity / "bundle"
        return self.evidence_dir(job["config"]["source"])

    def detail(self, identity: str) -> dict[str, Any]:
        row = self.job(identity)
        path = self.evidence_dir(identity)
        frames = (
            []
            if path is None
            else sorted(
                f.stem for f in (path / "frames").glob("*.png") if re.fullmatch(r"[0-9]{6}", f.stem)
            )
        )
        if path is not None and (path / "final.png").is_file():
            frames.append("final")
        result = None
        if row["state"] == "finished":
            result = json.loads((self.root / identity / "result.json").read_text(encoding="utf-8"))
        return {
            **row,
            "frames": frames,
            "result": result,
            "evidence_registration": self.evidence_registration(identity),
        }

    def frame(self, identity: str, name: str) -> Path:
        path = self.evidence_dir(identity)
        if path is None or (name != "final" and not re.fullmatch(r"[0-9]{6}", name)):
            raise KeyError(name)
        png = path / "final.png" if name == "final" else path / "frames" / (name + ".png")
        if not png.is_file():
            raise KeyError(name)
        return png

    def trace(self, identity: str, offset: int) -> list[dict[str, Any]]:
        path = self.evidence_dir(identity)
        if path is None:
            return []
        trace = path / "trace.jsonl"
        if not trace.is_file():
            trace = path / "source-run" / "trace.jsonl"
        with trace.open(encoding="utf-8") as f:
            return [json.loads(line) for line in islice(f, offset, offset + 4)]

    def create_sim(self, job: str, map_id: str, seed: int) -> dict[str, Any]:
        pack = self.check_selection(job, map_id, "pixel")
        sim = Simulator(
            seed,
            job,
            map_id="meadow" if pack is None else pack.entry_map,
            map_pack=pack,
            class_package=self.classes[job],
        )
        identity = uuid4().hex
        state = json.dumps(sim.save())
        with self.db() as db:
            db.execute("INSERT INTO sims VALUES (?,0,?,?,NULL)", (identity, state, state))
        return self.sim_view(sim, identity, 0)

    def session(
        self,
        identity: str,
        mode: str,
        version: int | None = None,
        action: SimAction | None = None,
        *,
        key: str | None = None,
        bindings: dict[str, str] | None = None,
        profile_id: str | None = None,
    ) -> dict[str, Any]:
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sims WHERE id=?", (identity,)).fetchone()
            if row is None:
                raise KeyError(identity)
            if mode != "read" and version != row["version"]:
                raise Conflict("session changed; refresh its current revision")
            current = row["current"]
            if mode == "reset":
                current = row["initial"]
            elif mode == "restore":
                if row["saved"] is None:
                    raise Conflict("no saved state")
                current = row["saved"]
            elif mode not in {"read", "step", "save", "key-step"}:
                raise ValueError("unknown session operation")
            sim = Simulator.restore(json.loads(current))
            receipt: dict[str, Any] | None = None
            if mode == "key-step":
                if profile_id is not None and not 1 <= len(profile_id.strip()) <= 100:
                    raise ValueError("invalid profile ID")
                if not key:
                    raise ValueError("invalid or duplicate key")
                if not normalize_key(key):
                    raise ValueError("invalid or duplicate key")
                if bindings:
                    profile = InputBindingProfile.from_key_map(
                        profile_id or "interactive", bindings
                    )
                    skill, action = profile.action_for_key(key, sim.job, sim.class_package)
                else:
                    skill, action = None, None
                if action is None:
                    receipt = {
                        "accepted": False,
                        "reason": "unbound_key" if skill is None else "unsupported_skill",
                        "events": (),
                    }
                else:
                    result = sim.step(action)
                    receipt = {
                        "accepted": result.accepted,
                        "reason": result.reason,
                        "events": result.events,
                    }
                    current = json.dumps(sim.save())
                db.execute(
                    "INSERT INTO key_steps (sim_id, revision, sequence, key_name, skill, "
                    "accepted, reason, events, profile_id) VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        identity,
                        row["version"] + 1,
                        sim.snapshot().sequence,
                        key,
                        skill,
                        receipt["accepted"],
                        receipt["reason"],
                        json.dumps(receipt["events"]),
                        profile_id,
                    ),
                )
            if mode == "step":
                if action is None:
                    raise ValueError("an action is required")
                receipt = asdict(sim.step(action))
                current = json.dumps(sim.save())
            revision = int(row["version"])
            if mode != "read":
                revision += 1
                db.execute(
                    "UPDATE sims SET version=?,current=?,saved=? WHERE id=?",
                    (revision, current, current if mode == "save" else row["saved"], identity),
                )
        return {**self.sim_view(sim, identity, revision), "receipt": receipt}

    @staticmethod
    def sim_view(sim: Simulator, identity: str, revision: int) -> dict[str, Any]:
        snapshot = sim.snapshot()
        frame = SceneRenderer(map_pack=sim.map_pack).render(snapshot)
        markers = None if sim.map_pack is None else sim.map_pack.markers
        obs = PixelPerception(map_markers=markers).observe(frame)
        return {
            "id": identity,
            "revision": revision,
            "sequence": frame.sequence,
            "timestamp_ms": frame.timestamp_ms,
            "ground_truth": asdict(snapshot),
            "observation": asdict(obs),
            "image": base64.b64encode(frame.png_bytes()).decode(),
        }
