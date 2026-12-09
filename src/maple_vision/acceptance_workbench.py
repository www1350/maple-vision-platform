"""Saved-state D07 workbench operations, with no model, replay or game input.

Only the server supplies binding facts. An explicit recorded observation never
establishes release qualification; current ordinary drafts remain unqualified.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from .acceptance_ledger import (
    MAX_EXPORT_BYTES,
    MAX_PLAN_BYTES,
    OBSERVATION_SCOPE,
    AcceptanceConflict,
    AcceptanceLedger,
    _unresolved,
)
from .acceptance_resources import materialize_packaged_plan, observed_binding
from .catalog import canonical_json, strict_json
from .feedback_bundle import FeedbackConflict, FeedbackStore, _recording_ranges
from .local_environment import observe_local_resources
from .local_files import publish_new, read_regular
from .recording_feedback import CapturedRecordingProjection, validate_recording_projection_metadata

MAX_WORKBENCH_EVIDENCE = 128
FEEDBACK_EXTENSIONS = {".png", ".txt", ".log", ".json", ".jsonl"}
BindingProvider = Callable[[dict[str, Any]], dict[str, Any]]
SavedRunProvider = Callable[[], dict[str, Any]]
SavedRunProjectionAssetsProvider = Callable[..., tuple[dict[str, Any], dict[str, bytes]]]
MAX_SAVED_RUN_PROJECTIONS = 128
MAX_SAVED_RUN_PROJECTION_BYTES = 16 << 20
MAX_RECORDING_PROJECTIONS = 128
MAX_RECORDING_RECEIPT_BYTES = 64 << 10
RecordingCatalogProvider = Callable[[], dict[str, Any]]
RecordingProjectionProvider = Callable[..., CapturedRecordingProjection]


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _id(value: str, length: int = 32) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{" + str(length) + "}", value) is None:
        raise ValueError("invalid saved acceptance identity")
    return value


class AcceptanceWorkbench:
    """A durable local UI boundary around the existing append-only ledger.

    ``binding_provider`` is a trusted server integration seam, not HTTP input.
    Tests use explicitly authored context; production uses observed facts and
    retains unknown release/package/support identities.
    """

    def __init__(
        self,
        root: Path,
        *,
        binding_provider: BindingProvider | None = None,
        installed_bundle: Path | None = None,
        resource_workspace: Path | None = None,
        saved_run_provider: SavedRunProvider | None = None,
        saved_run_projection_assets_provider: SavedRunProjectionAssetsProvider | None = None,
        recording_catalog_provider: RecordingCatalogProvider | None = None,
        recording_projection_provider: RecordingProjectionProvider | None = None,
    ) -> None:
        root = Path(root).absolute()
        if any(path.is_symlink() for path in (root, *root.parents)):
            raise ValueError("acceptance workspace cannot traverse a symlink")
        plan_path = materialize_packaged_plan(root)
        self.ledger = AcceptanceLedger(root, plan_path)
        self.root = self.ledger.root
        self._resource_workspace = self.root if resource_workspace is None else resource_workspace
        self._binding_provider = binding_provider or (
            lambda plan: observed_binding(plan, bundle_root=installed_bundle)
        )
        self._saved_run_provider = saved_run_provider
        self._saved_run_projection_assets_provider = saved_run_projection_assets_provider
        self._recording_catalog_provider = recording_catalog_provider
        self._recording_projection_provider = recording_projection_provider

    def configure_recording_sources(
        self,
        catalog_provider: RecordingCatalogProvider,
        projection_provider: RecordingProjectionProvider,
    ) -> None:
        """Bind the API's configured sessions; this is never an HTTP input."""
        self._recording_catalog_provider = catalog_provider
        self._recording_projection_provider = projection_provider

    def _recording_evidence(self) -> dict[str, Any]:
        catalog = (
            {"configured": False, "sessions": []}
            if self._recording_catalog_provider is None
            else self._recording_catalog_provider()
        )
        return {
            "configured": catalog["configured"],
            "sessions": deepcopy(catalog["sessions"]),
            "scope": "configured_saved_recording_sessions",
            "is_execution_attempt": False,
            "ready_for_user_acceptance": False,
        }

    def recording_catalog(self, ledger_id: str) -> dict[str, Any]:
        snapshot = self._reader(ledger_id).get(ledger_id)
        return {
            **self._recording_evidence(),
            "ledger_id": ledger_id,
            "ledger_revision": snapshot["revision"],
        }

    def _saved_runs(self) -> dict[str, Any]:
        if self._saved_run_provider is None:
            return {
                "schema_version": 1,
                "kind": "saved_workbench_run_evidence_catalog",
                "runs": [],
                "configured": False,
                "ready_for_user_acceptance": False,
            }
        value = self._saved_run_provider()
        if (
            not isinstance(value, dict)
            or value.get("kind") != "saved_workbench_run_evidence_catalog"
        ):
            raise ValueError("invalid saved run evidence provider")
        return {**value, "configured": True, "ready_for_user_acceptance": False}

    def _context_binding(self) -> dict[str, Any]:
        return self.ledger.binding_preview(self._binding_provider(self.ledger.plan_snapshot()))

    def _reader(self, ledger_id: str) -> AcceptanceLedger:
        """Open an old record against its own captured plan, for read/export only."""
        raw = self.ledger.saved_plan_bytes(ledger_id)
        digest = _sha(raw)
        if digest == self.ledger.plan_sha256:
            return self.ledger
        parent = self.root / "plans"
        if self.root.resolve() != self.root or parent.resolve() != parent or not parent.is_dir():
            raise ValueError("saved acceptance plan directory changed")
        target = parent / (digest + ".json")
        try:
            publish_new(target, raw, MAX_PLAN_BYTES, "historical acceptance plan")
        except FileExistsError:
            if read_regular(target, MAX_PLAN_BYTES, "historical acceptance plan") != raw:
                raise ValueError("saved historical acceptance plan changed") from None
        return AcceptanceLedger(
            self.root,
            target,
            read_only=True,
            case_evidence_verifier=self.ledger.case_evidence_verifier,
        )

    def catalog(self, *, offset: int = 0, limit: int = 25) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "plan": self.ledger.plan_snapshot(),
            "plan_sha256": self.ledger.plan_sha256,
            "context": {
                "binding": self._context_binding(),
                "mode": "development",
                "title": "研发记录 · 统一验收尚未开放",
                "ready_for_user_acceptance": False,
                "user_action_required_now": False,
            },
            "saved_run_evidence": self._saved_runs(),
            **self.ledger.list_summaries(offset=offset, limit=limit),
            "ready_for_user_acceptance": False,
            "user_action_required_now": False,
        }

    def current_environment(self) -> dict[str, Any]:
        """Observe the running workbench without selecting a ledger or collecting game data."""
        plan = self.ledger.plan_snapshot()
        binding = self.ledger.binding_preview(self._binding_provider(plan))
        environment = binding["environment"] or {}
        observed = {}
        for name, fields in {
            "os": ("system", "release", "version", "machine"),
            "python": ("implementation", "version"),
            "package": ("name", "version", "fingerprint_sha256"),
        }.items():
            group = environment.get(name)
            observed[name] = {
                key: group.get(key) if isinstance(group, dict) else None for key in fields
            }
        installation = environment.get("installation")
        package_identity = binding["release_configuration"]["package_identity"]
        source_commit = binding["release_configuration"]["source_commit"]
        verified_wheel = (
            isinstance(installation, dict)
            and installation.get("source_identity_origin")
            == "local_manifest_claim_with_package_bytes_bound"
            and installation.get("installed_files_match_wheel") is True
            and isinstance(installation.get("source_checkout"), dict)
            and installation["source_checkout"].get("commit") == source_commit
            and source_commit is not None
            and package_identity is not None
            and installation.get("wheel") == package_identity
        )
        supported = plan["support_matrix"].get("supported_combinations")
        release = plan["release_configuration"]
        return {
            "plan_sha256": self.ledger.plan_sha256,
            "observed": observed,
            # Changing host counters must never enter the frozen ledger binding.
            "resources": observe_local_resources(self._resource_workspace),
            "installed_wheel": package_identity if verified_wheel else None,
            "manifest_source_commit": source_commit if verified_wheel else None,
            "declared_requirements": {
                key: None if _unresolved(release[key]) else release[key]
                for key in (
                    "minimum_supported_windows_environment",
                    "minimum_free_storage",
                    "installation_permissions",
                    "installation_network_requirement",
                )
            },
            "supported_combination_count": len(supported) if isinstance(supported, list) else None,
            "live_compatibility_checked": False,
        }

    @staticmethod
    def _evidence_id(ledger_id: str, reference: dict[str, Any]) -> str:
        return _sha(canonical_json({"ledger_id": ledger_id, **reference}).encode("utf-8"))

    def _references(self, snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
        references = {}
        for entry in snapshot["history"]:
            for reference in entry["evidence"]:
                token = self._evidence_id(snapshot["ledger_id"], reference)
                references[token] = reference
                if len(references) > MAX_WORKBENCH_EVIDENCE:
                    raise ValueError(
                        "saved acceptance evidence exceeds the workbench inventory limit"
                    )
        return references

    def _saved_run_projection_references(
        self, snapshot: dict[str, Any]
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        parent = self.root / "saved-run-projections" / snapshot["ledger_id"]
        if not parent.exists():
            return {}, []
        if parent.is_symlink() or not parent.is_dir() or parent.resolve() != parent:
            raise FeedbackConflict("已保存的任务投影目录发生变化。")
        directories = sorted(parent.iterdir(), key=lambda path: path.name)
        if len(directories) > MAX_SAVED_RUN_PROJECTIONS:
            raise FeedbackConflict("已保存的任务投影超过本地数量限制。")
        references = {}
        summaries = []
        for directory in directories:
            if (
                directory.is_symlink()
                or not directory.is_dir()
                or re.fullmatch(r"[0-9a-f]{64}", directory.name) is None
            ):
                raise FeedbackConflict("已保存的任务投影目录无效。")
            raw = read_regular(
                directory / "receipt.json", MAX_PLAN_BYTES, "saved run projection receipt"
            )
            receipt = strict_json(raw.decode("utf-8"))
            schema_version = receipt.get("schema_version") if isinstance(receipt, dict) else None
            identity_keys = {
                "ledger_id",
                "ledger_revision",
                "plan_sha256",
                "binding_sha256",
                "attempt_id",
                "registration_sha256",
                "trace",
                "screenshots",
                "files",
            }
            if schema_version == 2:
                identity_keys.add("producer")
            if (
                not isinstance(receipt, dict)
                or set(receipt)
                != {
                    "schema_version",
                    "kind",
                    "projection_id",
                    *identity_keys,
                    "ready_for_user_acceptance",
                }
                or type(schema_version) is not int
                or schema_version not in {1, 2}
                or receipt.get("kind") != "acceptance_saved_run_projection"
                or receipt.get("projection_id") != directory.name
                or receipt.get("ledger_id") != snapshot["ledger_id"]
                or receipt.get("plan_sha256") != snapshot["plan_sha256"]
                or receipt.get("binding_sha256") != snapshot["binding_sha256"]
                or type(receipt.get("ledger_revision")) is not int
                or receipt["ledger_revision"] > snapshot["revision"]
                or not isinstance(receipt.get("files"), list)
                or receipt.get("ready_for_user_acceptance") is not False
            ):
                raise FeedbackConflict("已保存的任务投影与验收记录不一致。")
            identity = {key: receipt[key] for key in identity_keys}
            if _sha(canonical_json(identity).encode("utf-8")) != receipt["projection_id"]:
                raise FeedbackConflict("已保存的任务投影身份发生变化。")
            files = receipt["files"]
            expected = {"receipt.json"}
            for row in files:
                if (
                    not isinstance(row, dict)
                    or set(row) != {"path", "sha256", "bytes"}
                    or not isinstance(row["path"], str)
                    or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", row["path"]) is None
                    or row["path"] in expected
                ):
                    raise FeedbackConflict("已保存的任务投影清单无效。")
                path = directory / row["path"]
                contents = read_regular(path, MAX_SAVED_RUN_PROJECTION_BYTES, "run projection")
                if (_sha(contents), len(contents)) != (row["sha256"], row["bytes"]):
                    raise FeedbackConflict("已保存的任务投影字节发生变化。")
                relative = path.relative_to(self.root).as_posix()
                references[relative] = {
                    "path": relative,
                    "sha256": row["sha256"],
                    "bytes": row["bytes"],
                    "projection_id": receipt["projection_id"],
                }
                expected.add(row["path"])
            if {path.name for path in directory.iterdir()} != expected:
                raise FeedbackConflict("已保存的任务投影包含未登记文件。")
            # These values come from the same captured, fully verified receipt
            # as the file references above. Schema 1 is the historical offline
            # Workbench contract; it has no owned-route producer or real-client
            # context to backfill.
            summaries.append(
                {
                    "projection_id": receipt["projection_id"],
                    "attempt_id": receipt["attempt_id"],
                    "producer": receipt["producer"]
                    if schema_version == 2
                    else {
                        "kind": "workbench_offline_run",
                        "scope": "project_owned_synthetic_fixture",
                        "real_client_result": False,
                    },
                    "trace": {
                        key: value for key, value in receipt["trace"].items() if key != "rows"
                    },
                    "screenshots": receipt["screenshots"],
                    "ready_for_user_acceptance": False,
                }
            )
        return references, summaries

    def _recording_projection_references(
        self, snapshot: dict[str, Any]
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        parent = self.root / "recording-projections" / snapshot["ledger_id"]
        if not parent.exists():
            return {}, []
        if parent.is_symlink() or not parent.is_dir() or parent.resolve() != parent:
            raise FeedbackConflict("已保存的录像投影目录发生变化。")
        directories = sorted(parent.iterdir(), key=lambda path: path.name)
        if len(directories) > MAX_RECORDING_PROJECTIONS:
            raise FeedbackConflict("已保存的录像投影超过本地数量限制。")
        references = {}
        receipts = []
        identity_keys = {"ledger_id", "ledger_revision", "plan_sha256", "binding_sha256", "capture"}
        for directory in directories:
            if (
                directory.is_symlink()
                or not directory.is_dir()
                or re.fullmatch(r"[0-9a-f]{64}", directory.name) is None
            ):
                raise FeedbackConflict("已保存的录像投影目录无效。")
            raw = read_regular(
                directory / "receipt.json",
                MAX_RECORDING_RECEIPT_BYTES,
                "saved recording projection receipt",
            )
            try:
                receipt = strict_json(raw.decode("utf-8"))
                if (
                    not isinstance(receipt, dict)
                    or set(receipt)
                    != {
                        "schema_version",
                        "kind",
                        "projection_id",
                        "ready_for_user_acceptance",
                        *identity_keys,
                    }
                    or type(receipt["schema_version"]) is not int
                    or receipt["schema_version"] != 1
                    or receipt["kind"] != "acceptance_recording_projection"
                    or receipt["projection_id"] != directory.name
                    or receipt["ledger_id"] != snapshot["ledger_id"]
                    or receipt["plan_sha256"] != snapshot["plan_sha256"]
                    or receipt["binding_sha256"] != snapshot["binding_sha256"]
                    or type(receipt["ledger_revision"]) is not int
                    or not 0 <= receipt["ledger_revision"] <= snapshot["revision"]
                    or receipt["ready_for_user_acceptance"] is not False
                ):
                    raise ValueError("recording projection receipt fields changed")
                identity = {key: receipt[key] for key in identity_keys}
                if _sha(canonical_json(identity).encode("utf-8")) != directory.name:
                    raise ValueError("recording projection identity changed")
                capture = validate_recording_projection_metadata(receipt["capture"])
            except (UnicodeError, ValueError) as exc:
                raise FeedbackConflict("已保存的录像投影身份或时间信息发生变化。") from exc
            expected = {"receipt.json"}
            for frame in capture["frames"]:
                path = directory / frame["file"]
                contents = read_regular(path, MAX_SAVED_RUN_PROJECTION_BYTES, "recording frame")
                if (_sha(contents), len(contents)) != (frame["sha256"], frame["bytes"]):
                    raise FeedbackConflict("已保存的录像帧字节发生变化。")
                relative = path.relative_to(self.root).as_posix()
                references[relative] = {
                    "path": relative,
                    "sha256": frame["sha256"],
                    "bytes": frame["bytes"],
                    "recording_projection_id": receipt["projection_id"],
                    "recording_projection_revision": receipt["ledger_revision"],
                    "recording_capture": capture,
                    "recording_frame": frame,
                }
                expected.add(frame["file"])
            if {path.name for path in directory.iterdir()} != expected:
                raise FeedbackConflict("已保存的录像投影包含未登记文件。")
            receipts.append(receipt)
        return references, receipts

    def _recording_projection_summaries(
        self, receipts: Sequence[dict[str, Any]], sources: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        by_path = {source["source_path"]: source for source in sources}
        summaries = []
        for receipt in receipts:
            capture = receipt["capture"]
            base = f"recording-projections/{receipt['ledger_id']}/{receipt['projection_id']}/"
            summaries.append(
                {
                    "projection_id": receipt["projection_id"],
                    "ledger_revision": receipt["ledger_revision"],
                    **{
                        key: deepcopy(capture[key])
                        for key in (
                            "session_id",
                            "capture_sha256",
                            "source_manifest_sha256",
                            "frame_count",
                            "source_start_frame",
                            "timing",
                            "selected_range",
                            "selected_frame_count",
                            "omitted_before",
                            "omitted_after",
                        )
                    },
                    "frames": [
                        {
                            **{key: value for key, value in frame.items() if key != "file"},
                            "source_id": by_path[base + frame["file"]]["source_id"],
                        }
                        for frame in capture["frames"]
                    ],
                    "ready_for_user_acceptance": False,
                }
            )
        return summaries

    def _evidence(self, snapshot: dict[str, Any]) -> list[dict[str, Any]]:
        identities: dict[str, tuple[str, int] | None] = {}
        result = []
        for token, reference in self._references(snapshot).items():
            name = reference["path"]
            if name not in identities:
                try:
                    raw = self.ledger.read_evidence(name)
                    identities[name] = (_sha(raw), len(raw))
                except (OSError, ValueError):
                    identities[name] = None
            available = identities[name] == (reference["sha256"], reference["bytes"])
            result.append(
                {
                    "id": token,
                    "label": name,
                    "sha256": reference["sha256"],
                    "bytes": reference["bytes"],
                    "available": available,
                    "download_url": (
                        f"/api/acceptance/ledgers/{snapshot['ledger_id']}/evidence/{token}"
                        if available
                        else None
                    ),
                }
            )
        return result

    def _matched_evidence(self, reference: dict[str, Any]) -> bytes:
        try:
            raw = self.ledger.read_evidence(reference["path"])
        except OSError as exc:
            raise ValueError("已保存的证据无法读取，请核查原始文件。") from exc
        if (_sha(raw), len(raw)) != (reference["sha256"], reference["bytes"]):
            raise ValueError("已保存的证据发生变化，请重新核查。")
        return raw

    def _detail(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        binding = snapshot["binding"]
        unresolved = set(snapshot["readiness"]["unresolved_binding_fields"])
        reasons = []
        plan_matches = snapshot["plan_sha256"] == self.ledger.plan_sha256
        observation_reasons = []
        if snapshot["storage_schema_version"] != 2:
            observation_reasons.append("该工作目录为旧版只读格式；请先迁移到新的 v2 工作副本。")
            reasons.append("旧版存储仅供读取；新写入需要显式迁移到新工作副本。")
        if not plan_matches:
            reasons.append("该记录绑定历史验收计划，仅供查看与导出；请按当前计划创建新记录。")
            observation_reasons.append("该记录绑定历史计划，不能追加当前步骤的本地观察。")
        for name, label in (
            ("release_id", "发布标识"),
            ("source_commit", "源码版本"),
            ("package_identity", "交付包身份"),
        ):
            if "release_configuration." + name in unresolved:
                reasons.append(label + "尚未确认，当前不能填写实际用户结果。")
        if "environment" in unresolved:
            reasons.append("实际运行环境尚未记录。")
        if canonical_json(binding) != canonical_json(self._context_binding()):
            reasons.append("当前版本或环境与该记录的固定绑定不同，请创建新记录。")
            observation_reasons.append("当前版本或环境与固定绑定不同，请创建新记录。")
        if snapshot["evidence_issues"]:
            reasons.append("已有证据缺失或发生变化，请先核查原始证据。")
        return {
            "ledger": snapshot,
            "submission": {
                "can_record_user": not reasons,
                "observation_schema_version": 2,
                "storage_schema_version": snapshot["storage_schema_version"],
                "can_record_observation": not observation_reasons,
                "observation_reasons": observation_reasons,
                "can_start_case_session": not observation_reasons,
                "supported_case_adapters": {
                    "UA12": "feedback_practice_v1",
                    "UA02": "environment_snapshot_v1",
                },
                "observation_scope": OBSERVATION_SCOPE,
                "plan_matches_current": plan_matches,
                "reasons": reasons,
                "evidence": self._evidence(snapshot),
                "scope": "explicit_local_observations_not_release_qualification",
                "release_qualification_validated": False,
                "ready_for_user_acceptance": False,
                "user_action_required_now": False,
            },
            "saved_run_evidence": self._saved_runs(),
        }

    def create(self) -> dict[str, Any]:
        return self._detail(self.ledger.create(self._context_binding()))

    def get(self, ledger_id: str) -> dict[str, Any]:
        return self._detail(self._reader(ledger_id).get(ledger_id))

    def record_user(
        self,
        ledger_id: str,
        *,
        case_id: str,
        choice: str,
        user_confirmed: bool,
        expected_revision: int,
        note: str = "",
        evidence_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        if user_confirmed is not True or type(user_confirmed) is not bool:
            raise ValueError("请先明确确认本次选择，再保存记录。")
        detail = self.get(ledger_id)
        snapshot = detail["ledger"]
        if snapshot["revision"] != expected_revision:
            raise AcceptanceConflict("验收记录已更新，请重新读取后确认本次选择。")
        if not detail["submission"]["can_record_user"]:
            raise ValueError("当前绑定或证据不完整，不能记录实际用户结果。")
        if not isinstance(evidence_ids, (list, tuple)) or len(evidence_ids) > 16:
            raise ValueError("一次最多选择 16 份已有证据。")
        for token in evidence_ids:
            _id(token, 64)
        if len(set(evidence_ids)) != len(evidence_ids):
            raise ValueError("不能重复选择同一份证据。")
        references = self._references(snapshot)
        paths = []
        expected_evidence = []
        for token in evidence_ids:
            reference = references.get(token)
            if reference is None:
                raise ValueError("证据不属于当前验收记录。")
            self._matched_evidence(reference)
            paths.append(reference["path"])
            expected_evidence.append(reference)
        snapshot = self.ledger.record_user_result(
            ledger_id,
            case_id,
            choice,
            user_confirmed=True,
            expected_revision=expected_revision,
            evidence=paths,
            note=note,
            expected_evidence=expected_evidence,
        )
        return self._detail(snapshot)

    def evidence_bytes(self, ledger_id: str, evidence_id: str) -> bytes:
        _id(evidence_id, 64)
        snapshot = self._reader(ledger_id).get(ledger_id)
        reference = self._references(snapshot).get(evidence_id)
        if reference is None:
            raise KeyError(evidence_id)
        return self._matched_evidence(reference)

    def _feedback_store(
        self, snapshot: dict[str, Any]
    ) -> tuple[
        FeedbackStore, dict[str, dict[str, Any]], int, list[dict[str, Any]], list[dict[str, Any]]
    ]:
        if snapshot["plan_sha256"] != self.ledger.plan_sha256:
            raise FeedbackConflict(
                "该记录属于历史验收计划，可查看与导出原记录；新反馈需使用当前计划。"
            )
        if snapshot["evidence_issues"]:
            raise FeedbackConflict("已登记的证据缺失或发生变化，请先核查原始文件。")
        if canonical_json(snapshot["binding"]) != canonical_json(self._context_binding()):
            raise FeedbackConflict("当前版本或环境与该记录不同，请重新选择对应记录。")
        references: dict[str, dict[str, Any]] = {}
        unsupported = set()
        for reference in self._references(snapshot).values():
            name = reference["path"]
            if Path(name).suffix.lower() not in FEEDBACK_EXTENSIONS:
                unsupported.add(name)
                continue
            previous = references.get(name)
            if previous is not None and previous != reference:
                raise FeedbackConflict("同一证据路径存在不同版本，请先核查历史记录。")
            references[name] = reference
        projections, summaries = self._saved_run_projection_references(snapshot)
        for name, reference in projections.items():
            if name in references:
                raise FeedbackConflict("任务投影与验收证据路径冲突。")
            references[name] = reference
        recording_refs, recording_receipts = self._recording_projection_references(snapshot)
        for name, reference in recording_refs.items():
            if name in references:
                raise FeedbackConflict("录像投影与已登记证据路径冲突。")
            references[name] = reference
        return (
            FeedbackStore(
                self.root, self.root / "feedback" / snapshot["ledger_id"], list(references)
            ),
            references,
            len(unsupported),
            summaries,
            recording_receipts,
        )

    def _preflight_feedback_assets(
        self, snapshot: dict[str, Any], stage: Path, files: Sequence[dict[str, Any]]
    ) -> None:
        store, references, _, _, _ = self._feedback_store(snapshot)
        for row in files:
            relative = (stage / row["path"]).relative_to(self.root).as_posix()
            if relative in references:
                raise FeedbackConflict("新投影与验收证据路径冲突。")
            references[relative] = {**row, "path": relative}
        combined = FeedbackStore(self.root, store.storage_root, list(references))
        for source in combined.inventory()["sources"]:
            self._registered_source(source, references)

    @staticmethod
    def _registered_source(
        source: dict[str, Any], references: dict[str, dict[str, Any]]
    ) -> dict[str, Any]:
        reference = references.get(source["source_path"])
        if reference is None or (source["sha256"], source["bytes"]) != (
            reference["sha256"],
            reference["bytes"],
        ):
            raise FeedbackConflict("素材与已登记的证据不同，请重新核查。")
        frame = reference.get("recording_frame")
        if frame is not None and (
            source["kind"] != "png"
            or (source.get("width"), source.get("height")) != (frame["width"], frame["height"])
        ):
            raise FeedbackConflict("录像素材与已登记的帧尺寸不一致。")
        return source

    def feedback_inventory(self, ledger_id: str) -> dict[str, Any]:
        snapshot = self._reader(ledger_id).get(ledger_id)
        store, references, excluded, projections, recordings = self._feedback_store(snapshot)
        inventory = store.inventory()
        for source in inventory["sources"]:
            self._registered_source(source, references)
        return {
            **inventory,
            "configured": True,
            "ledger_id": snapshot["ledger_id"],
            "ledger_revision": snapshot["revision"],
            "excluded_unsupported_sources": excluded,
            "context_scope": "acceptance_record_only",
            "saved_run_evidence": self._saved_runs(),
            "saved_run_projection_ids": [row["projection_id"] for row in projections],
            "saved_run_projections": projections,
            "recording_evidence": self._recording_evidence(),
            "recording_projections": self._recording_projection_summaries(
                recordings, inventory["sources"]
            ),
            "user_action_required_now": False,
        }

    def feedback_source(
        self, ledger_id: str, source_id: str, expected_sha256: str
    ) -> dict[str, Any]:
        snapshot = self._reader(ledger_id).get(ledger_id)
        store, references, _, _, _ = self._feedback_store(snapshot)
        result = store.source_detail(source_id, expected_sha256)
        self._registered_source(result, references)
        return result

    def feedback_source_bytes(
        self, ledger_id: str, source_id: str, expected_sha256: str
    ) -> tuple[bytes, str]:
        snapshot = self._reader(ledger_id).get(ledger_id)
        store, references, _, _, _ = self._feedback_store(snapshot)
        source = self._registered_source(store.source_identity(source_id), references)
        if expected_sha256 != source["sha256"]:
            raise FeedbackConflict("请求的素材版本与已登记的证据不同。")
        return store.read_source(source_id, expected_sha256)

    @staticmethod
    def _feedback_context(
        snapshot: dict[str, Any],
        sources: Sequence[dict[str, Any]],
        references: dict[str, dict[str, Any]],
        *,
        at_revision: int | None = None,
    ) -> dict[str, Any]:
        revision = snapshot["revision"] if at_revision is None else at_revision
        selected = {(source["source_path"], source["sha256"]) for source in sources}
        result = {
            "context_scope": "acceptance_record_only",
            "ledger_id": snapshot["ledger_id"],
            "ledger_revision": revision,
            "plan_sha256": snapshot["plan_sha256"],
            "binding_sha256": snapshot["binding_sha256"],
            "entry_revisions": [
                entry["revision"]
                for entry in snapshot["history"]
                if entry["revision"] <= revision
                and any(
                    (reference["path"], reference["sha256"]) in selected
                    for reference in entry["evidence"]
                )
            ],
        }
        projection_ids = sorted(
            {
                match.group(1)
                for path, _ in selected
                if (
                    match := re.fullmatch(
                        r"saved-run-projections/[0-9a-f]{32}/([0-9a-f]{64})/[^/]+", path
                    )
                )
            }
        )
        if projection_ids:
            result["context_scope"] = "acceptance_record_and_saved_run_projection"
            result["saved_run_projection_ids"] = projection_ids
        recording_sources = [
            source
            for source in sources
            if "recording_projection_id" in references[source["source_path"]]
        ]
        recording_ids = {
            references[source["source_path"]]["recording_projection_id"]
            for source in recording_sources
        }
        if len(recording_ids) > 1:
            raise FeedbackConflict("一次反馈只能选择一份录像投影，可以同时选择其他已有证据。")
        if recording_sources:
            reference = references[recording_sources[0]["source_path"]]
            if reference["recording_projection_revision"] > revision:
                raise FeedbackConflict("录像投影晚于本次固定记录版本。")
            capture = reference["recording_capture"]
            frames = sorted(
                [
                    {
                        "source_id": source["source_id"],
                        **{
                            key: references[source["source_path"]]["recording_frame"][key]
                            for key in ("sequence", "source_frame_index", "timestamp_ms", "pts")
                        },
                    }
                    for source in recording_sources
                ],
                key=lambda frame: frame["sequence"],
            )
            sequences = [frame["sequence"] for frame in frames]
            result["context_scope"] = "acceptance_record_and_recording_projection"
            result["saved_run_projection_ids"] = projection_ids
            result["recording_projection"] = {
                "projection_id": reference["recording_projection_id"],
                **{
                    key: capture[key]
                    for key in (
                        "session_id",
                        "source_manifest_sha256",
                        "capture_sha256",
                        "frame_count",
                        "source_start_frame",
                    )
                },
                "projection_range": deepcopy(capture["selected_range"]),
                "included_ranges": _recording_ranges(sequences),
                "omitted_ranges": _recording_ranges(
                    [number for number in range(capture["frame_count"]) if number not in sequences]
                ),
                "timing": deepcopy(capture["timing"]),
                "frames": frames,
            }
        return result

    def create_saved_run_projection(
        self,
        ledger_id: str,
        *,
        attempt_id: str,
        expected_revision: int,
        trace_offset: int,
        trace_limit: int,
        frame_sequences: Sequence[int],
    ) -> dict[str, Any]:
        _id(attempt_id)
        if self._saved_run_projection_assets_provider is None:
            raise ValueError("当前工作台未配置已保存任务证据。")
        with self.ledger.locked_snapshot(
            ledger_id, expected_revision=expected_revision
        ) as snapshot:
            if snapshot["plan_sha256"] != self.ledger.plan_sha256:
                raise FeedbackConflict("历史验收计划不能创建新的任务投影。")
            projection, saved_assets = self._saved_run_projection_assets_provider(
                attempt_id,
                trace_offset=trace_offset,
                trace_limit=trace_limit,
                frame_sequences=list(frame_sequences),
            )
            if projection.get("attempt_id") != attempt_id:
                raise FeedbackConflict("任务投影来源与请求不一致。")
            metadata = {**projection, "trace": {**projection["trace"], "rows": []}}
            trace_header = {
                "kind": (
                    "owned_live_route_trace_projection_header"
                    if projection["producer"].get("kind") == "owned_live_route_execution"
                    else "saved_workbench_trace_projection_header"
                ),
                "attempt_id": attempt_id,
                "registration_sha256": projection["registration_sha256"],
                "producer": projection["producer"],
                "source_manifest": projection["source_manifest"],
                "result": projection["result"],
                "range": metadata["trace"],
                "scope": projection["scope"],
            }
            trace_rows = [trace_header, *projection["trace"]["rows"]]
            assets: dict[str, bytes] = {
                "projection.json": (canonical_json(metadata) + "\n").encode("utf-8"),
                "trace.jsonl": b"".join(
                    (canonical_json(row) + "\n").encode("utf-8") for row in trace_rows
                ),
                **saved_assets,
            }
            for frame in projection["screenshots"]:
                if not frame["available"]:
                    continue
                sequence = frame["sequence"]
                contents = assets.get(f"frame-{sequence:06d}.png")
                if contents is None or (_sha(contents), len(contents)) != (
                    frame["sha256"],
                    frame["bytes"],
                ):
                    raise FeedbackConflict("已保存的任务截图与登记版本不一致。")
                assets[f"frame-{sequence:06d}.png"] = contents
            identity_input = {
                "ledger_id": ledger_id,
                "ledger_revision": expected_revision,
                "plan_sha256": snapshot["plan_sha256"],
                "binding_sha256": snapshot["binding_sha256"],
                "attempt_id": attempt_id,
                "registration_sha256": projection["registration_sha256"],
                "trace": metadata["trace"],
                "screenshots": projection["screenshots"],
                "files": [
                    {"path": name, "sha256": _sha(raw), "bytes": len(raw)}
                    for name, raw in sorted(assets.items())
                ],
            }
            projection_schema = (
                2 if projection["producer"].get("kind") == "owned_live_route_execution" else 1
            )
            if projection_schema == 2:
                identity_input["producer"] = projection["producer"]
            projection_id = _sha(canonical_json(identity_input).encode("utf-8"))
            receipt = {
                "schema_version": projection_schema,
                "kind": "acceptance_saved_run_projection",
                "projection_id": projection_id,
                **identity_input,
                "ready_for_user_acceptance": False,
            }
            parent = self.root / "saved-run-projections" / ledger_id
            for ancestor in (parent.parent, parent):
                if ancestor.exists() and (
                    ancestor.is_symlink() or not ancestor.is_dir() or ancestor.resolve() != ancestor
                ):
                    raise FeedbackConflict("已保存的任务投影目录发生变化。")
            parent.mkdir(parents=True, exist_ok=True)
            directory = parent / projection_id
            if directory.exists():
                if (
                    directory.is_symlink()
                    or not directory.is_dir()
                    or directory.resolve() != directory
                ):
                    raise FeedbackConflict("已保存的任务投影目录发生变化。")
                existing = strict_json(
                    read_regular(
                        directory / "receipt.json",
                        MAX_PLAN_BYTES,
                        "saved run projection receipt",
                    ).decode("utf-8")
                )
                if existing != receipt:
                    raise FeedbackConflict("已保存的任务投影身份发生冲突。")
                self._saved_run_projection_references(snapshot)
            else:
                if len(list(parent.iterdir())) >= MAX_SAVED_RUN_PROJECTIONS:
                    raise FeedbackConflict("已保存的任务投影达到本地数量限制。")
                # Never expose a partial projection to a concurrent inventory
                # read. Stage outside the per-ledger directory that readers
                # scan, then publish the complete directory in one rename.
                # TemporaryDirectory only cleans this call's own staging area.
                with TemporaryDirectory(prefix="projection-", dir=parent.parent) as temporary:
                    stage = Path(temporary)
                    for name, raw in assets.items():
                        publish_new(
                            stage / name,
                            raw,
                            MAX_SAVED_RUN_PROJECTION_BYTES,
                            "saved run projection",
                        )
                    publish_new(
                        stage / "receipt.json",
                        (canonical_json(receipt) + "\n").encode("utf-8"),
                        MAX_PLAN_BYTES,
                        "saved run projection receipt",
                    )
                    # A projection directory can contribute many feedback
                    # sources. Check the actual combined inventory before
                    # making it visible, including ordinary ledger evidence
                    # and every existing projection under the same write lock.
                    self._preflight_feedback_assets(snapshot, stage, identity_input["files"])
                    stage.rename(directory)
        return receipt

    def create_recording_projection(
        self,
        ledger_id: str,
        *,
        session_id: str,
        expected_revision: int,
        start_sequence: int,
        frame_count: int,
    ) -> dict[str, Any]:
        _id(session_id, 64)
        if (
            type(start_sequence) is not int
            or not 0 <= start_sequence < 10_000
            or type(frame_count) is not int
            or not 1 <= frame_count <= 16
        ):
            raise ValueError("请选择同一录像会话的 1 至 16 张连续原帧。")
        if self._recording_projection_provider is None:
            raise ValueError("当前工作台未配置已保存录像。")
        with self.ledger.locked_snapshot(
            ledger_id, expected_revision=expected_revision
        ) as snapshot:
            if snapshot["plan_sha256"] != self.ledger.plan_sha256:
                raise FeedbackConflict("历史验收计划不能创建新的录像投影。")
            captured = self._recording_projection_provider(
                session_id=session_id, start_sequence=start_sequence, frame_count=frame_count
            )
            capture = validate_recording_projection_metadata(captured.metadata)
            if (
                capture["session_id"] != session_id
                or capture["selected_range"]
                != {"start": start_sequence, "end_exclusive": start_sequence + frame_count}
                or capture["selected_frame_count"] != frame_count
            ):
                raise FeedbackConflict("录像投影来源或帧区间与请求不一致。")
            assets = dict(captured.files)
            if set(assets) != {frame["file"] for frame in capture["frames"]}:
                raise FeedbackConflict("录像投影文件清单与固定区间不一致。")
            for frame in capture["frames"]:
                raw = assets[frame["file"]]
                if not isinstance(raw, bytes) or (_sha(raw), len(raw)) != (
                    frame["sha256"],
                    frame["bytes"],
                ):
                    raise FeedbackConflict("录像投影字节与固定帧身份不一致。")
            identity = {
                "ledger_id": ledger_id,
                "ledger_revision": expected_revision,
                "plan_sha256": snapshot["plan_sha256"],
                "binding_sha256": snapshot["binding_sha256"],
                "capture": capture,
            }
            projection_id = _sha(canonical_json(identity).encode("utf-8"))
            receipt = {
                "schema_version": 1,
                "kind": "acceptance_recording_projection",
                "projection_id": projection_id,
                **identity,
                "ready_for_user_acceptance": False,
            }
            parent = self.root / "recording-projections" / ledger_id
            for ancestor in (parent.parent, parent):
                if ancestor.exists() and (
                    ancestor.is_symlink() or not ancestor.is_dir() or ancestor.resolve() != ancestor
                ):
                    raise FeedbackConflict("已保存的录像投影目录发生变化。")
            parent.mkdir(parents=True, exist_ok=True)
            directory = parent / projection_id
            if directory.exists():
                if (
                    directory.is_symlink()
                    or not directory.is_dir()
                    or directory.resolve() != directory
                ):
                    raise FeedbackConflict("已保存的录像投影目录发生变化。")
                previous = strict_json(
                    read_regular(
                        directory / "receipt.json",
                        MAX_RECORDING_RECEIPT_BYTES,
                        "recording projection receipt",
                    ).decode("utf-8")
                )
                if canonical_json(previous) != canonical_json(receipt):
                    raise FeedbackConflict("已保存的录像投影身份发生冲突。")
                self._recording_projection_references(snapshot)
            else:
                if len(list(parent.iterdir())) >= MAX_RECORDING_PROJECTIONS:
                    raise FeedbackConflict("已保存的录像投影达到本地数量限制。")
                with TemporaryDirectory(prefix="projection-", dir=parent.parent) as temporary:
                    stage = Path(temporary)
                    for name, raw in assets.items():
                        publish_new(
                            stage / name, raw, MAX_SAVED_RUN_PROJECTION_BYTES, "recording frame"
                        )
                    publish_new(
                        stage / "receipt.json",
                        (canonical_json(receipt) + "\n").encode("utf-8"),
                        MAX_RECORDING_RECEIPT_BYTES,
                        "recording projection receipt",
                    )
                    self._preflight_feedback_assets(
                        snapshot,
                        stage,
                        [
                            {
                                "path": frame["file"],
                                "sha256": frame["sha256"],
                                "bytes": frame["bytes"],
                                "recording_frame": frame,
                            }
                            for frame in capture["frames"]
                        ],
                    )
                    stage.rename(directory)
        return receipt

    def feedback_preview(
        self,
        ledger_id: str,
        *,
        expected_revision: int,
        selections: Sequence[dict[str, Any]],
    ) -> dict[str, Any]:
        # Keep the ledger revision fixed while the immutable preview is published.
        with self.ledger.locked_snapshot(
            ledger_id, expected_revision=expected_revision
        ) as snapshot:
            store, references, _, _, _ = self._feedback_store(snapshot)
            sources = [
                self._registered_source(store.source_identity(row["source_id"]), references)
                for row in selections
            ]
            if any(
                row["expected_sha256"] != source["sha256"]
                for row, source in zip(selections, sources, strict=True)
            ):
                raise FeedbackConflict("选择的素材版本与已登记的证据不同。")
            result = store.preview(
                selections, context=self._feedback_context(snapshot, sources, references)
            )
        return {**result, "ledger_revision": expected_revision}

    def _checked_feedback_preview(
        self,
        snapshot: dict[str, Any],
        store: FeedbackStore,
        references: dict[str, dict[str, Any]],
        preview_id: str,
        *,
        require_current_revision: bool = False,
    ) -> dict[str, Any]:
        preview = store.get_preview(preview_id)
        context = preview["context"]
        if context is None or context["ledger_id"] != snapshot["ledger_id"]:
            raise FeedbackConflict("反馈预览不属于当前记录。")
        revision = context["ledger_revision"]
        if revision > snapshot["revision"] or (
            require_current_revision and revision != snapshot["revision"]
        ):
            raise FeedbackConflict("验收记录已更新，请重新读取并生成新的反馈预览。")
        sources = [
            self._registered_source(store.source_identity(row["source_id"]), references)
            for row in preview["files"]
        ]
        expected = self._feedback_context(snapshot, sources, references, at_revision=revision)
        if canonical_json(context) != canonical_json(expected):
            raise FeedbackConflict("反馈预览与固定的记录版本或证据来源不一致。")
        return preview

    def feedback_get_preview(self, ledger_id: str, preview_id: str) -> dict[str, Any]:
        snapshot = self._reader(ledger_id).get(ledger_id)
        store, references, _, _, _ = self._feedback_store(snapshot)
        result = self._checked_feedback_preview(snapshot, store, references, preview_id)
        return {**result, "ledger_revision": result["context"]["ledger_revision"]}

    def feedback_preview_bytes(
        self, ledger_id: str, preview_id: str, file_id: str
    ) -> tuple[bytes, str]:
        snapshot = self._reader(ledger_id).get(ledger_id)
        store, references, _, _, _ = self._feedback_store(snapshot)
        self._checked_feedback_preview(snapshot, store, references, preview_id)
        return store.read_preview_asset(preview_id, file_id)

    def feedback_export(
        self,
        ledger_id: str,
        *,
        preview_id: str,
        expected_preview_sha256: str,
        confirmed: bool,
    ) -> dict[str, Any]:
        snapshot = self._reader(ledger_id).get(ledger_id)
        store, references, _, _, _ = self._feedback_store(snapshot)
        preview = self._checked_feedback_preview(
            snapshot, store, references, preview_id, require_current_revision=True
        )
        revision = preview["context"]["ledger_revision"]
        # A concurrent append cannot commit between the context check and publication,
        # including when the local database uses WAL mode.
        with self.ledger.locked_snapshot(ledger_id, expected_revision=revision) as current:
            store, references, _, _, _ = self._feedback_store(current)
            self._checked_feedback_preview(
                current, store, references, preview_id, require_current_revision=True
            )
            exported = store.export(preview_id, expected_preview_sha256, confirmed)
        identity = exported["export_id"]
        return {
            **exported,
            "filename": "maple-vision-feedback-" + identity + ".zip",
            "download_url": f"/api/acceptance/ledgers/{ledger_id}/feedback/exports/{identity}",
            "ledger_revision": revision,
        }

    def feedback_export_bytes(self, ledger_id: str, export_id: str) -> tuple[bytes, str]:
        # A previously published bundle stays downloadable after a later history append
        # or source change; read_export verifies its frozen bytes and receipt directly.
        self._reader(ledger_id).get(ledger_id)
        store = FeedbackStore(self.root, self.root / "feedback" / ledger_id, [])
        return store.read_export(export_id)

    def _export_directory(self) -> Path:
        if self.root.is_symlink() or self.root.resolve() != self.root:
            raise ValueError("acceptance workspace changed")
        target = self.root / "exports"
        if target.resolve() != target or target.exists() and not target.is_dir():
            raise ValueError("acceptance export directory must be a local directory")
        target.mkdir(exist_ok=True)
        return target

    def export(self, ledger_id: str, *, expected_revision: int) -> dict[str, Any]:
        identity = uuid4().hex
        target = self._export_directory()
        exported = self._reader(ledger_id).export(
            ledger_id, target / (identity + ".json"), expected_revision=expected_revision
        )
        receipt = {key: value for key, value in exported.items() if key != "path"} | {
            "export_id": identity,
            "filename": "maple-vision-acceptance-" + identity + ".json",
            "download_url": "/api/acceptance/exports/" + identity,
        }
        publish_new(
            target / (identity + ".receipt.json"),
            (canonical_json(receipt) + "\n").encode("utf-8"),
            8192,
            "acceptance export receipt",
        )
        return receipt

    def export_bytes(self, export_id: str) -> tuple[bytes, str]:
        _id(export_id)
        directory = self._export_directory()
        receipt_path = directory / (export_id + ".receipt.json")
        if not receipt_path.exists():
            raise KeyError(export_id)
        receipt = strict_json(read_regular(receipt_path, 8192, "export receipt").decode("utf-8"))
        if not isinstance(receipt, dict) or receipt.get("export_id") != export_id:
            raise ValueError("invalid saved export receipt")
        filename = "maple-vision-acceptance-" + export_id + ".json"
        if receipt.get("filename") != filename:
            raise ValueError("saved export filename changed")
        raw = read_regular(directory / (export_id + ".json"), MAX_EXPORT_BYTES, "acceptance export")
        if (_sha(raw), len(raw)) != (receipt.get("sha256"), receipt.get("bytes")):
            raise ValueError("saved acceptance export changed")
        return raw, filename
