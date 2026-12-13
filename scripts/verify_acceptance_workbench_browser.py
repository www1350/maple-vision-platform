"""Real HTTP/Chromium D07/D08 checks using explicitly authored engineering fixtures."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from fractions import Fraction
from importlib.resources import files as resource_files
from pathlib import Path
from typing import Any
from urllib.request import urlopen
from uuid import uuid4

from PIL import Image, ImageDraw, PngImagePlugin
from playwright.sync_api import Page, Request, Route, expect, sync_playwright

from maple_vision.acceptance_workbench import AcceptanceWorkbench
from maple_vision.catalog import canonical_json
from maple_vision.owned_session import OwnedSession
from maple_vision.workbench import Workbench


def require(condition: object, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def authored_binding(plan: dict[str, Any]) -> dict[str, Any]:
    release = json.loads(json.dumps(plan["release_configuration"]))
    release.update(
        release_id="authored-browser-engineering-fixture",
        source_commit="a" * 40,
        package_identity={"name": "authored-fixture", "sha256": "b" * 64, "bytes": 1},
    )
    return {
        "release_configuration": release,
        "environment": {"scope": "authored_browser_fixture_not_player_acceptance"},
        "support_combination": None,
        "window_identity": None,
        "key_profile": None,
    }


def seed_fixture(service: AcceptanceWorkbench) -> dict[str, Any]:
    root = service.root
    image = Image.new("RGB", (192, 120), (25, 68, 96))
    draw = ImageDraw.Draw(image)
    draw.rectangle((24, 24, 119, 47), fill=(214, 63, 102))
    draw.text((28, 30), "PRIVATE-NICK", fill=(255, 255, 255))
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Comment", "PRIVATE-NICK-METADATA")
    image.save(root / "private-nickname-screen.png", pnginfo=metadata)
    (root / "authored-events.txt").write_text(
        "Authored browser engineering fixture.\n"
        "visible_state=blocked actor=PRIVATE-NICK\n"
        "authorization=Bearer SECRET-TOKEN-FOR-QA\n",
        encoding="utf-8",
    )
    (root / "authored-summary.json").write_text(
        json.dumps({"status": "blocked", "latency_ms": 17, "password": "SECRET-PASSWORD"}),
        encoding="utf-8",
    )
    draft = service.create()["ledger"]
    service.ledger.record_developer_result(
        draft["ledger_id"],
        "G08",
        "blocked",
        expected_revision=0,
        note="Authored engineering fixture, never an actual player outcome.",
        evidence=["private-nickname-screen.png", "authored-events.txt", "authored-summary.json"],
    )
    return {"ledger_id": draft["ledger_id"], "initial_revision": 1}


def seed_saved_producer_fixtures(manager: Workbench, root: Path) -> dict[str, Any]:
    """Create two bounded project-owned fixtures; the browser imports the sealed route later."""
    offline_id = manager.submit(
        "run",
        {
            "job": "assassin",
            "map_id": "builtin",
            "model": "pixel",
            "seed": 7,
            "fault": "none",
            "max_steps": 30,
            "mission": "standard",
            "input_profile": None,
            "input_confirmation": None,
        },
    )
    for _ in range(300):
        registration = manager.evidence_registration(offline_id)
        if registration["state"] in {"registered", "error"}:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("authored offline fixture registration timed out")
    require(registration["state"] == "registered", "authored offline fixture did not register")
    offline_frame = registration["receipt"]["screenshots"]["available_sequences"][0]

    # OwnedSession is the project's headless synthetic renderer, never a client window.
    session = OwnedSession()
    session.confirm("J")
    route_root = root / "authored-owned-route"
    execution = session.start_live_layered_route(route_root)
    for _ in range(2):
        require(execution.step() is not None, "authored route ended before saving two frames")
    execution.cancel("manual_takeover")
    require((route_root / "frames/000001.png").is_file(), "owned fixture frame 1 was not saved")
    return {
        "producer_fixture_scope": "project_owned_synthetic_engineering_not_real_client",
        "offline_attempt_id": offline_id,
        "offline_frame_sequence": offline_frame,
        "owned_attempt_id": execution.attempt_id,
        "owned_route_path": str(route_root.resolve()),
        "owned_frame_sequence": 1,
        "missing_frame_sequence": 999999,
    }


def seed_recording_fixtures(root: Path) -> dict[str, Any]:
    """Author normalized saved contracts directly; no source video is decoded.

    The existing manifest's required user-supplied scope describes its input
    contract only. Explicit self-authored provenance and the fixture report
    prevent this synthetic example from claiming real user recording evidence.
    """
    sessions_root = root / "authored-normalized-recordings"
    sessions_root.mkdir()
    result: dict[str, Any] = {
        "recording_fixture_scope": "self_authored_normalized_fixture_no_decode_not_execution",
        "recording_sessions_root": str(sessions_root.resolve()),
    }
    for label, pts, source_start in (
        ("exact", (2**53 + 17, 2**53 + 18, 2**53 + 19, 2**53 + 1018), 2**53),
        ("nominal", None, 17),
    ):
        session_root = sessions_root / label
        (session_root / "frames").mkdir(parents=True)
        frames = []
        for sequence in range(4):
            image = Image.new("RGB", (192, 120), (20 + sequence, 68, 96))
            draw = ImageDraw.Draw(image)
            draw.rectangle((24, 24, 119, 47), fill=(214, 63, 102))
            draw.text((28, 30), "PRIVATE-NICK", fill=(255, 255, 255))
            metadata = PngImagePlugin.PngInfo()
            metadata.add_text("Comment", "PRIVATE-RECORDING-METADATA")
            stream = io.BytesIO()
            image.save(stream, format="PNG", pnginfo=metadata)
            raw = stream.getvalue()
            filename = f"frames/{sequence:06d}.png"
            (session_root / filename).write_bytes(raw)
            frame = {
                "sequence": sequence,
                "timestamp_ms": (
                    round((pts[sequence] - pts[0]) * Fraction(1, 1_000_000) * 1000)
                    if pts is not None
                    else sequence * 50
                ),
                "file": filename,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "rgb_sha256": hashlib.sha256(image.tobytes()).hexdigest(),
                "source_name": f"video-frame-{source_start + sequence:06d}",
                "source_sha256": None,
                "width": image.width,
                "height": image.height,
            }
            if pts is not None:
                frame["pts"] = pts[sequence]
            frames.append(frame)
        manifest = {
            "schema_version": 3,
            "kind": "offline_recording",
            "scope": "user_supplied_recording",
            "source_kind": "mp4",
            "source_uri": "urn:self:authored-recording-feedback-browser-fixture",
            "permission": "self_authored",
            "license": "CC0-1.0",
            "source_name": "PRIVATE-AUTHORED-RECORDING-NAME.mp4",
            "source_sha256": hashlib.sha256(
                ("self-authored normalized " + label + " contract; no video decoded").encode()
            ).hexdigest(),
            "source_hash_basis": "mp4_file",
            "source_start_frame": source_start,
            "fps": None if pts is not None else 20.0,
            "timebase": (
                "video_presentation_ticks" if pts is not None else "nominal_fps_video_metadata"
            ),
            "frame_count": 4,
            "width": 192,
            "height": 120,
            "max_frames": 4,
            "total_source_frames": None,
            "truncated": False,
            "completion_reason": "decoder_stopped",
            "frames": frames,
        }
        if pts is not None:
            manifest["video_clock"] = {
                "stream_index": 0,
                "numerator": 1,
                "denominator": 1_000_000,
            }
        manifest["session_id"] = hashlib.sha256(canonical_json(manifest).encode()).hexdigest()
        (session_root / "manifest.json").write_text(
            canonical_json(manifest) + "\n", encoding="utf-8"
        )
        result["recording_" + label + "_session_id"] = manifest["session_id"]
        result["recording_" + label + "_root"] = str(session_root.resolve())
        result["recording_" + label + "_frames"] = [
            {
                "sequence": frame["sequence"],
                "source_frame_index": str(source_start + frame["sequence"]),
                "timestamp_ms": str(frame["timestamp_ms"]),
                "pts": str(frame["pts"]) if pts is not None else None,
            }
            for frame in frames
        ]
    return result


def serve(root: Path, port: int, authored: bool) -> None:
    import uvicorn
    from fastapi import FastAPI

    from maple_vision.workbench_api import create_app

    if authored:
        recording_fixture = seed_recording_fixtures(root)
        service = AcceptanceWorkbench(
            root / "acceptance",
            binding_provider=authored_binding,
            saved_run_provider=lambda: application.state.manager.saved_run_catalog(),
            saved_run_projection_assets_provider=lambda identity, **selection: (
                application.state.manager.saved_run_projection_assets(identity, **selection)
            ),
        )
        application = create_app(
            root,
            recordings=Path(recording_fixture["recording_sessions_root"]),
            acceptance_service=service,
        )
        original_lifespan = application.router.lifespan_context

        @asynccontextmanager
        async def fixture_lifespan(app: FastAPI) -> AsyncIterator[None]:
            async with original_lifespan(app):
                manager = app.state.manager
                fixture = seed_fixture(service)
                fixture.update(seed_saved_producer_fixtures(manager, root))
                fixture.update(recording_fixture)
                (root / "fixture.json").write_text(json.dumps(fixture), encoding="utf-8")
                yield

        application.router.lifespan_context = fixture_lifespan
    else:
        application = create_app(root)
    uvicorn.run(application, host="127.0.0.1", port=port)


@contextmanager
def running_server(root: Path, authored: bool, python: str) -> Iterator[str]:
    root.mkdir(parents=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command = [
        python,
        str(Path(__file__).resolve()),
        "--serve",
        "--workspace",
        str(root),
        "--port",
        str(port),
    ]
    if authored:
        command.append("--authored")
    with (root / "server.log").open("w", encoding="utf-8") as log:
        with subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT) as process:
            try:
                url = f"http://127.0.0.1:{port}"
                for _ in range(300):
                    if process.poll() is not None:
                        raise RuntimeError(
                            "fixture server exited: "
                            + (root / "server.log").read_text(encoding="utf-8")
                        )
                    if "Uvicorn running on " + url not in (root / "server.log").read_text(
                        encoding="utf-8"
                    ):
                        time.sleep(0.1)
                        continue
                    try:
                        with urlopen(url + "/api/acceptance", timeout=1) as response:
                            if response.status == 200 and process.poll() is None:
                                break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError("fixture server did not start")
                yield url
            finally:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def screenshot(page: Page, root: Path | None, name: str) -> None:
    if root is not None:
        root.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(root / (name + ".png")), full_page=True)


def preserve_failure(
    root: Path,
    page: Page | None,
    error: BaseException,
    page_errors: list[str],
    *,
    output: Path | None,
    screenshots: Path | None,
    completed: dict[str, Any],
    chromium: str | None,
) -> None:
    """Retain real failure evidence before temporary server workspaces disappear."""
    destination = screenshots or (output.parent if output else Path("artifacts/acceptance-browser"))
    report: dict[str, Any] = {
        "scope": "authored_local_engineering_browser",
        "passed": False,
        "ready_for_user_acceptance": False,
        "chromium": chromium,
        "completed": completed,
        "error": {
            "type": type(error).__name__,
            "message": str(error),
            "traceback": "".join(traceback.format_exception(error)),
        },
        "page_errors": list(page_errors),
        "server_logs": {},
        "screenshot": None,
        "artifact_errors": [],
    }
    try:
        destination.mkdir(parents=True, exist_ok=True)
        for name in ("default", "authored"):
            source = root / name / "server.log"
            if source.is_file():
                target = destination / ("acceptance-failure-" + name + "-server.log")
                try:
                    shutil.copyfile(source, target)
                    report["server_logs"][name] = str(target)
                except OSError as exc:
                    report["artifact_errors"].append("server log: " + str(exc))
        if page is not None:
            target = destination / "acceptance-failure.png"
            try:
                page.screenshot(path=str(target), full_page=True, timeout=5000)
                report["screenshot"] = str(target)
            except Exception as exc:
                report["artifact_errors"].append("failure screenshot: " + str(exc))
        report_path = output or destination / "acceptance-failure.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print("Acceptance browser failure report: " + str(report_path), file=sys.stderr)
    except OSError as exc:
        # Artifact failure must not replace the original browser/HTTP failure.
        print("Could not preserve acceptance browser failure: " + str(exc), file=sys.stderr)


def open_details_for(page: Page, selector: str) -> None:
    control = page.locator(selector)
    details = page.locator("details").filter(has=control)
    expect(details).to_have_count(1)
    if details.get_attribute("open") is None:
        details.locator("summary").click()
    expect(control).to_be_visible()


def practice_json_values(raw: bytes) -> dict[str, Any]:
    """Independent scalar oracle from the fixed public JSON bytes, never preview output."""
    values: dict[str, Any] = {}

    def visit(value: Any, pointer: str) -> None:
        if isinstance(value, dict):
            for key in sorted(value):
                visit(value[key], pointer + "/" + key.replace("~", "~0").replace("/", "~1"))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, pointer + "/" + str(index))
        else:
            values[pointer] = value

    visit(json.loads(raw), "")
    return values


def practice_reference_assets(inventory: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Bind all four declared sources to the actual packaged sample before iterating output."""
    raw = (
        resource_files("maple_vision")
        .joinpath("resources", "feedback-practice", "target-wait-v1.json")
        .read_bytes()
    )
    packaged = json.loads(raw)
    expected = {asset["asset_id"]: asset for asset in packaged["assets"]}
    declared = {asset["asset_id"]: asset for asset in inventory["example"]["assets"]}
    sources = {source["source_id"]: source for source in inventory["sources"]}
    require(
        set(expected) == set(declared) == {"start-frame", "wait-frame", "events", "diagnostic"}
        and len(inventory["example"]["assets"]) == len(inventory["sources"]) == len(sources) == 4,
        "practice inventory omitted, duplicated or replaced one of the four fixed assets",
    )
    require(
        inventory["example"]["source_manifest_sha256"] == hashlib.sha256(raw).hexdigest()
        and inventory["example"]["events"] == packaged["events"],
        "practice inventory is not bound to the packaged sample and its event definitions",
    )
    require(
        {asset["source_id"] for asset in declared.values()} == set(sources),
        "practice asset/source mapping is incomplete or duplicated",
    )
    result = {}
    for asset_id, reference in expected.items():
        asset = declared[asset_id]
        source = sources[asset["source_id"]]
        for key in (
            "kind",
            "media_type",
            "sha256",
            "bytes",
            "frame_sequence",
            "event_ids",
            "width",
            "height",
        ):
            require(asset[key] == reference[key], "practice asset identity changed: " + asset_id)
        for key in ("kind", "media_type", "sha256", "bytes"):
            require(source[key] == reference[key], "practice source identity changed: " + asset_id)
        content = base64.b64decode(reference["data_base64"], validate=True)
        require(
            hashlib.sha256(content).hexdigest() == reference["sha256"]
            and len(content) == reference["bytes"],
            "packaged practice reference bytes do not match their identity",
        )
        result[asset_id] = {**asset, "raw": content}
    defaults = inventory["default_selections"]
    require(
        [item["source_id"] for item in defaults]
        == [item["source_id"] for item in inventory["sources"]],
        "practice defaults did not include each of the four sources exactly once in order",
    )
    by_source = {asset["source_id"]: asset for asset in result.values()}
    for selection in defaults:
        asset = by_source[selection["source_id"]]
        fields = (
            [{"line": 1, "pointer": pointer} for pointer in practice_json_values(asset["raw"])]
            if asset["kind"] == "json"
            else []
        )
        require(
            selection
            == {
                "source_id": asset["source_id"],
                "expected_sha256": asset["sha256"],
                "rectangles": [],
                "line_numbers": [],
                "json_fields": fields,
                "redact_literals": [],
            },
            "practice defaults lost expected public JSON fields or changed source identity",
        )
    return result


def expected_practice_selections(
    inventory: dict[str, Any],
    selected_assets: tuple[str, ...] = ("start-frame", "wait-frame", "events", "diagnostic"),
    *,
    masks: list[dict[str, int]] | None = None,
    json_fields: dict[str, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    assets = practice_reference_assets(inventory)
    selected = {assets[identity]["source_id"]: assets[identity] for identity in selected_assets}
    require(len(selected) == len(selected_assets) > 0, "invalid expected practice source range")
    selections = []
    for source in inventory["sources"]:
        if source["source_id"] not in selected:
            continue
        asset = selected[source["source_id"]]
        row = {"source_id": source["source_id"], "expected_sha256": asset["sha256"]}
        if asset["kind"] == "png":
            row["rectangles"] = masks or []
        else:
            row["json_fields"] = (json_fields or {}).get(
                asset["asset_id"],
                [{"line": 1, "pointer": pointer} for pointer in practice_json_values(asset["raw"])],
            )
            row["redact_literals"] = []
        selections.append(row)
    return selections


def assert_practice_preview_contract(
    preview: dict[str, Any], inventory: dict[str, Any], selections: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    assets = practice_reference_assets(inventory)
    sources = {asset["source_id"]: asset for asset in assets.values()}
    expected_ids = [item["source_id"] for item in selections]
    require(len(expected_ids) == len(set(expected_ids)) > 0, "empty or duplicate expected outputs")
    manifest = preview["manifest"]
    require(
        [file["source_id"] for file in preview["files"]] == expected_ids
        and canonical_json(preview["files"]) == canonical_json(manifest["files"]),
        "practice preview files do not match the explicitly selected source count and order",
    )
    selected = [
        {
            key: asset[key]
            for key in ("source_id", "asset_id", "kind", "frame_sequence", "event_ids")
        }
        | {"coverage": "visible_pixels_only" if asset["kind"] == "png" else "selected_fields_only"}
        for asset in sorted(assets.values(), key=lambda value: value["asset_id"])
        if asset["source_id"] in expected_ids
    ]
    expected_context = {
        "context_scope": "feedback_practice_only",
        "practice_id": inventory["practice_id"],
        "practice": {
            **{
                key: inventory["example"][key]
                for key in ("example_id", "source_manifest_sha256", "capture_sha256", "scope")
            },
            "selected_assets": selected,
            "omitted_asset_ids": sorted(
                asset["asset_id"]
                for asset in assets.values()
                if asset["source_id"] not in expected_ids
            ),
            "events": [
                {
                    key: event[key]
                    for key in (
                        "event_id",
                        "sequence",
                        "illustrated_time_ms",
                        "frame_asset_id",
                        "code",
                    )
                }
                for event in inventory["example"]["events"]
            ],
            "event_links_are_source_associations_only": True,
            "is_execution_attempt": False,
            "real_client_result": False,
            "claims_action_success": False,
            "attempt_denominator_contribution": 0,
        },
        "observed_environment": inventory["observed_environment"],
        "ready_for_user_acceptance": False,
    }
    require(
        canonical_json(preview["context"])
        == canonical_json(manifest["context"])
        == canonical_json(expected_context),
        "practice context does not exactly describe the selected fixed assets and omitted items",
    )
    require(
        manifest["excluded_source_count"] == 4 - len(expected_ids)
        and preview["preview_sha256"]
        == hashlib.sha256((canonical_json(manifest) + "\n").encode()).hexdigest(),
        "practice manifest identity or omitted source count changed",
    )
    for index, (selection, file) in enumerate(zip(selections, preview["files"], strict=True), 1):
        asset = sources[selection["source_id"]]
        require(
            file["source_sha256"] == selection["expected_sha256"] == asset["sha256"]
            and file["source_bytes"] == asset["bytes"]
            and file["kind"] == asset["kind"]
            and file["media_type"] == asset["media_type"]
            and file["file_id"] == f"file-{index:04d}"
            and file["archive_path"] == f"evidence/file-{index:04d}." + asset["kind"],
            "practice preview source, type or ordered archive identity changed",
        )
        if asset["kind"] == "png":
            expected_transform = {
                "kind": "fresh_rgb_png_with_opaque_masks",
                "rectangles": selection["rectangles"],
                "metadata_removed": True,
                "original_included": False,
            }
            require(
                (file["width"], file["height"]) == (asset["width"], asset["height"]),
                "practice PNG dimensions changed",
            )
        else:
            expected_transform = {
                "kind": "selected_json_scalar_fields",
                "selected_field_count": len(selection["json_fields"]),
                "source_lines": [1],
                "original_keys_and_structure_included": False,
                "literal_redaction_count": 0,
                "original_included": False,
            }
        require(
            canonical_json(file["transform"]) == canonical_json(expected_transform),
            "practice transformation differs from the explicitly selected masks or JSON fields",
        )
    return sources


def assert_practice_output_bytes(
    file: dict[str, Any], raw: bytes, selection: dict[str, Any], reference: dict[str, Any]
) -> None:
    require(
        len(raw) == file["bytes"] and hashlib.sha256(raw).hexdigest() == file["sha256"],
        "practice output bytes differ from the bound preview descriptor",
    )
    if reference["kind"] == "png":
        with Image.open(io.BytesIO(reference["raw"])) as original:
            expected = original.convert("RGB")
        for mask in selection["rectangles"]:
            x, y, width, height = (mask[key] for key in ("x", "y", "width", "height"))
            expected.paste((0, 0, 0), (x, y, x + width, y + height))
        with Image.open(io.BytesIO(raw)) as actual:
            require(
                actual.mode == "RGB"
                and actual.size == expected.size
                and not actual.info
                and actual.tobytes() == expected.tobytes(),
                "practice PNG pixels do not equal the correct packaged frame plus selected masks",
            )
    else:
        output = json.loads(raw)
        original_values = practice_json_values(reference["raw"])
        expected_values = [original_values[field["pointer"]] for field in selection["json_fields"]]
        require(
            set(output) == {"source_line", "fields"}
            and output["source_line"] == 1
            and [field["field_id"] for field in output["fields"]]
            == [f"field-{index:04d}" for index in range(1, len(expected_values) + 1)]
            and canonical_json([field["value"] for field in output["fields"]])
            == canonical_json(expected_values),
            "practice JSON did not return every selected field value in its original type/order",
        )


def generate_practice_preview(
    page: Page, expected_selections: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    with page.expect_response(
        lambda response: (
            "/api/feedback-practice/sessions/" in response.url
            and response.url.endswith("/previews")
            and response.request.method == "POST"
        )
    ) as generated:
        page.click("#feedback-generate")
    require(generated.value.status == 201, generated.value.text())
    require(
        set(generated.value.request.post_data_json) == {"selections"},
        "independent practice preview sent acceptance revision or binding fields",
    )
    if expected_selections is not None:
        require(
            canonical_json(generated.value.request.post_data_json["selections"])
            == canonical_json(expected_selections),
            "independent practice request differs from the intended complete selection",
        )
    return generated.value.json()


def inspect_practice_preview(
    page: Page,
    base: str,
    preview: dict[str, Any],
    *,
    inventory: dict[str, Any] | None = None,
    selections: list[dict[str, Any]] | None = None,
) -> dict[str, bytes]:
    references = None
    if inventory is not None:
        require(selections is not None, "expected practice selection is required")
        assert selections is not None
        references = assert_practice_preview_contract(preview, inventory, selections)
    expect(page.locator(".feedback-preview-file")).to_have_count(len(preview["files"]))
    expect(page.locator("#feedback-confirm")).to_be_disabled()
    inspected = {}
    for index, file in enumerate(preview["files"]):
        page.locator('.feedback-preview-file[data-file-id="' + file["file_id"] + '"]').click()
        expect(page.locator("#feedback-preview-file-status")).to_contain_text(
            file["archive_path"] + " · " + str(file["bytes"]) + " 字节 · 与将要打包的文件一致"
        )
        response = page.request.get(
            base + "/previews/" + preview["preview_id"] + "/files/" + file["file_id"]
        )
        require(response.status == 200, "practice preview file could not be read")
        inspected[file["archive_path"]] = response.body()
        if references is not None:
            assert selections is not None
            assert_practice_output_bytes(
                file, response.body(), selections[index], references[file["source_id"]]
            )
        if file["media_type"] == "image/png":
            expect(page.locator("#feedback-preview-image")).to_be_visible()
            page.locator("#feedback-preview-image").evaluate("image => image.decode()")
    open_details_for(page, "#feedback-preview-manifest")
    require(
        json.loads(page.locator("#feedback-preview-manifest").inner_text()) == preview["manifest"],
        "visible practice manifest differs from the actual export manifest",
    )
    expect(page.locator("#feedback-confirm")).to_be_enabled()
    expect(page.locator("#feedback-export")).to_be_disabled()
    return inspected


def verify_feedback_practice(
    page: Page, url: str, root: Path, screenshots: Path | None
) -> dict[str, Any]:
    """Use the normal app's packaged example before creating any acceptance ledger."""
    before = page.request.get(url + "/api/acceptance").json()
    before_attempts = page.request.get(url + "/api/saved-run-evidence").json()
    require(before["pagination"]["total"] == 0, "practice did not begin with an empty workspace")
    require(before_attempts["attempt_denominator"] == 0, "practice started after a task execution")
    unexpected_writes: list[str] = []
    creations: list[str] = []

    def record_write(request: Request) -> None:
        if request.method != "POST":
            return
        if request.url == url + "/api/feedback-practice/sessions":
            creations.append(request.url)
        elif not request.url.startswith(url + "/api/feedback-practice/"):
            unexpected_writes.append(request.url)

    page.on("request", record_write)
    try:
        page.goto(url + "/#feedback")
        expect(page.locator("#feedback-practice-show")).to_be_visible()
        expect(page.locator("#feedback-practice-show")).to_be_enabled()
        expect(page.locator("#feedback-workspace")).to_be_hidden()
        page.click("#feedback-practice-show")
        expect(page.locator("#feedback-practice-catalog")).to_be_visible()
        expect(page.locator("#feedback-practice-assets > li")).to_have_count(4)
        expect(page.locator("#feedback-practice-events > li")).to_have_count(2)
        expect(page.locator("#feedback-practice-panel")).to_contain_text("不会读取你的游戏或录像")
        expect(page.locator("#feedback-practice-start")).to_be_enabled()
        require(not creations, "reading the example range implicitly created a practice session")
        screenshot(page, screenshots, "feedback-practice-public-range-before-consent")
        with page.expect_response(
            lambda response: (
                response.url == url + "/api/feedback-practice/sessions"
                and response.request.method == "POST"
            )
        ) as started:
            page.click("#feedback-practice-start")
        require(started.value.status == 201, started.value.text())
        require(
            started.value.request.post_data_json
            == {"example_id": "target-wait-v1", "confirmed": True},
            "practice start sent an unconfirmed selection, path or real-context field",
        )
        inventory = started.value.json()
        practice_id = inventory["practice_id"]
        base = url + "/api/feedback-practice/sessions/" + practice_id
        expect(page).to_have_url(url + "/#feedback/practice/" + practice_id)
        expect(page.locator(".feedback-source-row")).to_have_count(4)
        expect(page.locator(".feedback-source-row input:checked")).to_have_count(4)
        expect(page.locator("#feedback-refresh")).to_be_enabled()
        expect(page.locator("#feedback-choose-ledger")).to_be_hidden()
        expect(page.locator("#feedback-saved-runs")).to_be_hidden()
        expect(page.locator("#feedback-recordings")).to_be_hidden()
        require(
            "ledger_id" not in inventory, "practice session masquerades as an acceptance ledger"
        )
        assets = {asset["asset_id"]: asset for asset in inventory["example"]["assets"]}
        sources = {source["source_id"]: source for source in inventory["sources"]}
        masks = [
            {"x": 80, "y": 132, "width": 137, "height": 20},
            {"x": 14, "y": 234, "width": 453, "height": 33},
        ]
        for asset_id in ("start-frame", "wait-frame"):
            asset = assets[asset_id]
            source = sources[asset["source_id"]]
            row = page.locator('.feedback-source-row[data-source-id="' + source["source_id"] + '"]')
            row.locator("button").click()
            expect(page.locator("#feedback-source-label")).to_have_text(source["local_label"])
            expect(page.locator("#feedback-include")).to_be_enabled()
            expect(page.locator("#feedback-include")).to_be_checked()
            expect(page.locator("#feedback-source-practice")).to_contain_text("自制演练素材")
            for rectangle in masks:
                for name, value in rectangle.items():
                    page.fill("#feedback-mask-" + name, str(value))
                page.click("#feedback-mask-add")
            expect(page.locator("#feedback-mask-count")).to_contain_text("2 处遮挡")

        diagnostic = sources[assets["diagnostic"]["source_id"]]
        page.locator(
            '.feedback-source-row[data-source-id="' + diagnostic["source_id"] + '"] button'
        ).click()
        expect(page.locator("#feedback-source-label")).to_have_text(diagnostic["local_label"])
        expect(page.locator("#feedback-include")).to_be_enabled()
        fields = page.locator("#feedback-field-list .feedback-field-row input:not(:disabled)")
        for index in range(fields.count()):
            fields.nth(index).uncheck()
        detail = page.request.get(
            base
            + "/sources/"
            + diagnostic["source_id"]
            + "?expected_sha256="
            + diagnostic["sha256"]
        ).json()
        message = next(field for field in detail["fields"] if field["pointer"] == "/message")
        selected_field = page.locator("#feedback-field-list .feedback-field-row").filter(
            has_text="第 " + str(message["line"]) + " 行 · " + message["label"]
        )
        expect(selected_field).to_have_count(1)
        selected_field.locator("input").check()
        page.locator(
            '.feedback-source-row[data-source-id="' + assets["events"]["source_id"] + '"] input'
        ).uncheck()
        preview = generate_practice_preview(page)
        manifest = preview["manifest"]
        context = manifest["context"]
        require(context["context_scope"] == "feedback_practice_only", "practice context is missing")
        require(
            context["practice_id"] == practice_id, "preview belongs to another practice session"
        )
        require("ledger_id" not in context, "practice output contains a fabricated ledger binding")
        practice = context["practice"]
        require(practice["is_execution_attempt"] is False, "practice is mislabeled as an attempt")
        require(practice["real_client_result"] is False, "practice claims a real client outcome")
        require(practice["attempt_denominator_contribution"] == 0, "practice changes task counts")
        require(practice["omitted_asset_ids"] == ["events"], "excluded event file is not explicit")
        require(
            {asset["asset_id"] for asset in practice["selected_assets"]}
            == {"start-frame", "wait-frame", "diagnostic"},
            "practice preview did not retain the actual selected asset range",
        )
        require(
            {asset["source_id"] for asset in practice["selected_assets"]}
            == {file["source_id"] for file in manifest["files"]},
            "practice source associations differ from actual output files",
        )
        diagnostic_file = next(
            file for file in manifest["files"] if file["source_id"] == diagnostic["source_id"]
        )
        require(diagnostic_file["transform"]["selected_field_count"] == 1, "text subset changed")
        expect(page.locator("#feedback-preview-practice")).to_be_visible()
        expect(page.locator("#feedback-preview-practice-assets > ul > li")).to_have_count(3)
        expect(page.locator("#feedback-preview-practice-assets")).to_contain_text(
            "仅所选字段（1 项），不代表全文"
        )
        expect(page.locator("#feedback-preview-practice-omitted")).to_contain_text(
            assets["events"]["label"]
        )
        expect(page.locator("#feedback-preview-practice-scope")).to_contain_text(
            "创建本次演练时实际观察的环境"
        )
        inspected = inspect_practice_preview(page, base, preview)
        screenshot(page, screenshots, "feedback-practice-redacted-range-and-partial-text")
        page.check("#feedback-confirm")
        with page.expect_download() as downloaded:
            with page.expect_response(
                lambda response: (
                    response.url == base + "/exports" and response.request.method == "POST"
                )
            ) as exported:
                page.click("#feedback-export")
        require(exported.value.status == 201, exported.value.text())
        export_receipt = exported.value.json()
        require(
            export_receipt["download_url"]
            == "/api/feedback-practice/sessions/"
            + practice_id
            + "/exports/"
            + export_receipt["export_id"],
            "practice export response did not provide its own session-bound download address",
        )
        require(
            downloaded.value.url == url + export_receipt["download_url"],
            "the browser did not use the service's actual practice download address",
        )
        destination = root / "browser-feedback-practice.zip"
        downloaded.value.save_as(destination)
        with zipfile.ZipFile(destination) as archive:
            require(
                set(archive.namelist()) == {"manifest.json", *inspected}, "unreviewed file exported"
            )
            require(
                archive.read("manifest.json") == (canonical_json(manifest) + "\n").encode("utf-8"),
                "practice ZIP manifest differs from the inspected manifest",
            )
            for name, raw in inspected.items():
                require(archive.read(name) == raw, "practice ZIP differs from inspected file bytes")
            for file in manifest["files"]:
                if file["media_type"] != "image/png":
                    continue
                with Image.open(io.BytesIO(archive.read(file["archive_path"]))) as redacted:
                    require(not redacted.info, "practice PNG metadata was retained")
                    require(
                        redacted.getpixel((0, 0)) == (24, 62, 59),
                        "unmasked practice pixels changed",
                    )
                    for mask in masks:
                        x, y, width, height = (mask[key] for key in ("x", "y", "width", "height"))
                        require(
                            set(redacted.crop((x, y, x + width, y + height)).getdata())
                            == {(0, 0, 0)},
                            "practice nickname or chat mask is not part of actual output pixels",
                        )
        page.click("#feedback-refresh")
        expect(page.locator("#feedback-refresh")).to_be_enabled()
        expect(page.locator(".feedback-source-row input:checked")).to_have_count(0)
        page.reload()
        expect(page).to_have_url(url + "/#feedback/practice/" + practice_id)
        expect(page.locator("#feedback-refresh")).to_be_enabled()
        expect(page.locator(".feedback-source-row")).to_have_count(4)
        expect(page.locator(".feedback-source-row input:checked")).to_have_count(0)
        expect(page.locator("#feedback-preview-section")).to_be_hidden()
        expect(page.locator("#feedback-confirm")).not_to_be_checked()
        require(len(creations) == 1, "refresh or reload created another practice session")
        page.click("#feedback-practice-include-all")
        expect(page.locator(".feedback-source-row input:checked")).to_have_count(4)
        renewed = generate_practice_preview(page)
        inspect_practice_preview(page, base, renewed)
        page.check("#feedback-confirm")

        # Hold a real export while the UI returns to its separate local-record mode.
        held: list[Route] = []
        late_downloads: list[str] = []

        def hold_export(route: Route) -> None:
            held.append(route)

        def record_download(download: Any) -> None:
            late_downloads.append(download.suggested_filename)

        pattern = "**/api/feedback-practice/sessions/" + practice_id + "/exports"
        page.route(pattern, hold_export, times=1)
        page.on("download", record_download)
        try:
            with page.expect_request(lambda request: request.url == base + "/exports"):
                page.click("#feedback-export")
            expect(page.locator("#feedback-export")).to_be_disabled()
            require(len(held) == 1, "practice export was not held for the mode-switch check")
            page.click("#feedback-practice-leave")
            expect(page).to_have_url(url + "/#feedback")
            expect(page.locator("#feedback-workspace")).to_be_hidden()
            expect(page.locator("#feedback-choose-ledger")).to_be_visible()
            with page.expect_response(lambda response: response.url == base + "/exports") as stale:
                held[0].continue_()
            require(stale.value.status == 201, stale.value.text())
            stale.value.finished()
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => resolve()))")
            require(not late_downloads, "a previous practice mode triggered a late download")
            expect(page.locator("#feedback-confirm")).not_to_be_checked()
        finally:
            page.unroute(pattern, hold_export)
            page.remove_listener("download", record_download)

        # Only this temporary session copy changes; the packaged sample remains intact.
        page.goto(url + "/#feedback/practice/" + practice_id)
        expect(page.locator("#feedback-refresh")).to_be_enabled()
        page.click("#feedback-practice-include-all")
        changed_preview = generate_practice_preview(page)
        inspect_practice_preview(page, base, changed_preview)
        page.check("#feedback-confirm")
        copied = (
            root / "feedback-practice" / "sessions" / practice_id / "sources" / "diagnostic.json"
        )
        require(copied.is_file(), "practice test cannot identify its temporary copied source")
        copied.write_bytes(copied.read_bytes() + b"\n")
        with page.expect_response(lambda response: response.url == base + "/exports") as conflict:
            page.click("#feedback-export")
        require(conflict.value.status == 409, "changed practice source was exported")
        expect(page.locator("#feedback-status")).to_contain_text("重新读取")
        expect(page.locator("#feedback-preview-section")).to_be_hidden()
        expect(page.locator("#feedback-confirm")).not_to_be_checked()
        expect(page.locator("#feedback-export")).to_be_disabled()
        page.click("#feedback-practice-leave")
        expect(page.locator("#feedback-workspace")).to_be_hidden()
        require(
            not unexpected_writes,
            "practice wrote outside its own service: " + repr(unexpected_writes),
        )
        require(len(creations) == 1, "practice silently created an extra session")
        after = page.request.get(url + "/api/acceptance").json()
        require(after["pagination"]["total"] == 0, "practice created an acceptance ledger")
        require(after["ready_for_user_acceptance"] is False, "practice qualified a release")
        require(
            page.request.get(url + "/api/saved-run-evidence").json()["attempt_denominator"] == 0,
            "practice created an execution attempt",
        )
        return {
            "scope": "packaged_self_authored_feedback_practice_not_user_acceptance",
            "normal_empty_workspace_entry": True,
            "range_shown_before_explicit_start": True,
            "no_ledger_gate_or_execution_created": True,
            "actual_nickname_and_chat_pixels_redacted": True,
            "partial_text_and_omitted_assets_visible": True,
            "manifest_and_file_bytes_match_zip": True,
            "refresh_and_reload_restore_same_session_without_consent": True,
            "cross_mode_late_export_does_not_download": True,
            "changed_source_export_409_clears_confirmation": True,
            "feedback_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
            "ready_for_user_acceptance": False,
        }
    finally:
        page.remove_listener("request", record_write)


def verify_default(page: Page, url: str, screenshots: Path | None) -> dict[str, Any]:
    page.goto(url + "/#runs")
    with page.expect_response(
        lambda response: response.url == url + "/api/acceptance/current-environment"
    ) as loaded:
        page.locator("#player-environment summary").click()
    require(loaded.value.request.method == "GET", "environment check performed a write")
    card = loaded.value.json()
    expect(page.locator("#player-environment-status")).to_contain_text("0 个支持组合")
    expect(page.locator("#player-environment-runtime")).to_contain_text(
        card["observed"]["os"]["version"]
    )
    expect(page.locator("#player-environment-runtime")).to_contain_text(
        card["observed"]["os"]["machine"]
    )
    resources = card["resources"]
    for label, field in (
        ("系统逻辑处理器数", "logical_cpu_count"),
        ("系统物理内存总量", "physical_memory_total_bytes"),
        ("工作目录所在磁盘可用空间", "workspace_free_bytes"),
    ):
        row = page.locator("#player-environment-runtime > div").filter(has_text=label)
        reading = resources[field]
        if reading["value"] is None:
            expect(row).to_contain_text(
                "当前系统暂不支持读取"
                if reading["unavailable_reason"] == "unsupported_platform"
                else "未取得"
            )
        else:
            exact = (
                str(reading["value"])
                if field == "logical_cpu_count"
                else f"{int(reading['value']):,} 字节"
            )
            expect(row).to_contain_text(exact)
    expect(page.locator("#player-environment-runtime")).to_contain_text(
        resources["observed_at_utc"]
    )
    expect(page.locator("#player-environment-requirements li")).to_have_count(4)
    expect(page.locator("#player-environment-requirements li").first).to_contain_text(
        "发布计划尚未声明"
    )
    screenshot(page, screenshots, "current-host-before-task")
    endpoint = "**/api/acceptance/current-environment"
    page.route(
        endpoint, lambda route: route.fulfill(status=503, json={"detail": "设备信息读取失败"})
    )
    try:
        page.locator("#player-environment summary").click()
        page.locator("#player-environment summary").click()
        expect(page.locator("#player-environment-status")).to_contain_text("无法读取当前环境")
        expect(page.locator("#player-environment-facts")).to_be_hidden()
    finally:
        page.unroute(endpoint)
    page.goto(url + "/#acceptance")
    expect(page.locator("#acceptance-create")).to_be_enabled()
    expect(page.locator("#acceptance-user-plan > details")).to_have_count(15)
    expect(page.locator("#acceptance-developer-plan .acceptance-plan-item")).to_have_count(30)
    expect(page.locator("#acceptance-readiness")).to_have_text("统一验收尚未开放")
    open_details_for(page, "#acceptance-support-status")
    expect(page.locator("#acceptance-support-status")).to_have_text("本计划登记了 0 个支持组合")
    planned = page.locator("#acceptance-support-rows li")
    expect(planned).to_have_count(4)
    expect(planned.first).to_contain_text("规划 · 无影人规划组合 · 死亡之林Ⅰ、死亡之林Ⅱ")
    open_details_for(page, "#acceptance-model-measurement")
    expect(page.locator("#acceptance-model-measurement")).to_contain_text("锚点后主角匹配 0/48")
    expect(page.locator("#acceptance-model-measurement")).to_contain_text("25 帧")
    expect(page.locator("#acceptance-model-admission")).to_contain_text("尚未获准启用")
    open_details_for(page, "#acceptance-plan-sources")
    expect(page.locator("#acceptance-plan-sources")).to_contain_text("MASTER_SPEC.md")
    catalog = page.request.get(url + "/api/acceptance").json()
    require(catalog["pagination"]["total"] == 0, "reading the plan created a ledger")
    packaged_plan = (
        resource_files("maple_vision")
        .joinpath("resources", "acceptance", "user-acceptance-v1.json")
        .read_bytes()
    )
    plan_digest = hashlib.sha256(packaged_plan).hexdigest()
    require(catalog["plan_sha256"] == plan_digest, "catalog plan differs from packaged bytes")
    expect(page.locator("#acceptance-plan-sha")).to_have_text(plan_digest)
    expect(page.locator("#acceptance-plan-origin")).to_contain_text("当前随包")
    expect(page.locator("#acceptance-code-commit")).to_have_text("未记录")
    expect(page.locator("#owned-route-evidence-import")).to_be_disabled()
    open_details_for(page, "#owned-route-evidence-path")
    page.fill("#owned-route-evidence-path", "/not/imported/by-this-browser-check")
    expect(page.locator("#owned-route-evidence-import")).to_be_enabled()
    page.fill("#owned-route-evidence-path", "")
    screenshot(page, screenshots, "acceptance-complete-plan")
    page.click("#acceptance-create")
    expect(page.locator("#acceptance-steps > button")).to_have_count(15)
    expect(page.locator("#acceptance-choice")).to_be_enabled()
    expect(page.locator("#acceptance-submit")).to_be_disabled()
    expect(page.locator("#acceptance-history-count")).to_have_text("0")
    expect(page.locator("#acceptance-plan-origin")).to_contain_text("所选记录")
    expect(page.locator("#acceptance-plan-sha")).to_have_text(plan_digest)
    detail_json = page.locator("#acceptance-detail-json")
    open_details_for(page, "#acceptance-detail-json")
    detail = json.loads(detail_json.inner_text())
    capabilities = page.request.get(url + "/api/acceptance/ledgers/" + detail["ledger_id"]).json()[
        "submission"
    ]
    require(capabilities["can_record_user"] is False, "unqualified legacy verdict write enabled")
    require(
        capabilities["can_record_observation"] is True,
        "a truthful user observation was incorrectly gated on release qualification",
    )
    require(detail["ready_for_user_acceptance"] is False, "ordinary draft falsely ready")
    require(
        all(item["choice"] == "未执行" for item in detail["user_cases"]),
        "draft manufactured results",
    )
    require(
        detail["binding"]["release_configuration"]["release_id"] is None,
        "invented release identity",
    )
    require(
        detail["binding"]["environment"]["package"]["fingerprint_sha256"],
        "runtime identity missing",
    )
    screenshot(page, screenshots, "acceptance-unqualified-draft")
    return {
        "user_cases": 15,
        "developer_items": 30,
        "checked_current_host_from_task_page": True,
        "observed_host_resources": resources,
        "planned_support_and_recorded_model_result_viewed_without_ledger": True,
        "actual_user_cases_unexecuted": True,
        "unqualified_legacy_verdict_submission_disabled": True,
        "explicit_user_observation_available_without_release_claim": True,
    }


def submit_choice(page: Page, choice: str, note: str, revision: int) -> None:
    page.select_option("#acceptance-choice", label=choice)
    page.fill("#acceptance-note", note)
    expect(page.locator("#acceptance-evidence-fieldset")).to_be_hidden()
    expect(page.locator("#acceptance-submit")).to_be_disabled()
    page.check("#acceptance-confirm")
    expect(page.locator("#acceptance-submit")).to_be_enabled()
    with page.expect_response(
        lambda response: (
            response.url.endswith("/user-observations") and response.request.method == "POST"
        )
    ) as observed:
        page.click("#acceptance-submit")
    require(observed.value.status == 200, observed.value.text())
    body = observed.value.request.post_data_json
    require(body["schema_version"] == 2 and "evidence_ids" not in body, "wrong observation API")
    expect(page.locator("#acceptance-history-count")).to_have_text(str(revision))
    expect(page.locator("#acceptance-case-state")).to_have_text(
        choice if choice == "未执行" else "用户观察：" + choice
    )
    require(
        "success" not in (page.locator("#acceptance-case-state").get_attribute("class") or ""),
        "user observation was shown as verified success",
    )
    expect(page.locator("#acceptance-confirm")).not_to_be_checked()


def generate_case_preview(
    page: Page, case_base: str, expected_selections: list[dict[str, Any]]
) -> dict[str, Any]:
    with page.expect_response(
        lambda response: (
            response.url == case_base + "/previews" and response.request.method == "POST"
        )
    ) as generated:
        page.click("#feedback-generate")
    require(generated.value.status == 201, generated.value.text())
    body = generated.value.request.post_data_json
    require(
        set(body) == {"selections", "request_id", "expected_case_revision"},
        "case preview body mixed scopes",
    )
    require(
        len(body["request_id"]) == 32 and type(body["expected_case_revision"]) is int,
        "case request identity missing",
    )
    require(
        canonical_json(body["selections"]) == canonical_json(expected_selections),
        "case preview request differs from the explicitly intended source/field selection",
    )
    return generated.value.json()


def verify_case_observations(
    page: Page, url: str, root: Path, screenshots: Path | None
) -> dict[str, Any]:
    """Exercise actual UI observations in a temporary engineering workspace only."""
    page.goto(url + "/#acceptance")
    expect(page.locator("#acceptance-choice")).to_be_enabled()
    ledger_id = page.locator("#acceptance-select").input_value()
    base = url + "/api/acceptance/ledgers/" + ledger_id
    before = page.request.get(base).json()["ledger"]
    require(before["revision"] == 0, "case check did not begin from its unexecuted draft")
    for revision, choice in enumerate(("符合", "不符合", "无法判断", "未执行"), 1):
        submit_choice(page, choice, "", revision)
    observations = page.request.get(base).json()["ledger"]["history"]
    require(
        [item["status"] for item in observations]
        == ["reported_match", "reported_mismatch", "reported_unknown", "not_run"],
        "four empty-note observations lost their reported meaning",
    )
    require(
        all(item["kind"] == "user_observation" and item["note"] == "" for item in observations),
        "plain observations require a fabricated note or verdict",
    )
    expect(page.locator("#acceptance-case-association-status")).to_contain_text("尚未接入")
    page.locator('.acceptance-step[data-case-id="UA12"]').click()
    expect(page.locator("#acceptance-case-start")).to_be_enabled()
    expect(page.locator("#acceptance-case-session-select")).to_have_value("")
    with page.expect_response(
        lambda response: (
            response.url == base + "/case-sessions" and response.request.method == "POST"
        )
    ) as created:
        page.click("#acceptance-case-start")
    require(created.value.status == 201, created.value.text())
    case = created.value.json()
    case_id = case["case_session_id"]
    case_base = base + "/case-sessions/" + case_id
    require(
        case["ledger_id"] == ledger_id and case["case_id"] == "UA12",
        "case was attributed by latest page or record",
    )
    require(case["practice_id"] is None, "starting a case implicitly started a sample")
    expect(page).to_have_url(url + "/#feedback/case/" + ledger_id + "/" + case_id)
    expect(page.locator("#feedback-case-panel")).to_be_visible()
    expect(page.locator("#feedback-practice-show")).to_be_enabled()
    page.click("#feedback-practice-show")
    expect(page.locator("#feedback-practice-assets > li")).to_have_count(4)
    expect(page.locator("#feedback-practice-start")).to_be_enabled()
    with page.expect_response(
        lambda response: (
            response.url == case_base + "/feedback-practice" and response.request.method == "POST"
        )
    ) as started:
        page.click("#feedback-practice-start")
    require(started.value.status == 201, started.value.text())
    body = started.value.request.post_data_json
    require(
        set(body) == {"example_id", "confirmed", "request_id", "expected_case_revision"},
        "case sample start used an independent session route",
    )
    require(
        body["confirmed"] is True and body["expected_case_revision"] == case["revision"],
        "case start lacked explicit/current confirmation",
    )
    inventory = started.value.json()["result"]
    all_selections = expected_practice_selections(inventory)
    practice_id = inventory["practice_id"]
    expect(page.locator(".feedback-source-row input:checked")).to_have_count(4)
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    assets = {asset["asset_id"]: asset for asset in inventory["example"]["assets"]}
    sources = {item["source_id"]: item for item in inventory["sources"]}
    image_source = sources[assets["start-frame"]["source_id"]]
    page.locator(
        '.feedback-source-row[data-source-id="' + image_source["source_id"] + '"] button'
    ).click()
    expect(page.locator("#feedback-include")).to_be_enabled()
    expect(page.locator("#feedback-source-label")).to_have_text(image_source["local_label"])
    masks = [
        {"x": 80, "y": 132, "width": 137, "height": 20},
        {"x": 14, "y": 234, "width": 453, "height": 33},
    ]
    for mask in masks:
        for name, value in mask.items():
            page.fill("#feedback-mask-" + name, str(value))
        page.click("#feedback-mask-add")
    expect(page.locator("#feedback-mask-count")).to_contain_text("2 处遮挡")
    for asset_id in ("wait-frame", "events"):
        page.locator(
            '.feedback-source-row[data-source-id="' + assets[asset_id]["source_id"] + '"] input'
        ).uncheck()
    diagnostic = sources[assets["diagnostic"]["source_id"]]
    page.locator(
        '.feedback-source-row[data-source-id="' + diagnostic["source_id"] + '"] button'
    ).click()
    expect(page.locator("#feedback-source-label")).to_have_text(diagnostic["local_label"])
    expect(page.locator("#feedback-include")).to_be_enabled()
    fields = page.locator("#feedback-field-list .feedback-field-row input:not(:disabled)")
    for index in range(fields.count()):
        fields.nth(index).uncheck()
    detail = page.request.get(
        case_base
        + "/sources/"
        + diagnostic["source_id"]
        + "?expected_sha256="
        + diagnostic["sha256"]
    ).json()
    message = next(item for item in detail["fields"] if item["pointer"] == "/message")
    page.locator("#feedback-field-list .feedback-field-row").filter(
        has_text="第 " + str(message["line"]) + " 行 · " + message["label"]
    ).locator("input").check()
    partial_selections = expected_practice_selections(
        inventory,
        ("start-frame", "diagnostic"),
        masks=masks,
        json_fields={"diagnostic": [{"line": message["line"], "pointer": "/message"}]},
    )
    generated = generate_case_preview(page, case_base, partial_selections)
    preview = generated["result"]
    require(
        preview["manifest"]["context"]["practice_id"] == practice_id,
        "case preview belongs to another sample",
    )
    require(len(preview["files"]) == 2, "case preview silently included unselected assets")
    inspected = inspect_practice_preview(
        page, case_base, preview, inventory=inventory, selections=partial_selections
    )
    expect(page.locator("#feedback-case-status")).to_contain_text("不能证明浏览器已经保存")
    page.check("#feedback-confirm")
    with page.expect_download() as downloaded:
        with page.expect_response(
            lambda response: (
                response.url == case_base + "/exports" and response.request.method == "POST"
            )
        ) as exported:
            page.click("#feedback-export")
    require(exported.value.status == 201, exported.value.text())
    expect(page.locator("#feedback-status")).to_contain_text("反馈包已在本机生成")
    expect(page.locator("#feedback-status")).not_to_contain_text("尚未导出")
    expect(page.locator("#feedback-status")).to_contain_text("没有上传或发送")
    export_result = exported.value.json()["result"]
    require(
        url + export_result["download_url"] == case_base + "/exports/" + export_result["export_id"],
        "case download address escaped its ledger/session",
    )
    require(
        downloaded.value.url == url + export_result["download_url"],
        "browser did not use the actual case download address",
    )
    destination = root / "browser-case-feedback.zip"
    downloaded.value.save_as(destination)
    with zipfile.ZipFile(destination) as archive:
        require(
            set(archive.namelist()) == {"manifest.json", *inspected},
            "case ZIP includes unreviewed files",
        )
        require(
            archive.read("manifest.json") == (canonical_json(preview["manifest"]) + "\n").encode(),
            "case ZIP differs from the shown manifest",
        )
        for name, raw in inspected.items():
            require(archive.read(name) == raw, "case ZIP differs from inspected bytes")
            if name.endswith(".png"):
                with Image.open(io.BytesIO(raw)) as image:
                    require(
                        not image.info and image.getpixel((0, 0)) == (24, 62, 59),
                        "case PNG metadata or untouched pixels changed",
                    )
                    for mask in masks:
                        x, y, width, height = (mask[key] for key in ("x", "y", "width", "height"))
                        require(
                            set(image.crop((x, y, x + width, y + height)).getdata()) == {(0, 0, 0)},
                            "case masks are not actual opaque pixels",
                        )
    completed_case = page.request.get(case_base).json()
    require(
        completed_case["practice_id"] == practice_id
        and completed_case["revision"] > case["revision"],
        "case event chain did not advance",
    )
    require(
        any(
            item["action"] == "download" and item["state"] == "completed"
            for item in completed_case["operations"]
        ),
        "case ZIP response was not linked",
    )
    require(
        page.request.get(base).json()["ledger"]["revision"] == 4,
        "case software events wrote user outcomes",
    )
    screenshot(page, screenshots, "acceptance-case-preview-and-software-records")
    page.reload()
    expect(page).to_have_url(url + "/#feedback/case/" + ledger_id + "/" + case_id)
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    expect(page.locator(".feedback-source-row input:checked")).to_have_count(0)
    expect(page.locator("#feedback-confirm")).not_to_be_checked()
    page.click("#feedback-case-return")
    expect(page.locator("#acceptance-case-session-select")).to_have_value(case_id)
    expect(page.locator("#acceptance-choice")).to_be_enabled()
    open_details_for(page, "#acceptance-case-events")
    expect(page.locator("#acceptance-case-events")).to_contain_text("准备响应")
    submit_choice(page, "符合", "", 5)
    saved = page.request.get(base).json()["ledger"]
    last = saved["history"][-1]
    require(
        last["kind"] == "user_observation" and last["status"] == "reported_match",
        "linked observation became a verdict",
    )
    require(
        last["case_snapshot"]["case_session_id"] == case_id,
        "saved observation did not bind the explicit case",
    )
    require(saved["ready_for_user_acceptance"] is False, "case completion qualified a release")
    expect(page.locator("#acceptance-case-start")).to_be_enabled()
    with page.expect_response(
        lambda response: (
            response.url == base + "/case-sessions" and response.request.method == "POST"
        )
    ) as another:
        page.click("#acceptance-case-start")
    require(another.value.status == 201, another.value.text())
    other = another.value.json()
    other_id = other["case_session_id"]
    require(
        other_id != case_id and other["practice_id"] is None,
        "explicit new case reused another practice",
    )
    expect(page).to_have_url(url + "/#feedback/case/" + ledger_id + "/" + other_id)
    expect(page.locator("#feedback-workspace")).to_be_hidden()
    wrong_source = page.request.get(
        base
        + "/case-sessions/"
        + other_id
        + "/sources/"
        + image_source["source_id"]
        + "?expected_sha256="
        + image_source["sha256"]
    )
    require(wrong_source.status in (404, 409), "a different case read an unassociated source")
    other_ledger = page.request.post(url + "/api/acceptance/ledgers", data={}).json()["ledger"][
        "ledger_id"
    ]
    require(
        page.request.get(
            url + "/api/acceptance/ledgers/" + other_ledger + "/case-sessions/" + case_id
        ).status
        in (404, 409),
        "case could be resolved under another ledger",
    )

    page.goto(url + "/#feedback/case/" + ledger_id + "/" + case_id)
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    page.click("#feedback-practice-include-all")
    renewed = generate_case_preview(page, case_base, all_selections)["result"]
    inspect_practice_preview(
        page, case_base, renewed, inventory=inventory, selections=all_selections
    )
    page.check("#feedback-confirm")
    held: list[Route] = []
    late_downloads: list[str] = []

    def hold_export(route: Route) -> None:
        held.append(route)

    def record_download(download: Any) -> None:
        late_downloads.append(download.suggested_filename)

    pattern = "**/api/acceptance/ledgers/" + ledger_id + "/case-sessions/" + case_id + "/exports"
    page.route(pattern, hold_export, times=1)
    page.on("download", record_download)
    try:
        with page.expect_request(lambda request: request.url == case_base + "/exports"):
            page.click("#feedback-export")
        require(len(held) == 1, "case export was not held")
        page.click("#feedback-case-return")
        expect(page.locator("#acceptance-case-session-select")).to_be_enabled()
        page.select_option("#acceptance-case-session-select", other_id)
        expect(page.locator("#acceptance-case-open")).to_be_enabled()
        page.click("#acceptance-case-open")
        expect(page).to_have_url(url + "/#feedback/case/" + ledger_id + "/" + other_id)
        with page.expect_response(lambda response: response.url == case_base + "/exports") as late:
            held[0].continue_()
        require(late.value.status == 201, late.value.text())
        late.value.finished()
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => resolve()))")
        require(not late_downloads, "old case triggered a download under a new case")
        expect(page.locator("#feedback-preview-section")).to_be_hidden()
        expect(page.locator("#feedback-confirm")).not_to_be_checked()
    finally:
        page.unroute(pattern, hold_export)
        page.remove_listener("download", record_download)

    page.goto(url + "/#feedback/case/" + ledger_id + "/" + case_id)
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    page.click("#feedback-practice-include-all")
    concurrent = generate_case_preview(page, case_base, all_selections)
    inspect_practice_preview(
        page, case_base, concurrent["result"], inventory=inventory, selections=all_selections
    )
    page.check("#feedback-confirm")
    advanced = page.request.post(
        case_base + "/previews",
        data={
            "request_id": uuid4().hex,
            "expected_case_revision": concurrent["case_session"]["revision"],
            "selections": inventory["default_selections"],
        },
    )
    require(advanced.status == 201, advanced.text())
    with page.expect_response(
        lambda response: (
            response.url == case_base + "/exports" and response.request.method == "POST"
        )
    ) as stale:
        page.click("#feedback-export")
    require(stale.value.status == 409, "stale case confirmation was accepted")
    expect(page.locator("#feedback-preview-section")).to_be_hidden()
    expect(page.locator("#feedback-confirm")).not_to_be_checked()
    expect(page.locator("#feedback-status")).to_contain_text("重新读取")

    case_before_independent = [
        page.request.get(base + "/case-sessions/" + identity).json()
        for identity in (case_id, other_id)
    ]
    history_before_independent = page.request.get(base).json()["ledger"]
    page.click("#feedback-practice-leave")
    expect(page).to_have_url(url + "/#feedback")
    page.click("#feedback-practice-show")
    expect(page.locator("#feedback-practice-start")).to_be_enabled()
    with page.expect_response(
        lambda response: (
            response.url == url + "/api/feedback-practice/sessions"
            and response.request.method == "POST"
        )
    ) as independent:
        page.click("#feedback-practice-start")
    require(independent.value.status == 201, independent.value.text())
    independent_inventory = independent.value.json()
    independent_selections = expected_practice_selections(independent_inventory)
    independent_base = (
        url + "/api/feedback-practice/sessions/" + independent.value.json()["practice_id"]
    )
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    unlinked_preview = generate_practice_preview(page, independent_selections)
    unlinked_files = inspect_practice_preview(
        page,
        independent_base,
        unlinked_preview,
        inventory=independent_inventory,
        selections=independent_selections,
    )
    page.check("#feedback-confirm")
    with page.expect_download() as unlinked:
        page.click("#feedback-export")
    unlinked_destination = root / "browser-independent-after-case.zip"
    unlinked.value.save_as(unlinked_destination)
    with zipfile.ZipFile(unlinked_destination) as archive:
        require(
            len(archive.namelist()) == 5
            and set(archive.namelist()) == {"manifest.json", *unlinked_files},
            "complete independent practice ZIP did not contain both PNGs and both JSON outputs",
        )
        require(
            archive.read("manifest.json")
            == (canonical_json(unlinked_preview["manifest"]) + "\n").encode(),
            "complete independent practice ZIP changed its reviewed manifest",
        )
        for name, raw in unlinked_files.items():
            require(
                archive.read(name) == raw, "complete independent practice ZIP changed output bytes"
            )
    require(
        page.request.get(base).json()["ledger"] == history_before_independent,
        "independent practice changed ledger observations",
    )
    require(
        [
            page.request.get(base + "/case-sessions/" + identity).json()
            for identity in (case_id, other_id)
        ]
        == case_before_independent,
        "independent practice silently linked case events",
    )
    return {
        "scope": "temporary_engineering_user_observation_not_actual_user_acceptance",
        "empty_note_four_choices": True,
        "reported_status_separate_from_verified_verdict": True,
        "explicit_case_source_preview_export_chain": True,
        "actual_redacted_preview_zip_bytes_equal": True,
        "complete_four_asset_source_context_and_output_bytes_verified": True,
        "reload_preserves_identity_clears_consent": True,
        "cross_ledger_and_case_rejected": True,
        "late_case_export_not_downloaded": True,
        "stale_case_revision_409_clears_consent": True,
        "independent_practice_leaves_case_and_ledger_unchanged": True,
        "ready_for_user_acceptance": False,
    }


def verify_environment_case(
    page: Page, url: str, root: Path, screenshots: Path | None
) -> dict[str, Any]:
    """Record actual host facts only inside a disposable engineering case."""
    page.goto(url + "/#acceptance")
    expect(page.locator("#acceptance-create")).to_be_enabled()
    with page.expect_response(
        lambda response: (
            response.url == url + "/api/acceptance/ledgers" and response.request.method == "POST"
        )
    ) as created_ledger:
        page.click("#acceptance-create")
    require(created_ledger.value.status == 201, created_ledger.value.text())
    ledger_id = created_ledger.value.json()["ledger"]["ledger_id"]
    base = url + "/api/acceptance/ledgers/" + ledger_id
    expect(page.locator("#acceptance-select")).to_have_value(ledger_id)
    page.locator('.acceptance-step[data-case-id="UA02"]').click()
    expect(page.locator("#acceptance-case-start")).to_be_enabled()
    expect(page.locator("#acceptance-case-session-select")).to_have_value("")
    expect(page.locator("#acceptance-environment-capture")).to_be_disabled()
    environment_posts: list[dict[str, Any]] = []

    def observe(request: Request) -> None:
        if request.method == "POST" and request.url.endswith("/environment-snapshot"):
            environment_posts.append({"url": request.url, "body": request.post_data_json})

    page.on("request", observe)
    try:
        with page.expect_response(
            lambda response: (
                response.url == base + "/case-sessions" and response.request.method == "POST"
            )
        ) as created_case:
            page.click("#acceptance-case-start")
        require(created_case.value.status == 201, created_case.value.text())
        case = created_case.value.json()
        case_base = base + "/case-sessions/" + case["case_session_id"]
        require(
            case["case_id"] == "UA02"
            and case["adapter"] == "environment_snapshot_v1"
            and case["snapshot_id"] is None
            and case["operations"] == []
            and case["events"] == [],
            "environment case creation acquired producer data or mixed adapters",
        )
        expect(page).to_have_url(url + "/#acceptance")
        expect(page.locator("#acceptance-environment-capture")).to_be_enabled()
        expect(page.locator("#acceptance-case-open")).to_be_hidden()
        require(not environment_posts, "case creation implicitly captured an environment")
        before = page.request.get(base).json()["ledger"]
        with page.expect_response(
            lambda response: (
                response.url == case_base + "/environment-snapshot"
                and response.request.method == "POST"
            )
        ) as captured:
            page.click("#acceptance-environment-capture")
        require(captured.value.status == 201, captured.value.text())
        body = captured.value.request.post_data_json
        require(
            set(body) == {"request_id", "expected_case_revision", "confirmed"}
            and body["confirmed"] is True
            and body["expected_case_revision"] == case["revision"],
            "environment capture was not explicitly bound to the selected case",
        )
        result = captured.value.json()
        snapshot = result["result"]["snapshot"]
        require(
            result["case_session"]["association_status"] == "partial"
            and snapshot["case_binding"]["case_session_id"] == case["case_session_id"]
            and snapshot["case_binding"]["ledger_id"] == ledger_id
            and snapshot["scope"] == "workbench_host_environment_snapshot"
            and all(
                snapshot[key] is False
                for key in (
                    "live_compatibility_checked",
                    "is_execution_attempt",
                    "real_client_result",
                    "ready_for_user_acceptance",
                )
            ),
            "host snapshot overstated its partial scope or changed ownership",
        )
        fixed = (
            root
            / "acceptance"
            / "environment-snapshots"
            / "snapshots"
            / (result["result"]["snapshot_id"] + ".json")
        )
        raw = fixed.read_bytes()
        require(
            len(raw) == result["result"]["bytes"]
            and hashlib.sha256(raw).hexdigest() == result["result"]["snapshot_sha256"]
            and json.loads(raw) == snapshot,
            "browser snapshot differs from the actual retained producer bytes",
        )
        expect(page.locator("#acceptance-environment-facts")).to_be_visible()
        expect(page.locator("#acceptance-environment-capture")).to_be_disabled()
        expect(page.locator("#acceptance-choice")).to_have_value("未执行")
        expect(page.locator("#acceptance-environment-unverified")).to_contain_text("均未核验")
        environment_json = page.locator("#acceptance-environment-json")
        details_before_open = {
            "open": page.locator("details").filter(has=environment_json).get_attribute("open")
            is not None,
            "rendered_text_chars": len(environment_json.inner_text()),
            "dom_text_chars": len(environment_json.text_content() or ""),
        }
        open_details_for(page, "#acceptance-environment-json")
        require(
            json.loads(environment_json.inner_text()) == result["result"],
            "environment card replaced the stored data with current readings",
        )
        require(
            page.request.get(base).json()["ledger"] == before,
            "capturing a host snapshot silently wrote a user observation",
        )
        screenshot(page, screenshots, "acceptance-ua02-fixed-environment")
        if screenshots is not None:
            (screenshots / "acceptance-ua02-fixed-environment.json").write_bytes(raw)
        page.check("#acceptance-confirm")
        with page.expect_response(
            lambda response: (
                response.url == case_base + "/environment-snapshot"
                and response.request.method == "GET"
            )
        ) as refreshed:
            page.click("#acceptance-case-refresh")
        require(refreshed.value.json() == result, "history refresh changed fixed evidence")
        expect(page.locator("#acceptance-confirm")).not_to_be_checked()
        require(len(environment_posts) == 1, "history refresh dispatched another capture")
        page.reload()
        expect(page.locator("#acceptance-choice")).to_be_enabled()
        page.locator('.acceptance-step[data-case-id="UA02"]').click()
        expect(page.locator("#acceptance-case-start")).to_be_enabled()
        expect(page.locator("#acceptance-case-session-select")).to_have_value("")
        expect(page.locator("#acceptance-environment-facts")).to_be_hidden()
        with page.expect_response(
            lambda response: (
                response.url == case_base + "/environment-snapshot"
                and response.request.method == "GET"
            )
        ) as reopened:
            page.select_option("#acceptance-case-session-select", case["case_session_id"])
        require(reopened.value.json() == result, "explicit history selection changed the snapshot")
        expect(page.locator("#acceptance-environment-facts")).to_be_visible()
        open_details_for(page, "#acceptance-environment-json")
        require(
            json.loads(page.locator("#acceptance-environment-json").inner_text())
            == result["result"],
            "explicitly opened historical environment data differs from the original snapshot",
        )
        require(fixed.read_bytes() == raw, "history reads rewrote fixed snapshot bytes")
        require(len(environment_posts) == 1, "reloading selected or captured the latest case")
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#acceptance-environment-heading").scroll_into_view_if_needed()
        require(
            page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),
            "environment evidence card overflows the mobile viewport",
        )
        screenshot(page, screenshots, "acceptance-ua02-environment-mobile")
        page.set_viewport_size({"width": 1440, "height": 1000})
        submit_choice(page, "无法判断", "", before["revision"] + 1)
        observation = page.request.get(base).json()["ledger"]["history"][-1]
        require(
            observation["case_snapshot"]["case_session_id"] == case["case_session_id"]
            and observation["case_snapshot"]["association_status"] == "partial"
            and observation["note"] == "",
            "environment observation lost the selected partial snapshot or required a note",
        )
        expect(page.locator("#acceptance-case-start")).to_be_enabled()
        with page.expect_response(
            lambda response: (
                response.url == base + "/case-sessions" and response.request.method == "POST"
            )
        ) as second_case:
            page.click("#acceptance-case-start")
        require(second_case.value.status == 201, second_case.value.text())
        second = second_case.value.json()
        second_base = base + "/case-sessions/" + second["case_session_id"]
        expect(page.locator("#acceptance-environment-capture")).to_be_enabled()
        concurrent = page.request.post(
            second_base + "/environment-snapshot",
            data={
                "request_id": uuid4().hex,
                "expected_case_revision": second["revision"],
                "confirmed": True,
            },
        )
        require(concurrent.status == 201, concurrent.text())
        with page.expect_response(
            lambda response: (
                response.url == second_base + "/environment-snapshot"
                and response.request.method == "POST"
            )
        ) as stale:
            page.click("#acceptance-environment-capture")
        require(stale.value.status == 409, "stale environment confirmation was accepted")
        expect(page.locator("#acceptance-environment-status")).to_contain_text("重新读取")
        expect(page.locator("#acceptance-environment-capture")).to_be_disabled()
        expect(page.locator("#acceptance-confirm")).not_to_be_checked()
        require(len(environment_posts) == 2, "stale capture automatically retried")
        with page.expect_response(
            lambda response: (
                response.url == second_base + "/environment-snapshot"
                and response.request.method == "GET"
            )
        ) as recovered:
            page.click("#acceptance-refresh")
        require(recovered.value.json() == concurrent.json(), "reread invented new environment data")
        expect(page.locator("#acceptance-environment-facts")).to_be_visible()
        expect(page.locator("#acceptance-environment-capture")).to_be_disabled()
        require(fixed.read_bytes() == raw, "a new case changed the first fixed snapshot")
        require(len(environment_posts) == 2, "conflict recovery resampled the environment")
        return {
            "scope": "temporary_engineering_actual_host_snapshot_not_user_acceptance",
            "case_creation_without_capture_or_latest_selection": True,
            "explicit_capture_bound_to_case_and_actual_saved_bytes": True,
            "history_get_refresh_and_reload_preserve_snapshot": True,
            "details_before_first_open": details_before_open,
            "fixed_data_visible_after_actual_summary_click_and_history_reopen": True,
            "unknown_support_and_partial_association_retained": True,
            "empty_note_observation_binds_selected_case": True,
            "actual_concurrent_capture_then_stale_ui_409": True,
            "stale_confirmation_cleared_and_reread_does_not_capture": True,
            "mobile_width": 390,
            "horizontal_overflow": False,
            "snapshot_sha256": result["result"]["snapshot_sha256"],
            "snapshot_bytes": len(raw),
            "snapshot": snapshot,
            "ready_for_user_acceptance": False,
        }
    finally:
        page.remove_listener("request", observe)


def verify_legacy_qualified_user_api(page: Page, url: str, root: Path) -> dict[str, Any]:
    """Keep the legacy qualified-v1 contract as a separate authored HTTP check."""
    ledger_id = json.loads((root / "fixture.json").read_bytes())["ledger_id"]
    base = url + "/api/acceptance/ledgers/" + ledger_id
    before = page.request.get(base).json()
    require(
        before["submission"]["can_record_user"] is True, "authored legacy qualifier fixture missing"
    )
    old_history = before["ledger"]["history"]
    revision = before["ledger"]["revision"]
    evidence = [item["id"] for item in before["submission"]["evidence"] if item["available"]]
    for choice, status in (
        ("不符合", "failed"),
        ("无法判断", "unknown"),
        ("符合", "passed"),
        ("未执行", "not_run"),
    ):
        response = page.request.post(
            base + "/user-results",
            data={
                "case_id": "UA04",
                "choice": choice,
                "user_confirmed": True,
                "expected_revision": revision,
                "note": "Authored legacy API fixture, not actual user acceptance"
                if choice in ("不符合", "无法判断")
                else "",
                "evidence_ids": evidence[:1] if choice == "符合" else [],
            },
        )
        require(response.status == 200, response.text())
        ledger = response.json()["ledger"]
        require(
            ledger["history"][-1]["kind"] == "user" and ledger["history"][-1]["status"] == status,
            "legacy user record was silently rewritten as a v2 observation",
        )
        revision += 1
    require(
        ledger["history"][: len(old_history)] == old_history, "legacy writes changed prior entries"
    )
    require(
        ledger["ready_for_user_acceptance"] is False, "legacy authored records qualified a release"
    )
    return {
        "scope": "authored_qualified_legacy_api_only",
        "four_v1_choices_retained": True,
        "prior_raw_history_unchanged": True,
        "ready_for_user_acceptance": False,
    }


def verify_authored(page: Page, url: str, root: Path, screenshots: Path | None) -> dict[str, Any]:
    fixture = json.loads((root / "fixture.json").read_bytes())
    identity = fixture["ledger_id"]
    page.goto(url + "/#acceptance")
    expect(page.locator("#acceptance-choice")).to_be_enabled()
    expect(page.locator("#acceptance-history-count")).to_have_text("1")
    for revision, (choice, note) in enumerate(
        [
            ("不符合", "自制浏览器演练：保留原失败"),
            ("无法判断", "自制演练：证据尚不足"),
            ("符合", ""),
            ("未执行", ""),
        ],
        2,
    ):
        submit_choice(page, choice, note, revision)
    expect(page.locator("#acceptance-history")).to_contain_text("自制浏览器演练：保留原失败")
    page.reload()
    expect(page.locator("#acceptance-history-count")).to_have_text("5")
    base = url + "/api/acceptance/ledgers/" + identity
    response = page.request.post(
        base + "/user-results",
        data={
            "case_id": "UA02",
            "choice": "无法判断",
            "user_confirmed": True,
            "expected_revision": 5,
            "note": "Authored second client concurrency check",
            "evidence_ids": [],
        },
    )
    require(
        response.status == 200, "second client could not append authored record: " + response.text()
    )
    page.check("#acceptance-confirm")
    page.click("#acceptance-submit")
    expect(page.locator("#acceptance-record-status")).to_contain_text("未被自动重试")
    expect(page.locator("#acceptance-submit")).to_be_disabled()
    require(
        page.request.get(base).json()["ledger"]["revision"] == 6,
        "conflicting UI submit was retried",
    )
    page.click("#acceptance-refresh")
    expect(page.locator("#acceptance-history-count")).to_have_text("6")
    screenshot(page, screenshots, "acceptance-authored-history")
    with page.expect_download() as pending:
        page.click("#acceptance-export")
    download = pending.value
    export_path = root / "browser-acceptance-export.json"
    download.save_as(export_path)
    exported = json.loads(export_path.read_bytes())
    require(
        exported["ledger"]["revision"] == 6 if "ledger" in exported else exported["revision"] == 6,
        "downloaded record revision differs",
    )
    page.click('[data-view="feedback"]')
    expect(page.locator(".feedback-source-row")).to_have_count(3)
    expect(page.locator("#feedback-generate")).to_be_disabled()
    require(
        page.locator(".feedback-source-row input:checked").count() == 0,
        "feedback opt-in was not empty",
    )
    sources = page.request.get(base + "/feedback").json()["sources"]
    by_kind = {item["kind"]: item for item in sources}
    for kind in ("png", "text", "json"):
        source = by_kind[kind]
        row = page.locator('.feedback-source-row[data-source-id="' + source["source_id"] + '"]')
        row.locator("button").click()
        expect(page.locator("#feedback-source-label")).to_have_text(source["local_label"])
        expect(page.locator("#feedback-include")).to_be_enabled()
        page.check("#feedback-include")
        if kind == "png":
            for name, value in (("x", 24), ("y", 24), ("width", 96), ("height", 24)):
                page.fill("#feedback-mask-" + name, str(value))
            page.click("#feedback-mask-add")
            expect(page.locator("#feedback-mask-count")).to_contain_text("1 处遮挡")
        else:
            rows = page.locator("#feedback-field-list .feedback-field-row")
            require(
                rows.locator("input:disabled").count() >= 1, "credential field/line not protected"
            )
            enabled = rows.locator("input:not(:disabled)")
            for index in range(enabled.count()):
                enabled.nth(index).check()
            if kind == "text":
                page.fill("#feedback-literals", "PRIVATE-NICK")
    with page.expect_response(
        lambda response: (
            response.url.endswith("/feedback/previews") and response.request.method == "POST"
        )
    ) as pending_preview:
        page.click("#feedback-generate")
    preview_response = pending_preview.value
    require(preview_response.status == 201, "preview failed: " + preview_response.text())
    preview = preview_response.json()
    expect(page.locator(".feedback-preview-file")).to_have_count(3)
    expect(page.locator("#feedback-confirm")).to_be_disabled()
    preview_bytes = {}
    for file in preview["files"]:
        page.locator('.feedback-preview-file[data-file-id="' + file["file_id"] + '"]').click()
        expect(page.locator("#feedback-preview-file-status")).to_contain_text(
            file["archive_path"] + " · " + str(file["bytes"]) + " 字节 · 与将要打包的文件一致"
        )
        response = page.request.get(
            base + "/feedback/previews/" + preview["preview_id"] + "/files/" + file["file_id"]
        )
        require(response.status == 200, "actual preview bytes unavailable")
        preview_bytes[file["archive_path"]] = response.body()
        if file["media_type"] == "image/png":
            expect(page.locator("#feedback-preview-image")).to_be_visible()
            page.locator("#feedback-preview-image").evaluate("image => image.decode()")
            screenshot(page, screenshots, "feedback-redacted-image")
    expect(page.locator("#feedback-confirm")).to_be_enabled()
    expect(page.locator("#feedback-export")).to_be_disabled()
    page.check("#feedback-confirm")
    screenshot(page, screenshots, "feedback-reviewed-preview")
    with page.expect_download() as pending_zip:
        page.click("#feedback-export")
    zip_path = root / "browser-feedback.zip"
    pending_zip.value.save_as(zip_path)
    with zipfile.ZipFile(zip_path) as archive:
        require(len(archive.namelist()) == 4, "unexpected original/thumbnail exported")
        for name, raw in preview_bytes.items():
            require(archive.read(name) == raw, "ZIP bytes differ from inspected preview")
        all_bytes = b"\n".join(archive.read(name) for name in archive.namelist())
        require(
            not any(
                secret in all_bytes
                for secret in (
                    b"PRIVATE-NICK",
                    b"SECRET-TOKEN",
                    b"SECRET-PASSWORD",
                    b"private-nickname-screen",
                )
            ),
            "private text or source name leaked",
        )
        image_name = next(name for name in archive.namelist() if name.endswith(".png"))
        with Image.open(io.BytesIO(archive.read(image_name))) as redacted:
            require(not redacted.info, "PNG metadata retained")
            require(
                set(redacted.crop((24, 24, 120, 48)).getdata()) == {(0, 0, 0)},
                "mask is not actual opaque pixels",
            )
            require(redacted.getpixel((0, 0)) == (25, 68, 96), "unselected pixels changed")
    require(page.request.get(base).json()["ledger"]["revision"] == 6, "feedback wrote user results")
    # A fresh preview cannot be exported against a concurrently appended history.
    with page.expect_response(
        lambda response: (
            response.url.endswith("/feedback/previews") and response.request.method == "POST"
        )
    ) as second_preview:
        page.click("#feedback-generate")
    updated = second_preview.value.json()
    for file in updated["files"]:
        page.locator('.feedback-preview-file[data-file-id="' + file["file_id"] + '"]').click()
        expect(page.locator("#feedback-preview-file-status")).to_contain_text(
            file["archive_path"] + " · " + str(file["bytes"]) + " 字节 · 与将要打包的文件一致"
        )
    response = page.request.post(
        base + "/user-results",
        data={
            "case_id": "UA03",
            "choice": "无法判断",
            "user_confirmed": True,
            "expected_revision": 6,
            "note": "Authored ledger drift during feedback review",
            "evidence_ids": [],
        },
    )
    require(response.status == 200, "could not create authored feedback conflict")
    page.check("#feedback-confirm")
    with page.expect_response(
        lambda response: (
            response.url.endswith("/feedback/exports") and response.request.method == "POST"
        )
    ) as conflict:
        page.click("#feedback-export")
    require(conflict.value.status == 409, "stale feedback exported")
    expect(page.locator("#feedback-status")).to_contain_text("重新读取")
    expect(page.locator("#feedback-export")).to_be_disabled()
    page.click("#feedback-refresh")
    expect(page.locator("#feedback-status")).to_contain_text(
        "已读取 3 份已有素材，尚未加入任何内容"
    )
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    expect(page.locator("#feedback-generate")).to_be_disabled()
    require(
        page.locator(".feedback-source-row input:checked").count() == 0,
        "refresh retained stale consent",
    )
    return {
        "scope": "authored_browser_fixture_not_actual_user_acceptance",
        "four_choices_persisted": True,
        "failure_history_retained": True,
        "record_conflict_409_without_retry": True,
        "feedback_requires_explicit_review": True,
        "exported_files_match_inspected_bytes": True,
        "pixel_mask_and_metadata_removal": True,
        "credential_and_private_text_excluded": True,
        "feedback_revision_conflict_409": True,
        "record_sha256": hashlib.sha256(export_path.read_bytes()).hexdigest(),
        "feedback_sha256": hashlib.sha256(zip_path.read_bytes()).hexdigest(),
        "ready_for_user_acceptance": False,
    }


def project_saved_attempt(
    page: Page,
    *,
    attempt_id: str,
    scope: str,
    frame: int,
    missing: int,
    expected_count: int,
) -> dict[str, Any]:
    page.select_option("#feedback-saved-run-select", value=attempt_id)
    expect(page.locator("#feedback-saved-run-scope")).to_contain_text(scope)
    expect(page.locator("#feedback-saved-run-scope")).to_contain_text("非真实客户端结果")
    page.fill("#feedback-trace-offset", "0")
    page.fill("#feedback-trace-limit", "2")
    page.fill("#feedback-frame-sequences", f"{frame},{missing}")
    held: list[Route] = []

    def hold_projection(route: Route) -> None:
        held.append(route)

    pattern = "**/feedback/saved-run-projections"
    page.route(pattern, hold_projection, times=1)
    try:
        with page.expect_request(
            lambda request: (
                request.url.endswith("/feedback/saved-run-projections") and request.method == "POST"
            )
        ) as submitted:
            page.click("#feedback-create-run-projection")
        require(
            submitted.value.post_data_json["frame_sequences"] == [frame, missing],
            "projection changed the explicitly selected screenshots",
        )
        for selector in (
            "#feedback-saved-run-select",
            "#feedback-trace-offset",
            "#feedback-trace-limit",
            "#feedback-frame-sequences",
            "#feedback-create-run-projection",
        ):
            expect(page.locator(selector)).to_be_disabled()
        expect(page.locator("#feedback-export")).to_be_disabled()
        expect(page.locator("#feedback-confirm")).not_to_be_checked()
        require(len(held) == 1, "projection request was not held for the pending-state check")
        with page.expect_response(
            lambda response: (
                response.url.endswith("/feedback/saved-run-projections")
                and response.request.method == "POST"
            )
        ) as response:
            held[0].continue_()
        require(response.value.status == 201, "projection failed: " + response.value.text())
        receipt = response.value.json()
    finally:
        page.unroute(pattern, hold_projection)
    require(receipt["attempt_id"] == attempt_id, "projection belongs to a different attempt")
    require(receipt["ready_for_user_acceptance"] is False, "projection claims user readiness")
    require(
        receipt["screenshots"][0]["sequence"] == frame
        and receipt["screenshots"][0]["available"] is True,
        "the exact saved screenshot was not projected",
    )
    require(
        receipt["screenshots"][1]
        == {"sequence": missing, "available": False, "reason": "not_saved"},
        "missing screenshot was hidden or substituted",
    )
    expect(page.locator("#feedback-projection-count")).to_have_text(str(expected_count))
    entry = page.locator('[data-projection-id="' + receipt["projection_id"] + '"]')
    expect(entry).to_be_visible()
    expect(entry).to_contain_text(scope)
    expect(entry.locator('[data-frame-sequence="' + str(frame) + '"]')).to_contain_text("已保存")
    expect(entry.locator('[data-frame-sequence="' + str(missing) + '"]')).to_contain_text(
        "原任务未保存（not_saved）"
    )
    expect(entry).to_contain_text("未使用邻帧替代")
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    require(
        page.locator(".feedback-source-row input:checked").count() == 0,
        "adding a projection silently opted sources into feedback",
    )
    return receipt


def verify_saved_producers(
    page: Page, url: str, root: Path, screenshots: Path | None
) -> dict[str, Any]:
    """Exercise UI import and feedback using two actual, explicitly synthetic producers."""
    fixture = json.loads((root / "fixture.json").read_bytes())
    identity = fixture["ledger_id"]
    base = url + "/api/acceptance/ledgers/" + identity
    before = page.request.get(base).json()["ledger"]
    page.goto(url + "/#acceptance")
    expect(page.locator("#acceptance-history-count")).to_have_text(str(before["revision"]))
    expect(page.locator("#acceptance-readiness")).to_have_text("统一验收尚未开放")
    open_details_for(page, "#owned-route-evidence-path")
    page.fill("#owned-route-evidence-path", fixture["owned_route_path"])
    with page.expect_response(
        lambda response: (
            response.url.endswith("/owned-route-evidence/import")
            and response.request.method == "POST"
        )
    ) as imported_response:
        page.click("#owned-route-evidence-import")
    require(imported_response.value.status == 201, imported_response.value.text())
    imported = imported_response.value.json()
    require(imported["attempt_id"] == fixture["owned_attempt_id"], "UI imported another attempt")
    require(imported["receipt"]["producer"]["real_client_result"] is False, "wrong source scope")
    require(
        all(value == 0 for value in imported["receipt"]["operations_performed"].values()),
        "passive import claims an execution operation",
    )
    expect(page.locator("#owned-route-evidence-status")).to_contain_text("已登记")
    expect(page.locator("#acceptance-refresh")).to_be_enabled()
    open_details_for(page, "#acceptance-saved-run-list")
    expect(page.locator("#acceptance-saved-run-list")).to_contain_text("离线工作台（合成）")
    expect(page.locator("#acceptance-saved-run-list")).to_contain_text("项目自有路线（合成）")
    page.click('[data-view="feedback"]')
    expect(page.locator("#feedback-saved-run-select option")).to_have_count(2)
    expect(page.locator("#feedback-saved-run-select")).to_contain_text("离线工作台（合成）")
    expect(page.locator("#feedback-saved-run-select")).to_contain_text("项目自有路线（合成）")
    expect(page.locator("#feedback-refresh")).to_be_enabled()

    sent: list[str] = []

    def record_projection_request(request: Request) -> None:
        if request.url.endswith("/feedback/saved-run-projections") and request.method == "POST":
            sent.append(request.post_data or "")

    page.on("request", record_projection_request)
    try:
        page.fill("#feedback-frame-sequences", "1,")
        page.click("#feedback-create-run-projection")
        expect(page.locator("#feedback-run-projection-status")).to_contain_text("不能留空项")
        require(not sent, "a blank screenshot item was silently submitted as frame zero")
    finally:
        page.remove_listener("request", record_projection_request)

    offline = project_saved_attempt(
        page,
        attempt_id=fixture["offline_attempt_id"],
        scope="project_owned_synthetic_fixture",
        frame=fixture["offline_frame_sequence"],
        missing=fixture["missing_frame_sequence"],
        expected_count=1,
    )
    require(offline["schema_version"] == 1, "legacy offline projection schema changed")
    owned = project_saved_attempt(
        page,
        attempt_id=fixture["owned_attempt_id"],
        scope="project_owned_live_synthetic_route",
        frame=fixture["owned_frame_sequence"],
        missing=fixture["missing_frame_sequence"],
        expected_count=2,
    )
    require(owned["schema_version"] == 2, "owned producer identity was not captured")
    require(fixture["owned_frame_sequence"] % 8 != 0, "owned fixture reused offline sampling")
    page.click("#feedback-refresh")
    expect(page.locator("#feedback-projection-count")).to_have_text("2")
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    owned_entry = page.locator('[data-projection-id="' + owned["projection_id"] + '"]')
    expect(owned_entry).to_contain_text("原任务未保存（not_saved）")
    screenshot(page, screenshots, "feedback-two-producers-and-missing-screenshot")

    # Full page reload drops unsaved drafts; reopening the ledger restores saved summaries.
    page.reload()
    page.click("#feedback-choose-ledger")
    expect(page.locator("#acceptance-history-count")).to_have_text(str(before["revision"]))
    page.click('[data-view="feedback"]')
    expect(page.locator("#feedback-projection-count")).to_have_text("2")
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    expect(owned_entry).to_contain_text("截图 999999：原任务未保存（not_saved）")

    inventory = page.request.get(base + "/feedback").json()
    prefix = f"saved-run-projections/{identity}/{owned['projection_id']}/"
    projected_sources = {
        item["source_path"].removeprefix(prefix): item
        for item in inventory["sources"]
        if item["source_path"].startswith(prefix)
    }
    frame_name = f"frame-{fixture['owned_frame_sequence']:06d}.png"
    require(frame_name in projected_sources, "exact owned screenshot is not available")
    require("frame-999999.png" not in projected_sources, "a missing screenshot was fabricated")
    for filename in (frame_name, "projection.json"):
        source = projected_sources[filename]
        row = page.locator('.feedback-source-row[data-source-id="' + source["source_id"] + '"]')
        row.locator("button").click()
        expect(page.locator("#feedback-source-label")).to_have_text(source["local_label"])
        expect(page.locator("#feedback-include")).to_be_enabled()
        page.check("#feedback-include")
        if filename.endswith(".png"):
            for name, value in (("x", 0), ("y", 0), ("width", 8), ("height", 8)):
                page.fill("#feedback-mask-" + name, str(value))
            page.click("#feedback-mask-add")
            expect(page.locator("#feedback-mask-count")).to_contain_text("1 处遮挡")
        else:
            reason = page.locator("#feedback-field-list .feedback-field-row").filter(
                has_text="not_saved"
            )
            expect(reason).to_have_count(1)
            reason.locator("input").check()
    with page.expect_response(
        lambda response: (
            response.url.endswith("/feedback/previews") and response.request.method == "POST"
        )
    ) as generated:
        page.click("#feedback-generate")
    require(
        generated.value.status == 201, "owned projection preview failed: " + generated.value.text()
    )
    preview = generated.value.json()
    require(
        preview["context"]["saved_run_projection_ids"] == [owned["projection_id"]],
        "preview context did not bind the selected owned projection",
    )
    require(preview["ready_for_user_acceptance"] is False, "preview claims user readiness")
    expect(page.locator(".feedback-preview-file")).to_have_count(2)
    expect(page.locator("#feedback-confirm")).to_be_disabled()
    inspected = {}
    for file in preview["files"]:
        page.locator('.feedback-preview-file[data-file-id="' + file["file_id"] + '"]').click()
        expect(page.locator("#feedback-preview-file-status")).to_contain_text(
            file["archive_path"] + " · " + str(file["bytes"]) + " 字节 · 与将要打包的文件一致"
        )
        response = page.request.get(
            base + "/feedback/previews/" + preview["preview_id"] + "/files/" + file["file_id"]
        )
        require(response.status == 200, "owned projection preview bytes unavailable")
        inspected[file["archive_path"]] = response.body()
        if file["media_type"] != "image/png":
            expect(page.locator("#feedback-preview-text")).to_contain_text("not_saved")
    expect(page.locator("#feedback-confirm")).to_be_enabled()
    expect(page.locator("#feedback-export")).to_be_disabled()
    page.check("#feedback-confirm")
    screenshot(page, screenshots, "feedback-owned-projection-reviewed-preview")
    with page.expect_download() as download:
        page.click("#feedback-export")
    destination = root / "browser-owned-projection-feedback.zip"
    download.value.save_as(destination)
    with zipfile.ZipFile(destination) as archive:
        require(len(archive.namelist()) == 3, "owned feedback included unreviewed source files")
        for name, raw in inspected.items():
            require(archive.read(name) == raw, "owned ZIP differs from reviewed output")
        png = next(name for name in inspected if name.endswith(".png"))
        with Image.open(io.BytesIO(archive.read(png))) as masked:
            require(
                set(masked.crop((0, 0, 8, 8)).getdata()) == {(0, 0, 0)}, "owned mask not applied"
            )
            source_image = Path(fixture["owned_route_path"]) / "frames/000001.png"
            with Image.open(source_image) as original:
                require(
                    masked.getpixel((10, 10)) == original.convert("RGB").getpixel((10, 10)),
                    "owned preview substituted another frame",
                )
    after = page.request.get(base).json()["ledger"]
    require(after["revision"] == before["revision"], "saved evidence changed acceptance history")
    require(after["user_cases"] == before["user_cases"], "saved evidence wrote user outcomes")
    require(after["ready_for_user_acceptance"] is False, "saved evidence claims user readiness")
    require(
        page.request.get(url + "/api/saved-run-evidence").json()["attempt_denominator"] == 2,
        "viewing, projecting or exporting created an extra task attempt",
    )
    return {
        "scope": fixture["producer_fixture_scope"],
        "actual_ui_owned_import": True,
        "two_producer_scopes_visible": True,
        "blank_frame_token_rejected": True,
        "parameters_frozen_while_pending": True,
        "exact_owned_noninterval_frame": True,
        "missing_frame_explicit_after_refresh_and_reload": True,
        "reviewed_owned_feedback_bytes_match_zip": True,
        "acceptance_history_unchanged": True,
        "projection_ids": [offline["projection_id"], owned["projection_id"]],
        "feedback_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        "ready_for_user_acceptance": False,
    }


def project_recording_frames(
    page: Page,
    *,
    session_id: str,
    revision: int,
    start: int,
    count: int,
    expected_count: int,
) -> dict[str, Any]:
    page.select_option("#feedback-recording-select", value=session_id)
    page.fill("#feedback-recording-start", str(start))
    page.fill("#feedback-recording-count", str(count))
    held: list[Route] = []

    def hold_projection(route: Route) -> None:
        held.append(route)

    pattern = "**/feedback/recording-projections"
    page.route(pattern, hold_projection, times=1)
    try:
        with page.expect_request(
            lambda request: (
                request.url.endswith("/feedback/recording-projections") and request.method == "POST"
            )
        ) as submitted:
            page.click("#feedback-recording-create")
        require(
            submitted.value.post_data_json
            == {
                "session_id": session_id,
                "expected_revision": revision,
                "start_sequence": start,
                "frame_count": count,
            },
            "recording projection changed the selected session or bounded interval",
        )
        for selector in (
            "#feedback-recording-select",
            "#feedback-recording-start",
            "#feedback-recording-count",
            "#feedback-recording-create",
            "#feedback-create-run-projection",
        ):
            expect(page.locator(selector)).to_be_disabled()
        expect(page.locator("#feedback-recording-status")).to_contain_text(
            f"会话内第 {start}–{start + count} 帧"
        )
        expect(page.locator("#feedback-preview-section")).to_be_hidden()
        expect(page.locator("#feedback-confirm")).not_to_be_checked()
        expect(page.locator("#feedback-export")).to_be_disabled()
        require(len(held) == 1, "recording projection pending state was not held")
        with page.expect_response(
            lambda response: (
                response.url.endswith("/feedback/recording-projections")
                and response.request.method == "POST"
            )
        ) as response:
            held[0].continue_()
        require(
            response.value.status == 201, "recording projection failed: " + response.value.text()
        )
        receipt = response.value.json()
    finally:
        page.unroute(pattern, hold_projection)
    require(receipt["ledger_revision"] == revision, "recording bound to another ledger revision")
    require(receipt["ready_for_user_acceptance"] is False, "recording falsely qualified release")
    capture = receipt["capture"]
    require(capture["session_id"] == session_id, "another recording session was captured")
    require(
        capture["selected_range"] == {"start": start, "end_exclusive": start + count},
        "captured range differs from the explicit request",
    )
    require(capture["selected_frame_count"] == count, "recording projection frame count differs")
    require(capture["is_execution_attempt"] is False, "recording is mislabeled as an attempt")
    require(
        all(value == 0 for value in capture["operations_performed"].values()),
        "saved frame projection performed execution, decoding or inference",
    )
    expect(page.locator("#feedback-recording-projection-count")).to_have_text(str(expected_count))
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    entry = page.locator('[data-recording-projection-id="' + receipt["projection_id"] + '"]')
    expect(entry).to_be_visible()
    expect(entry.locator("tbody tr")).to_have_count(count)
    require(
        page.locator(".feedback-source-row input:checked").count() == 0,
        "recording projection automatically opted frames into feedback",
    )
    return receipt


def verify_recording_feedback(
    page: Page, url: str, root: Path, screenshots: Path | None
) -> dict[str, Any]:
    """Use saved authored frames, exact string timing and actual transformed export bytes."""
    fixture = json.loads((root / "fixture.json").read_bytes())
    identity = fixture["ledger_id"]
    base = url + "/api/acceptance/ledgers/" + identity
    before = page.request.get(base).json()["ledger"]
    denominator = page.request.get(url + "/api/saved-run-evidence").json()["attempt_denominator"]
    exact_session = fixture["recording_exact_session_id"]
    nominal_session = fixture["recording_nominal_session_id"]
    expected_frames = fixture["recording_exact_frames"]
    expect(page.locator("#feedback-recording-select option")).to_have_count(2)
    page.select_option("#feedback-recording-select", value=nominal_session)
    expect(page.locator("#feedback-recording-scope")).to_contain_text("nominal_fps_only")
    expect(page.locator("#feedback-recording-scope")).to_contain_text("没有原始 PTS")
    page.select_option("#feedback-recording-select", value=exact_session)
    expect(page.locator("#feedback-recording-scope")).to_contain_text("source_pts")
    expect(page.locator("#feedback-recording-scope")).to_contain_text("1/1000000 秒/刻度")
    expect(page.locator("#feedback-recording-scope")).to_contain_text("9007199254740992")
    expect(page.locator("#feedback-recording-scope")).to_contain_text("不是本软件执行任务的结果")

    sent: list[str] = []

    def record_projection_request(request: Request) -> None:
        if request.url.endswith("/feedback/recording-projections") and request.method == "POST":
            sent.append(request.post_data or "")

    page.on("request", record_projection_request)
    try:
        for start, count in (("", "1"), ("0", "17"), ("3", "2")):
            page.fill("#feedback-recording-start", start)
            page.fill("#feedback-recording-count", count)
            page.click("#feedback-recording-create")
            expect(page.locator("#feedback-recording-status")).to_contain_text("连续 1–16 帧")
        require(not sent, "an invalid recording range reached the server")
    finally:
        page.remove_listener("request", record_projection_request)

    exact_receipt = project_recording_frames(
        page,
        session_id=exact_session,
        revision=before["revision"],
        start=1,
        count=3,
        expected_count=1,
    )
    exact_capture = exact_receipt["capture"]
    require(
        exact_capture["timing"]["session_origin"] == expected_frames[0],
        "selection rebased or rounded the original session timing origin",
    )
    for frame, expected in zip(exact_capture["frames"], expected_frames[1:], strict=True):
        require(
            all(frame[key] == value for key, value in expected.items()),
            "captured decimal frame/PTS/ms data differs from the authored normalized source",
        )
    require(
        exact_capture["frames"][0]["timestamp_ms"]
        == exact_capture["frames"][1]["timestamp_ms"]
        == "0"
        and exact_capture["frames"][0]["pts"] != exact_capture["frames"][1]["pts"],
        "fixture did not exercise distinct source PTS sharing one millisecond display",
    )
    exact_entry = page.locator(
        '[data-recording-projection-id="' + exact_receipt["projection_id"] + '"]'
    )
    for expected in expected_frames[1:]:
        row = exact_entry.locator('tbody tr[data-sequence="' + str(expected["sequence"]) + '"]')
        expect(row.locator("td").nth(1)).to_have_text(expected["source_frame_index"])
        expect(row.locator("td").nth(2)).to_have_text(expected["pts"])
        expect(row.locator("td").nth(3)).to_have_text(expected["timestamp_ms"])
    page.click("#feedback-refresh")
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    expect(page.locator("#feedback-recording-projection-count")).to_have_text("1")
    expect(exact_entry).to_contain_text(expected_frames[1]["source_frame_index"])
    page.reload()
    page.click("#feedback-choose-ledger")
    expect(page.locator("#acceptance-history-count")).to_have_text(str(before["revision"]))
    page.click('[data-view="feedback"]')
    expect(page.locator("#feedback-recording-projection-count")).to_have_text("1")
    expect(page.locator("#feedback-refresh")).to_be_enabled()
    expect(exact_entry).to_contain_text(expected_frames[3]["pts"])
    expect(page.locator("#feedback-generate")).to_be_disabled()
    require(
        page.locator(".feedback-source-row input:checked").count() == 0,
        "reload reused an earlier feedback selection or consent",
    )
    screenshot(page, screenshots, "feedback-recording-exact-time-restored")

    nominal_receipt = project_recording_frames(
        page,
        session_id=nominal_session,
        revision=before["revision"],
        start=0,
        count=1,
        expected_count=2,
    )
    require(
        nominal_receipt["capture"]["frames"][0]["pts"] is None,
        "nominal recording was given a fabricated original PTS",
    )
    inventory = page.request.get(base + "/feedback").json()
    projections = {item["projection_id"]: item for item in inventory["recording_projections"]}
    selected_projection = projections[exact_receipt["projection_id"]]
    projected_frames = {frame["sequence"]: frame for frame in selected_projection["frames"]}
    sources = {source["source_id"]: source for source in inventory["sources"]}
    for sequence in (1, 3):
        frame = projected_frames[sequence]
        source = sources[frame["source_id"]]
        row = page.locator('.feedback-source-row[data-source-id="' + source["source_id"] + '"]')
        row.locator("button").click()
        expect(page.locator("#feedback-source-label")).to_have_text(source["local_label"])
        expect(page.locator("#feedback-include")).to_be_enabled()
        expect(page.locator("#feedback-source-recording")).to_contain_text(
            expected_frames[sequence]["source_frame_index"]
        )
        expect(page.locator("#feedback-source-recording")).to_contain_text(
            expected_frames[sequence]["pts"]
        )
        page.check("#feedback-include")
        for name, value in (("x", 24), ("y", 24), ("width", 96), ("height", 24)):
            page.fill("#feedback-mask-" + name, str(value))
        page.click("#feedback-mask-add")
        expect(page.locator("#feedback-mask-count")).to_contain_text("1 处遮挡")
    unselected = page.locator(
        '.feedback-source-row[data-source-id="' + projected_frames[2]["source_id"] + '"] input'
    )
    expect(unselected).not_to_be_checked()
    nominal_frame = projections[nominal_receipt["projection_id"]]["frames"][0]
    nominal_toggle = page.locator(
        '.feedback-source-row[data-source-id="' + nominal_frame["source_id"] + '"] input'
    )
    nominal_toggle.check()
    expect(page.locator("#feedback-generate")).to_be_disabled()
    expect(page.locator("#feedback-recording-selection-note")).to_contain_text(
        "一次反馈只能包含一个录像帧段"
    )
    require(
        page.locator(".feedback-source-row input:checked").count() == 3,
        "conflicting projection selection silently dropped an existing frame",
    )
    nominal_toggle.uncheck()
    expect(page.locator("#feedback-generate")).to_be_enabled()
    expect(page.locator("#feedback-recording-selection-note")).to_contain_text("2 / 3 帧")

    # Mix one already fixed task result without treating the recording as a task attempt.
    owned_projection = next(
        item
        for item in inventory["saved_run_projections"]
        if item["attempt_id"] == fixture["owned_attempt_id"]
    )
    owned_source = next(
        source
        for source in inventory["sources"]
        if source["source_path"]
        == f"saved-run-projections/{identity}/{owned_projection['projection_id']}/projection.json"
    )
    page.locator(
        '.feedback-source-row[data-source-id="' + owned_source["source_id"] + '"] button'
    ).click()
    expect(page.locator("#feedback-source-label")).to_have_text(owned_source["local_label"])
    expect(page.locator("#feedback-include")).to_be_enabled()
    page.check("#feedback-include")
    reason = page.locator("#feedback-field-list .feedback-field-row").filter(has_text="not_saved")
    expect(reason).to_have_count(1)
    reason.locator("input").check()
    with page.expect_response(
        lambda response: (
            response.url.endswith("/feedback/previews") and response.request.method == "POST"
        )
    ) as generated:
        page.click("#feedback-generate")
    require(generated.value.status == 201, "recording preview failed: " + generated.value.text())
    preview = generated.value.json()
    manifest = preview["manifest"]
    context = manifest["context"]
    require(context == preview["context"], "preview returned inconsistent frozen contexts")
    require(
        context["context_scope"] == "acceptance_record_and_recording_projection",
        "recording context scope is missing",
    )
    require(
        context["saved_run_projection_ids"] == [owned_projection["projection_id"]],
        "mixed saved task evidence did not retain its separate projection identity",
    )
    timing = context["recording_projection"]
    selected_ids = [projected_frames[sequence]["source_id"] for sequence in (1, 3)]
    require(timing["projection_id"] == exact_receipt["projection_id"], "wrong frozen frame segment")
    require(timing["session_id"] == exact_session, "wrong original recording identity")
    require(
        [frame["source_id"] for frame in timing["frames"]] == selected_ids,
        "time manifest included an unselected frame or omitted a selected PNG",
    )
    require(
        timing["included_ranges"]
        == [{"start": 1, "end_exclusive": 2}, {"start": 3, "end_exclusive": 4}],
        "selected feedback frame intervals differ",
    )
    require(
        timing["omitted_ranges"]
        == [{"start": 0, "end_exclusive": 1}, {"start": 2, "end_exclusive": 3}],
        "unselected normalized-session frames were not explicitly excluded",
    )
    expect(page.locator("#feedback-preview-recording")).to_be_visible()
    expect(page.locator("#feedback-preview-recording-frames tbody tr")).to_have_count(2)
    expect(page.locator("#feedback-preview-recording-omitted")).to_contain_text(
        "当前已导入会话内未导出范围：[0, 1)、[2, 3)"
    )
    expect(page.locator("#feedback-preview-recording-omitted")).to_contain_text(
        "不代表原视频全长覆盖"
    )
    require(
        expected_frames[2]["pts"]
        not in page.locator("#feedback-preview-recording-frames").inner_text(),
        "selected preview time table includes a frame that was not selected",
    )
    files_by_source = {file["source_id"]: file for file in manifest["files"]}
    for frame, sequence in zip(timing["frames"], (1, 3), strict=True):
        expected = expected_frames[sequence]
        require(
            all(frame[key] == value for key, value in expected.items()),
            "final timing manifest rounded or rebased original PTS/frame/ms strings",
        )
        output = files_by_source[frame["source_id"]]
        require(output["media_type"] == "image/png", "time table maps to a non-PNG output")
        row = page.locator(
            '#feedback-preview-recording-frames tr[data-source-id="' + frame["source_id"] + '"]'
        )
        expect(row.locator("td").nth(1)).to_have_text(expected["source_frame_index"])
        expect(row.locator("td").nth(2)).to_have_text(expected["pts"])
        expect(row.locator("td").nth(3)).to_have_text(expected["timestamp_ms"])
        expect(row.locator("td").nth(4)).to_have_text(output["archive_path"])
    expect(page.locator(".feedback-preview-file")).to_have_count(3)
    expect(page.locator("#feedback-confirm")).to_be_disabled()
    inspected = {}
    for file in preview["files"]:
        page.locator('.feedback-preview-file[data-file-id="' + file["file_id"] + '"]').click()
        expect(page.locator("#feedback-preview-file-status")).to_contain_text(
            file["archive_path"] + " · " + str(file["bytes"]) + " 字节 · 与将要打包的文件一致"
        )
        response = page.request.get(
            base + "/feedback/previews/" + preview["preview_id"] + "/files/" + file["file_id"]
        )
        require(response.status == 200, "actual recording feedback preview bytes unavailable")
        inspected[file["archive_path"]] = response.body()
        if file["media_type"] == "image/png":
            expect(page.locator("#feedback-preview-image")).to_be_visible()
            page.locator("#feedback-preview-image").evaluate("image => image.decode()")
    expect(page.locator("#feedback-confirm")).to_be_enabled()
    expect(page.locator("#feedback-export")).to_be_disabled()
    open_details_for(page, "#feedback-preview-manifest")
    require(
        json.loads(page.locator("#feedback-preview-manifest").inner_text()) == manifest,
        "visible recording timing and processing manifest differs from the actual preview",
    )
    shown_png = next(
        file for file in reversed(preview["files"]) if file["media_type"] == "image/png"
    )
    page.locator('.feedback-preview-file[data-file-id="' + shown_png["file_id"] + '"]').click()
    expect(page.locator("#feedback-preview-file-status")).to_contain_text(shown_png["archive_path"])
    expect(page.locator("#feedback-preview-image")).to_be_visible()
    page.locator("#feedback-preview-image").evaluate("image => image.decode()")
    screenshot(page, screenshots, "feedback-recording-selected-time-and-pixels")
    page.check("#feedback-confirm")
    with page.expect_download() as downloaded:
        page.click("#feedback-export")
    destination = root / "browser-recording-feedback.zip"
    downloaded.value.save_as(destination)
    with zipfile.ZipFile(destination) as archive:
        require(
            set(archive.namelist()) == {"manifest.json", *inspected},
            "recording feedback exported an original, unselected frame or unreviewed asset",
        )
        manifest_bytes = (canonical_json(manifest) + "\n").encode("utf-8")
        require(
            archive.read("manifest.json") == manifest_bytes,
            "ZIP time/processing manifest bytes differ from the previewed manifest",
        )
        for name, raw in inspected.items():
            require(archive.read(name) == raw, "recording ZIP differs from inspected bytes")
        for frame in timing["frames"]:
            output = files_by_source[frame["source_id"]]
            with Image.open(io.BytesIO(archive.read(output["archive_path"]))) as masked:
                require(not masked.info, "original recording PNG metadata leaked")
                require(
                    set(masked.crop((24, 24, 120, 48)).getdata()) == {(0, 0, 0)},
                    "recording mask was not applied to the actual exported pixels",
                )
                source_path = (
                    Path(fixture["recording_exact_root"]) / f"frames/{frame['sequence']:06d}.png"
                )
                with Image.open(source_path) as original:
                    require(
                        masked.getpixel((0, 0)) == original.convert("RGB").getpixel((0, 0)),
                        "recording export substituted another frame",
                    )
        all_bytes = b"\n".join(archive.read(name) for name in archive.namelist())
        require(
            not any(
                marker in all_bytes
                for marker in (
                    b"PRIVATE-RECORDING-METADATA",
                    b"PRIVATE-AUTHORED-RECORDING-NAME",
                    b"urn:self:authored-recording-feedback-browser-fixture",
                )
            ),
            "original source name, provenance or PNG metadata leaked into recording feedback",
        )
    after = page.request.get(base).json()["ledger"]
    require(after["revision"] == before["revision"], "recording feedback appended ledger history")
    require(after["user_cases"] == before["user_cases"], "recording feedback wrote user outcomes")
    require(after["ready_for_user_acceptance"] is False, "recording feedback claims user readiness")
    require(
        page.request.get(url + "/api/saved-run-evidence").json()["attempt_denominator"]
        == denominator
        == 2,
        "recording session or projection was counted as a task attempt",
    )
    return {
        "scope": fixture["recording_fixture_scope"],
        "exact_and_nominal_timing_distinguished": True,
        "invalid_ranges_not_submitted": True,
        "bounded_projection_parameters_frozen": True,
        "exact_frame_and_pts_strings_above_javascript_safe_integer": True,
        "submillisecond_pts_and_original_session_origin_preserved": True,
        "saved_frame_summary_restored_after_refresh_and_reload": True,
        "one_recording_projection_per_feedback_enforced": True,
        "mixed_task_evidence_retains_separate_identity": True,
        "selected_time_table_matches_manifest_output_sources": True,
        "unselected_frames_explicitly_omitted": True,
        "pixel_masks_and_exact_preview_zip_manifest_verified": True,
        "task_denominator_and_user_results_unchanged": True,
        "projection_id": exact_receipt["projection_id"],
        "feedback_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        "ready_for_user_acceptance": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--browser", default=shutil.which("google-chrome") or shutil.which("chromium")
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--authored", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--workspace", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve:
        serve(args.workspace, args.port, args.authored)
        return
    errors: list[str] = []
    with tempfile.TemporaryDirectory(prefix="maple-acceptance-browser-") as folder:
        root = Path(folder)
        page = None
        browser = None
        chromium = None
        completed: dict[str, Any] = {}
        failure_preserved = False
        try:
            require(args.browser, "a local Chromium or Chrome executable is required")
            with sync_playwright() as p:
                try:
                    browser = p.chromium.launch(
                        executable_path=args.browser, headless=True, args=["--no-sandbox"]
                    )
                    chromium = browser.version
                    page = browser.new_page(
                        viewport={"width": 1440, "height": 1000}, locale="zh-CN"
                    )
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    with running_server(root / "default", False, args.python) as url:
                        completed["feedback_practice"] = verify_feedback_practice(
                            page, url, root / "default", args.screenshots
                        )
                        completed["default"] = verify_default(page, url, args.screenshots)
                        completed["case_observations"] = verify_case_observations(
                            page, url, root / "default", args.screenshots
                        )
                        completed["environment_case"] = verify_environment_case(
                            page, url, root / "default", args.screenshots
                        )
                    with running_server(root / "authored", True, args.python) as url:
                        completed["authored"] = verify_authored(
                            page, url, root / "authored", args.screenshots
                        )
                        completed["saved_producers"] = verify_saved_producers(
                            page, url, root / "authored", args.screenshots
                        )
                        completed["recording_feedback"] = verify_recording_feedback(
                            page, url, root / "authored", args.screenshots
                        )
                        completed["legacy_qualified_user_api"] = verify_legacy_qualified_user_api(
                            page, url, root / "authored"
                        )
                    require(not errors, "browser script errors: " + repr(errors))
                    report = {
                        "scope": "authored_local_engineering_browser",
                        "passed": True,
                        "chromium": chromium,
                        **completed,
                        "page_errors": errors,
                    }
                except BaseException as error:
                    preserve_failure(
                        root,
                        page,
                        error,
                        errors,
                        output=args.output,
                        screenshots=args.screenshots,
                        completed=completed,
                        chromium=chromium,
                    )
                    failure_preserved = True
                    raise
                finally:
                    if browser is not None:
                        try:
                            browser.close()
                        except Exception:
                            if not failure_preserved:
                                raise
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(
                    json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
            print(json.dumps(report, ensure_ascii=False))
        except BaseException as error:
            if not failure_preserved:
                preserve_failure(
                    root,
                    page,
                    error,
                    errors,
                    output=args.output,
                    screenshots=args.screenshots,
                    completed=completed,
                    chromium=chromium,
                )
            raise


if __name__ == "__main__":
    main()
