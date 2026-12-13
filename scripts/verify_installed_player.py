"""Verify the ordinary player entry from a clean, installed Python environment.

Driver orchestration uses the standard library; package and player dependencies,
HTTP service and native Tk checks use the interpreter into which the exact wheel
was installed. No checkout examples directory or model training is supplied.
"""

import argparse
import hashlib
import io
import json
import os
import platform
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def require(condition, message):
    if not condition:
        raise ValueError(message)


def request_json(origin, path, body=None):
    data = None if body is None else json.dumps(body, ensure_ascii=True).encode()
    request = Request(
        origin + path, data=data, headers={"Origin": origin, "Content-Type": "application/json"}
    )
    with urlopen(request, timeout=5) as reply:
        return json.loads(reply.read())


def stop_owned_workbench(process):
    """Stop only the child process tree started by this verification driver."""
    if process.poll() is None:
        if os.name == "nt":
            # The installed Windows console launcher can own a Python child.
            # Stop that whole owned tree before reusing its workspace/listener.
            result = subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=15,
            )
            require(
                result.returncode == 0 or process.poll() is not None,
                "installed workbench child tree did not stop: " + result.stderr,
            )
        else:
            process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def wait_workbench_listener(process, origin, log_path):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        require(process.poll() is None, "installed workbench exited before opening its listener")
        # Bind evidence must come from this child, not another process winning
        # the short free-port selection race. Each child has a separate log.
        if f"Uvicorn running on {origin}" in log_path.read_text(encoding="utf-8", errors="replace"):
            require(process.poll() is None, "installed workbench exited after binding")
            return
        time.sleep(0.05)
    raise RuntimeError("installed workbench did not open its listener")


def wait_job(origin, identity, process):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        require(process.poll() is None, "installed workbench exited during a task")
        result = request_json(origin, f"/api/jobs/{identity}")
        if result["state"] == "finished":
            return result
        require(result["state"] in {"queued", "running"}, f"unexpected task state: {result}")
        time.sleep(0.05)
    raise RuntimeError("installed workbench task did not finish within 90 seconds")


def verify_installed_saved_events(origin, workspace, identity, process, ledger_id):
    """GET the existing installed run's original events; do not create another attempt."""
    registration_url = "/api/saved-run-evidence/" + identity
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        require(process.poll() is None, "installed service exited before event registration")
        registered = request_json(origin, registration_url)
        if registered["state"] == "registered":
            break
        require(registered["state"] != "error", "installed saved event registration failed")
        time.sleep(0.01)
    else:
        raise ValueError("installed saved event registration did not finish")
    receipt = registered["receipt"]
    require(receipt["attempt_id"] == identity, "installed event attempt identity differs")
    root = workspace / identity / "run"

    def originals():
        return {
            str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*")
            if path.is_file()
        }

    def database():
        connection = sqlite3.connect(
            (workspace / "sessions.sqlite").resolve().as_uri() + "?mode=ro", uri=True
        )
        try:
            return tuple(connection.iterdump())
        finally:
            connection.close()

    trace_raw = (root / "trace.jsonl").read_bytes()
    rows = [json.loads(line) for line in trace_raw.splitlines()]
    summary = json.loads((root / "summary.json").read_bytes())
    require(len(rows) > 8, "installed event verification requires its original multi-frame route")
    original_files = originals()
    database_before = database()
    attempts = request_json(origin, "/api/saved-run-evidence")
    ledger_url = "/api/acceptance/ledgers/" + ledger_id
    ledger = request_json(origin, ledger_url)["ledger"]
    base = registration_url + "/events"
    query = "?registration_sha256=" + receipt["registration_sha256"]
    catalog = request_json(origin, base + "?limit=32")
    require(
        catalog["read_only"] is True
        and catalog["attempt_id"] == identity
        and catalog["registration_sha256"] == receipt["registration_sha256"]
        and catalog["source_manifest"] == receipt["source_manifest"]
        and catalog["trace_rows"] == len(rows)
        and catalog["event_count"] == len(rows) + 1
        and catalog["trace_sha256"] == hashlib.sha256(trace_raw).hexdigest()
        and all(value == 0 for value in catalog["operations_performed"].values()),
        "installed event catalog lost its original source or attempt denominator",
    )
    samples = []
    for event_id, side, filename in [
        ("action-000000", "before", "frames/000000.png"),
        ("action-000007", "after", "frames/000008.png"),
        (f"action-{len(rows) - 1:06d}", "after", "final.png"),
        ("terminal", "after", "final.png"),
    ]:
        detail = request_json(origin, base + "/" + event_id + query)
        require(
            detail["attempt_id"] == identity
            and detail["registration_sha256"] == receipt["registration_sha256"]
            and detail["event"]["event_id"] == event_id,
            "installed event detail crossed a source or selected event",
        )
        if event_id != "terminal":
            position = int(event_id.removeprefix("action-"))
            row = rows[position]
            following = (
                rows[position + 1]["observation"]
                if position + 1 < len(rows)
                else summary["perception_evidence"]["terminal"]["observation"]
            )
            require(
                detail["raw_trace_row"] == row
                and detail["decision"] == row["decision"]
                and detail["execution"] == row["execution"]
                and detail["before"]["observation"] == row["observation"]
                and detail["after"]["observation"] == following
                and detail["event"]["visual_effect"] == row["visual_effect"],
                "installed event view replaced its original action, observation or effect",
            )
        else:
            require(
                detail["execution"] is None
                and detail["before"]["frame"]
                == {"available": False, "reason": "no_additional_action"}
                and detail["previous_action_event_id"] == f"action-{len(rows) - 1:06d}"
                and detail["stop_evidence"] is None,
                "installed ordinary terminal invented an additional action or stop",
            )
        frame = detail[side]["frame"]
        with urlopen(
            origin + base + "/" + event_id + "/frames/" + side + query, timeout=5
        ) as response:
            raw = response.read()
            require(
                response.headers.get_content_type() == "image/png",
                "installed event image media type differs",
            )
        require(
            frame["available"] is True
            and frame["path"] == filename
            and raw == (root / filename).read_bytes()
            and len(raw) == frame["bytes"]
            and hashlib.sha256(raw).hexdigest() == frame["sha256"],
            "installed event image does not match the exact saved source",
        )
        samples.append({"event": detail["event"], "side": side, "original_frame": frame})
    for path in ["/action-000000/frames/after", "/terminal/frames/before"]:
        try:
            request_json(origin, base + path + query)
        except HTTPError as error:
            require(error.code == 404, "installed absent event frame did not remain missing")
        else:
            raise ValueError("installed missing event frame was substituted")
    require(originals() == original_files, "installed event GET changed original files")
    require(database() == database_before, "installed event GET changed jobs or registrations")
    require(
        request_json(origin, ledger_url)["ledger"] == ledger,
        "installed event GET changed the ledger",
    )
    require(
        request_json(origin, "/api/saved-run-evidence") == attempts,
        "installed event GET changed the execution denominator",
    )
    return {
        "passed": True,
        "scope": "read_only_existing_installed_synthetic_run_events",
        "attempt_id": identity,
        "registration_sha256": receipt["registration_sha256"],
        "source_manifest": receipt["source_manifest"],
        "trace_sha256": catalog["trace_sha256"],
        "summary_sha256": catalog["summary_sha256"],
        "trace_rows": len(rows),
        "event_count": len(rows) + 1,
        "sampled_events": samples,
        "missing_before_and_after_frames_remain_404": True,
        "original_files_unchanged": True,
        "database_semantics_unchanged": True,
        "ledger_unchanged": True,
        "execution_denominator_unchanged": True,
        "new_attempts_created_by_event_read": 0,
        "browser_clicks_tested": False,
        "ready_for_user_acceptance": False,
    }


def verify_installed_acceptance(origin, workspace):
    """Read installed plan/UI service and export authored saved evidence without a model."""
    from maple_vision.acceptance_ledger import AcceptanceLedger

    catalog = request_json(origin, "/api/acceptance")
    require(len(catalog["plan"]["user_cases"]) == 15, "installed complete user plan missing")
    require(
        sum(
            len(catalog["plan"][key])
            for key in ("deliveries", "developer_gates", "full_v8_coverage")
        )
        == 30,
        "installed full development plan missing",
    )
    draft = request_json(origin, "/api/acceptance/ledgers", {})
    ledger = draft["ledger"]
    require(
        not draft["submission"]["can_record_user"],
        "unqualified installed draft accepts user results",
    )
    require(ledger["ready_for_user_acceptance"] is False, "installed draft falsely qualified")
    require(
        ledger["binding"]["environment"]["package"]["version"], "installed version not observed"
    )
    base = "/api/acceptance/ledgers/" + ledger["ledger_id"]
    try:
        request_json(
            origin,
            base + "/user-results",
            {
                "case_id": "UA01",
                "choice": "无法判断",
                "user_confirmed": True,
                "expected_revision": 0,
                "note": "Authored unqualified write rejection check",
            },
        )
    except HTTPError as error:
        require(error.code == 422, "unexpected unqualified submission status")
    else:
        raise ValueError("unqualified installed UI accepted a user result")
    root = workspace / "acceptance"
    proof = root / "authored-feedback.json"
    proof.write_text(
        json.dumps({"result": "blocked", "password": "MUST-NOT-EXPORT"}), encoding="utf-8"
    )
    stored = AcceptanceLedger(root, root / "plans" / (ledger["plan_sha256"] + ".json"))
    stored.record_developer_result(
        ledger["ledger_id"],
        "G08",
        "blocked",
        expected_revision=0,
        note="Authored installed HTTP engineering check, not player acceptance",
        evidence=[proof.name],
    )
    current = request_json(origin, base)
    require(current["ledger"]["revision"] == 1, "installed service missed saved developer record")
    require(
        all(row["choice"] == "未执行" for row in current["ledger"]["user_cases"]),
        "engineering check wrote user results",
    )
    exported = request_json(origin, base + "/exports", {"expected_revision": 1})
    with urlopen(origin + exported["download_url"], timeout=5) as response:
        record_bytes = response.read()
    require(
        hashlib.sha256(record_bytes).hexdigest() == exported["sha256"],
        "installed record download differs",
    )
    inventory = request_json(origin, base + "/feedback")
    require(len(inventory["sources"]) == 1, "installed feedback source is missing")
    source = inventory["sources"][0]
    preview = request_json(
        origin,
        base + "/feedback/previews",
        {
            "expected_revision": 1,
            "selections": [
                {
                    "source_id": source["source_id"],
                    "expected_sha256": source["sha256"],
                    "json_fields": [{"line": 1, "pointer": "/result"}],
                }
            ],
        },
    )
    file = preview["files"][0]
    with urlopen(
        origin + base + "/feedback/previews/" + preview["preview_id"] + "/files/" + file["file_id"],
        timeout=5,
    ) as response:
        selected_bytes = response.read()
    bundle = request_json(
        origin,
        base + "/feedback/exports",
        {
            "preview_id": preview["preview_id"],
            "expected_preview_sha256": preview["preview_sha256"],
            "confirmed": True,
        },
    )
    with urlopen(origin + bundle["download_url"], timeout=5) as response:
        zip_bytes = response.read()
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        require(
            len(archive.namelist()) == 2, "installed feedback included unexpected original files"
        )
        require(
            archive.read(file["archive_path"]) == selected_bytes,
            "installed feedback differs from preview",
        )
        require(
            all(b"MUST-NOT-EXPORT" not in archive.read(name) for name in archive.namelist()),
            "installed feedback included private field",
        )
    return {
        "scope": "authored_saved_evidence_not_player_acceptance",
        "passed": True,
        "packaged_plan_sha256": ledger["plan_sha256"],
        "developer_items": 30,
        "user_cases": 15,
        "unqualified_user_write_rejected": True,
        "user_cases_unexecuted": True,
        "record_download_sha256": hashlib.sha256(record_bytes).hexdigest(),
        "feedback_download_sha256": hashlib.sha256(zip_bytes).hexdigest(),
        "preview_matches_zip": True,
        "ready_for_user_acceptance": False,
    }


def seed_installed_feedback_recording(workspace):
    """Normalize actual authored PNGs using the installed package, without video extras."""
    from PIL import Image, ImageDraw, PngImagePlugin

    from maple_vision.recordings import import_recording

    source = workspace.parent / "authored-PRIVATE-NICK-recording-input"
    recordings = workspace.parent / "authored-feedback-recordings"
    source.mkdir()
    recordings.mkdir()
    for sequence in range(5):
        image = Image.new("RGB", (32, 24), (20 + sequence * 30, 90, 160))
        ImageDraw.Draw(image).rectangle((0, 0, 7, 7), fill=(215, 30, 100))
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", "PRIVATE-NICK-METADATA")
        image.save(source / f"PRIVATE-NICK-frame-{sequence:03d}.png", pnginfo=info)
    session = recordings / "authored-window"
    summary = import_recording(
        source,
        session,
        source_uri="urn:maple:PRIVATE-SOURCE-URI:authored-installed-feedback",
        permission="self_authored",
        license="PRIVATE-LICENSE-TEXT; authored engineering fixture, no player results",
        fps=25,
        start_frame=1,
        max_frames=4,
    )
    require(summary["schema_version"] == 3, "authored recording window schema missing")
    return {"recordings": recordings, "session": session, "session_id": summary["session_id"]}


def verify_installed_recording_feedback(origin, fixture):
    """Use installed HTTP and exact saved PNGs; this is not a browser or player result."""
    from PIL import Image

    source_bytes = {
        path.relative_to(fixture["session"]).as_posix(): path.read_bytes()
        for path in fixture["session"].rglob("*")
        if path.is_file()
    }
    denominator = request_json(origin, "/api/saved-run-evidence")["attempt_denominator"]
    ledger = request_json(origin, "/api/acceptance/ledgers", {})["ledger"]
    base = "/api/acceptance/ledgers/" + ledger["ledger_id"]
    inventory = request_json(origin, base + "/feedback")
    sessions = inventory["recording_evidence"]["sessions"]
    require(len(sessions) == 1, "installed recording catalog is missing its authored session")
    session = sessions[0]
    require(session["session_id"] == fixture["session_id"], "installed catalog changed session")
    require(
        session["source_start_frame"] == "1"
        and session["frame_count"] == 4
        and session["timing"]["accuracy"] == "nominal_fps_only",
        "installed recording window or declared timing was changed",
    )
    require(
        session["is_execution_attempt"] is False
        and session["claims_action_success"] is False
        and session["ready_for_user_acceptance"] is False,
        "recording catalog manufactured execution or acceptance claims",
    )
    require(inventory["sources"] == [], "recording catalog automatically included feedback")
    request = {
        "session_id": fixture["session_id"],
        "expected_revision": ledger["revision"],
        "start_sequence": 1,
        "frame_count": 2,
    }
    receipt = request_json(origin, base + "/feedback/recording-projections", request)
    require(
        receipt["capture"]["selected_range"] == {"start": 1, "end_exclusive": 3},
        "installed capture changed the requested consecutive range",
    )
    require(
        request_json(origin, base + "/feedback/recording-projections", request) == receipt,
        "installed recording projection is not idempotent",
    )
    require(receipt["ready_for_user_acceptance"] is False, "recording projection claims ready")
    inventory = request_json(origin, base + "/feedback")
    require(len(inventory["recording_projections"]) == 1, "duplicate recording projection")
    projection = inventory["recording_projections"][0]
    require(projection["projection_id"] == receipt["projection_id"], "wrong fixed frame segment")
    require(
        [frame["sequence"] for frame in projection["frames"]] == [1, 2],
        "installed projection omitted or substituted a requested recording frame",
    )
    selected = next(row for row in projection["frames"] if row["sequence"] == 1)
    source = next(row for row in inventory["sources"] if row["source_id"] == selected["source_id"])
    preview = request_json(
        origin,
        base + "/feedback/previews",
        {
            "expected_revision": ledger["revision"],
            "selections": [
                {
                    "source_id": source["source_id"],
                    "expected_sha256": source["sha256"],
                    "rectangles": [{"x": 0, "y": 0, "width": 8, "height": 8}],
                }
            ],
        },
    )
    require(len(preview["files"]) == 1, "unselected recording frames entered the preview")
    context = preview["context"]["recording_projection"]
    require(
        context["session_id"] == fixture["session_id"]
        and context["projection_id"] == receipt["projection_id"]
        and context["projection_range"] == {"start": 1, "end_exclusive": 3}
        and context["timing"]["accuracy"] == "nominal_fps_only"
        and context["timing"]["session_origin"]
        == {"sequence": 0, "source_frame_index": "1", "timestamp_ms": "0", "pts": None},
        "installed preview changed recording identity or timing precision",
    )
    require(
        context["frames"]
        == [
            {
                "source_id": source["source_id"],
                "sequence": 1,
                "source_frame_index": "2",
                "timestamp_ms": "40",
                "pts": None,
            }
        ],
        "installed output does not map exactly to the selected source frame/time",
    )
    require(
        context["included_ranges"] == [{"start": 1, "end_exclusive": 2}]
        and context["omitted_ranges"]
        == [{"start": 0, "end_exclusive": 1}, {"start": 2, "end_exclusive": 4}],
        "unselected normalized-session frames were not explicitly omitted",
    )
    file = preview["files"][0]
    require(file["source_id"] == source["source_id"], "output file lost its timing association")
    with urlopen(
        origin + base + "/feedback/previews/" + preview["preview_id"] + "/files/" + file["file_id"],
        timeout=5,
    ) as reply:
        inspected = reply.read()
    require(hashlib.sha256(inspected).hexdigest() == file["sha256"], "preview bytes changed")
    with Image.open(io.BytesIO(inspected)) as masked:
        require(not masked.info, "recording feedback retained PNG metadata")
        require(set(masked.crop((0, 0, 8, 8)).getdata()) == {(0, 0, 0)}, "mask is not pixels")
        with Image.open(io.BytesIO(source_bytes["frames/000001.png"])) as original:
            require(
                masked.getpixel((10, 10)) == original.convert("RGB").getpixel((10, 10)),
                "installed feedback substituted a neighboring frame",
            )
    bundle = request_json(
        origin,
        base + "/feedback/exports",
        {
            "preview_id": preview["preview_id"],
            "expected_preview_sha256": preview["preview_sha256"],
            "confirmed": True,
        },
    )
    with urlopen(origin + bundle["download_url"], timeout=5) as reply:
        zipped = reply.read()
    with zipfile.ZipFile(io.BytesIO(zipped)) as archive:
        require(len(archive.namelist()) == 2, "recording ZIP included unreviewed frames or source")
        require(
            archive.read(file["archive_path"]) == inspected, "recording ZIP differs from preview"
        )
        manifest = archive.read("manifest.json")
        require(
            hashlib.sha256(manifest).hexdigest() == preview["preview_sha256"]
            and json.loads(manifest)["context"]["recording_projection"] == context,
            "ZIP timing/processing manifest differs from its reviewed identity",
        )
        exported_bytes = b"\n".join(archive.read(name) for name in archive.namelist())
        require(
            not any(
                token in exported_bytes
                for token in (b"PRIVATE-NICK", b"PRIVATE-SOURCE-URI", b"PRIVATE-LICENSE-TEXT")
            ),
            "private recording names/provenance entered the feedback ZIP",
        )
    require(request_json(origin, base)["ledger"] == ledger, "recording feedback changed history")
    require(
        request_json(origin, "/api/saved-run-evidence")["attempt_denominator"] == denominator,
        "recording feedback changed the execution attempt denominator",
    )
    require(
        {
            path.relative_to(fixture["session"]).as_posix(): path.read_bytes()
            for path in fixture["session"].rglob("*")
            if path.is_file()
        }
        == source_bytes,
        "recording feedback modified the source session",
    )
    return {
        "passed": True,
        "scope": "authored_normalized_png_window_installed_http_not_player_acceptance",
        "session_id": fixture["session_id"],
        "projection_id": receipt["projection_id"],
        "timing_accuracy": "nominal_fps_only",
        "exact_saved_frame_and_time_mapping": True,
        "unselected_frames_explicitly_omitted": True,
        "actual_pixel_mask_and_metadata_removal": True,
        "preview_and_zip_bytes_equal": True,
        "private_source_fields_excluded": True,
        "task_denominator_and_user_history_unchanged": True,
        "feedback_sha256": hashlib.sha256(zipped).hexdigest(),
        "ready_for_user_acceptance": False,
    }


def verify_installed_feedback_practice(origin):
    """Exercise the packaged public example without creating an acceptance ledger."""
    from importlib.metadata import version

    from PIL import Image

    before_acceptance = request_json(origin, "/api/acceptance")
    before_attempts = request_json(origin, "/api/saved-run-evidence")["attempt_denominator"]
    require(request_json(origin, "/api/recordings") == [], "practice needs an unconfigured entry")
    catalog = request_json(origin, "/api/feedback-practice")
    require(catalog["ready_for_user_acceptance"] is False, "practice catalog claims ready")
    example = next(row for row in catalog["examples"] if row["example_id"] == "target-wait-v1")
    require(
        example["scope"] == "self_authored_feedback_practice"
        and example["asset_count"] == 4
        and example["is_execution_attempt"] is False
        and example["real_client_result"] is False,
        "installed example lost its public authored scope",
    )
    session = request_json(
        origin,
        "/api/feedback-practice/sessions",
        {"example_id": example["example_id"], "confirmed": True},
    )
    require("ledger_id" not in session, "practice session pretends to be an acceptance ledger")
    base = "/api/feedback-practice/sessions/" + session["practice_id"]
    require(request_json(origin, base) == session, "saved practice session changed on read")
    observed = session["observed_environment"]
    require(
        observed["operating_system"] == platform.system()
        and observed["python_version"] == platform.python_version()
        and observed["package_name"] == "maple-vision-platform"
        and observed["package_version"] == version("maple-vision-platform"),
        "practice environment does not describe the actual installed runtime",
    )
    assets = {asset["asset_id"]: asset for asset in session["example"]["assets"]}
    require(
        set(assets) == {"start-frame", "wait-frame", "events", "diagnostic"},
        "installed practice asset inventory is incomplete",
    )
    selections = session["default_selections"]
    require(len(selections) == 4, "confirmed practice did not prepare the public example range")
    require(
        {row["source_id"] for row in selections}
        == {asset["source_id"] for asset in assets.values()},
        "practice defaults select material outside the declared public example",
    )
    for identity in ("start-frame", "wait-frame"):
        asset = assets[identity]
        selection = next(row for row in selections if row["source_id"] == asset["source_id"])
        require(not selection["rectangles"], "practice silently applied privacy choices")
        selection["rectangles"] = [
            {"x": 80, "y": 132, "width": 137, "height": 20},
            {"x": 14, "y": 234, "width": 453, "height": 33},
        ]
    preview = request_json(origin, base + "/previews", {"selections": selections})
    require(len(preview["files"]) == 4, "practice preview silently omitted a selected file")
    context = preview["context"]
    require(
        context["context_scope"] == "feedback_practice_only"
        and context["practice_id"] == session["practice_id"]
        and context["observed_environment"] == observed
        and context["ready_for_user_acceptance"] is False,
        "practice output mixed its authored scenario with acceptance or environment facts",
    )
    details = context["practice"]
    require(
        details["scope"] == "self_authored_feedback_practice"
        and details["is_execution_attempt"] is False
        and details["real_client_result"] is False
        and details["claims_action_success"] is False
        and details["attempt_denominator_contribution"] == 0
        and details["event_links_are_source_associations_only"] is True
        and details["omitted_asset_ids"] == [],
        "practice manifest manufactures execution or omits source coverage",
    )
    selected_assets = {row["asset_id"]: row for row in details["selected_assets"]}
    require(set(selected_assets) == set(assets), "practice output lost an asset relationship")
    inspected = {}
    for file in preview["files"]:
        with urlopen(
            origin + base + "/previews/" + preview["preview_id"] + "/files/" + file["file_id"],
            timeout=5,
        ) as reply:
            raw = reply.read()
        require(hashlib.sha256(raw).hexdigest() == file["sha256"], "practice preview bytes changed")
        inspected[file["archive_path"]] = raw
        asset_id = next(
            key for key, asset in assets.items() if asset["source_id"] == file["source_id"]
        )
        association = selected_assets[asset_id]
        require(
            association["source_id"] == file["source_id"]
            and association["event_ids"] == assets[asset_id]["event_ids"],
            "processed file no longer maps to its original authored event",
        )
        if assets[asset_id]["kind"] == "png":
            require(association["coverage"] == "visible_pixels_only", "PNG coverage was upgraded")
            with Image.open(io.BytesIO(raw)) as masked:
                require(masked.size == (480, 280), "practice output substituted a different frame")
                require(not masked.info, "practice retained PNG text metadata")
                require(
                    set(masked.crop((80, 132, 217, 152)).getdata()) == {(0, 0, 0)}
                    and set(masked.crop((14, 234, 467, 267)).getdata()) == {(0, 0, 0)}
                    and masked.getpixel((0, 0)) == (24, 62, 59),
                    "practice nickname/chat masking differs from the actual public pixels",
                )
        else:
            require(
                association["coverage"] == "selected_fields_only",
                "selected diagnostic fields were described as the entire original document",
            )
            json.loads(raw)
    bundle = request_json(
        origin,
        base + "/exports",
        {
            "preview_id": preview["preview_id"],
            "expected_preview_sha256": preview["preview_sha256"],
            "confirmed": True,
        },
    )
    require(
        bundle["download_url"].startswith(base + "/exports/"),
        "practice download left its controlled session",
    )
    with urlopen(origin + bundle["download_url"], timeout=5) as reply:
        zipped = reply.read()
    with zipfile.ZipFile(io.BytesIO(zipped)) as archive:
        require(
            set(archive.namelist()) == {"manifest.json", *inspected},
            "practice ZIP added original or unreviewed material",
        )
        require(
            all(archive.read(name) == raw for name, raw in inspected.items()),
            "practice ZIP differs from the inspected output",
        )
        manifest = archive.read("manifest.json")
        require(
            hashlib.sha256(manifest).hexdigest() == preview["preview_sha256"]
            and json.loads(manifest)["context"] == context,
            "practice ZIP manifest changed after review",
        )
    require(
        request_json(origin, "/api/acceptance") == before_acceptance, "practice changed ledgers"
    )
    require(
        request_json(origin, "/api/saved-run-evidence")["attempt_denominator"] == before_attempts,
        "practice changed the task attempt denominator",
    )
    return {
        "passed": True,
        "scope": "packaged_public_feedback_practice_installed_http_not_user_acceptance",
        "practice_id": session["practice_id"],
        "source_manifest_sha256": example["source_manifest_sha256"],
        "source_ids": sorted(asset["source_id"] for asset in assets.values()),
        "download_url": bundle["download_url"],
        "feedback_sha256": hashlib.sha256(zipped).hexdigest(),
        "packaged_example_without_recordings_or_tasks": True,
        "actual_nickname_and_chat_masks": True,
        "png_metadata_removed": True,
        "preview_and_zip_bytes_equal": True,
        "source_event_mapping_preserved": True,
        "observed_environment_separate_from_scenario": True,
        "acceptance_catalog_and_attempt_denominator_unchanged": True,
        "ready_for_user_acceptance": False,
    }


def verify_installed_case_observations(origin):
    """Write authored local observations in the driver's temporary workspace."""
    from PIL import Image

    attempts = request_json(origin, "/api/saved-run-evidence")["attempt_denominator"]
    detail = request_json(origin, "/api/acceptance/ledgers", {})
    ledger = detail["ledger"]
    require(
        detail["submission"]["can_record_observation"] is True
        and detail["submission"]["can_record_user"] is False
        and ledger["binding"]["release_configuration"]["release_id"] is None,
        "installed observations require a fabricated final release or relax legacy admission",
    )
    ledger_base = "/api/acceptance/ledgers/" + ledger["ledger_id"]
    current = request_json(
        origin,
        ledger_base + "/case-sessions",
        {"case_id": "UA12", "expected_revision": 0, "request_id": uuid.uuid4().hex},
    )
    base = ledger_base + "/case-sessions/" + current["case_session_id"]

    def operation(path, payload):
        nonlocal current
        response = request_json(
            origin,
            base + path,
            {
                **payload,
                "request_id": uuid.uuid4().hex,
                "expected_case_revision": current["revision"],
            },
        )
        require(
            response["case_session"]["case_session_id"] == current["case_session_id"]
            and response["case_session"]["revision"] > current["revision"],
            "installed case operation lost its pre-existing association",
        )
        current = response["case_session"]
        return response["result"]

    practice = operation("/feedback-practice", {"example_id": "target-wait-v1", "confirmed": True})
    require(
        current["practice_id"] == practice["practice_id"]
        and current["is_execution_attempt"] is False,
        "installed case fabricated a task attempt",
    )
    selections = practice["default_selections"]
    assets = {row["source_id"]: row for row in practice["example"]["assets"]}
    require(
        len(practice["example"]["assets"]) == len(assets) == len(selections) == 4
        and {row["asset_id"] for row in assets.values()}
        == {"start-frame", "wait-frame", "events", "diagnostic"}
        and {row["source_id"] for row in selections} == set(assets)
        and all(row["expected_sha256"] == assets[row["source_id"]]["sha256"] for row in selections),
        "case defaults lost or substituted a declared public source",
    )
    private_literal = "AUTHORED-CASE-REDACTION-MUST-NOT-APPEAR-IN-RECORD"
    for selection in selections:
        asset = assets[selection["source_id"]]
        if asset["kind"] == "png":
            selection["rectangles"] = [
                {"x": 80, "y": 132, "width": 137, "height": 20},
                {"x": 14, "y": 234, "width": 453, "height": 33},
            ]
        elif asset["asset_id"] == "diagnostic":
            selection["redact_literals"] = [private_literal]
    preview = operation("/previews", {"selections": selections})
    expected_sources = [row["source_id"] for row in selections]
    require(
        [row["source_id"] for row in preview["files"]] == expected_sources
        and preview["files"] == preview["manifest"]["files"]
        and all(
            row["source_sha256"] == assets[row["source_id"]]["sha256"]
            and row["source_bytes"] == assets[row["source_id"]]["bytes"]
            and row["kind"] == assets[row["source_id"]]["kind"]
            and row["media_type"] == assets[row["source_id"]]["media_type"]
            for row in preview["files"]
        ),
        "case preview omitted or substituted an explicitly selected source",
    )
    expected_associations = [
        {
            "asset_id": assets[identity]["asset_id"],
            "source_id": identity,
            "kind": assets[identity]["kind"],
            "event_ids": assets[identity]["event_ids"],
            "frame_sequence": assets[identity]["frame_sequence"],
            "coverage": "visible_pixels_only"
            if assets[identity]["kind"] == "png"
            else "selected_fields_only",
        }
        for identity in expected_sources
    ]
    require(
        preview["context"]["context_scope"] == "feedback_practice_only"
        and "ledger_id" not in preview["context"]
        and preview["context"]["practice_id"] == practice["practice_id"]
        and preview["context"] == preview["manifest"]["context"]
        and preview["context"]["practice"]["selected_assets"] == expected_associations
        and preview["context"]["practice"]["omitted_asset_ids"] == [],
        "case adapter rewrote the independent practice output contract",
    )
    contents = {}
    for entry in preview["files"]:
        path = base + "/previews/" + preview["preview_id"] + "/files/" + entry["file_id"]
        with urlopen(origin + path, timeout=5) as reply:
            raw = reply.read()
        require(
            hashlib.sha256(raw).hexdigest() == entry["sha256"] and len(raw) == entry["bytes"],
            "case preview file differs from its exact output receipt",
        )
        if entry["media_type"] == "image/png":
            with Image.open(io.BytesIO(raw)) as image:
                require(
                    image.size == (480, 280)
                    and set(image.crop((80, 132, 217, 152)).getdata()) == {(0, 0, 0)}
                    and set(image.crop((14, 234, 467, 267)).getdata()) == {(0, 0, 0)}
                    and image.getpixel((0, 0)) == (24, 62, 59)
                    and not image.info,
                    "case feedback did not mask actual pixels and remove metadata",
                )
        contents[entry["archive_path"]] = raw
    exported = operation(
        "/exports",
        {
            "preview_id": preview["preview_id"],
            "expected_preview_sha256": preview["preview_sha256"],
            "confirmed": True,
        },
    )
    require(
        exported["download_url"] == base + "/exports/" + exported["export_id"],
        "case export download escaped its ledger and step session",
    )
    with urlopen(origin + exported["download_url"], timeout=5) as reply:
        zipped = reply.read()
    require(hashlib.sha256(zipped).hexdigest() == exported["sha256"], "case ZIP SHA differs")
    with zipfile.ZipFile(io.BytesIO(zipped)) as archive:
        require(
            set(archive.namelist()) == {"manifest.json", *contents}
            and json.loads(archive.read("manifest.json")) == preview["manifest"],
            "case ZIP manifest or file set differs from the preview",
        )
        require(
            all(archive.read(name) == raw for name, raw in contents.items()),
            "case ZIP bytes differ from preview bytes",
        )
    current = request_json(origin, base)
    require(
        request_json(origin, ledger_base)["ledger"]["history"] == [],
        "case workflow itself wrote user results",
    )
    require(private_literal not in json.dumps(current), "case view leaked a redaction literal")
    statuses = ("reported_match", "reported_mismatch", "reported_unknown", "not_run")
    for revision, (choice, status) in enumerate(
        zip(("符合", "不符合", "无法判断", "未执行"), statuses)
    ):
        result = request_json(
            origin,
            ledger_base + "/user-observations",
            {
                "schema_version": 2,
                "case_id": "UA12",
                "choice": choice,
                "user_confirmed": True,
                "expected_revision": revision,
                "note": "",
                "case_session_id": None if choice == "未执行" else current["case_session_id"],
                "expected_case_revision": None if choice == "未执行" else current["revision"],
            },
        )["ledger"]
        row = next(item for item in result["user_cases"] if item["id"] == "UA12")
        require(
            row["choice"] == choice
            and row["status"] == status
            and row["effective_status"] != "passed"
            and result["history"][-1]["note"] == "",
            "installed observation did not preserve an optional note and reported-only status",
        )
        require(
            result["developer"] == ledger["developer"]
            and result["ready_for_user_acceptance"] is False,
            "installed observation changed developer qualification or readiness",
        )
    record = request_json(origin, ledger_base + "/exports", {"expected_revision": 4})
    with urlopen(origin + record["download_url"], timeout=5) as reply:
        record_bytes = reply.read()
    require(
        hashlib.sha256(record_bytes).hexdigest() == record["sha256"]
        and json.loads(record_bytes)["ledger"]["history"] == result["history"]
        and private_literal.encode() not in record_bytes,
        "mixed record export changed observations or exposed private processing parameters",
    )
    require(
        request_json(origin, "/api/saved-run-evidence")["attempt_denominator"] == attempts,
        "case evidence or observations incremented task attempts",
    )
    return {
        "passed": True,
        "scope": "authored_installed_observations_and_case_http_not_actual_user_acceptance",
        "ledger_id": ledger["ledger_id"],
        "case_session_id": current["case_session_id"],
        "case_revision": current["revision"],
        "ledger_revision": result["revision"],
        "history_sha256": hashlib.sha256(
            json.dumps(result["history"], sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "download_url": exported["download_url"],
        "feedback_sha256": exported["sha256"],
        "four_empty_note_choices_preserved": True,
        "no_fabricated_release_identity": True,
        "workflow_did_not_write_user_results": True,
        "actual_source_and_output_bytes_bound": True,
        "private_processing_parameters_not_exported": True,
        "developer_results_and_task_denominator_unchanged": True,
        "http_response_does_not_claim_browser_disk_save": True,
        "ready_for_user_acceptance": False,
    }


def installed_environment_inventory(workspace):
    root = workspace / "acceptance" / "environment-snapshots"
    require(not root.is_symlink(), "environment evidence root is linked")
    if not root.exists():
        return {}
    result = {}
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink(), "environment evidence contains a linked path")
        if path.is_file():
            raw = path.read_bytes()
            result[path.relative_to(root).as_posix()] = {
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
    return result


def verify_installed_environment_case(origin, workspace, output):
    """Capture one actual host snapshot in a disposable installed engineering ledger."""
    from maple_vision import environment_snapshot

    attempts = request_json(origin, "/api/saved-run-evidence")["attempt_denominator"]
    detail = request_json(origin, "/api/acceptance/ledgers", {})
    ledger = detail["ledger"]
    require(
        detail["submission"]["supported_case_adapters"].get("UA02") == "environment_snapshot_v1"
        and ledger["ready_for_user_acceptance"] is False,
        "installed environment adapter is missing or incorrectly qualifies acceptance",
    )
    base = "/api/acceptance/ledgers/" + ledger["ledger_id"]
    empty_inventory = installed_environment_inventory(workspace)
    case = request_json(
        origin,
        base + "/case-sessions",
        {
            "case_id": "UA02",
            "expected_revision": ledger["revision"],
            "request_id": uuid.uuid4().hex,
        },
    )
    case_base = base + "/case-sessions/" + case["case_session_id"]
    require(
        case["case_id"] == "UA02"
        and case["adapter"] == "environment_snapshot_v1"
        and "practice_id" not in case
        and case["snapshot_id"] is None
        and case["operations"] == []
        and case["events"] == []
        and installed_environment_inventory(workspace) == empty_inventory,
        "creating an installed environment case produced evidence before explicit capture",
    )
    capture_request = uuid.uuid4().hex
    response = request_json(
        origin,
        case_base + "/environment-snapshot",
        {
            "request_id": capture_request,
            "expected_case_revision": case["revision"],
            "confirmed": True,
        },
    )
    current, result = response["case_session"], response["result"]
    snapshot = result["snapshot"]
    require(
        current["case_session_id"] == case["case_session_id"]
        and current["ledger_id"] == ledger["ledger_id"]
        and current["association_status"] == "partial"
        and len(current["operations"]) == 1
        and current["operations"][0]["state"] == "completed"
        and current["operations"][0]["request_id"] == capture_request
        and current["operations"][0]["operation_id"] == result["snapshot_id"]
        and current["snapshot_id"] == snapshot["snapshot_id"] == result["snapshot_id"]
        and snapshot["command_sha256"] == current["operations"][0]["command_sha256"],
        "installed snapshot lost its single explicitly bound operation",
    )
    require(
        snapshot["scope"] == "workbench_host_environment_snapshot"
        and all(
            snapshot["case_binding"][key] == current[key]
            for key in (
                "ledger_id",
                "case_session_id",
                "case_id",
                "plan_sha256",
                "binding_sha256",
                "ledger_identity_sha256",
            )
        )
        and snapshot["unverified"]
        == ["client", "character", "map", "display", "supported_combination"]
        and all(
            snapshot[key] is False
            for key in (
                "live_compatibility_checked",
                "is_execution_attempt",
                "real_client_result",
                "ready_for_user_acceptance",
            )
        ),
        "installed host evidence mixed cases or claimed unverified client support",
    )
    path = (
        workspace
        / "acceptance"
        / "environment-snapshots"
        / "snapshots"
        / (result["snapshot_id"] + ".json")
    )
    raw = path.read_bytes()
    require(
        len(raw) == result["bytes"]
        and hashlib.sha256(raw).hexdigest() == result["snapshot_sha256"]
        and json.loads(raw) == snapshot,
        "installed environment response differs from its actual saved bytes",
    )
    inventory = installed_environment_inventory(workspace)
    require(
        request_json(origin, case_base + "/environment-snapshot") == response
        and request_json(origin, case_base) == current
        and installed_environment_inventory(workspace) == inventory,
        "installed environment history read changed its result, case or store bytes",
    )
    require(
        request_json(origin, base)["ledger"] == ledger
        and request_json(origin, "/api/saved-run-evidence")["attempt_denominator"] == attempts,
        "host evidence wrote user/developer results or changed task attempts",
    )
    retained = output / ("environment-snapshot-" + result["snapshot_id"] + ".json")
    require(not retained.exists(), "installed environment evidence output already exists")
    retained.write_bytes(raw)
    return {
        "passed": True,
        "scope": "actual_installed_host_snapshot_in_temporary_engineering_case_not_user_acceptance",
        "ledger_id": ledger["ledger_id"],
        "case_session_id": current["case_session_id"],
        "fixed_response": response,
        "ledger_revision": ledger["revision"],
        "ledger_history": ledger["history"],
        "environment_file_inventory": inventory,
        "environment_module_sha256": hashlib.sha256(
            Path(environment_snapshot.__file__).read_bytes()
        ).hexdigest(),
        "retained_snapshot": {
            "file": retained.name,
            "bytes": len(raw),
            "sha256": result["snapshot_sha256"],
        },
        "case_creation_did_not_create_producer_evidence": True,
        "fixed_get_preserved_original_result_and_store_bytes": True,
        "user_developer_results_and_task_denominator_unchanged": True,
        "ready_for_user_acceptance": False,
    }


def verify_reopened_environment_case(origin, workspace, evidence):
    base = "/api/acceptance/ledgers/" + evidence["ledger_id"]
    case_base = base + "/case-sessions/" + evidence["case_session_id"]
    original = evidence["fixed_response"]
    require(
        request_json(origin, case_base + "/environment-snapshot") == original
        and request_json(origin, case_base) == original["case_session"]
        and installed_environment_inventory(workspace) == evidence["environment_file_inventory"],
        "installed environment evidence changed across the owned service restart",
    )
    # This separate explicit current read observes a new time; the historical
    # endpoint must still return its older exact snapshot without overwriting it.
    current = request_json(origin, "/api/acceptance/current-environment")
    stored = original["result"]["snapshot"]
    require(
        current["resources"]["observed_at_utc"] != stored["observed_at_utc"],
        "reopened current-environment probe did not produce a distinct observation time",
    )
    require(
        request_json(origin, case_base + "/environment-snapshot") == original
        and installed_environment_inventory(workspace) == evidence["environment_file_inventory"],
        "fresh current readings replaced a fixed installed environment record",
    )
    ledger = request_json(origin, base)["ledger"]
    require(
        ledger["revision"] == evidence["ledger_revision"]
        and ledger["history"] == evidence["ledger_history"]
        and ledger["ready_for_user_acceptance"] is False,
        "reopening host evidence changed user history or release readiness",
    )
    evidence["persisted_across_server_process_restart"] = True
    evidence["historical_get_did_not_change_store_bytes"] = True
    evidence["separate_current_observation_at_utc"] = current["resources"]["observed_at_utc"]
    evidence["separate_current_resource_values_changed"] = [
        key
        for key in ("logical_cpu_count", "physical_memory_total_bytes", "workspace_free_bytes")
        if current["resources"][key] != stored["resources"][key]
    ]
    evidence["restart_scope"] = (
        "driver_owned_test_service_restart_not_normal_application_exit_proof"
    )


def verify_workbench(executable, workspace, output, environment):
    recording_fixture = seed_installed_feedback_recording(workspace)
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    log_path = output / "workbench-server.log"
    command = [
        str(executable),
        "workbench",
        "--workspace",
        str(workspace),
        "--port",
        str(port),
    ]
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            command, cwd=Path.cwd(), env=environment, stdout=log, stderr=subprocess.STDOUT
        )
        restarted_log = None
        try:
            wait_workbench_listener(process, origin, log_path)
            content = request_json(origin, "/api/content")
            require(
                content["scope"] == "synthetic_fixture", "player content lost its synthetic scope"
            )
            require(
                "throwing_star" in content["classes"], "packaged throwing-star class is missing"
            )
            require(
                content["maps"]["dead-forest-drill"] == ["drill_forest_1", "drill_forest_2"],
                "packaged two-map route is missing",
            )
            require(
                "dead-forest-layered-hunt" in content["mission_options"]["dead-forest-drill"],
                "packaged layered hunt cannot be selected",
            )
            assets = {}
            for path in (
                "/",
                "/static/app.js",
                "/static/task-start-preview.js",
                "/static/offline-run-stop.js",
                "/static/saved-run-events.js",
                "/static/app.css",
                "/static/desktop-observation.js",
                "/static/owned-desktop-practice.js",
            ):
                with urlopen(origin + path, timeout=5) as reply:
                    raw = reply.read()
                require(bool(raw), f"installed workbench served an empty asset: {path}")
                if path == "/":
                    require(b'id="saved-results-workspace"' in raw, "saved-result UI is missing")
                    require(
                        b'id="task-start-confirm"' in raw and b'id="task-start-history"' in raw,
                        "explicit task preview and start history UI are missing",
                    )
                    require(
                        b'id="offline-run-stop-request"' in raw
                        and b'id="offline-run-stop-status"' in raw
                        and b'id="offline-run-stop-read"' in raw,
                        "cooperative offline task stop UI is missing",
                    )
                    require(b'id="acceptance-form"' in raw, "acceptance UI is missing")
                    require(
                        b'id="acceptance-environment-capture"' in raw
                        and b'id="acceptance-environment-facts"' in raw,
                        "installed environment evidence UI is missing",
                    )
                    require(b'id="feedback-preview-section"' in raw, "local feedback UI is missing")
                    require(
                        b'id="view-desktop-observation"' in raw,
                        "read-only window observation UI is missing",
                    )
                    require(
                        b'id="view-owned-desktop-practice"' in raw,
                        "explicit owned-window practice UI is missing",
                    )
                    require(
                        b'id="owned-desktop-practice-feedback"' in raw
                        and b'id="feedback-owned-panel"' in raw
                        and b'id="feedback-preview-owned"' in raw,
                        "saved owned-practice feedback UI is missing",
                    )
                assets[path] = hashlib.sha256(raw).hexdigest()
            observation_catalog = request_json(origin, "/api/desktop-observation")
            require(
                observation_catalog.get("sessions") == []
                and observation_catalog.get("active_id") is None
                and type(observation_catalog.get("available")) is bool,
                "opening the installed observation entry must not start a window job",
            )
            owned_practice_catalog = request_json(origin, "/api/owned-desktop-practice")
            require(
                owned_practice_catalog.get("scope") == "project_owned_native_desktop_visual_loop"
                and owned_practice_catalog.get("sessions") == []
                and owned_practice_catalog.get("active_id") is None
                and type(owned_practice_catalog.get("available")) is bool
                and owned_practice_catalog.get("real_client_result") is False
                and owned_practice_catalog.get("ready_for_user_acceptance") is False,
                "opening the installed practice entry must not create a child or attempt",
            )
            try:
                request_json(
                    origin,
                    "/api/owned-desktop-practice/sessions/" + "0" * 32 + "/feedback",
                )
            except HTTPError as error:
                require(error.code == 404, "unknown owned feedback did not remain absent")
            else:
                raise ValueError("a read fabricated owned feedback without a completed practice")
            require(
                request_json(origin, "/api/owned-desktop-practice")["sessions"] == [],
                "reading owned feedback started a practice",
            )
            practice_feedback = verify_installed_feedback_practice(origin)
            case_observations = verify_installed_case_observations(origin)
            environment_case = verify_installed_environment_case(origin, workspace, output)
            before_restart_acceptance = request_json(origin, "/api/acceptance")
            stop_owned_workbench(process)
            command.extend(["--recordings", str(recording_fixture["recordings"])])
            restarted_path = output / "workbench-reopened-server.log"
            restarted_log = restarted_path.open("wb")
            process = subprocess.Popen(
                command,
                cwd=Path.cwd(),
                env=environment,
                stdout=restarted_log,
                stderr=subprocess.STDOUT,
            )
            wait_workbench_listener(process, origin, restarted_path)
            restored = request_json(
                origin, "/api/feedback-practice/sessions/" + practice_feedback["practice_id"]
            )
            require(
                restored["practice_id"] == practice_feedback["practice_id"]
                and restored["example"]["source_manifest_sha256"]
                == practice_feedback["source_manifest_sha256"]
                and sorted(row["source_id"] for row in restored["sources"])
                == practice_feedback["source_ids"],
                "installed practice session or source identities changed after process restart",
            )
            with urlopen(origin + practice_feedback["download_url"], timeout=5) as reply:
                restored_zip = reply.read()
            require(
                hashlib.sha256(restored_zip).hexdigest() == practice_feedback["feedback_sha256"],
                "installed practice download did not survive a real process restart",
            )
            require(
                request_json(origin, "/api/acceptance") == before_restart_acceptance,
                "restoring practice material changed the acceptance catalog",
            )
            practice_feedback["persisted_across_server_process_restart"] = True
            case_base = (
                "/api/acceptance/ledgers/"
                + case_observations["ledger_id"]
                + "/case-sessions/"
                + case_observations["case_session_id"]
            )
            restored_case = request_json(origin, case_base)
            restored_ledger = request_json(
                origin, "/api/acceptance/ledgers/" + case_observations["ledger_id"]
            )["ledger"]
            require(
                restored_case["case_session_id"] == case_observations["case_session_id"]
                and restored_case["revision"] == case_observations["case_revision"]
                and restored_ledger["revision"] == case_observations["ledger_revision"]
                and hashlib.sha256(
                    json.dumps(
                        restored_ledger["history"], sort_keys=True, separators=(",", ":")
                    ).encode()
                ).hexdigest()
                == case_observations["history_sha256"],
                "installed case or immutable observation history changed after process restart",
            )
            with urlopen(origin + case_observations["download_url"], timeout=5) as reply:
                restored_case_zip = reply.read()
            require(
                hashlib.sha256(restored_case_zip).hexdigest()
                == case_observations["feedback_sha256"]
                and request_json(origin, case_base)["revision"] == restored_case["revision"],
                "repeated case download changed fixed bytes or appended duplicate operation",
            )
            case_observations["persisted_across_server_process_restart"] = True
            verify_reopened_environment_case(origin, workspace, environment_case)
            acceptance = verify_installed_acceptance(origin, workspace)
            recording_feedback = verify_installed_recording_feedback(origin, recording_fixture)
            saved_results = request_json(origin, "/api/recording-results")
            require(
                saved_results["configured"] is False
                and saved_results["results"] == []
                and saved_results["inference_performed"] is False
                and Path(saved_results["location"]) == workspace / "recording-results",
                "normal installed entry did not expose its fixed result directory",
            )
            require(
                request_json(origin, "/api/recording-results/reload", {}) == saved_results,
                "empty result reload changed normal installed behavior",
            )
            profile = {
                "schema_version": 1,
                "profile_id": "Installed synthetic preview / throwing star",
                "bindings": [{"key": "J", "skill": "lucky_seven"}],
            }
            confirmation = request_json(
                origin,
                "/api/input-profile/confirmation",
                {
                    "schema_version": 1,
                    "profile": profile,
                    "comparison_source": "live_window_manual_comparison",
                    "source_image": None,
                    "user_confirmed": True,
                    "automatic_skill_recognition": False,
                },
            )
            identity = request_json(
                origin,
                "/api/jobs",
                {
                    "kind": "run",
                    "job": "throwing_star",
                    "map_id": "dead-forest-drill",
                    "mission": "dead-forest-layered-hunt",
                    "seed": 17,
                    "input_profile": profile,
                    "input_confirmation": confirmation,
                },
            )["id"]
            run = wait_job(origin, identity, process)
            require(run["outcome"] == "completed", f"installed packaged route failed: {run}")
            result = run["result"]
            require(
                result["status"] == "completed" and result["independent_goal_check"],
                "installed route lacks its independent goal check",
            )
            require(
                result["maps_visited"] == ["drill_forest_1", "drill_forest_2"],
                "installed route did not visit both practice maps",
            )
            trace_path = workspace / identity / "run" / "trace.jsonl"
            trace = [
                json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()
            ]
            dispatches = [row["execution"].get("input_dispatch") for row in trace]
            casts = [
                item
                for item in dispatches
                if item and item["accepted"] and item["configured_skill"] == "lucky_seven"
            ]
            require(
                len(casts) == 4 and all(item["key"] == "J" for item in casts),
                "installed route did not use the confirmed J key for its four casts",
            )
            require(
                result["input_confirmation"]["receipt_sha256"] == confirmation["receipt_sha256"]
                and all(item["profile_id"] == profile["profile_id"] for item in casts),
                "installed route dispatch lost the confirmed profile binding",
            )
            saved_events = verify_installed_saved_events(
                origin, workspace, identity, process, environment_case["ledger_id"]
            )
            replay_id = request_json(origin, "/api/jobs", {"kind": "replay", "source": identity})[
                "id"
            ]
            replay = wait_job(origin, replay_id, process)
            require(
                replay["outcome"] == "verified"
                and replay["result"]["steps_replayed"] == result["steps"],
                "installed packaged route replay failed",
            )
            return {
                "passed": True,
                "scope": "project_owned_synthetic_practice",
                "examples_argument": None,
                "external_client_input": False,
                "class_id": "throwing_star",
                "map_pack": "dead-forest-drill",
                "mission": "dead-forest-layered-hunt",
                "maps_visited": result["maps_visited"],
                "steps": result["steps"],
                "confirmed_skill_key": "J",
                "casts": len(casts),
                "confirmation_receipt_sha256": confirmation["receipt_sha256"],
                "trace_sha256": hashlib.sha256(trace_path.read_bytes()).hexdigest(),
                "action_replay_verified": True,
                "served_assets_sha256": assets,
                "desktop_observation_entry": {
                    "available": observation_catalog["available"],
                    "initial_sessions": 0,
                    "initial_active_id": None,
                    "catalog_read_only": True,
                    "native_capture_exercised": False,
                },
                "owned_desktop_practice_entry": {
                    "available": owned_practice_catalog["available"],
                    "initial_sessions": 0,
                    "initial_active_id": None,
                    "catalog_read_only": True,
                    "native_execution": False,
                    "feedback_ui_present": True,
                    "unknown_feedback_read_status": 404,
                    "feedback_read_created_no_practice": True,
                    "ready_for_user_acceptance": False,
                },
                "saved_recording_result_viewer_available": True,
                "saved_run_event_viewer": saved_events,
                "acceptance_and_feedback": acceptance,
                "saved_recording_feedback": recording_feedback,
                "packaged_feedback_practice": practice_feedback,
                "user_observations_and_case_evidence": case_observations,
                "environment_case_evidence": environment_case,
                "transport": "real_loopback_http",
                "browser_clicks_tested": False,
            }
        finally:
            try:
                stop_owned_workbench(process)
            finally:
                if restarted_log is not None:
                    restarted_log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--forbid-checkout", type=Path, required=True)
    parser.add_argument("--owned-driver", type=Path, required=True)
    args = parser.parse_args()
    import maple_vision

    module_path = Path(maple_vision.__file__).resolve()
    prefix = Path(sys.prefix).resolve()
    require(
        module_path.is_relative_to(prefix),
        "player verification imported outside the installed environment",
    )
    require(
        not module_path.is_relative_to(args.forbid_checkout.resolve()),
        "player verification imported the checkout",
    )
    require(
        not Path.cwd().resolve().is_relative_to(args.forbid_checkout.resolve()),
        "player verification CWD must be outside the checkout",
    )
    output = args.output_root.resolve()
    require(not output.exists(), "installed-player evidence output must be new")
    output.mkdir(parents=True)
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYTHONUTF8"] = "1"
    executable = prefix / ("Scripts/maple-vision.exe" if os.name == "nt" else "bin/maple-vision")
    workbench = verify_workbench(executable, Path.cwd() / "player-workspace", output, environment)
    native = {
        "status": "not_run",
        "reason": "requires native Windows",
        "scope": "project_owned_native_tk_window",
    }
    if sys.platform == "win32":
        native_output = output / "owned-window-first-use"
        checked = subprocess.run(
            [sys.executable, str(args.owned_driver), "--output", str(native_output)],
            cwd=Path.cwd(),
            env=environment,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
            timeout=60,
        )
        (output / "native-first-use.log").write_text(
            checked.stdout + checked.stderr, encoding="utf-8"
        )
        require(
            checked.returncode == 0, f"installed Tk first-use verification failed: {checked.stderr}"
        )
        from maple_vision import owned_window
        from maple_vision.owned_evidence import verify_owned_window_evidence

        loaded_window = Path(owned_window.__file__).resolve()
        require(
            loaded_window.is_relative_to(prefix),
            "native window imported outside the installed environment",
        )
        verification = verify_owned_window_evidence(native_output)
        native = {
            "status": "passed",
            "scope": "project_owned_native_tk_window",
            "examples_argument": None,
            "loaded_module": str(loaded_window),
            "evidence_directory": native_output.relative_to(output.parent).as_posix(),
            "verification": verification,
            "driver_sha256": hashlib.sha256(args.owned_driver.read_bytes()).hexdigest(),
        }
    result = {
        "schema_version": 1,
        "passed": True,
        "platform": platform.system(),
        "loaded_module": str(module_path),
        "loaded_prefix": str(prefix),
        "working_directory": str(Path.cwd()),
        "installed_player_workbench": workbench,
        "installed_native_first_use": native,
    }
    (output / "summary.json").write_text(
        json.dumps(result, ensure_ascii=True, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()
