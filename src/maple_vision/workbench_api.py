"""Optional FastAPI interface for the local offline lab."""

import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from copy import deepcopy
from fractions import Fraction
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .acceptance_ledger import AcceptanceConflict
from .acceptance_observations import AcceptanceObservations
from .acceptance_workbench import AcceptanceWorkbench
from .boss_timer import register_boss_timer
from .desktop_observation_api import register_desktop_observation
from .desktop_observation_workbench import DesktopObservationWorkbench
from .feedback_bundle import MAX_SELECTION_BYTES, FeedbackConflict
from .feedback_practice import FeedbackPracticeConflict
from .feedback_practice_workbench import FeedbackPracticeWorkbench
from .input_bindings import (
    MAX_INPUT_BINDINGS_BYTES,
    MAX_INPUT_CONFIRMATION_BYTES,
    MAX_INPUT_SOURCE_IMAGE_BYTES,
    InputBindingProfile,
    confirm_input_profile,
)
from .key_profile_history import MAX_REQUEST_BYTES as MAX_KEY_PROFILE_REQUEST_BYTES
from .key_profile_history import KeyProfileError, KeyProfileHistory
from .key_profile_history_api import register_key_profile_history
from .lab import FAULTS
from .map_pack import MAX_MAP_PACK_BYTES, parse_map_pack
from .offline_stop import StopPersistenceError
from .owned_desktop_api import register_owned_desktop_practice
from .owned_desktop_feedback_workbench import OwnedDesktopFeedbackWorkbench
from .owned_desktop_workbench import OwnedDesktopWorkbench
from .recording_evaluation import (
    _event_report,
    _recording_window_report,
    _verify_event_report,
    _verify_recording_window_report,
)
from .recording_feedback import (
    CapturedRecordingProjection,
    RecordingFeedbackConflict,
    capture_recording_projection,
    recording_catalog_entry,
)
from .recording_result_viewer import RecordingResults
from .recording_tracking import _source_identity, build_recording_actor_selection
from .recordings import _load_frame, _validated_manifest
from .sim_types import SimAction
from .task_start import MAX_COMMAND_BYTES as MAX_TASK_START_COMMAND_BYTES
from .task_start import TaskStartStore
from .task_start_api import register_task_start
from .trial_evidence import verify_trial_evidence
from .workbench import Conflict, Workbench
from .workspace_maps import WorkspaceMapConflict, WorkspaceMapUnconfirmed

Identifier = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
RecordingIdentifier = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Name = Annotated[str, Field(min_length=1, max_length=80)]
Seed = Annotated[int, Field(ge=0, le=2**32 - 1)]
MAX_WORKBENCH_RECORDINGS = 128
MAX_WORKBENCH_EVENT_REPORTS = 256
MAX_WORKBENCH_COVERAGE_REPORTS = 64


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class OfflineRunStopInput(StrictModel):
    """The selected job supplies the single immutable stop request identity."""


class RecordingResultReloadInput(StrictModel):
    """The only readable directory comes from the server's fixed workspace."""


class AcceptanceCreateInput(StrictModel):
    """The server supplies the complete plan and observed context."""


class AcceptanceRevisionInput(StrictModel):
    expected_revision: Annotated[int, Field(ge=0, le=10_000)]


class AcceptanceUserResultInput(AcceptanceRevisionInput):
    case_id: Annotated[str, Field(pattern=r"^UA(?:0[1-9]|1[0-5])$")]
    choice: Literal["符合", "不符合", "无法判断", "未执行"]
    user_confirmed: bool
    note: Annotated[str, Field(max_length=2048)] = ""
    evidence_ids: Annotated[list[RecordingIdentifier], Field(max_length=16)] = []


class AcceptanceUserObservationInput(AcceptanceRevisionInput):
    schema_version: Annotated[int, Field(ge=2, le=2)]
    case_id: Annotated[str, Field(pattern=r"^UA(?:0[1-9]|1[0-5])$")]
    choice: Literal["符合", "不符合", "无法判断", "未执行"]
    user_confirmed: bool
    note: Annotated[str, Field(max_length=2048)] = ""
    case_session_id: Identifier | None = None
    expected_case_revision: Annotated[int, Field(ge=0, le=10_000)] | None = None

    @model_validator(mode="after")
    def check_case_reference(self) -> Self:
        if (self.case_session_id is None) != (self.expected_case_revision is None):
            raise ValueError("步骤会话与读取到的版本必须同时提供。")
        if self.choice == "未执行" and self.case_session_id is not None:
            raise ValueError("未执行的观察不能附带执行证据；原步骤历史会继续保留。")
        return self


class AcceptanceCaseCreateInput(AcceptanceRevisionInput):
    case_id: Annotated[str, Field(pattern=r"^UA(?:0[1-9]|1[0-5])$")]
    request_id: Identifier


class AcceptanceCaseOperationInput(StrictModel):
    request_id: Identifier
    expected_case_revision: Annotated[int, Field(ge=0, le=10_000)]


class FeedbackRectangleInput(StrictModel):
    x: Annotated[int, Field(ge=0, le=8192)]
    y: Annotated[int, Field(ge=0, le=8192)]
    width: Annotated[int, Field(ge=1, le=8192)]
    height: Annotated[int, Field(ge=1, le=8192)]


class FeedbackFieldInput(StrictModel):
    line: Annotated[int, Field(ge=1, le=4096)]
    pointer: Annotated[str, Field(max_length=512)]


class FeedbackSelectionInput(StrictModel):
    source_id: RecordingIdentifier
    expected_sha256: RecordingIdentifier
    rectangles: Annotated[list[FeedbackRectangleInput], Field(max_length=128)] = []
    line_numbers: Annotated[list[Annotated[int, Field(ge=1, le=4096)]], Field(max_length=512)] = []
    json_fields: Annotated[list[FeedbackFieldInput], Field(max_length=256)] = []
    redact_literals: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=1024)]], Field(max_length=64)
    ] = []


class FeedbackPreviewInput(AcceptanceRevisionInput):
    selections: Annotated[list[FeedbackSelectionInput], Field(min_length=1, max_length=32)]


class FeedbackExportInput(StrictModel):
    preview_id: Identifier
    expected_preview_sha256: RecordingIdentifier
    confirmed: bool


class FeedbackPracticeCreateInput(StrictModel):
    example_id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")]
    confirmed: bool


class FeedbackPracticePreviewInput(StrictModel):
    selections: Annotated[list[FeedbackSelectionInput], Field(min_length=1, max_length=32)]


class OwnedDesktopFeedbackPrepareInput(StrictModel):
    expected_run_id: Identifier
    confirmed: bool


class OwnedDesktopFeedbackPreviewInput(StrictModel):
    expected_projection_sha256: RecordingIdentifier
    selections: Annotated[list[FeedbackSelectionInput], Field(min_length=1, max_length=16)]


class AcceptanceCasePracticeInput(AcceptanceCaseOperationInput):
    example_id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")]
    confirmed: bool


class AcceptanceCaseEnvironmentInput(AcceptanceCaseOperationInput):
    confirmed: bool


class AcceptanceCasePreviewInput(AcceptanceCaseOperationInput):
    selections: Annotated[list[FeedbackSelectionInput], Field(min_length=1, max_length=32)]


class AcceptanceCaseExportInput(AcceptanceCaseOperationInput):
    preview_id: Identifier
    expected_preview_sha256: RecordingIdentifier
    confirmed: bool


class RecordingProjectionInput(AcceptanceRevisionInput):
    session_id: RecordingIdentifier
    start_sequence: Annotated[int, Field(ge=0, le=9999)]
    frame_count: Annotated[int, Field(ge=1, le=16)]


class SavedRunProjectionInput(AcceptanceRevisionInput):
    attempt_id: Identifier
    trace_offset: Annotated[int, Field(ge=0, le=999999)] = 0
    trace_limit: Annotated[int, Field(ge=1, le=64)] = 16
    frame_sequences: Annotated[
        list[Annotated[int, Field(ge=0, le=999999)]], Field(max_length=16)
    ] = Field(default_factory=list)


class OwnedRouteEvidenceImportInput(StrictModel):
    route_path: Annotated[str, Field(min_length=1, max_length=4096)]


class SceneInput(StrictModel):
    job: Name
    map_id: Name = "builtin"
    seed: Seed = 0


class KeyBindingEntryInput(StrictModel):
    key: Name
    skill: Name


class InputProfileInput(StrictModel):
    schema_version: Literal[1]
    profile_id: Annotated[str, Field(min_length=1, max_length=100)]
    bindings: Annotated[list[KeyBindingEntryInput], Field(min_length=1, max_length=128)]


class InputSourceImageInput(StrictModel):
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    bytes: Annotated[int, Field(ge=1, le=MAX_INPUT_SOURCE_IMAGE_BYTES)]
    media_type: Literal["image/png", "image/jpeg", "image/webp"]
    width: Annotated[int, Field(ge=1, le=8192)]
    height: Annotated[int, Field(ge=1, le=8192)]

    @model_validator(mode="after")
    def check_pixels(self) -> Self:
        if self.width * self.height > 32 * 1024 * 1024:
            raise ValueError("source image exceeds the 32-megapixel limit")
        return self


KeyGridKey = Annotated[str, Field(pattern=r"^[ASDFGHJKL]$")]


class KeyGridAnchorInput(StrictModel):
    key: Literal["A", "L"]
    x: Annotated[int | float, Field(ge=0, le=8192)]
    y: Annotated[int | float, Field(ge=0, le=8192)]


class KeyGridReviewInput(StrictModel):
    schema_version: Literal[1]
    row: Literal["ASDFGHJKL"]
    anchors: Annotated[list[KeyGridAnchorInput], Field(min_length=2, max_length=2)]
    algorithm_candidate_keys: Annotated[list[KeyGridKey], Field(max_length=9)]
    confirmed_content_keys: Annotated[list[KeyGridKey], Field(max_length=9)]
    user_reviewed: Literal[True]

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if [item.key for item in self.anchors] != ["A", "L"]:
            raise ValueError("key-grid anchors must be ordered A then L")
        order = "ASDFGHJKL"
        for keys in (self.algorithm_candidate_keys, self.confirmed_content_keys):
            if keys != [key for key in order if key in keys]:
                raise ValueError("key-grid candidates must be unique and in row order")
        return self


class InputProfileConfirmationInput(StrictModel):
    schema_version: Literal[1, 2]
    profile: InputProfileInput
    comparison_source: Literal["browser_selected_image_digest", "live_window_manual_comparison"]
    source_image: InputSourceImageInput | None
    key_grid_review: KeyGridReviewInput | None = None
    user_confirmed: Literal[True]
    automatic_skill_recognition: Literal[False]

    @model_validator(mode="after")
    def check_source(self) -> Self:
        selected = self.comparison_source == "browser_selected_image_digest"
        if selected != (self.source_image is not None):
            raise ValueError("comparison source and selected-image metadata disagree")
        if (self.schema_version == 2) != (self.key_grid_review is not None):
            raise ValueError("confirmation schema and key-grid review disagree")
        if self.key_grid_review is not None and not selected:
            raise ValueError("key-grid review requires a selected source image")
        return self


class RunInput(SceneInput):
    kind: Literal["run"]
    max_steps: Annotated[int, Field(ge=1, le=2500)] = 1500
    model: Name = "pixel"
    fault: Name = "none"
    mission: Name = "standard"
    input_profile: InputProfileInput | None = None
    input_confirmation: dict[str, Any] | None = None


class ActorInitializationInput(StrictModel):
    mode: Literal["fresh_current_observation"]
    algorithm_version: Literal["manual-anchor-fresh-state-v1"]


class ActorSelectionInput(StrictModel):
    source_sequence: Annotated[int, Field(ge=0, le=2**53)]
    rgb_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    bbox: Annotated[
        list[Annotated[int | float, Field(ge=0, allow_inf_nan=False)]],
        Field(min_length=4, max_length=4),
    ]
    reviewer: Annotated[str, Field(min_length=1, max_length=128)]
    subject: Annotated[str, Field(min_length=1, max_length=128)]
    user_confirmed: Literal[True]
    initialization: ActorInitializationInput | None = None

    @model_validator(mode="before")
    @classmethod
    def check_confirmation(cls, value: Any) -> Any:
        if isinstance(value, dict) and value.get("user_confirmed") is not True:
            raise ValueError("user_confirmed must be true")
        return value


class VerifyInput(StrictModel):
    kind: Literal["replay", "reinfer", "export_bundle", "verify_bundle"]
    source: Identifier


class EvidenceRegistrationRetryInput(StrictModel):
    pass


class ActionInput(StrictModel):
    kind: Name
    direction: int = 0
    skill: Name = "basic"
    target: Annotated[str, Field(max_length=80)] = ""


class KeyStepInput(StrictModel):
    profile_id: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    revision: Annotated[int, Field(ge=0)]
    key: Name
    bindings: Annotated[dict[Name, Name], Field(max_length=128)]


class ChangeInput(StrictModel):
    operation: Literal["step", "save", "reset", "restore"]
    revision: Annotated[int, Field(ge=0)]
    action: ActionInput | None = None

    @model_validator(mode="after")
    def check_action(self) -> Self:
        if (self.operation == "step") != (self.action is not None):
            raise ValueError("only step requests carry an action")
        return self


def _plain_directory(path: Path, label: str) -> Path:
    resolved = Path(path).absolute()
    if resolved.is_symlink() or not resolved.is_dir():
        raise ValueError(f"{label} must be a real local directory")
    return resolved


def _recording_catalog(
    recordings: Path | None, event_reports: Path | None
) -> dict[str, dict[str, Any]]:
    if recordings is None:
        if event_reports is not None:
            raise ValueError("recording event reports require a recordings directory")
        return {}
    root = _plain_directory(recordings, "recordings")
    children = sorted(root.iterdir(), key=lambda path: path.name)
    if len(children) > MAX_WORKBENCH_RECORDINGS:
        raise ValueError("recordings directory exceeds the 128-session workbench limit")
    catalog: dict[str, dict[str, Any]] = {}
    for child in children:
        if child.is_symlink() or not child.is_dir():
            raise ValueError("recordings directory may contain only real session directories")
        manifest = _validated_manifest(child)
        identity = manifest["session_id"]
        if identity in catalog:
            raise ValueError("recordings directory contains duplicate session identities")
        catalog[identity] = {
            "root": child,
            "manifest": manifest,
            "events": [],
            "feedback_catalog": recording_catalog_entry(child, session_id=identity),
        }
    if event_reports is None:
        return catalog
    report_root = _plain_directory(event_reports, "recording event reports")
    reports = sorted(report_root.iterdir(), key=lambda path: path.name)
    if len(reports) > MAX_WORKBENCH_EVENT_REPORTS:
        raise ValueError("recording event report directory exceeds the 256-file limit")
    for report_path in reports:
        if report_path.is_symlink() or not report_path.is_file() or report_path.suffix != ".json":
            raise ValueError("recording event report directory may contain only JSON files")
        report = _event_report(report_path)
        identity = report["source"].get("session_id")
        entry = catalog.get(identity)
        if entry is None:
            raise ValueError("recording event report references an unregistered session")
        verification = _verify_event_report(entry["manifest"], report_path)
        entry["events"].append({"report": report, "verification": verification})
    return catalog


def _recording_summary(entry: dict[str, Any], *, frames: bool = False) -> dict[str, Any]:
    manifest = entry["manifest"]
    summary = {
        **{
            key: manifest[key]
            for key in (
                "schema_version",
                "session_id",
                "scope",
                "source_kind",
                "frame_count",
                "fps",
                "timebase",
                "width",
                "height",
                "truncated",
                "completion_reason",
            )
        },
        **(
            {"source_start_frame": manifest["source_start_frame"]}
            if "source_start_frame" in manifest
            else {}
        ),
        "validated": True,
        "timing_accuracy": (
            "source_pts"
            if manifest["timebase"] == "video_presentation_ticks"
            else "nominal_fps_only"
        ),
        "source_name": manifest["source_name"],
        "source_sha256": manifest["source_sha256"],
        "permission": manifest["permission"],
        "license": manifest["license"],
        "event_reports": len(entry["events"]),
        "source_end_frame": manifest.get("source_start_frame", 0) + manifest["frame_count"] - 1,
    }
    if frames:
        summary["frames"] = [
            {
                "sequence": item["sequence"],
                "source_sequence": manifest.get("source_start_frame", 0) + item["sequence"],
                "timestamp_ms": item["timestamp_ms"],
                "source_name": item["source_name"],
                "rgb_sha256": item["rgb_sha256"],
            }
            for item in manifest["frames"]
        ]
        summary["reviewed_event_reports"] = entry["events"]
        summary["limitations"] = [
            "fixed recording frames cannot validate counterfactual actions or action success",
            "visible event labels do not identify a skill, actor, target, or keyboard input",
            "synthetic mechanics, key bindings, and ammunition rules remain separate evidence",
        ]
    return summary


def _recording_coverages(
    recordings: dict[str, dict[str, Any]], reports: Sequence[Path] | None
) -> dict[str, dict[str, Any]]:
    if reports is None:
        return {}
    if not recordings:
        raise ValueError("recording coverage reports require registered recording sessions")
    if (
        not isinstance(reports, (list, tuple))
        or not 1 <= len(reports) <= MAX_WORKBENCH_COVERAGE_REPORTS
    ):
        raise ValueError("supply 1..64 recording coverage reports")
    catalog: dict[str, dict[str, Any]] = {}
    for report_path in map(Path, reports):
        if report_path.is_symlink() or not report_path.is_file() or report_path.suffix != ".json":
            raise ValueError("recording coverage reports must be regular local JSON files")
        report = _recording_window_report(report_path)
        sessions = []
        for row in report["windows"]:
            if not isinstance(row, dict) or not isinstance(row.get("session_id"), str):
                raise ValueError("invalid recording coverage window")
            session = recordings.get(row["session_id"])
            if session is None:
                raise ValueError("recording coverage report references an unregistered session")
            sessions.append(session)
        verification = _verify_recording_window_report(
            [session["manifest"] for session in sessions], report_path
        )
        identity = verification["coverage_sha256"]
        if not isinstance(identity, str) or identity in catalog:
            raise ValueError("duplicate recording coverage report")
        catalog[identity] = {
            "report": report,
            "verification": verification,
            "sessions": sessions,
        }
    return catalog


def _coverage_summary(entry: dict[str, Any], *, frames: bool = False) -> dict[str, Any]:
    report = entry["report"]
    sessions = entry["sessions"]
    reviewed_events = sum(
        len(item["report"]["events"]) for session in sessions for item in session["events"]
    )
    summary = {
        "coverage_sha256": report["coverage_sha256"],
        "source_name": report["source"]["source_name"],
        "source_sha256": report["source"]["source_sha256"],
        "permission": report["source"]["permission"],
        "license": report["source"]["license"],
        "window_count": report["window_count"],
        "decoded_frame_count": report["decoded_frame_count"],
        "decoded_source_range": report["decoded_source_range"],
        "contiguous": report["contiguous"],
        "decoder_stop_reached": report["decoder_stop_reached"],
        "timing_accuracy": "source_pts",
        "event_reports": sum(len(session["events"]) for session in sessions),
        "reviewed_events": reviewed_events,
        "verified": True,
    }
    if not frames:
        return summary
    clock = report["source"]["video_clock"]
    timebase = Fraction(clock["numerator"], clock["denominator"])
    first_pts = report["windows"][0]["first"]["pts"]
    frame_rows = []
    frame_by_source: dict[int, dict[str, Any]] = {}
    for window, session in zip(report["windows"], sessions, strict=True):
        manifest = session["manifest"]
        for item in manifest["frames"]:
            source_sequence = window["source_start_frame"] + item["sequence"]
            row = {
                "source_sequence": source_sequence,
                "sequence": item["sequence"],
                "session_id": manifest["session_id"],
                "source_name": item["source_name"],
                "rgb_sha256": item["rgb_sha256"],
                "pts": item["pts"],
                "timestamp_ms": round((item["pts"] - first_pts) * timebase * 1000),
            }
            frame_rows.append(row)
            frame_by_source[source_sequence] = row
    event_rows = []
    for window, session in zip(report["windows"], sessions, strict=True):
        offset = window["source_start_frame"]
        for event_report in session["events"]:
            for event in event_report["report"]["events"]:
                start = offset + event["start"]["sequence"]
                end = offset + event["end"]["sequence"]
                event_rows.append(
                    {
                        "kind": event["kind"],
                        "reviewer": event_report["report"]["reviewer"],
                        "verified": event_report["verification"]["verified"],
                        "start_source_sequence": start,
                        "end_source_sequence": end,
                        "start_timestamp_ms": frame_by_source[start]["timestamp_ms"],
                        "end_timestamp_ms": frame_by_source[end]["timestamp_ms"],
                    }
                )
    return {
        **summary,
        "windows": report["windows"],
        "frames": frame_rows,
        "reviewed_visible_events": sorted(
            event_rows,
            key=lambda event: (
                event["start_source_sequence"],
                event["end_source_sequence"],
                event["kind"],
            ),
        ),
        "limitations": report["limitations"]
        + [
            "fixed recording frames cannot validate counterfactual actions or action success",
            "synthetic mechanics, key bindings, and ammunition rules remain separate evidence",
        ],
    }


def create_app(
    root: Path,
    examples: Path | None = None,
    recordings: Path | None = None,
    recording_events: Path | None = None,
    recording_coverages: Sequence[Path] | None = None,
    trial_evidence_root: Path | None = None,
    trial_evidence_ledger: Path | None = None,
    *,
    acceptance_service: AcceptanceWorkbench | None = None,
    feedback_practice_service: FeedbackPracticeWorkbench | None = None,
    desktop_observation_service: DesktopObservationWorkbench | None = None,
    owned_desktop_service_factory: Callable[
        [Workbench], OwnedDesktopWorkbench
    ] = OwnedDesktopWorkbench,
    installed_bundle: Path | None = None,
) -> FastAPI:
    if (trial_evidence_root is None) != (trial_evidence_ledger is None):
        raise ValueError("trial evidence root and ledger must be supplied together")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        manager = Workbench(root, examples)
        desktop_observations: DesktopObservationWorkbench | None = None
        owned_desktop_practice: OwnedDesktopWorkbench | None = None
        owned_desktop_feedback: OwnedDesktopFeedbackWorkbench | None = None
        key_profiles: KeyProfileHistory | None = None
        try:
            app.state.manager = manager

            def check_profile_owner() -> None:
                if not manager.guard.in_transaction:
                    raise KeyProfileError("storage_unavailable")

            key_profiles = KeyProfileHistory(manager.root, owner_check=check_profile_owner)
            app.state.key_profiles = key_profiles
            app.state.task_starts = TaskStartStore(
                manager.root,
                manager,
                validate_config=lambda value: RunInput.model_validate(value).model_dump(),
            )
            desktop_observations = desktop_observation_service or DesktopObservationWorkbench(
                Path(root)
            )
            app.state.desktop_observations = desktop_observations
            owned_desktop_practice = owned_desktop_service_factory(manager)
            app.state.owned_desktop_practice = owned_desktop_practice
            owned_desktop_feedback = OwnedDesktopFeedbackWorkbench(manager, owned_desktop_practice)
            app.state.owned_desktop_feedback = owned_desktop_feedback
            app.state.recordings = _recording_catalog(recordings, recording_events)
            app.state.recording_results = RecordingResults(Path(root) / "recording-results")
            app.state.feedback_practice = feedback_practice_service or FeedbackPracticeWorkbench(
                Path(root) / "feedback-practice"
            )
            app.state.acceptance = acceptance_service or AcceptanceWorkbench(
                Path(root) / "acceptance",
                installed_bundle=installed_bundle,
                resource_workspace=manager.root,
                saved_run_provider=manager.saved_run_catalog,
                saved_run_projection_assets_provider=manager.saved_run_projection_assets,
            )
            app.state.acceptance_observations = AcceptanceObservations(
                app.state.acceptance, app.state.feedback_practice
            )

            def capture_configured_recording(
                *, session_id: str, start_sequence: int, frame_count: int
            ) -> CapturedRecordingProjection:
                entry = app.state.recordings.get(session_id)
                if entry is None:
                    raise KeyError(session_id)
                captured = capture_recording_projection(
                    entry["root"],
                    session_id=session_id,
                    start_sequence=start_sequence,
                    frame_count=frame_count,
                )
                for key in (
                    "source_manifest_schema_version",
                    "source_manifest_sha256",
                    "source_manifest_bytes",
                ):
                    if captured.metadata[key] != entry["feedback_catalog"][key]:
                        raise RecordingFeedbackConflict(
                            "已配置的录像清单发生变化，请核查原始素材。"
                        )
                return captured

            app.state.acceptance.configure_recording_sources(
                lambda: {
                    "configured": recordings is not None,
                    "sessions": [
                        deepcopy(entry["feedback_catalog"])
                        for _, entry in sorted(app.state.recordings.items())
                    ],
                },
                capture_configured_recording,
            )
            app.state.recording_coverages = _recording_coverages(
                app.state.recordings, recording_coverages
            )
            app.state.trial_evidence = (
                None
                if trial_evidence_root is None or trial_evidence_ledger is None
                else verify_trial_evidence(trial_evidence_ledger, trial_evidence_root)
            )
            yield
        finally:
            try:
                if key_profiles is not None:
                    await run_in_threadpool(key_profiles.close)
            finally:
                try:
                    if owned_desktop_practice is not None:
                        owned_desktop_practice.close()
                finally:
                    try:
                        if owned_desktop_feedback is not None:
                            # Keep the workspace lease until already-admitted
                            # feedback writes really return; leave the event loop
                            # free while the synchronous worker completes.
                            await run_in_threadpool(owned_desktop_feedback.close)
                    finally:
                        try:
                            if desktop_observations is not None:
                                desktop_observations.close()
                        finally:
                            # Owned practice runs on this exact executor. The root
                            # workspace lease is held until its actual work returns.
                            manager.close()

    api = FastAPI(
        title="Maple Vision Workbench",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    def manager() -> Workbench:
        service: Workbench = api.state.manager
        return service

    register_boss_timer(api, manager)

    def desktop_observations() -> DesktopObservationWorkbench:
        service: DesktopObservationWorkbench = api.state.desktop_observations
        return service

    register_desktop_observation(api, desktop_observations)

    def key_profiles() -> KeyProfileHistory:
        service: KeyProfileHistory = api.state.key_profiles
        return service

    def profile_source_snapshot(
        preview_id: str, expected_window_sha256: str, expected_png_sha256: str
    ) -> tuple[dict[str, Any], bytes]:
        return desktop_observations().fixed_preview_source(
            preview_id, expected_window_sha256, expected_png_sha256
        )

    register_key_profile_history(api, key_profiles, profile_source_snapshot)

    def task_starts() -> TaskStartStore:
        service: TaskStartStore = api.state.task_starts
        return service

    register_task_start(api, task_starts)

    def owned_desktop_practice() -> OwnedDesktopWorkbench:
        service: OwnedDesktopWorkbench = api.state.owned_desktop_practice
        return service

    register_owned_desktop_practice(api, owned_desktop_practice)

    def owned_feedback() -> OwnedDesktopFeedbackWorkbench:
        service: OwnedDesktopFeedbackWorkbench = api.state.owned_desktop_feedback
        return service

    @api.post("/api/owned-desktop-practice/sessions/{identity}/feedback/prepare")
    def prepare_owned_feedback(
        identity: Identifier, config: OwnedDesktopFeedbackPrepareInput
    ) -> dict[str, Any]:
        return owned_feedback().prepare(identity, **config.model_dump())

    @api.get("/api/owned-desktop-practice/sessions/{identity}/feedback")
    def owned_feedback_inventory(identity: Identifier) -> dict[str, Any]:
        return owned_feedback().get(identity)

    @api.get("/api/owned-desktop-practice/sessions/{identity}/feedback/sources/{source_id}")
    def owned_feedback_source(
        identity: Identifier, source_id: RecordingIdentifier, expected_sha256: RecordingIdentifier
    ) -> dict[str, Any]:
        return owned_feedback().source_detail(identity, source_id, expected_sha256)

    @api.get("/api/owned-desktop-practice/sessions/{identity}/feedback/sources/{source_id}/content")
    def owned_feedback_source_content(
        identity: Identifier, source_id: RecordingIdentifier, expected_sha256: RecordingIdentifier
    ) -> Response:
        raw, media_type = owned_feedback().read_source(identity, source_id, expected_sha256)
        return Response(raw, media_type=media_type)

    @api.post("/api/owned-desktop-practice/sessions/{identity}/feedback/previews", status_code=201)
    def create_owned_feedback_preview(
        identity: Identifier, config: OwnedDesktopFeedbackPreviewInput
    ) -> dict[str, Any]:
        return owned_feedback().preview(
            identity,
            [selection.model_dump() for selection in config.selections],
            expected_projection_sha256=config.expected_projection_sha256,
        )

    @api.get("/api/owned-desktop-practice/sessions/{identity}/feedback/previews/{preview_id}")
    def saved_owned_feedback_preview(
        identity: Identifier, preview_id: Identifier
    ) -> dict[str, Any]:
        return owned_feedback().get_preview(identity, preview_id)

    @api.get(
        "/api/owned-desktop-practice/sessions/{identity}/feedback/previews/{preview_id}/files/{file_id}"
    )
    def owned_feedback_preview_content(
        identity: Identifier,
        preview_id: Identifier,
        file_id: Annotated[str, Field(pattern=r"^file-[0-9]{4}$")],
    ) -> Response:
        raw, media_type = owned_feedback().read_preview_asset(identity, preview_id, file_id)
        return Response(raw, media_type=media_type)

    @api.post("/api/owned-desktop-practice/sessions/{identity}/feedback/exports", status_code=201)
    def export_owned_feedback_preview(
        identity: Identifier, config: FeedbackExportInput
    ) -> dict[str, Any]:
        return owned_feedback().export(identity, **config.model_dump())

    @api.get("/api/owned-desktop-practice/sessions/{identity}/feedback/exports/{export_id}")
    def download_owned_feedback_export(identity: Identifier, export_id: Identifier) -> Response:
        raw, media_type = owned_feedback().read_export(identity, export_id)
        return Response(
            raw,
            media_type=media_type,
            headers={
                "Content-Disposition": 'attachment; filename="maple-vision-owned-feedback-'
                + export_id
                + '.zip"'
            },
        )

    def recording_results() -> RecordingResults:
        service: RecordingResults = api.state.recording_results
        return service

    def acceptance() -> AcceptanceWorkbench:
        service: AcceptanceWorkbench = api.state.acceptance
        return service

    def feedback_practice() -> FeedbackPracticeWorkbench:
        service: FeedbackPracticeWorkbench = api.state.feedback_practice
        return service

    def acceptance_observations() -> AcceptanceObservations:
        service: AcceptanceObservations = api.state.acceptance_observations
        return service

    def recording(identity: str) -> dict[str, Any]:
        entry: dict[str, Any] | None = api.state.recordings.get(identity)
        if entry is None:
            raise HTTPException(404, "找不到指定的录像会话")
        return entry

    def recording_coverage(identity: str) -> dict[str, Any]:
        entry: dict[str, Any] | None = api.state.recording_coverages.get(identity)
        if entry is None:
            raise HTTPException(404, "找不到指定的录像覆盖报告")
        return entry

    @api.middleware("http")
    async def local_origin(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.hostname not in {"127.0.0.1", "localhost", "::1"}:
            return Response(status_code=403)
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            return Response(status_code=403)
        if request.method == "POST":
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                return Response(status_code=415)
            length = request.headers.get("content-length")
            if length is None or not length.isascii() or not length.isdecimal() or len(length) > 6:
                return Response(status_code=413)
            size = int(length)
            if size > 4096:
                path = request.url.path
                if path in {"/api/map-studio/validate", "/api/map-studio/maps"}:
                    limit = MAX_MAP_PACK_BYTES
                elif path == "/api/input-profile":
                    limit = MAX_INPUT_BINDINGS_BYTES
                elif path in {"/api/key-profiles/sources", "/api/key-profiles/versions"}:
                    limit = MAX_KEY_PROFILE_REQUEST_BYTES
                elif path in {"/api/task-preview", "/api/task-starts"}:
                    limit = MAX_TASK_START_COMMAND_BYTES
                elif re.fullmatch(
                    r"/api/acceptance/ledgers/[0-9a-f]{32}/user-(?:results|observations)", path
                ):
                    limit = 16 * 1024
                elif re.fullmatch(
                    r"/api/(?:acceptance/ledgers/[0-9a-f]{32}/feedback|"
                    r"acceptance/ledgers/[0-9a-f]{32}/case-sessions/[0-9a-f]{32}|"
                    r"feedback-practice/sessions/[0-9a-f]{32})/previews",
                    path,
                ):
                    limit = MAX_SELECTION_BYTES + 4096
                elif path in {"/api/jobs", "/api/input-profile/confirmation"} or re.fullmatch(
                    "/api/sessions/[0-9a-f]{32}/key-step", path
                ):
                    limit = (
                        MAX_INPUT_BINDINGS_BYTES + MAX_INPUT_CONFIRMATION_BYTES + 4096
                        if path == "/api/jobs"
                        else MAX_INPUT_CONFIRMATION_BYTES
                    )
                else:
                    return Response(status_code=413)
                if size > limit:
                    return Response(status_code=413)
                if path == "/api/jobs":
                    try:
                        body = await request.json()
                    except (ValueError, RecursionError):
                        return Response(status_code=413)
                    if not isinstance(body, dict) or not isinstance(
                        body.get("input_profile"), dict
                    ):
                        return Response(status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        if "Content-Security-Policy" not in response.headers:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
                "frame-ancestors 'none'; base-uri 'none'"
            )
        return response

    @api.exception_handler(KeyError)
    async def missing(_: Request, exc: KeyError) -> JSONResponse:
        return JSONResponse({"detail": "找不到指定的会话或证据"}, status_code=404)

    @api.exception_handler(ValueError)
    async def invalid(_: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(
            {"detail": str(exc)},
            status_code=409
            if isinstance(
                exc,
                (
                    Conflict,
                    AcceptanceConflict,
                    FeedbackConflict,
                    RecordingFeedbackConflict,
                    FeedbackPracticeConflict,
                    WorkspaceMapConflict,
                ),
            )
            else 422,
        )

    resources = files("maple_vision").joinpath("resources", "workbench")

    @api.get("/")
    def page() -> Response:
        return Response(resources.joinpath("index.html").read_bytes(), media_type="text/html")

    @api.get("/map-studio")
    def map_studio() -> Response:
        return Response(resources.joinpath("map-studio.html").read_bytes(), media_type="text/html")

    @api.get("/api/map-studio/example")
    def map_studio_example() -> dict[str, object]:
        sample = files("maple_vision").joinpath(
            "resources", "practice", "maps", "dead-forest-drill.json"
        )
        return parse_map_pack(sample.read_bytes()).manifest()

    async def map_studio_bytes(request: Request) -> bytes:
        data = bytearray()
        async for chunk in request.stream():
            if len(chunk) > MAX_MAP_PACK_BYTES - len(data):
                raise HTTPException(413, "地图包超过 128 KiB")
            data.extend(chunk)
        return bytes(data)

    @api.post("/api/map-studio/validate")
    async def map_studio_validate(request: Request) -> dict[str, object]:
        data = await map_studio_bytes(request)
        try:
            return parse_map_pack(data).manifest()
        except ValueError as exc:
            # A duplicate key can contain JSON-escaped lone surrogates. Keep
            # the diagnostic displayable as UTF-8 and bounded like its input.
            detail = str(exc)[:512].encode("utf-8", "backslashreplace").decode("utf-8")
            raise HTTPException(422, detail) from exc

    @api.post("/api/map-studio/maps")
    async def map_studio_save(request: Request) -> JSONResponse:
        data = await map_studio_bytes(request)
        try:
            result = await run_in_threadpool(manager().save_map, data)
        except WorkspaceMapUnconfirmed as exc:
            return JSONResponse({"save_state": "unconfirmed", "detail": str(exc)}, status_code=409)
        except WorkspaceMapConflict:
            raise
        except ValueError as exc:
            detail = str(exc)[:512].encode("utf-8", "backslashreplace").decode("utf-8")
            raise HTTPException(422, detail) from exc
        return JSONResponse(result, status_code=201 if result["created"] else 200)

    @api.get("/api/map-studio/maps")
    def map_studio_catalog() -> dict[str, Any]:
        return manager().workspace_maps.snapshot().public

    @api.get("/api/map-studio/maps/{selection}")
    def map_studio_saved(selection: Name) -> dict[str, object]:
        return manager().workspace_maps.get(selection).manifest()

    @api.get("/static/{name}")
    def asset(name: str) -> Response:
        types = {
            "app.css": "text/css",
            "app.js": "text/javascript",
            "metronome.js": "text/javascript",
            "boss-timer.js": "text/javascript",
            "hud-meter.js": "text/javascript",
            "map-reference.js": "text/javascript",
            "visual-anchor.js": "text/javascript",
            "visual-follow.js": "text/javascript",
            "hud-panel.js": "text/javascript",
            "hud-panel.css": "text/css",
            "desktop-observation.js": "text/javascript",
            "owned-desktop-practice.js": "text/javascript",
            "map-studio.js": "text/javascript",
            "task-start-preview.js": "text/javascript",
            "offline-run-stop.js": "text/javascript",
            "saved-run-events.js": "text/javascript",
        }
        if name not in types:
            raise HTTPException(404)
        return Response(resources.joinpath(name).read_bytes(), media_type=types[name])

    @api.get("/api/content")
    def content() -> dict[str, Any]:
        m = manager()
        maps, workspace_maps = m.map_catalog()
        return {
            "classes": {
                name: {
                    "skills": [] if package is None else [s.id for s in package.skills],
                    "version": "builtin" if package is None else package.version,
                }
                for name, package in m.classes.items()
            },
            "maps": {
                name: ["meadow", "cavern"] if pack is None else list(pack.map_ids)
                for name, pack in maps.items()
            },
            "workspace_maps": workspace_maps,
            "world_graphs": {
                key: {"nodes": graph.nodes, "scope": graph.provenance.scope}
                for key, graph in m.world_graphs.items()
            },
            "mission_options": {name: m.compatible_missions(pack) for name, pack in maps.items()},
            "models": list(m.models),
            "missions": {k: None if v is None else v.to_dict() for k, v in m.missions.items()},
            "faults": list(FAULTS),
            "scope": "synthetic_fixture",
        }

    @api.get("/api/trial-evidence")
    def trial_evidence() -> dict[str, Any]:
        result: dict[str, Any] | None = api.state.trial_evidence
        return {"configured": False} if result is None else {"configured": True, **result}

    @api.get("/api/acceptance")
    def acceptance_catalog(
        offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
    ) -> dict[str, Any]:
        return acceptance().catalog(offset=offset, limit=limit)

    @api.get("/api/acceptance/current-environment")
    def current_environment() -> dict[str, Any]:
        return acceptance().current_environment()

    @api.post("/api/acceptance/ledgers", status_code=201)
    def create_acceptance_record(config: AcceptanceCreateInput) -> dict[str, Any]:
        return acceptance().create()

    @api.get("/api/acceptance/ledgers/{identity}")
    def saved_acceptance_record(identity: Identifier) -> dict[str, Any]:
        return acceptance().get(identity)

    @api.post("/api/acceptance/ledgers/{identity}/user-results")
    def save_acceptance_user_result(
        identity: Identifier, config: AcceptanceUserResultInput
    ) -> dict[str, Any]:
        return acceptance().record_user(identity, **config.model_dump())

    @api.post("/api/acceptance/ledgers/{identity}/user-observations")
    def save_acceptance_user_observation(
        identity: Identifier, config: AcceptanceUserObservationInput
    ) -> dict[str, Any]:
        return acceptance_observations().record_user(identity, **config.model_dump())

    @api.post("/api/acceptance/ledgers/{identity}/case-sessions", status_code=201)
    def create_acceptance_case(
        identity: Identifier, config: AcceptanceCaseCreateInput
    ) -> dict[str, Any]:
        return acceptance_observations().create_case(identity, **config.model_dump())

    @api.get("/api/acceptance/ledgers/{identity}/case-sessions")
    def acceptance_case_catalog(
        identity: Identifier,
        case_id: Annotated[str | None, Query(pattern=r"^UA(?:0[1-9]|1[0-5])$")] = None,
    ) -> dict[str, Any]:
        return acceptance_observations().list_cases(identity, case_id=case_id)

    @api.get("/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}")
    def saved_acceptance_case(identity: Identifier, case_session_id: Identifier) -> dict[str, Any]:
        return acceptance_observations().get_case(identity, case_session_id)

    @api.get(
        "/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}/environment-snapshot"
    )
    def saved_case_environment(identity: Identifier, case_session_id: Identifier) -> dict[str, Any]:
        return acceptance_observations().environment_detail(identity, case_session_id)

    @api.post(
        "/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}/environment-snapshot",
        status_code=201,
    )
    def capture_case_environment(
        identity: Identifier,
        case_session_id: Identifier,
        config: AcceptanceCaseEnvironmentInput,
    ) -> dict[str, Any]:
        return acceptance_observations().perform(
            identity,
            case_session_id,
            action="capture_environment",
            request_id=config.request_id,
            expected_case_revision=config.expected_case_revision,
            payload={"confirmed": config.confirmed},
        )

    @api.get("/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}/feedback-practice")
    def acceptance_case_practice(
        identity: Identifier, case_session_id: Identifier
    ) -> dict[str, Any]:
        return acceptance_observations().practice_detail(identity, case_session_id)

    @api.post(
        "/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}/feedback-practice",
        status_code=201,
    )
    def start_acceptance_case_practice(
        identity: Identifier, case_session_id: Identifier, config: AcceptanceCasePracticeInput
    ) -> dict[str, Any]:
        return acceptance_observations().perform(
            identity,
            case_session_id,
            action="start",
            request_id=config.request_id,
            expected_case_revision=config.expected_case_revision,
            payload={"example_id": config.example_id, "confirmed": config.confirmed},
        )

    @api.get(
        "/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}/sources/{source_id}"
    )
    def acceptance_case_source(
        identity: Identifier,
        case_session_id: Identifier,
        source_id: RecordingIdentifier,
        expected_sha256: RecordingIdentifier,
    ) -> dict[str, Any]:
        return acceptance_observations().source_detail(
            identity, case_session_id, source_id, expected_sha256
        )

    @api.get(
        "/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}/sources/{source_id}/content"
    )
    def acceptance_case_source_content(
        identity: Identifier,
        case_session_id: Identifier,
        source_id: RecordingIdentifier,
        expected_sha256: RecordingIdentifier,
    ) -> Response:
        raw, media_type = acceptance_observations().read_source(
            identity, case_session_id, source_id, expected_sha256
        )
        return Response(raw, media_type=media_type)

    @api.post(
        "/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}/previews",
        status_code=201,
    )
    def create_acceptance_case_preview(
        identity: Identifier, case_session_id: Identifier, config: AcceptanceCasePreviewInput
    ) -> dict[str, Any]:
        return acceptance_observations().perform(
            identity,
            case_session_id,
            action="preview",
            request_id=config.request_id,
            expected_case_revision=config.expected_case_revision,
            payload={"selections": [selection.model_dump() for selection in config.selections]},
        )

    @api.get(
        "/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}/previews/{preview_id}"
    )
    def saved_acceptance_case_preview(
        identity: Identifier, case_session_id: Identifier, preview_id: Identifier
    ) -> dict[str, Any]:
        return acceptance_observations().get_preview(identity, case_session_id, preview_id)

    @api.get(
        "/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}/previews/{preview_id}/files/{file_id}"
    )
    def acceptance_case_preview_content(
        identity: Identifier,
        case_session_id: Identifier,
        preview_id: Identifier,
        file_id: Annotated[str, Field(pattern=r"^file-[0-9]{4}$")],
    ) -> Response:
        raw, media_type = acceptance_observations().read_preview_asset(
            identity, case_session_id, preview_id, file_id
        )
        return Response(raw, media_type=media_type)

    @api.post(
        "/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}/exports",
        status_code=201,
    )
    def export_acceptance_case_preview(
        identity: Identifier, case_session_id: Identifier, config: AcceptanceCaseExportInput
    ) -> dict[str, Any]:
        return acceptance_observations().perform(
            identity,
            case_session_id,
            action="export",
            request_id=config.request_id,
            expected_case_revision=config.expected_case_revision,
            payload={
                "preview_id": config.preview_id,
                "expected_preview_sha256": config.expected_preview_sha256,
                "confirmed": config.confirmed,
            },
        )

    @api.get(
        "/api/acceptance/ledgers/{identity}/case-sessions/{case_session_id}/exports/{export_id}"
    )
    def download_acceptance_case_export(
        identity: Identifier, case_session_id: Identifier, export_id: Identifier
    ) -> Response:
        raw, media_type = acceptance_observations().download(identity, case_session_id, export_id)
        return Response(
            raw,
            media_type=media_type,
            headers={
                "Content-Disposition": 'attachment; filename="maple-vision-case-feedback-'
                + export_id
                + '.zip"'
            },
        )

    @api.get("/api/acceptance/ledgers/{identity}/evidence/{evidence_id}")
    def saved_acceptance_evidence(
        identity: Identifier, evidence_id: RecordingIdentifier
    ) -> Response:
        raw = acceptance().evidence_bytes(identity, evidence_id)
        return Response(
            raw,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": 'attachment; filename="evidence-' + evidence_id + '.bin"'
            },
        )

    @api.post("/api/acceptance/ledgers/{identity}/exports", status_code=201)
    def export_acceptance_record(
        identity: Identifier, config: AcceptanceRevisionInput
    ) -> dict[str, Any]:
        return acceptance().export(identity, expected_revision=config.expected_revision)

    @api.get("/api/acceptance/exports/{identity}")
    def download_acceptance_record(identity: Identifier) -> Response:
        raw, filename = acceptance().export_bytes(identity)
        return Response(
            raw,
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="' + filename + '"'},
        )

    @api.get("/api/acceptance/ledgers/{identity}/feedback")
    def saved_feedback_inventory(identity: Identifier) -> dict[str, Any]:
        return acceptance().feedback_inventory(identity)

    @api.post("/api/acceptance/ledgers/{identity}/feedback/saved-run-projections", status_code=201)
    def create_saved_run_feedback_projection(
        identity: Identifier, config: SavedRunProjectionInput
    ) -> dict[str, Any]:
        return acceptance().create_saved_run_projection(identity, **config.model_dump())

    @api.get("/api/acceptance/ledgers/{identity}/feedback/recordings")
    def feedback_recording_catalog(identity: Identifier) -> dict[str, Any]:
        return acceptance().recording_catalog(identity)

    @api.post("/api/acceptance/ledgers/{identity}/feedback/recording-projections", status_code=201)
    def create_recording_feedback_projection(
        identity: Identifier, config: RecordingProjectionInput
    ) -> dict[str, Any]:
        return acceptance().create_recording_projection(identity, **config.model_dump())

    @api.get("/api/acceptance/ledgers/{identity}/feedback/sources/{source_id}")
    def saved_feedback_source(
        identity: Identifier, source_id: RecordingIdentifier, expected_sha256: RecordingIdentifier
    ) -> dict[str, Any]:
        return acceptance().feedback_source(identity, source_id, expected_sha256)

    @api.get("/api/acceptance/ledgers/{identity}/feedback/sources/{source_id}/content")
    def saved_feedback_source_content(
        identity: Identifier, source_id: RecordingIdentifier, expected_sha256: RecordingIdentifier
    ) -> Response:
        raw, media_type = acceptance().feedback_source_bytes(identity, source_id, expected_sha256)
        return Response(raw, media_type=media_type)

    @api.post("/api/acceptance/ledgers/{identity}/feedback/previews", status_code=201)
    def create_feedback_preview(
        identity: Identifier, config: FeedbackPreviewInput
    ) -> dict[str, Any]:
        return acceptance().feedback_preview(identity, **config.model_dump())

    @api.get("/api/acceptance/ledgers/{identity}/feedback/previews/{preview_id}")
    def saved_feedback_preview(identity: Identifier, preview_id: Identifier) -> dict[str, Any]:
        return acceptance().feedback_get_preview(identity, preview_id)

    @api.get("/api/acceptance/ledgers/{identity}/feedback/previews/{preview_id}/files/{file_id}")
    def saved_feedback_preview_content(
        identity: Identifier,
        preview_id: Identifier,
        file_id: Annotated[str, Field(pattern=r"^file-[0-9]{4}$")],
    ) -> Response:
        raw, media_type = acceptance().feedback_preview_bytes(identity, preview_id, file_id)
        return Response(raw, media_type=media_type)

    @api.post("/api/acceptance/ledgers/{identity}/feedback/exports", status_code=201)
    def export_feedback_preview(
        identity: Identifier, config: FeedbackExportInput
    ) -> dict[str, Any]:
        return acceptance().feedback_export(identity, **config.model_dump())

    @api.get("/api/acceptance/ledgers/{identity}/feedback/exports/{export_id}")
    def download_feedback_export(identity: Identifier, export_id: Identifier) -> Response:
        raw, media_type = acceptance().feedback_export_bytes(identity, export_id)
        return Response(
            raw,
            media_type=media_type,
            headers={
                "Content-Disposition": 'attachment; filename="maple-vision-feedback-'
                + export_id
                + '.zip"'
            },
        )

    @api.get("/api/feedback-practice")
    def feedback_practice_catalog() -> dict[str, Any]:
        return feedback_practice().catalog()

    @api.post("/api/feedback-practice/sessions", status_code=201)
    def create_feedback_practice(config: FeedbackPracticeCreateInput) -> dict[str, Any]:
        return feedback_practice().create(**config.model_dump())

    @api.get("/api/feedback-practice/sessions/{identity}")
    def saved_feedback_practice(identity: Identifier) -> dict[str, Any]:
        return feedback_practice().get(identity)

    @api.get("/api/feedback-practice/sessions/{identity}/sources/{source_id}")
    def practice_source(
        identity: Identifier, source_id: RecordingIdentifier, expected_sha256: RecordingIdentifier
    ) -> dict[str, Any]:
        return feedback_practice().source_detail(identity, source_id, expected_sha256)

    @api.get("/api/feedback-practice/sessions/{identity}/sources/{source_id}/content")
    def practice_source_content(
        identity: Identifier, source_id: RecordingIdentifier, expected_sha256: RecordingIdentifier
    ) -> Response:
        raw, media_type = feedback_practice().read_source(identity, source_id, expected_sha256)
        return Response(raw, media_type=media_type)

    @api.post("/api/feedback-practice/sessions/{identity}/previews", status_code=201)
    def create_practice_preview(
        identity: Identifier, config: FeedbackPracticePreviewInput
    ) -> dict[str, Any]:
        return feedback_practice().preview(
            identity, [selection.model_dump() for selection in config.selections]
        )

    @api.get("/api/feedback-practice/sessions/{identity}/previews/{preview_id}")
    def saved_practice_preview(identity: Identifier, preview_id: Identifier) -> dict[str, Any]:
        return feedback_practice().get_preview(identity, preview_id)

    @api.get("/api/feedback-practice/sessions/{identity}/previews/{preview_id}/files/{file_id}")
    def practice_preview_content(
        identity: Identifier,
        preview_id: Identifier,
        file_id: Annotated[str, Field(pattern=r"^file-[0-9]{4}$")],
    ) -> Response:
        raw, media_type = feedback_practice().read_preview_asset(identity, preview_id, file_id)
        return Response(raw, media_type=media_type)

    @api.post("/api/feedback-practice/sessions/{identity}/exports", status_code=201)
    def export_practice_preview(
        identity: Identifier, config: FeedbackExportInput
    ) -> dict[str, Any]:
        return feedback_practice().export(identity, **config.model_dump())

    @api.get("/api/feedback-practice/sessions/{identity}/exports/{export_id}")
    def download_practice_export(identity: Identifier, export_id: Identifier) -> Response:
        raw, media_type = feedback_practice().read_export(identity, export_id)
        return Response(
            raw,
            media_type=media_type,
            headers={
                "Content-Disposition": 'attachment; filename="maple-vision-feedback-practice-'
                + export_id
                + '.zip"'
            },
        )

    @api.get("/api/recordings")
    def recording_sessions() -> list[dict[str, Any]]:
        return [
            _recording_summary(entry)
            for _, entry in sorted(
                api.state.recordings.items(),
                key=lambda item: (
                    item[1]["manifest"].get("source_start_frame", 0),
                    item[1]["manifest"]["source_name"],
                    item[0],
                ),
            )
        ]

    @api.get("/api/recording-results")
    def saved_recording_results() -> dict[str, Any]:
        return recording_results().catalog()

    @api.post("/api/recording-results/reload")
    def reload_recording_results(config: RecordingResultReloadInput) -> dict[str, Any]:
        return recording_results().reload()

    @api.get("/api/recording-results/{identity}")
    def saved_recording_result(identity: RecordingIdentifier) -> dict[str, Any]:
        return recording_results().detail(identity)

    @api.get("/api/recording-results/{identity}/frames/{sequence}")
    def saved_recording_result_frame(
        identity: RecordingIdentifier,
        sequence: Annotated[int, Field(ge=0, le=4999)],
    ) -> dict[str, Any]:
        return recording_results().frame(identity, sequence)

    @api.get("/api/recording-results/{identity}/frames/{sequence}/image")
    def saved_recording_result_image(
        identity: RecordingIdentifier,
        sequence: Annotated[int, Field(ge=0, le=4999)],
    ) -> Response:
        return Response(recording_results().image(identity, sequence), media_type="image/png")

    @api.get("/api/recording-results/{identity}/preview")
    def saved_recording_result_preview(identity: RecordingIdentifier) -> Response:
        return Response(recording_results().preview(identity), media_type="image/gif")

    @api.get("/api/recording-coverages")
    def recording_coverage_reports() -> list[dict[str, Any]]:
        return [
            _coverage_summary(entry)
            for _, entry in sorted(api.state.recording_coverages.items(), key=lambda item: item[0])
        ]

    @api.get("/api/recording-coverages/{identity}")
    def recording_coverage_detail(identity: RecordingIdentifier) -> dict[str, Any]:
        return _coverage_summary(recording_coverage(identity), frames=True)

    @api.get("/api/recording-coverages/{identity}/frames/{source_sequence}")
    def recording_coverage_frame(
        identity: RecordingIdentifier,
        source_sequence: Annotated[int, Field(ge=0, le=2**53)],
    ) -> Response:
        entry = recording_coverage(identity)
        for window, session in zip(entry["report"]["windows"], entry["sessions"], strict=True):
            if window["source_start_frame"] <= source_sequence <= window["source_end_frame"]:
                root_path: Path = session["root"]
                if root_path.is_symlink():
                    raise HTTPException(404, "找不到指定的录像帧")
                sequence = source_sequence - window["source_start_frame"]
                frame_value = _load_frame(root_path, session["manifest"]["frames"][sequence])
                return Response(frame_value.png_bytes(), media_type="image/png")
        raise HTTPException(404, "找不到指定的录像帧")

    @api.get("/api/recordings/{identity}")
    def recording_detail(identity: RecordingIdentifier) -> dict[str, Any]:
        return _recording_summary(recording(identity), frames=True)

    @api.post("/api/recordings/{identity}/actor-selection")
    def recording_actor_selection(
        identity: RecordingIdentifier, config: ActorSelectionInput
    ) -> dict[str, Any]:
        entry = recording(identity)
        root_path: Path = entry["root"]
        if root_path.is_symlink():
            raise ValueError("registered recording root changed")
        specification = build_recording_actor_selection(
            root_path,
            source_sequence=config.source_sequence,
            bbox=(
                float(config.bbox[0]),
                float(config.bbox[1]),
                float(config.bbox[2]),
                float(config.bbox[3]),
            ),
            reviewer=config.reviewer,
            subject=config.subject,
            initialization=(
                config.initialization.model_dump() if config.initialization is not None else None
            ),
        )
        if specification["source"] != _source_identity(entry["manifest"]):
            raise ValueError("recording source changed after workbench registration")
        if specification["anchor"]["rgb_sha256"] != config.rgb_sha256:
            raise ValueError("selected frame RGB differs from the displayed recording frame")
        return specification

    @api.get("/api/recordings/{identity}/frames/{sequence}")
    def recording_frame(
        identity: RecordingIdentifier,
        sequence: Annotated[int, Field(ge=0, le=9999)],
    ) -> Response:
        entry = recording(identity)
        root_path: Path = entry["root"]
        manifest = entry["manifest"]
        if root_path.is_symlink() or sequence >= manifest["frame_count"]:
            raise HTTPException(404, "找不到指定的录像帧")
        frame_value = _load_frame(root_path, manifest["frames"][sequence])
        return Response(frame_value.png_bytes(), media_type="image/png")

    @api.get("/api/world-graphs/{graph_id}/route")
    def route(graph_id: Name, source: Name, target: Name) -> dict[str, Any]:
        graph = manager().world_graphs.get(graph_id)
        if graph is None:
            raise HTTPException(404, "找不到指定的世界图")
        path = graph.shortest_path(source, target)
        return {
            "graph_sha256": graph.content_sha256,
            "scope": graph.provenance.scope,
            "route": path.to_dict() if path is not None else None,
        }

    @api.post("/api/input-profile")
    def input_profile(profile: InputProfileInput) -> dict[str, Any]:
        return InputBindingProfile.from_manifest(profile.model_dump()).manifest()

    @api.post("/api/input-profile/confirmation")
    def input_profile_confirmation(config: InputProfileConfirmationInput) -> dict[str, Any]:
        profile = InputBindingProfile.from_manifest(config.profile.model_dump())
        image = None if config.source_image is None else config.source_image.model_dump()
        review = None if config.key_grid_review is None else config.key_grid_review.model_dump()
        return confirm_input_profile(profile, config.comparison_source, image, review)

    @api.get("/api/jobs")
    def jobs() -> list[dict[str, Any]]:
        return manager().entries()

    @api.post("/api/jobs", status_code=202)
    def submit(config: RunInput | VerifyInput) -> dict[str, str]:
        return {"id": manager().submit(config.kind, config.model_dump(exclude={"kind"}))}

    @api.get("/api/jobs/{identity}")
    def detail(identity: Identifier) -> dict[str, Any]:
        return manager().detail(identity)

    @api.get("/api/saved-run-evidence")
    def saved_run_evidence_catalog() -> dict[str, Any]:
        return manager().saved_run_catalog()

    @api.get("/api/saved-run-evidence/{identity}")
    def saved_run_evidence_registration(identity: Identifier) -> dict[str, Any]:
        return manager().evidence_registration(identity)

    @api.get("/api/saved-run-evidence/{identity}/projection")
    def saved_run_evidence_projection(
        identity: Identifier,
        trace_offset: Annotated[int, Query(ge=0, le=999999)] = 0,
        trace_limit: Annotated[int, Query(ge=1, le=64)] = 16,
        frame_sequence: Annotated[list[int] | None, Query(max_length=16)] = None,
    ) -> dict[str, Any]:
        return manager().saved_run_projection(
            identity,
            trace_offset=trace_offset,
            trace_limit=trace_limit,
            frame_sequences=() if frame_sequence is None else frame_sequence,
        )

    @api.get("/api/saved-run-evidence/{identity}/events")
    def saved_run_event_catalog(
        identity: Identifier,
        offset: Annotated[int, Query(ge=0, le=2502)] = 0,
        limit: Annotated[int, Query(ge=1, le=32)] = 16,
        category: Literal["all", "attack", "navigation", "other", "terminal"] = "all",
    ) -> dict[str, Any]:
        return manager().saved_run_events(identity, offset=offset, limit=limit, category=category)

    @api.get("/api/saved-run-evidence/{identity}/events/{event_id}")
    def saved_run_event_detail(
        identity: Identifier, event_id: str, registration_sha256: RecordingIdentifier
    ) -> dict[str, Any]:
        return manager().saved_run_event(identity, event_id, registration_sha256)

    @api.get("/api/saved-run-evidence/{identity}/events/{event_id}/frames/{side}")
    def saved_run_event_image(
        identity: Identifier,
        event_id: str,
        side: Literal["before", "after"],
        registration_sha256: RecordingIdentifier,
    ) -> Response:
        return Response(
            manager().saved_run_event_frame(identity, event_id, side, registration_sha256),
            media_type="image/png",
        )

    @api.post("/api/owned-route-evidence/import", status_code=201)
    def import_owned_route_evidence(
        config: OwnedRouteEvidenceImportInput,
    ) -> dict[str, Any]:
        return manager().register_owned_route_evidence(Path(config.route_path))

    @api.get("/api/owned-route-evidence/{identity}")
    def owned_route_evidence_registration(identity: Identifier) -> dict[str, Any]:
        return manager().owned_route_evidence_registration(identity)

    @api.post("/api/jobs/{identity}/evidence-registration")
    def retry_saved_run_evidence_registration(
        identity: Identifier, config: EvidenceRegistrationRetryInput
    ) -> dict[str, Any]:
        return manager().register_run_evidence(identity)

    @api.post("/api/jobs/{identity}/cancel")
    def cancel(identity: Identifier) -> dict[str, str]:
        manager().cancel(identity)
        return {"state": "cancelled"}

    @api.get("/api/jobs/{identity}/stop")
    def read_offline_run_stop(identity: Identifier) -> dict[str, Any]:
        return manager().stop_projection(identity)

    @api.post("/api/jobs/{identity}/stop")
    def stop_offline_run(identity: Identifier, config: OfflineRunStopInput) -> JSONResponse:
        try:
            created, result = manager().request_stop(identity)
        except StopPersistenceError:
            return JSONResponse(manager().stop_projection(identity), status_code=503)
        return JSONResponse(result, status_code=202 if created else 200)

    @api.get("/api/jobs/{identity}/frames/{name}")
    def frame(identity: Identifier, name: str) -> FileResponse:
        return FileResponse(manager().frame(identity, name), media_type="image/png")

    @api.get("/api/jobs/{identity}/trace")
    def trace(
        identity: Identifier, offset: Annotated[int, Query(ge=0, le=2500)] = 0
    ) -> list[dict[str, Any]]:
        return manager().trace(identity, offset)

    @api.post("/api/sessions", status_code=201)
    def new_session(config: SceneInput) -> dict[str, Any]:
        return manager().create_sim(config.job, config.map_id, config.seed)

    @api.post("/api/sessions/{identity}/key-step")
    def key_step(identity: Identifier, config: KeyStepInput) -> dict[str, Any]:
        return manager().session(
            identity,
            "key-step",
            config.revision,
            key=config.key,
            bindings=config.bindings,
            profile_id=config.profile_id,
        )

    @api.get("/api/sessions/{identity}/key-log")
    def key_log(identity: Identifier) -> list[dict[str, Any]]:
        with manager().db() as db:
            if db.execute("SELECT 1 FROM sims WHERE id=?", (identity,)).fetchone() is None:
                raise HTTPException(404, "找不到指定的模拟会话")
            return [
                {
                    **dict(row),
                    "accepted": bool(row["accepted"]),
                    "events": json.loads(row["events"]),
                }
                for row in db.execute(
                    "SELECT revision, sequence, key_name, skill, accepted, reason, events, "
                    "profile_id FROM key_steps WHERE sim_id=? ORDER BY revision DESC LIMIT 50",
                    (identity,),
                )
            ]

    @api.get("/api/sessions/{identity}")
    def read_session(identity: Identifier) -> dict[str, Any]:
        return manager().session(identity, "read")

    @api.post("/api/sessions/{identity}")
    def change(identity: Identifier, config: ChangeInput) -> dict[str, Any]:
        action = None if config.action is None else SimAction(**config.action.model_dump())
        return manager().session(identity, config.operation, config.revision, action)

    return api
