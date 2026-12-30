"""Offline knowledge, vision, simulation and reproducible validation commands."""

import argparse
import json
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from .config import RuntimeConfig, load_config
from .contracts import SCHEMA_VERSION
from .knowledge import initialize, open_readonly
from .pipeline import (
    FreshnessEstimator,
    NoOpController,
    NoOpPerception,
    NoOpPolicy,
    NoOpVerifier,
    Pipeline,
)
from .sources import DemoSource
from .telemetry import write_tick


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="maple-vision", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="run deterministic NoOp foundation pipeline")
    demo.add_argument("--config", type=Path)
    demo.add_argument("--frames", type=int)
    demo.add_argument("--output", type=Path, default=Path("p0-trace.jsonl"))
    database = commands.add_parser("db", help="initialize or inspect a knowledge database")
    db_commands = database.add_subparsers(dest="db_command", required=True)
    for command in ("init", "check"):
        subparser = db_commands.add_parser(command)
        subparser.add_argument("path", type=Path)
    acceptance = commands.add_parser(
        "acceptance", help="developer tools for persistent local acceptance records"
    )
    acceptance_commands = acceptance.add_subparsers(dest="operation", required=True)
    for operation in ("create", "show", "record-developer", "export"):
        subparser = acceptance_commands.add_parser(operation)
        subparser.add_argument("workspace", type=Path)
        subparser.add_argument("--plan", type=Path, required=True)
        if operation == "create":
            subparser.add_argument("--binding", type=Path)
        else:
            subparser.add_argument("ledger_id")
        if operation == "record-developer":
            subparser.add_argument("item_id")
            subparser.add_argument("status", choices=("not_run", "passed", "failed", "blocked"))
            subparser.add_argument("--expected-revision", type=int, required=True)
            subparser.add_argument("--evidence", action="append", default=[])
            subparser.add_argument("--note", default="")
            subparser.add_argument("--failure", type=Path)
        if operation == "export":
            subparser.add_argument("output", type=Path)
    knowledge = commands.add_parser("knowledge", help="versioned offline catalog and snapshots")
    knowledge_commands = knowledge.add_subparsers(dest="operation", required=True)
    for operation in (
        "init",
        "check",
        "import",
        "query",
        "snapshot",
        "verify-snapshot",
        "plan-sync",
        "apply-sync",
    ):
        subparser = knowledge_commands.add_parser(operation)
        subparser.add_argument("path", type=Path)
        if operation in {"import", "plan-sync"}:
            subparser.add_argument("source", type=Path)
            if operation == "plan-sync":
                subparser.add_argument("output", type=Path)
        elif operation == "apply-sync":
            subparser.add_argument("plan", type=Path)
        elif operation == "query":
            subparser.add_argument("kind")
            subparser.add_argument("entity_id")
            subparser.add_argument("game_version")
            subparser.add_argument("--allow-unverified", action="store_true")
        elif operation == "snapshot":
            subparser.add_argument("output", type=Path)
    fetch = knowledge_commands.add_parser(
        "fetch-plan", help="capture a permitted HTTPS JSON export for offline review"
    )
    fetch.add_argument("path", type=Path)
    fetch.add_argument("url")
    fetch.add_argument("output", type=Path)
    fetch.add_argument("--permission", required=True)
    fetch.add_argument("--license", required=True)
    fetch.add_argument("--sha256")
    for operation in ("project-domains", "verify-domains", "query-domain"):
        subparser = knowledge_commands.add_parser(operation)
        subparser.add_argument("path", type=Path)
        if operation == "project-domains":
            subparser.add_argument("output", type=Path)
        elif operation == "query-domain":
            subparser.add_argument("table")
            subparser.add_argument("game_version")
            subparser.add_argument("--scope", required=True)
            subparser.add_argument("--entity-id")
            subparser.add_argument("--limit", type=int, default=1000)
    assets = commands.add_parser("assets", help="authorized local asset registry")
    asset_commands = assets.add_subparsers(dest="operation", required=True)
    for operation in ("import", "list", "verify"):
        subparser = asset_commands.add_parser(operation)
        subparser.add_argument("registry", type=Path)
        if operation == "import":
            subparser.add_argument("source", type=Path)
            for flag in ("entity-id", "game-version", "source-uri", "license", "permission"):
                subparser.add_argument(f"--{flag}", required=True)
        elif operation == "verify":
            subparser.add_argument("asset_id")
    for operation in ("index", "index-check", "index-query"):
        subparser = asset_commands.add_parser(operation)
        subparser.add_argument("registry", type=Path)
        subparser.add_argument("database", type=Path)
        if operation == "index":
            subparser.add_argument("asset_ids", nargs="+")
        elif operation == "index-query":
            subparser.add_argument("entity_id")
            subparser.add_argument("game_version")
            subparser.add_argument("--after-asset-id")
            subparser.add_argument("--limit", type=int, default=256)
    animations = commands.add_parser("animations", help="versioned local animation content")
    animation_commands = animations.add_subparsers(dest="operation", required=True)
    for operation in ("build", "check", "scene", "sample"):
        subparser = animation_commands.add_parser(operation)
        subparser.add_argument("path", type=Path)
        if operation in {"build", "scene"}:
            subparser.add_argument("mapping", type=Path)
            subparser.add_argument("output", type=Path)
        if operation == "sample":
            subparser.add_argument("--clip", required=True)
            subparser.add_argument("--elapsed-ms", type=int, default=0)
            subparser.add_argument("--output", type=Path, required=True)
            subparser.add_argument("--size", type=int, nargs=2, default=(96, 96))
            subparser.add_argument("--position", type=int, nargs=2, default=(48, 64))
            subparser.add_argument("--flip-x", action="store_true")
    maps = commands.add_parser("maps", help="validate a bounded offline synthetic map pack")
    map_commands = maps.add_subparsers(dest="operation", required=True)
    map_check = map_commands.add_parser("check")
    map_check.add_argument("path", type=Path)
    classes = commands.add_parser("classes", help="validate and compile local class packages")
    class_commands = classes.add_subparsers(dest="operation", required=True)
    class_check = class_commands.add_parser("check")
    class_check.add_argument("path", type=Path)
    dataset = commands.add_parser(
        "dataset", help="generate or verify session-split fixture datasets"
    )
    dataset_commands = dataset.add_subparsers(dest="operation", required=True)
    for operation in ("create", "check"):
        subparser = dataset_commands.add_parser(operation)
        subparser.add_argument("path", type=Path)
        if operation == "create":
            subparser.add_argument("--sessions", type=int, default=9)
            subparser.add_argument(
                "--frames", type=int, help="frames per session; default legacy=8, lifecycle=48"
            )
            subparser.add_argument("--seed", type=int, default=0)
            subparser.add_argument("--profile", choices=("legacy", "lifecycle"), default="legacy")
            subparser.add_argument("--asset-registry", type=Path)
            subparser.add_argument("--sprite-map", type=Path)
            subparser.add_argument("--map-pack", type=Path)
            subparser.add_argument("--animation-scene", type=Path)
    vision = commands.add_parser("vision", help="observe local images or benchmark a dataset")
    vision_commands = vision.add_subparsers(dest="operation", required=True)
    for operation in ("observe", "benchmark"):
        subparser = vision_commands.add_parser(operation)
        subparser.add_argument("path", type=Path)
        subparser.add_argument("--model", type=Path)
        subparser.add_argument("--manifest", type=Path)
        if operation == "benchmark":
            subparser.add_argument("--output", type=Path, required=True)
            subparser.add_argument("--split", choices=("train", "val", "test"), default="test")
            subparser.add_argument(
                "--terrain-metrics",
                action="store_true",
                help="include full-width floor recall and matched terrain edge errors",
            )
        else:
            subparser.add_argument(
                "--terrain-source", choices=("fixture", "model"), default="fixture"
            )
            subparser.add_argument("--map-pack", type=Path)
    ocr = vision_commands.add_parser("ocr", help="read text locally with installed Tesseract")
    ocr.add_argument("path", type=Path)
    ocr.add_argument("--language", default="eng")
    ocr.add_argument("--binary", type=Path)
    ocr.add_argument("--tessdata-dir", type=Path)
    ocr.add_argument("--timeout", type=float, default=5.0)
    ocr.add_argument("--crop", type=int, nargs=4)
    recording = commands.add_parser(
        "recording", help="import and observe authorized local recordings"
    )
    recording_commands = recording.add_subparsers(dest="operation", required=True)
    recording_import = recording_commands.add_parser("import")
    recording_import.add_argument("source", type=Path)
    recording_import.add_argument("output", type=Path)
    recording_import.add_argument("--source-uri", required=True)
    recording_import.add_argument("--permission", required=True)
    recording_import.add_argument("--license", required=True)
    recording_import.add_argument("--presentation-time", action="store_true")
    recording_import.add_argument("--fps", type=float)
    recording_import.add_argument("--max-frames", type=int, default=300)
    recording_import.add_argument(
        "--start-frame",
        type=int,
        default=0,
        help="zero-based source frame at which this bounded import window begins",
    )
    label_command = recording_commands.add_parser("label-template")
    label_command.add_argument("path", type=Path)
    label_command.add_argument("output", type=Path)
    movement_labels = recording_commands.add_parser(
        "movement-labels", help="create source-bound, initially unreviewed movement labels"
    )
    movement_labels.add_argument("path", type=Path)
    movement_labels.add_argument("--output", type=Path, required=True)
    state_labels = recording_commands.add_parser(
        "state-labels", help="create a source-bound, initially unreviewed six-state template"
    )
    state_labels.add_argument("path", type=Path)
    state_labels.add_argument("--output", type=Path, required=True)
    verify_state_labels_command = recording_commands.add_parser(
        "verify-state-labels", help="validate six-state human labels against source frames"
    )
    verify_state_labels_command.add_argument("path", type=Path)
    verify_state_labels_command.add_argument("labels", type=Path)
    actor_labels = recording_commands.add_parser(
        "actor-labels", help="create source-bound, initially unreviewed target identity labels"
    )
    actor_labels.add_argument("path", type=Path)
    actor_labels.add_argument("--output", type=Path, required=True)
    for operation in ("actor-text", "verify-actor-text"):
        text_command = recording_commands.add_parser(
            operation,
            help="explicitly run local line-aware OCR on saved caption candidates",
        )
        text_command.add_argument("path", type=Path)
        text_command.add_argument("replay", type=Path)
        text_command.add_argument("--ocr-binary", type=Path, required=True)
        text_command.add_argument("--tessdata-dir", type=Path, required=True)
        text_command.add_argument("--ocr-language", default="eng")
        if operation == "actor-text":
            text_command.add_argument("--source-frames", type=int, nargs="+", required=True)
            text_command.add_argument("--output", type=Path, required=True)
        else:
            text_command.add_argument("report", type=Path)
    continuity = recording_commands.add_parser(
        "actor-continuity", help="analyze saved observations with opt-in bounded actor suspension"
    )
    continuity.add_argument("path", type=Path)
    continuity.add_argument("replay", type=Path)
    continuity.add_argument("--config", type=Path)
    continuity.add_argument(
        "--strategy",
        choices=("global_appearance", "motion_scoped_appearance"),
        default="global_appearance",
    )
    continuity.add_argument("--output", type=Path, required=True)
    continuity_check = recording_commands.add_parser(
        "verify-actor-continuity", help="recompute actor continuity without calling a model"
    )
    continuity_check.add_argument("path", type=Path)
    continuity_check.add_argument("replay", type=Path)
    continuity_check.add_argument("report", type=Path)
    continuity_score = recording_commands.add_parser(
        "benchmark-actor-continuity", help="score completed continuity predictions against reviews"
    )
    continuity_score.add_argument("path", type=Path)
    continuity_score.add_argument("replay", type=Path)
    continuity_score.add_argument("report", type=Path)
    continuity_score.add_argument("--labels", type=Path, required=True)
    continuity_score.add_argument("--output", type=Path, required=True)
    continuity_score.add_argument("--actor-iou-threshold", type=float, default=0.5)
    actor_cue = recording_commands.add_parser(
        "actor-cue", help="freeze a reviewed source-frame visual cue for read-only localization"
    )
    actor_cue.add_argument("path", type=Path)
    actor_cue.add_argument("--source-frame", type=int, required=True)
    actor_cue.add_argument("--actor-bbox", type=int, nargs=4, required=True)
    actor_cue.add_argument("--cue-bbox", type=int, nargs=4, required=True)
    actor_cue.add_argument("--reviewer", required=True)
    actor_cue.add_argument("--subject", required=True)
    actor_cue.add_argument("--cue-config", type=Path)
    actor_cue.add_argument("--output", type=Path, required=True)
    actor_flow = recording_commands.add_parser(
        "actor-flow", help="bind a reviewed actor box for read-only feature motion tracking"
    )
    actor_flow.add_argument("path", type=Path)
    actor_flow.add_argument("--source-frame", type=int, required=True)
    actor_flow.add_argument("--actor-bbox", type=int, nargs=4, required=True)
    actor_flow.add_argument("--reviewer", required=True)
    actor_flow.add_argument("--subject", required=True)
    actor_flow.add_argument("--flow-config", type=Path)
    actor_flow.add_argument("--output", type=Path, required=True)
    recording_dataset = recording_commands.add_parser(
        "dataset", help="build reviewed real-recording body/caption training crops"
    )
    recording_dataset.add_argument("path", type=Path)
    recording_dataset.add_argument("--labels", type=Path, required=True)
    recording_dataset.add_argument("--output", type=Path, required=True)
    recording_dataset_check = recording_commands.add_parser(
        "check-dataset", help="verify recording crop provenance and independent labels"
    )
    recording_dataset_check.add_argument("path", type=Path)
    recording_collection = recording_commands.add_parser(
        "collection", help="assemble reviewed recordings with explicit source-group assignments"
    )
    recording_collection.add_argument("assignment", type=Path)
    recording_collection.add_argument("--bindings", type=Path, required=True)
    recording_collection.add_argument("--output", type=Path, required=True)
    collection_check = recording_commands.add_parser(
        "check-collection", help="verify original sources, assignments and collected image views"
    )
    collection_check.add_argument("path", type=Path)
    canvas_inputs = recording_commands.add_parser(
        "materialize-canvas-inputs", help="derive fixed source-pixel 320-canvas collection inputs"
    )
    canvas_inputs.add_argument("collection", type=Path)
    canvas_inputs.add_argument("--output", type=Path, required=True)
    canvas_inputs.add_argument(
        "--input-contract",
        choices=("project_canvas320_v1", "project_canvas320_position_v1"),
        default="project_canvas320_v1",
        help="explicit finite positions keep the original base loader and centered validation",
    )
    canvas_check = recording_commands.add_parser(
        "check-canvas-inputs", help="rebuild and verify every fixed source-canvas pixel and target"
    )
    canvas_check.add_argument("collection", type=Path)
    canvas_check.add_argument("derived", type=Path)
    reference_projection = recording_commands.add_parser(
        "project-reference", help="derive explicit scoring labels without changing original reviews"
    )
    reference_projection.add_argument("collection", type=Path)
    reference_projection.add_argument("--reference-id", required=True)
    reference_projection.add_argument(
        "--purpose",
        choices=("development_validation", "development_diagnostic"),
        default="development_validation",
    )
    reference_projection.add_argument("--output", type=Path, required=True)
    projection_check = recording_commands.add_parser(
        "check-projection",
        help="verify the exact annotation split projection and source assignment",
    )
    projection_check.add_argument("collection", type=Path)
    projection_check.add_argument("projection", type=Path)
    select_actor = recording_commands.add_parser(
        "select-actor", help="bind an explicitly reviewed player box to one source frame"
    )
    select_actor.add_argument("path", type=Path)
    select_actor.add_argument("--source-frame", type=int, required=True)
    select_actor.add_argument("--bbox", type=float, nargs=4, required=True)
    select_actor.add_argument("--reviewer", required=True)
    select_actor.add_argument("--subject", required=True)
    select_actor.add_argument("--selection-config", type=Path)
    select_actor.add_argument(
        "--initialization",
        choices=("fresh_current_observation",),
        help="explicitly start a new observation segment at the reviewed source frame",
    )
    select_actor.add_argument("--output", type=Path, required=True)
    audit = recording_commands.add_parser("audit-route")
    for name in ("path", "labels", "graph", "output"):
        audit.add_argument(name, type=Path)
    strike = recording_commands.add_parser("measure-strike")
    for name in ("path", "labels", "output"):
        strike.add_argument(name, type=Path)
    for name in ("start", "end", "player-index", "monster-index", "level"):
        strike.add_argument("--" + name, type=int, required=True)
    for name in ("skill-id", "weapon", "reviewer"):
        strike.add_argument("--" + name, required=True)
    strike.add_argument("--facing", choices=("left", "right"), required=True)
    strike.add_argument(
        "--feedback", choices=("damage_visible", "miss_text_visible", "no_feedback"), required=True
    )
    strike.add_argument(
        "--feedback-frame",
        type=int,
        action="append",
        default=[],
        help="reviewed frame containing a distinct feedback event; repeat in time order",
    )
    strike.add_argument(
        "--movement-frame", type=int, help="reviewed first visible movement after final feedback"
    )
    strike.add_argument(
        "--weapon-speed-grade",
        type=int,
        choices=range(2, 10),
        help="reviewed weapon speed grade (2 fastest through 9 slowest)",
    )
    strike.add_argument(
        "--speed-effect",
        action="append",
        default=[],
        help="reviewed attack-speed effect; repeat for each active effect",
    )
    strike.add_argument(
        "--input-profile",
        type=Path,
        help="reviewed local key-binding profile to bind into the evidence",
    )
    strike.add_argument(
        "--input-key",
        help="configured key used for this cast; requires --input-profile",
    )
    verify_strike_command = recording_commands.add_parser("verify-strike")
    for name in ("path", "labels", "report"):
        verify_strike_command.add_argument(name, type=Path)
    strike_summary = recording_commands.add_parser("summarize-strikes")
    strike_inputs = strike_summary.add_mutually_exclusive_group(required=True)
    strike_inputs.add_argument("--report", type=Path, action="append")
    strike_inputs.add_argument(
        "--verified-case",
        type=Path,
        nargs=3,
        action="append",
        metavar=("RECORDING", "LABELS", "REPORT"),
    )
    strike_summary.add_argument("--output", type=Path, required=True)
    strike_readiness = recording_commands.add_parser("assess-strike-readiness")
    strike_readiness.add_argument("requirements", type=Path)
    strike_readiness.add_argument("--output", type=Path, required=True)
    strike_readiness.add_argument(
        "--verified-case",
        type=Path,
        nargs=3,
        action="append",
        required=True,
        metavar=("RECORDING", "LABELS", "REPORT"),
    )
    event_review = recording_commands.add_parser("review-events")
    event_review.add_argument("path", type=Path)
    event_review.add_argument("output", type=Path)
    event_review.add_argument("--reviewer", required=True)
    event_review.add_argument(
        "--event",
        action="append",
        nargs=3,
        required=True,
        metavar=("KIND", "START", "END"),
        help="reviewed visible event kind and inclusive frame interval; repeat as needed",
    )
    verify_events_command = recording_commands.add_parser("verify-events")
    for name in ("path", "report"):
        verify_events_command.add_argument(name, type=Path)
    window_summary = recording_commands.add_parser("summarize-windows")
    window_summary.add_argument("--session", type=Path, action="append", required=True)
    window_summary.add_argument("--output", type=Path, required=True)
    window_verify = recording_commands.add_parser("verify-windows")
    window_verify.add_argument("report", type=Path)
    window_verify.add_argument("--session", type=Path, action="append", required=True)
    reviewed_replay = recording_commands.add_parser("render-reviewed-events")
    reviewed_replay.add_argument(
        "--window",
        nargs=2,
        type=Path,
        action="append",
        required=True,
        metavar=("SESSION", "EVENT_REPORT"),
    )
    reviewed_replay.add_argument("--coverage", type=Path, required=True)
    reviewed_replay.add_argument("--output", type=Path, required=True)
    reviewed_replay.add_argument("--stride", type=int, default=3)
    reviewed_replay.add_argument("--context-frames", type=int, default=6)
    reviewed_replay.add_argument("--max-width", type=int, default=720)
    review_queue = recording_commands.add_parser("build-review-queue")
    review_queue.add_argument(
        "--window",
        nargs=2,
        type=Path,
        action="append",
        required=True,
        metavar=("SESSION", "EVENT_REPORT"),
    )
    review_queue.add_argument("--coverage", type=Path, required=True)
    review_queue.add_argument("--output", type=Path, required=True)
    review_queue.add_argument("--chunk-frames", type=int, default=150)
    verify_review_queue = recording_commands.add_parser("verify-review-queue")
    verify_review_queue.add_argument("report", type=Path)
    verify_review_queue.add_argument(
        "--window",
        nargs=2,
        type=Path,
        action="append",
        required=True,
        metavar=("SESSION", "EVENT_REPORT"),
    )
    verify_review_queue.add_argument("--coverage", type=Path, required=True)
    score = recording_commands.add_parser("benchmark")
    score.add_argument(
        "--case",
        dest="cases",
        nargs=2,
        type=Path,
        action="append",
        required=True,
        metavar=("RECORDING", "LABELS"),
    )
    score.add_argument("--development-dataset", type=Path, action="append", default=[])
    score.add_argument("--output", type=Path, required=True)
    score.add_argument("--confidence", type=float, default=0.25)
    score.add_argument("--model", type=Path)
    score.add_argument("--manifest", type=Path)
    recording_check = recording_commands.add_parser("check")
    recording_check.add_argument("path", type=Path)
    recording_observe = recording_commands.add_parser("observe")
    recording_observe.add_argument("path", type=Path)
    recording_observe.add_argument("--output", type=Path, required=True)
    recording_observe.add_argument("--model", type=Path)
    recording_observe.add_argument("--manifest", type=Path)
    recording_track = recording_commands.add_parser(
        "track", help="replay one imported window with read-only temporal tracks"
    )
    recording_track.add_argument("path", type=Path)
    recording_track.add_argument("--output", type=Path, required=True)
    recording_track.add_argument("--model", type=Path)
    recording_track.add_argument("--manifest", type=Path)
    recording_track.add_argument("--state-config", type=Path)
    recording_track.add_argument(
        "--actor-selection", type=Path, help="source-bound target anchor; enables all-player tracks"
    )
    recording_track.add_argument(
        "--movement", action="store_true", help="include read-only geometric movement candidates"
    )
    recording_track.add_argument(
        "--movement-config", type=Path, help="movement configuration JSON; also enables candidates"
    )
    recording_track.add_argument("--preview-stride", type=int, default=3)
    recording_track.add_argument("--preview-max-frames", type=int, default=120)
    tracking_check = recording_commands.add_parser(
        "verify-tracking", help="recompute tracked frames and verify their review replay"
    )
    tracking_check.add_argument("path", type=Path)
    tracking_check.add_argument("replay", type=Path)
    tracking_check.add_argument("--model", type=Path)
    tracking_check.add_argument("--manifest", type=Path)
    movement_score = recording_commands.add_parser(
        "benchmark-movement", help="compare recomputed movement candidates with reviewed labels"
    )
    movement_score.add_argument("path", type=Path)
    movement_score.add_argument("replay", type=Path)
    movement_score.add_argument("--labels", type=Path, required=True)
    movement_score.add_argument("--output", type=Path, required=True)
    movement_score.add_argument("--model", type=Path)
    movement_score.add_argument("--manifest", type=Path)
    movement_score.add_argument("--actor-iou-threshold", type=float, default=0.5)
    actor_score = recording_commands.add_parser(
        "benchmark-actor", help="compare recomputed target selection with independent reviews"
    )
    actor_score.add_argument("path", type=Path)
    actor_score.add_argument("replay", type=Path)
    actor_score.add_argument("--labels", type=Path, required=True)
    actor_score.add_argument("--output", type=Path, required=True)
    actor_score.add_argument("--model", type=Path)
    actor_score.add_argument("--manifest", type=Path)
    actor_score.add_argument("--actor-iou-threshold", type=float, default=0.5)
    candidate_score = recording_commands.add_parser(
        "benchmark-candidates", help="score body/caption candidates against complete region reviews"
    )
    candidate_score.add_argument("path", type=Path)
    candidate_score.add_argument("replay", type=Path)
    candidate_score.add_argument("--labels", type=Path, required=True)
    candidate_score.add_argument("--output", type=Path, required=True)
    candidate_score.add_argument("--model", type=Path, required=True)
    candidate_score.add_argument("--manifest", type=Path, required=True)
    candidate_score.add_argument("--iou-threshold", type=float, default=0.5)
    assigned_candidate_score = recording_commands.add_parser(
        "benchmark-assigned-candidates",
        help="score explicitly assigned collection frames with original references retained",
    )
    assigned_candidate_score.add_argument("path", type=Path)
    assigned_candidate_score.add_argument("replay", type=Path)
    assigned_candidate_score.add_argument("--labels", type=Path, required=True)
    assigned_candidate_score.add_argument("--collection", type=Path, required=True)
    assigned_candidate_score.add_argument("--projection", type=Path, required=True)
    assigned_candidate_score.add_argument("--output", type=Path, required=True)
    assigned_candidate_score.add_argument("--model", type=Path, required=True)
    assigned_candidate_score.add_argument("--manifest", type=Path, required=True)
    assigned_candidate_score.add_argument("--iou-threshold", type=float, default=0.5)
    for region_command in (
        recording_track,
        tracking_check,
        movement_score,
        actor_score,
        candidate_score,
        assigned_candidate_score,
    ):
        region_command.add_argument(
            "--detector-region",
            type=int,
            nargs=4,
            help="reviewed original-image xyxy region; requires a recording candidate ONNX model",
        )
        region_command.add_argument(
            "--input-contract",
            choices=("project_pil_v1", "project_canvas320_v1", "project_canvas320_position_v1"),
            default="project_pil_v1",
            help=(
                "canvas320 requires --detector-region and an explicit recording-model.json envelope"
            ),
        )
    for cue_command in (recording_track, tracking_check, movement_score, actor_score):
        cue_command.add_argument(
            "--actor-cue",
            type=Path,
            help="source-bound frozen visual cue; cannot be combined with an ONNX model",
        )
        cue_command.add_argument(
            "--actor-flow",
            type=Path,
            help="source-bound sequential feature tracker; exclusive with cue or ONNX detection",
        )
    model = commands.add_parser("model", help="local-only CPU YOLO training and ONNX export")
    model_commands = model.add_subparsers(dest="operation", required=True)
    train = model_commands.add_parser("train")
    train.add_argument("dataset", type=Path)
    train.add_argument("--output", type=Path, required=True)
    train.add_argument(
        "--config", type=Path, default=Path(__file__).parent / "resources" / "tiny-yolo.yaml"
    )
    train.add_argument("--epochs", type=int, default=3)
    train.add_argument("--image-size", type=int, default=160)
    train.add_argument("--batch", type=int, default=8)
    train.add_argument("--seed", type=int, default=0)
    recording_train = model_commands.add_parser(
        "train-recording", help="train one bounded CPU attempt on reviewed recording crops"
    )
    collection_train = model_commands.add_parser(
        "train-recording-collection",
        help="train a source-group recording collection with an explicit project input contract",
    )
    for recording_training_command in (recording_train, collection_train):
        recording_training_command.add_argument("dataset", type=Path)
        recording_training_command.add_argument("--output", type=Path, required=True)
        recording_training_command.add_argument("--config", type=Path, required=True)
        recording_training_command.add_argument("--epochs", type=int, default=3)
        recording_training_command.add_argument("--image-size", type=int, default=320)
        recording_training_command.add_argument("--batch", type=int, default=8)
        recording_training_command.add_argument(
            "--nominal-batch-size",
            type=int,
            default=64,
            help=(
                "gradient accumulation target (default: 64; use batch size for each-batch updates)"
            ),
        )
        recording_training_command.add_argument("--seed", type=int, default=0)
        recording_training_command.add_argument("--threads", type=int, default=2)
    recording_train.add_argument(
        "--input-contract",
        choices=("native", "project_pil_v1"),
        default="native",
        help="recording train/validation image pipeline (default: native)",
    )
    collection_train.add_argument(
        "--input-contract",
        choices=("project_pil_v1", "project_canvas320_v1", "project_canvas320_position_v1"),
        default="project_pil_v1",
        help="collection image pipeline; canvas320 requires --image-size 512",
    )
    canvas_export = model_commands.add_parser(
        "export-recording-canvas", help="export verified canvas training with its model contract"
    )
    canvas_export.add_argument("training", type=Path)
    canvas_export.add_argument("--output", type=Path, required=True)
    export = model_commands.add_parser("export")
    export.add_argument("weights", type=Path)
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--image-size", type=int, default=160)
    export.add_argument(
        "--scope",
        choices=("synthetic_fixture", "authorized_recordings"),
        default="synthetic_fixture",
    )
    audit = model_commands.add_parser(
        "audit-terrain", help="audit a local detection head before training; train/val only"
    )
    audit.add_argument("dataset", type=Path)
    audit.add_argument(
        "--config", type=Path, default=Path(__file__).parent / "resources" / "terrain-yolo.yaml"
    )
    audit.add_argument("--output", type=Path, required=True)
    audit.add_argument("--split", choices=("train", "val"), default="val")
    audit.add_argument("--image-size", type=int, default=320)
    audit.add_argument("--warmup", type=int, default=3)
    audit.add_argument("--iterations", type=int, default=20)
    audit.add_argument("--seed", type=int, default=42)
    lab = commands.add_parser("lab", help="simulator-only visual missions, fault tests and replay")
    lab_commands = lab.add_subparsers(dest="operation", required=True)
    run = lab_commands.add_parser("run")
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--job", help="builtin class, or the exact class ID in --class-pack")
    run.add_argument("--class-pack", type=Path)
    run.add_argument("--seed", type=int, default=0)
    run.add_argument("--max-steps", type=int, default=1000)
    run.add_argument("--record-stride", type=int, default=4)
    run.add_argument(
        "--fault",
        choices=(
            "none",
            "brief_dropout",
            "persistent_dropout",
            "duplicate_frames",
            "freeze_input",
            "loot_false_negative",
        ),
        default="none",
    )
    run.add_argument("--model", type=Path)
    run.add_argument("--manifest", type=Path)
    run.add_argument("--knowledge-db", type=Path)
    run.add_argument("--game-version", default="fixture-v1")
    run.add_argument("--asset-registry", type=Path)
    run.add_argument("--sprite-map", type=Path)
    run.add_argument(
        "--input-bindings",
        type=Path,
        help="versioned role key profile for offline simulated skill dispatch",
    )
    suite = lab_commands.add_parser("suite")
    suite.add_argument("--output", type=Path, required=True)
    suite.add_argument("--seeds", type=int, default=3)
    replay = lab_commands.add_parser("replay")
    replay.add_argument("path", type=Path)
    reinfer = lab_commands.add_parser(
        "reinfer", help="re-run every recorded perception and policy decision with matching inputs"
    )
    reinfer.add_argument("path", type=Path)
    export_bundle = lab_commands.add_parser(
        "export-bundle", help="capture a self-contained layered replay or failure bundle"
    )
    export_bundle.add_argument("path", type=Path)
    export_bundle.add_argument("output", type=Path)
    export_bundle.add_argument("--video", action="store_true")
    verify_bundle = lab_commands.add_parser(
        "verify-bundle", help="replay and independently reproject every recorded evidence layer"
    )
    verify_bundle.add_argument("path", type=Path)
    verify_trial = lab_commands.add_parser(
        "verify-trial-evidence",
        help="recheck separated real, synthetic, key-binding and resource evidence lanes",
    )
    verify_trial.add_argument("path", type=Path)
    verify_trial.add_argument("--root", type=Path, default=Path("."))
    for bundle_command in (export_bundle, verify_bundle):
        bundle_command.add_argument("--reinfer", action="store_true")
    soak = lab_commands.add_parser("soak")
    soak.add_argument("--output", type=Path, required=True)
    soak.add_argument("--seconds", type=int, default=60)
    soak.add_argument("--resource-interval", type=float, default=1.0)
    soak.add_argument("--max-resource-samples", type=int, default=1024)
    for model_command in (suite, soak, reinfer, export_bundle, verify_bundle):
        model_command.add_argument("--model", type=Path)
        model_command.add_argument("--manifest", type=Path)
    for class_command in (suite, soak):
        class_command.add_argument("--class-pack", type=Path, action="append")
    for model_command in (run, suite, soak, reinfer, export_bundle, verify_bundle):
        model_command.add_argument(
            "--terrain-source", choices=("fixture", "model"), default="fixture"
        )
    for map_command in (run, suite, soak):
        map_command.add_argument("--map-pack", type=Path)
        map_command.add_argument("--mission-program", type=Path)
        map_command.add_argument("--animation-scene", type=Path)
        map_command.add_argument(
            "--runtime",
            choices=("legacy", "structured"),
            help="default: structured with --class-pack, otherwise legacy",
        )
    chat = commands.add_parser(
        "chat-draft", help="prepare a local human-reviewed reply; sends nothing"
    )
    chat.add_argument("--incoming", required=True)
    chat.add_argument("--reply", required=True)
    bench = commands.add_parser("workbench", help="start the local simulator workbench")
    bench.add_argument("--workspace", type=Path, required=True)
    bench.add_argument(
        "--examples",
        type=Path,
        help="override content directory; default: the installed synthetic Death Forest pack",
    )
    bench.add_argument(
        "--recordings",
        type=Path,
        help="read-only directory whose direct children are validated recording sessions",
    )
    bench.add_argument(
        "--recording-events",
        type=Path,
        help="read-only directory of reviewed visible-event JSON reports",
    )
    bench.add_argument(
        "--recording-coverage",
        type=Path,
        action="append",
        help="read-only verified recording-window coverage JSON (repeatable)",
    )
    bench.add_argument(
        "--trial-evidence-root",
        type=Path,
        help="read-only root containing a separated trial evidence ledger and its inputs",
    )
    bench.add_argument(
        "--trial-evidence-ledger",
        type=Path,
        help="read-only four-lane trial evidence ledger inside --trial-evidence-root",
    )
    bench.add_argument("--port", type=int, default=8765)
    bench.add_argument(
        "--installed-bundle",
        type=Path,
        help="bind local engineering bundle and installation receipts; not release approval",
    )
    world = map_commands.add_parser("route", help="plan a weighted route between maps")
    world.add_argument("path", type=Path)
    world.add_argument("--map-pack", action="store_true")
    world.add_argument("source")
    world.add_argument("target")
    platform = map_commands.add_parser("platform-route", help="search a fixed-step movement graph")
    platform.add_argument("geometry", type=Path)
    platform.add_argument("movement", type=Path)
    platform.add_argument("--start", type=float, nargs=2, required=True)
    platform.add_argument("--target", required=True)
    return parser


def _demo(config: RuntimeConfig, output: Path) -> dict[str, str | int]:
    pipeline = Pipeline(
        DemoSource(config.frames, config.frame_interval_ms),
        NoOpPerception(),
        FreshnessEstimator(config.max_observation_age_ms),
        NoOpPolicy(),
        NoOpController(),
        NoOpVerifier(),
    )
    count = 0
    run_id = uuid4().hex
    # Exclusive creation preserves prior evidence. Parent directories must exist.
    with output.open("x", encoding="utf-8") as stream:
        while (result := pipeline.tick()) is not None:
            write_tick(stream, run_id, result)
            count += 1
    return {
        "schema_version": SCHEMA_VERSION,
        "frames_processed": count,
        "intents_emitted": count,
        "executions_skipped": count,
        "verifications_not_applicable": count,
        "output": str(output),
    }


def _database(command: str, path: Path) -> dict[str, str | int]:
    if command == "init":
        initialize(path)
    connection = open_readonly(path)
    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        count = int(connection.execute("SELECT COUNT(*) FROM source_records").fetchone()[0])
        return {"path": str(path), "schema_version": version, "source_records": count}
    finally:
        connection.close()


def _extended(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "acceptance":
        from .acceptance_ledger import MAX_BINDING_BYTES, MAX_ENTRY_BYTES, AcceptanceLedger
        from .catalog import strict_json
        from .local_files import read_regular

        def object_file(path: Path, limit: int, label: str) -> dict[str, Any]:
            value = strict_json(read_regular(path, limit, label).decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError(label + " must be an object")
            return value

        ledger = AcceptanceLedger(args.workspace, args.plan)
        if args.operation == "create":
            return ledger.create(
                object_file(args.binding, MAX_BINDING_BYTES, "acceptance binding")
                if args.binding is not None
                else None
            )
        try:
            if args.operation == "show":
                return ledger.get(args.ledger_id)
            if args.operation == "record-developer":
                return ledger.record_developer_result(
                    args.ledger_id,
                    args.item_id,
                    args.status,
                    expected_revision=args.expected_revision,
                    evidence=args.evidence,
                    note=args.note,
                    failure=object_file(args.failure, MAX_ENTRY_BYTES, "acceptance failure")
                    if args.failure is not None
                    else None,
                )
            return ledger.export(args.ledger_id, args.output)
        except KeyError as exc:
            raise ValueError("unknown acceptance ledger") from exc
    if args.command == "maps" and args.operation == "route":
        from .map_pack import load_map_pack
        from .navigation_graph import WorldMapGraph, load_world_graph

        world = (
            WorldMapGraph.from_map_pack(load_map_pack(args.path))
            if args.map_pack
            else load_world_graph(args.path)
        )
        route = world.shortest_path(args.source, args.target)
        return {
            "found": route is not None,
            "route": None if route is None else route.to_dict(),
            "verification": None if route is None else world.verify_route(route),
        }
    if args.command == "maps" and args.operation == "platform-route":
        from .navigation_graph import (
            MotionState,
            build_platform_graph,
            load_movement_capabilities,
            load_platform_geometry,
        )

        graph = build_platform_graph(
            load_platform_geometry(args.geometry), load_movement_capabilities(args.movement)
        )
        result = graph.find_path(MotionState(*args.start), args.target)
        return {
            "search": result.to_dict(),
            "verification": None if result.path is None else graph.verify_path(result.path),
        }
    if args.command == "knowledge":
        if args.operation == "fetch-plan":
            from .knowledge_sync import HttpsExportSource, plan_from_source

            return plan_from_source(
                args.path,
                HttpsExportSource(args.url, args.permission, args.license, args.sha256),
                args.output,
            )
        if args.operation in {"project-domains", "verify-domains", "query-domain"}:
            from .catalog_domains import (
                build_domain_snapshot,
                query_domain,
                verify_domain_snapshot,
            )

            if args.operation == "project-domains":
                return build_domain_snapshot(args.path, args.output)
            if args.operation == "verify-domains":
                return {"verified": True, **verify_domain_snapshot(args.path)}
            return {
                "records": query_domain(
                    args.path,
                    args.table,
                    args.game_version,
                    scope=args.scope,
                    entity_id=args.entity_id,
                    limit=args.limit,
                )
            }
        if args.operation in {"plan-sync", "apply-sync"}:
            from .knowledge_sync import apply_sync, plan_sync

            if args.operation == "plan-sync":
                return plan_sync(args.path, args.source, args.output)
            return apply_sync(args.path, args.plan)
        from .catalog import (
            catalog_summary,
            create_snapshot,
            import_catalog,
            initialize_catalog,
            query_catalog,
            verify_snapshot,
        )

        if args.operation == "init":
            initialize_catalog(args.path)
        if args.operation in {"init", "check"}:
            return catalog_summary(args.path)
        if args.operation == "import":
            return asdict(import_catalog(args.path, args.source))
        if args.operation == "query":
            return {
                "records": [
                    asdict(record)
                    for record in query_catalog(
                        args.path,
                        args.kind,
                        args.entity_id,
                        args.game_version,
                        allow_unverified=args.allow_unverified,
                    )
                ]
            }
        if args.operation == "snapshot":
            return create_snapshot(args.path, args.output)
        return {"verified": True, **verify_snapshot(args.path)}
    if args.command == "assets":
        if args.operation in {"index", "index-check", "index-query"}:
            from .asset_index import index_assets, query_assets, verify_asset_index

            if args.operation == "index":
                return asdict(index_assets(args.database, args.registry, tuple(args.asset_ids)))
            indexed = (
                verify_asset_index(args.database, args.registry)
                if args.operation == "index-check"
                else query_assets(
                    args.database,
                    args.registry,
                    entity_id=args.entity_id,
                    game_version=args.game_version,
                    after_asset_id=args.after_asset_id,
                    limit=args.limit,
                )
            )
            return {"verified": True, "assets": [asdict(entry) for entry in indexed]}
        from .asset_registry import import_asset, list_assets, verify_asset

        if args.operation == "import":
            return asdict(
                import_asset(
                    args.registry,
                    args.source,
                    entity_id=args.entity_id,
                    game_version=args.game_version,
                    source_uri=args.source_uri,
                    license=args.license,
                    permission=args.permission,
                )
            )
        if args.operation == "verify":
            return asdict(verify_asset(args.registry, args.asset_id))
        return {"assets": [asdict(item) for item in list_assets(args.registry)]}
    if args.command == "animations":
        from .animation_pack import (
            AnimationPlacement,
            compose_animation,
            export_animation_pack,
            load_animation_pack,
            verify_animation_pack,
        )
        from .scene_animation import (
            bind_scene_animation,
            export_scene_animation,
            load_scene_animation,
        )

        if args.operation == "build":
            return export_animation_pack(load_animation_pack(args.path, args.mapping), args.output)
        scene = (
            load_scene_animation(args.path)
            if (args.path / "scene-animation.json").exists()
            else None
        )
        animation_pack = scene.pack if scene is not None else verify_animation_pack(args.path)
        if args.operation == "scene":
            from .catalog import strict_json

            if args.mapping.is_symlink() or not args.mapping.is_file():
                raise ValueError("invalid scene binding file")
            with args.mapping.open("rb") as stream:
                binding_bytes = stream.read(4097)
            if len(binding_bytes) > 4096:
                raise ValueError("scene binding file exceeds 4KiB")
            bindings = strict_json(binding_bytes.decode("utf-8"))
            return export_scene_animation(
                bind_scene_animation(animation_pack, bindings), args.output
            )
        if args.operation == "sample":
            rendered = compose_animation(
                animation_pack,
                (
                    AnimationPlacement(
                        args.clip,
                        args.elapsed_ms,
                        tuple(args.position),
                        flip_x=args.flip_x,
                    ),
                ),
                size=tuple(args.size),
            )
            rendered.save_png(args.output)
            return {
                "output": str(args.output),
                "placements": [asdict(p) for p in rendered.placements],
            }
        return {
            "verified": True,
            "animation_pack": animation_pack.manifest(),
            "scene": None if scene is None else scene.manifest(),
        }
    if args.command == "classes":
        from .class_package import compile_class_package, load_class_package

        class_content = load_class_package(args.path)
        compiled = compile_class_package(class_content)
        return {
            "verified": True,
            "validation_scope": "synthetic_package_structure_and_compilation; mission_not_run",
            "class_package": class_content.manifest(),
            "capabilities": compiled.to_dict(),
        }
    if args.command == "maps":
        from .map_pack import load_map_pack

        checked_pack = load_map_pack(args.path)
        return {
            "verified": True,
            "validation_scope": "bounded_structure_and_identity; task_solvability_not_proven",
            "map_ids": list(checked_pack.map_ids),
            "map_pack": checked_pack.manifest(),
        }
    if args.command == "dataset":
        from .dataset import generate_dataset, validate_dataset

        if args.operation == "create":
            from .map_pack import load_map_pack
            from .scene_animation import load_scene_animation
            from .sprite_pack import load_sprite_pack

            if bool(args.asset_registry) != bool(args.sprite_map):
                raise ValueError("--asset-registry and --sprite-map must be supplied together")
            sprites = (
                load_sprite_pack(args.asset_registry, args.sprite_map)
                if args.asset_registry
                else None
            )
            return generate_dataset(
                args.path,
                args.sessions,
                args.frames
                if args.frames is not None
                else (48 if args.profile == "lifecycle" else 8),
                args.seed,
                sprite_pack=sprites,
                profile=args.profile,
                map_pack=load_map_pack(args.map_pack) if args.map_pack else None,
                animation=load_scene_animation(args.animation_scene)
                if args.animation_scene
                else None,
            )
        return validate_dataset(args.path)
    if args.command == "recording" and args.operation == "movement-labels":
        from .recording_movement_evaluation import create_movement_label_template

        return create_movement_label_template(args.path, args.output)
    if args.command == "recording" and args.operation == "actor-labels":
        from .recording_actor_evaluation import create_actor_label_template

        return create_actor_label_template(args.path, args.output)
    if args.command == "recording" and args.operation in {"actor-text", "verify-actor-text"}:
        from .actor_text_evidence import ActorTextEvidenceConfig, ActorTextEvidenceExtractor
        from .recording_actor_text import (
            analyze_recording_actor_text,
            verify_recording_actor_text,
        )

        text_extractor = ActorTextEvidenceExtractor(
            binary=args.ocr_binary,
            tessdata_dir=args.tessdata_dir,
            config=ActorTextEvidenceConfig(language=args.ocr_language),
        )
        if args.operation == "actor-text":
            text_result = analyze_recording_actor_text(
                args.path,
                args.replay,
                args.output,
                extractor=text_extractor,
                source_sequences=args.source_frames,
            )
        else:
            text_result = verify_recording_actor_text(
                args.path, args.replay, args.report, extractor=text_extractor
            )
        return {
            "kind": text_result["kind"],
            "output": str(args.output if args.operation == "actor-text" else args.report),
            "recomputed": args.operation == "verify-actor-text",
            "frames_processed": text_result["frames_processed"],
            "execution": text_result["execution"],
            "text_correctness_verified": False,
            "owner_identity_verified": False,
            "ready_for_user_acceptance": False,
        }
    if args.command == "recording" and args.operation in {
        "actor-continuity",
        "verify-actor-continuity",
        "benchmark-actor-continuity",
    }:
        from .actor_continuity import ActorContinuityConfig
        from .catalog import strict_json
        from .local_files import read_regular
        from .recording_actor_continuity import (
            analyze_recording_actor_continuity,
            benchmark_recording_actor_continuity,
            verify_recording_actor_continuity,
        )

        if args.operation == "actor-continuity":
            continuity_config = (
                ActorContinuityConfig.from_dict(
                    strict_json(read_regular(args.config, 64 * 1024, "continuity config").decode())
                )
                if args.config
                else None
            )
            continuity_result = analyze_recording_actor_continuity(
                args.path,
                args.replay,
                args.output,
                config=continuity_config,
                strategy=args.strategy,
            )
        elif args.operation == "verify-actor-continuity":
            continuity_result = verify_recording_actor_continuity(
                args.path, args.replay, args.report
            )
        else:
            continuity_result = benchmark_recording_actor_continuity(
                args.path,
                args.replay,
                args.report,
                args.labels,
                args.output,
                actor_iou_threshold=args.actor_iou_threshold,
            )
        return {
            "kind": continuity_result["kind"],
            "strategy": continuity_result.get("strategy", "global_appearance"),
            "output": str(
                args.report if args.operation == "verify-actor-continuity" else args.output
            ),
            "verified": args.operation != "actor-continuity",
            "frames_processed": continuity_result.get(
                "frames_processed", len(continuity_result["frames"])
            ),
            "status_counts": continuity_result.get("status_counts"),
            "sections": continuity_result.get("sections"),
            "first_invalidated": continuity_result["first_invalidated"],
            "new_model_calls": 0,
            "ready_for_user_acceptance": False,
        }
    if args.command == "recording" and args.operation == "actor-cue":
        from .actor_cue import CueMatchConfig, create_recording_actor_cue
        from .catalog import strict_json
        from .local_files import read_regular

        cue_config = (
            CueMatchConfig.from_dict(
                strict_json(read_regular(args.cue_config, 64 * 1024, "cue config").decode())
            )
            if args.cue_config is not None
            else None
        )
        return create_recording_actor_cue(
            args.path,
            args.output,
            source_sequence=args.source_frame,
            actor_bbox=tuple(args.actor_bbox),
            cue_bbox=tuple(args.cue_bbox),
            reviewer=args.reviewer,
            subject=args.subject,
            config=cue_config,
        )
    if args.command == "recording" and args.operation == "actor-flow":
        from .actor_flow import ActorFlowConfig, create_recording_actor_flow
        from .catalog import strict_json
        from .local_files import read_regular

        flow_config = (
            ActorFlowConfig.from_dict(
                strict_json(read_regular(args.flow_config, 64 * 1024, "flow config").decode())
            )
            if args.flow_config is not None
            else None
        )
        return create_recording_actor_flow(
            args.path,
            args.output,
            source_sequence=args.source_frame,
            actor_bbox=tuple(args.actor_bbox),
            reviewer=args.reviewer,
            subject=args.subject,
            config=flow_config,
        )
    if args.command == "recording" and args.operation == "dataset":
        from .recording_dataset import create_recording_dataset

        return create_recording_dataset(args.path, args.labels, args.output)
    if args.command == "recording" and args.operation == "check-dataset":
        from .recording_dataset import validate_recording_dataset

        return validate_recording_dataset(args.path)
    if args.command == "recording" and args.operation == "collection":
        from .recording_collection import create_recording_collection

        return create_recording_collection(args.assignment, args.bindings, args.output)
    if args.command == "recording" and args.operation == "check-collection":
        from .recording_collection import validate_recording_collection

        return validate_recording_collection(args.path)
    if args.command == "recording" and args.operation == "materialize-canvas-inputs":
        from .recording_canvas_inputs import materialize_collection_canvas_inputs

        if args.input_contract == "project_canvas320_v1":
            return materialize_collection_canvas_inputs(args.collection, args.output)
        return materialize_collection_canvas_inputs(
            args.collection, args.output, input_contract=args.input_contract
        )
    if args.command == "recording" and args.operation == "check-canvas-inputs":
        from .recording_canvas_inputs import validate_collection_canvas_inputs

        return validate_collection_canvas_inputs(args.collection, args.derived)
    if args.command == "recording" and args.operation == "project-reference":
        from .recording_reference_projection import create_recording_reference_projection

        return create_recording_reference_projection(
            args.collection, args.reference_id, args.output, purpose=args.purpose
        )
    if args.command == "recording" and args.operation == "check-projection":
        from .recording_reference_projection import validate_recording_reference_projection

        return validate_recording_reference_projection(args.collection, args.projection)
    if args.command == "recording" and args.operation == "select-actor":
        from .actor_selection import ActorSelectionConfig
        from .catalog import strict_json
        from .local_files import read_regular
        from .recording_tracking import create_recording_actor_selection

        selection_config = (
            ActorSelectionConfig.from_dict(
                strict_json(
                    read_regular(
                        args.selection_config, 64 * 1024, "actor selection config"
                    ).decode()
                )
            )
            if args.selection_config is not None
            else None
        )
        return create_recording_actor_selection(
            args.path,
            args.output,
            source_sequence=args.source_frame,
            bbox=(args.bbox[0], args.bbox[1], args.bbox[2], args.bbox[3]),
            reviewer=args.reviewer,
            subject=args.subject,
            config=selection_config,
            initialization=(
                {
                    "mode": args.initialization,
                    "algorithm_version": "manual-anchor-fresh-state-v1",
                }
                if args.initialization is not None
                else None
            ),
        )
    if args.command == "recording" and args.operation == "measure-strike":
        from .input_bindings import load_input_profile
        from .recording_evaluation import measure_strike

        return measure_strike(
            args.path,
            args.labels,
            args.output,
            start=args.start,
            end=args.end,
            player_index=args.player_index,
            monster_index=args.monster_index,
            level=args.level,
            skill_id=args.skill_id,
            weapon=args.weapon,
            reviewer=args.reviewer,
            facing=args.facing,
            feedback=args.feedback,
            feedback_frames=args.feedback_frame,
            movement_frame=args.movement_frame,
            weapon_speed_grade=args.weapon_speed_grade,
            speed_effects=args.speed_effect,
            input_profile=load_input_profile(args.input_profile) if args.input_profile else None,
            input_key=args.input_key,
        )
    if args.command == "recording" and args.operation == "verify-strike":
        from .recording_evaluation import verify_strike

        return verify_strike(args.path, args.labels, args.report)
    if args.command == "recording" and args.operation == "summarize-strikes":
        from .recording_evaluation import summarize_strikes

        if args.verified_case:
            return summarize_strikes(
                [report for _, _, report in args.verified_case],
                args.output,
                sources=[(recording, labels) for recording, labels, _ in args.verified_case],
            )
        return summarize_strikes(args.report, args.output)
    if args.command == "recording" and args.operation == "assess-strike-readiness":
        from .recording_evaluation import assess_strike_readiness

        return assess_strike_readiness(args.requirements, args.verified_case, args.output)
    if args.command == "recording" and args.operation == "state-labels":
        from .recording_evaluation import create_state_label_template

        return create_state_label_template(args.path, args.output)
    if args.command == "recording" and args.operation == "verify-state-labels":
        from .recording_evaluation import verify_state_labels

        return verify_state_labels(args.path, args.labels)
    if args.command == "recording" and args.operation == "review-events":
        from .recording_evaluation import review_events

        return review_events(
            args.path,
            args.output,
            reviewer=args.reviewer,
            events=[(kind, int(start), int(end)) for kind, start, end in args.event],
        )
    if args.command == "recording" and args.operation == "verify-events":
        from .recording_evaluation import verify_events

        return verify_events(args.path, args.report)
    if args.command == "recording" and args.operation == "summarize-windows":
        from .recording_evaluation import summarize_recording_windows

        return summarize_recording_windows(args.session, args.output)
    if args.command == "recording" and args.operation == "verify-windows":
        from .recording_evaluation import verify_recording_windows

        return verify_recording_windows(args.session, args.report)
    if args.command == "recording" and args.operation == "render-reviewed-events":
        from .recording_evaluation import render_reviewed_event_replay

        return render_reviewed_event_replay(
            args.window,
            args.coverage,
            args.output,
            stride=args.stride,
            context_frames=args.context_frames,
            max_width=args.max_width,
        )
    if args.command == "recording" and args.operation == "build-review-queue":
        from .recording_evaluation import build_recording_review_queue

        return build_recording_review_queue(
            args.window,
            args.coverage,
            args.output,
            chunk_frames=args.chunk_frames,
        )
    if args.command == "recording" and args.operation == "verify-review-queue":
        from .recording_evaluation import verify_recording_review_queue

        return verify_recording_review_queue(args.window, args.coverage, args.report)
    if args.command == "recording" and args.operation == "audit-route":
        from .recording_evaluation import audit_route

        return audit_route(args.path, args.labels, args.graph, args.output)
    if args.command == "recording" and args.operation == "label-template":
        from .recording_evaluation import create_label_template

        return create_label_template(args.path, args.output)
    if args.command == "recording" and args.operation not in {
        "observe",
        "benchmark",
        "track",
        "verify-tracking",
        "benchmark-movement",
        "benchmark-actor",
        "benchmark-candidates",
        "benchmark-assigned-candidates",
    }:
        from .recordings import import_recording, validate_recording

        if args.operation == "import":
            return import_recording(
                args.source,
                args.output,
                source_uri=args.source_uri,
                permission=args.permission,
                license=args.license,
                fps=args.fps,
                max_frames=args.max_frames,
                presentation_time=args.presentation_time,
                start_frame=args.start_frame,
            )
        return validate_recording(args.path)
    if args.command == "model":
        if args.operation == "export-recording-canvas":
            from .recording_canvas_model import export_canvas_yolo

            return export_canvas_yolo(args.training, args.output)
        if args.operation == "train-recording-collection":
            from .recording_training import train_recording_collection_yolo

            contract_options: dict[str, Any] = (
                {"input_contract": args.input_contract}
                if args.input_contract != "project_pil_v1"
                else {}
            )
            return train_recording_collection_yolo(
                args.dataset,
                args.output,
                args.config,
                epochs=args.epochs,
                image_size=args.image_size,
                batch=args.batch,
                seed=args.seed,
                threads=args.threads,
                nominal_batch_size=args.nominal_batch_size,
                **contract_options,
            )
        if args.operation == "train-recording":
            from .recording_training import train_recording_yolo

            return train_recording_yolo(
                args.dataset,
                args.output,
                args.config,
                epochs=args.epochs,
                image_size=args.image_size,
                batch=args.batch,
                seed=args.seed,
                threads=args.threads,
                nominal_batch_size=args.nominal_batch_size,
                input_contract=args.input_contract,
            )
        if args.operation == "audit-terrain":
            from .terrain_audit import audit_terrain_architecture

            return audit_terrain_architecture(
                args.dataset,
                args.config,
                args.output,
                split=args.split,
                image_size=args.image_size,
                warmup=args.warmup,
                iterations=args.iterations,
                seed=args.seed,
            )
        from .training import export_yolo, train_yolo

        if args.operation == "train":
            return train_yolo(
                args.dataset,
                args.output,
                args.config,
                epochs=args.epochs,
                image_size=args.image_size,
                batch=args.batch,
                seed=args.seed,
            )
        return export_yolo(args.weights, args.output, image_size=args.image_size, scope=args.scope)
    if args.command == "chat-draft":
        from .lab import chat_draft

        return chat_draft(args.incoming, args.reply)
    if args.command == "lab" and args.operation == "verify-trial-evidence":
        from .trial_evidence import verify_trial_evidence

        return verify_trial_evidence(args.path, args.root)
    if args.command in {"vision", "lab", "recording"}:
        from .onnx_detector import OnnxDetector
        from .vision import Detector, validate_terrain_source

        detector: Detector | None = None
        cue_path = getattr(args, "actor_cue", None)
        flow_path = getattr(args, "actor_flow", None)
        region = getattr(args, "detector_region", None)
        input_contract = getattr(args, "input_contract", "project_pil_v1")
        if (
            input_contract in {"project_canvas320_v1", "project_canvas320_position_v1"}
            and region is None
        ):
            raise ValueError(f"{input_contract} requires --detector-region and its model envelope")
        if region is not None and (
            not getattr(args, "model", None)
            or not getattr(args, "manifest", None)
            or cue_path is not None
            or flow_path is not None
        ):
            raise ValueError("--detector-region requires only --model and --manifest")
        if flow_path is not None and (
            cue_path is not None
            or getattr(args, "model", None) is not None
            or getattr(args, "manifest", None) is not None
        ):
            raise ValueError(
                "--actor-flow cannot be combined with --actor-cue, --model or --manifest"
            )
        if cue_path is not None and (
            getattr(args, "model", None) is not None or getattr(args, "manifest", None) is not None
        ):
            raise ValueError("--actor-cue cannot be combined with --model or --manifest")
        if cue_path is not None:
            from .actor_cue import FrozenCueDetector

            detector = FrozenCueDetector(args.path, cue_path)
        if flow_path is not None:
            from .actor_flow import ActorFlowDetector

            detector = ActorFlowDetector(args.path, flow_path)
        if getattr(args, "model", None) or getattr(args, "manifest", None):
            if not args.model or not args.manifest:
                raise ValueError("--model and --manifest must be supplied together")
            if region is not None:
                if input_contract in {"project_canvas320_v1", "project_canvas320_position_v1"}:
                    from .recording_canvas_detector import (
                        RecordingCanvasDetector,
                        RecordingPositionCanvasDetector,
                    )

                    adapter = (
                        RecordingPositionCanvasDetector
                        if input_contract == "project_canvas320_position_v1"
                        else RecordingCanvasDetector
                    )
                    detector = adapter(args.path, args.model, args.manifest, region=tuple(region))
                else:
                    from .recording_candidates import RecordingRegionDetector

                    detector = RecordingRegionDetector(
                        args.path, args.model, args.manifest, region=tuple(region)
                    )
            elif args.command == "recording" and args.operation == "benchmark":
                detector = OnnxDetector(
                    args.model, args.manifest, confidence_threshold=args.confidence
                )
            else:
                detector = OnnxDetector(args.model, args.manifest)
        requested_terrain_source = getattr(args, "terrain_source", "fixture")
        if requested_terrain_source == "model" and detector is None:
            raise ValueError("--terrain-source model requires --model and --manifest")
        terrain_source = validate_terrain_source(requested_terrain_source, detector)
        if args.command == "lab" and args.operation in {"export-bundle", "verify-bundle"}:
            from .failure_bundle import export_failure_bundle, verify_failure_bundle

            if args.operation == "export-bundle":
                return export_failure_bundle(
                    args.path,
                    args.output,
                    include_video=args.video,
                    reinfer=args.reinfer,
                    detector=detector,
                    terrain_source=terrain_source,
                )
            return verify_failure_bundle(
                args.path, reinfer=args.reinfer, detector=detector, terrain_source=terrain_source
            )
        if args.command == "recording" and args.operation == "benchmark":
            from .recording_evaluation import benchmark_recordings

            return benchmark_recordings(
                args.cases,
                args.output,
                detector,
                confidence=args.confidence,
                development_datasets=args.development_dataset,
            )
        if args.command == "recording":
            if args.operation == "benchmark-assigned-candidates":
                from .recording_reference_projection import benchmark_recording_assigned_candidates

                return benchmark_recording_assigned_candidates(
                    args.path,
                    args.replay,
                    args.labels,
                    args.collection,
                    args.projection,
                    args.output,
                    detector=detector,
                    iou_threshold=args.iou_threshold,
                )
            if args.operation == "benchmark-candidates":
                from .recording_candidate_evaluation import benchmark_recording_candidates

                return benchmark_recording_candidates(
                    args.path,
                    args.replay,
                    args.labels,
                    args.output,
                    detector=detector,
                    iou_threshold=args.iou_threshold,
                )
            if args.operation == "benchmark-actor":
                from .recording_actor_evaluation import benchmark_actor_recording

                return benchmark_actor_recording(
                    args.path,
                    args.replay,
                    args.labels,
                    args.output,
                    detector=detector,
                    actor_iou_threshold=args.actor_iou_threshold,
                )
            if args.operation == "benchmark-movement":
                from .recording_movement_evaluation import benchmark_movement_recording

                return benchmark_movement_recording(
                    args.path,
                    args.replay,
                    args.labels,
                    args.output,
                    detector=detector,
                    actor_iou_threshold=args.actor_iou_threshold,
                )
            if args.operation == "track":
                from .catalog import strict_json
                from .local_files import read_regular
                from .movement_hypotheses import MovementConfig
                from .recording_tracking import track_recording
                from .state_estimation import StateConfig

                tracking_config = (
                    StateConfig.from_dict(
                        strict_json(
                            read_regular(args.state_config, 64 * 1024, "state config").decode()
                        )
                    )
                    if args.state_config is not None
                    else None
                )
                movement_config = (
                    MovementConfig.from_dict(
                        strict_json(
                            read_regular(
                                args.movement_config, 64 * 1024, "movement config"
                            ).decode()
                        )
                    )
                    if args.movement_config is not None
                    else MovementConfig()
                    if args.movement
                    else None
                )
                return track_recording(
                    args.path,
                    args.output,
                    detector=detector,
                    state_config=tracking_config,
                    movement_config=movement_config,
                    actor_selection=(
                        strict_json(
                            read_regular(
                                args.actor_selection, 64 * 1024, "actor selection"
                            ).decode()
                        )
                        if args.actor_selection is not None
                        else None
                    ),
                    preview_stride=args.preview_stride,
                    preview_max_frames=args.preview_max_frames,
                )
            if args.operation == "verify-tracking":
                from .recording_tracking import verify_recording_tracking

                return verify_recording_tracking(args.path, args.replay, detector=detector)
            from .recordings import observe_recording

            return observe_recording(args.path, args.output, detector=detector)
        if args.command == "vision":
            if args.operation == "ocr":
                from .ocr import TesseractOCR
                from .scene import ImageFrame

                reader = TesseractOCR(
                    binary=args.binary,
                    language=args.language,
                    tessdata_dir=args.tessdata_dir,
                    timeout_seconds=args.timeout,
                )
                return asdict(
                    reader.recognize(
                        ImageFrame.from_file(args.path),
                        crop=None if args.crop is None else tuple(args.crop),
                    )
                )
            if args.operation == "benchmark":
                from .evaluation import benchmark_dataset

                return benchmark_dataset(
                    args.path,
                    args.output,
                    detector=detector,
                    split=args.split,
                    terrain_metrics=args.terrain_metrics,
                )
            from .agent import HybridPerception
            from .map_pack import load_map_pack
            from .scene import ImageFrame
            from .vision import PixelPerception

            pack = load_map_pack(args.map_pack) if args.map_pack else None
            markers = None if pack is None else pack.markers
            perception = (
                PixelPerception(map_markers=markers)
                if detector is None
                else HybridPerception(detector, terrain_source=terrain_source, map_markers=markers)
            )
            return asdict(perception.observe(ImageFrame.from_file(args.path)))
        from .class_package import load_class_package
        from .lab import (
            CapabilityRunConfig,
            RunConfig,
            run_episode,
            run_soak,
            run_suite,
            verify_run,
        )
        from .map_pack import load_map_pack
        from .runtime_pipeline import RuntimeConfig as StructuredRuntimeConfig

        pack = load_map_pack(args.map_pack) if getattr(args, "map_pack", None) else None
        package_paths = getattr(args, "class_pack", None)
        class_packages = (
            None
            if package_paths is None
            else tuple(
                load_class_package(path)
                for path in ([package_paths] if isinstance(package_paths, Path) else package_paths)
            )
        )
        from .mission_program import load_mission_program

        mission_path = getattr(args, "mission_program", None)
        mission = None if mission_path is None else load_mission_program(mission_path)
        selected_runtime = getattr(args, "runtime", None)
        if selected_runtime is None:
            selected_runtime = (
                "structured"
                if class_packages is not None
                or mission is not None
                or (pack and any(len(m.portals) > 1 for m in pack.maps))
                else "legacy"
            )
        if class_packages is not None and selected_runtime != "structured":
            raise ValueError("--class-pack requires --runtime structured")
        if mission is not None and selected_runtime != "structured":
            raise ValueError("--mission-program requires --runtime structured")
        runtime = (
            StructuredRuntimeConfig(mission=mission) if selected_runtime == "structured" else None
        )
        from .scene_animation import load_scene_animation

        animation = (
            load_scene_animation(args.animation_scene)
            if getattr(args, "animation_scene", None)
            else None
        )

        if args.operation == "run":
            from .input_bindings import load_input_profile
            from .profiles import load_class_profile
            from .sprite_pack import load_sprite_pack

            if bool(args.asset_registry) != bool(args.sprite_map):
                raise ValueError("--asset-registry and --sprite-map must be supplied together")
            sprites = (
                load_sprite_pack(args.asset_registry, args.sprite_map)
                if args.asset_registry
                else None
            )
            class_package = None if class_packages is None else class_packages[0]
            job = args.job or ("assassin" if class_package is None else class_package.class_id)
            if class_package is not None and args.knowledge_db is not None:
                raise ValueError("--class-pack and legacy --knowledge-db cannot be combined")
            profile = (
                load_class_profile(args.knowledge_db, job, args.game_version)
                if args.knowledge_db
                else None
            )
            return run_episode(
                args.output,
                (RunConfig if class_package is None else CapabilityRunConfig)(
                    args.seed, job, args.max_steps, args.fault, args.record_stride
                ),
                detector,
                class_profile=profile,
                sprite_pack=sprites,
                terrain_source=terrain_source,
                map_pack=pack,
                runtime=runtime,
                animation=animation,
                class_package=class_package,
                input_profile=load_input_profile(args.input_bindings)
                if args.input_bindings
                else None,
            )
        if args.operation == "suite":
            return run_suite(
                args.output,
                args.seeds,
                detector=detector,
                terrain_source=terrain_source,
                map_pack=pack,
                runtime=runtime,
                animation=animation,
                class_packages=class_packages,
            )
        if args.operation == "soak":
            return run_soak(
                args.output,
                args.seconds,
                detector=detector,
                resource_interval_seconds=args.resource_interval,
                max_resource_samples=args.max_resource_samples,
                terrain_source=terrain_source,
                map_pack=pack,
                runtime=runtime,
                animation=animation,
                class_packages=class_packages,
            )
        if args.operation == "reinfer":
            from .lab import verify_perception

            return verify_perception(args.path, detector=detector, terrain_source=terrain_source)
        return verify_run(args.path)
    raise ValueError("unsupported command")


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "workbench":
            if not 1 <= args.port <= 65535:
                raise ValueError("port must be in [1, 65535]")
            try:
                import uvicorn

                from .workbench_api import create_app
            except ModuleNotFoundError as exc:
                raise ValueError("install the workbench extra: pip install '.[workbench]'") from exc
            uvicorn.run(
                create_app(
                    args.workspace,
                    args.examples
                    if args.examples is not None
                    else Path(__file__).with_name("resources") / "practice",
                    recordings=args.recordings,
                    recording_events=args.recording_events,
                    recording_coverages=args.recording_coverage,
                    trial_evidence_root=args.trial_evidence_root,
                    trial_evidence_ledger=args.trial_evidence_ledger,
                    installed_bundle=args.installed_bundle,
                ),
                host="127.0.0.1",
                port=args.port,
                proxy_headers=False,
            )
            return 0
        if args.command == "demo":
            config = load_config(args.config) if args.config else RuntimeConfig()
            if args.frames is not None:
                config = replace(config, frames=args.frames)
            summary = _demo(config, args.output)
        elif args.command == "db":
            summary = _database(args.db_command, args.path)
        else:
            summary = _extended(args)
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, ensure_ascii=True, allow_nan=False))
    if args.command == "lab" and (
        summary.get("status") in {"failed", "stopped"} or summary.get("passed") is False
    ):
        return 1
    return 0
