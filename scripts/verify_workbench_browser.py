"""Exercise the installed workbench through Chromium against its real HTTP server."""

import argparse
import hashlib
import io
import json
import runpy
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from PIL import Image, ImageDraw
from playwright.sync_api import APIResponse, Browser, Download, Page, Route, expect, sync_playwright

from maple_vision.catalog import canonical_json
from maple_vision.input_bindings import load_input_profile
from maple_vision.map_pack import load_map_pack
from maple_vision.recording_evaluation import review_events, summarize_recording_windows
from maple_vision.scene import ImageFrame


def task_history_layout(page: Page, screenshots: Path | None, name: str) -> dict:
    """Keep original geometry and pixels before a mobile layout assertion can fail."""
    geometry = page.evaluate(
        """() => {
          const describe = element => {
            if (!element) return null;
            const box = element.getBoundingClientRect();
            const style = getComputedStyle(element);
            return {tag: element.tagName, id: element.id, className: element.className,
              left: box.left, right: box.right, top: box.top, bottom: box.bottom,
              width: box.width, height: box.height, clientWidth: element.clientWidth,
              scrollWidth: element.scrollWidth, scrollLeft: element.scrollLeft,
              position: style.position, overflow: style.overflow, clip: style.clip,
              inset: style.inset, offsetParent: element.offsetParent?.tagName || null};
          };
          const elements = Object.fromEntries([
            '#task-start-history', '#task-start-history .table-scroll',
            '#task-start-table', '#task-start-table th:last-child',
            '#task-start-table th:last-child span'
          ].map(selector => [selector, describe(document.querySelector(selector))]));
          return {innerWidth, root: describe(document.documentElement),
            body: describe(document.body), elements,
            overflow: document.documentElement.scrollWidth > innerWidth,
            outsideViewport: [...document.querySelectorAll('#view-runs *')]
              .filter(element => { const b = element.getBoundingClientRect();
                return b.width && b.height && (b.right > innerWidth || b.left < 0); })
              .slice(0, 80).map(describe)};
        }"""
    )
    if screenshots:
        target = screenshots / (name + ".json")
        assert not target.exists(), "preserve original layout evidence"
        target.write_text(
            json.dumps(geometry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        page.screenshot(path=str(screenshots / (name + ".png")), full_page=True)
    return geometry


def verify_task_history_mobile(page: Page, screenshots: Path | None, original: dict) -> dict:
    """Compare only the old header markup, then use the actual scrollable history."""
    header = page.locator("#task-start-table th:last-child")
    original_html = header.inner_html()
    assert original_html == "记录"
    try:
        header.evaluate(
            "element => { element.innerHTML = '<span class=\"sr-only\">查看记录</span>'; }"
        )
        legacy = task_history_layout(page, screenshots, "runs-mobile-authored-old-header")
    finally:
        header.evaluate("(element, html) => { element.innerHTML = html; }", original_html)
    restored = task_history_layout(page, screenshots, "runs-mobile-restored-header")
    assert header.inner_html() == original_html
    assert legacy["overflow"], "authored old header did not reproduce the proposed mechanism"
    assert not restored["overflow"], restored
    wrapper = page.locator("#task-start-history .table-scroll")
    wrapper.evaluate("element => { element.scrollLeft = element.scrollWidth; }")
    button = page.locator("#task-start-list tr").first.locator("button")
    button.scroll_into_view_if_needed()
    visible = button.evaluate(
        """element => {
          const button = element.getBoundingClientRect();
          const wrapper = element.closest('.table-scroll');
          const box = wrapper.getBoundingClientRect();
          return {left: button.left, right: button.right, wrapperLeft: box.left,
            wrapperRight: box.right, scrollLeft: wrapper.scrollLeft};
        }"""
    )
    assert visible["scrollLeft"] > 0
    assert visible["left"] >= visible["wrapperLeft"]
    assert visible["right"] <= visible["wrapperRight"]
    with page.expect_response(
        lambda response: "/api/task-starts/" in response.url and response.request.method == "GET"
    ) as pending:
        button.click()
    response = pending.value
    assert response.status == 200
    raw = response.body()
    record = json.loads(raw)
    expect(page.locator("#task-start-detail-content")).to_contain_text(record["request_id"])
    projection = record["projection"]
    assert projection["job_binding"] == "matched" and projection["job"] is not None
    job = projection["job"]
    outcome_label = {
        "queued": "排队中",
        "running": "运行中",
        "finished": "已执行",
        "cancelled": "已取消",
        "interrupted": "已中断",
        "error": "出错",
        "completed": "目标完成",
        "stopped": "已停止",
        "failed": "目标失败",
    }[job["outcome"] or job["state"]]
    actual_job_text = job["id"][:8] + " · " + outcome_label
    expect(page.locator("#task-start-detail-content > dl").first).to_contain_text(actual_job_text)
    exact_row = page.locator(f'#task-start-list tr[data-request-id="{record["request_id"]}"]')
    expect(exact_row).to_have_count(1)
    expect(exact_row.locator("td").nth(3)).to_have_text(actual_job_text)
    after_read = task_history_layout(page, screenshots, "runs-mobile-history-detail")
    assert not after_read["overflow"], after_read
    if screenshots:
        (screenshots / "runs-mobile-history-response.json").write_bytes(raw)
    return {
        "scope": "real_history_with_authored_old_header_only_dom_comparison",
        "fixed_original": original,
        "authored_old_header": legacy,
        "restored_original": restored,
        "right_edge_button": visible,
        "actual_get": {
            "url": response.url,
            "status": response.status,
            "request_id": record["request_id"],
            "response_bytes": len(raw),
            "response_sha256": hashlib.sha256(raw).hexdigest(),
            "rendered_actual_job_text": actual_job_text,
            "same_projection_rendered_before_screenshot": True,
            "same_projection_in_exact_history_row_before_screenshot": True,
        },
        "after_read": after_read,
    }


def verify_saved_run_events(
    page: Page,
    origin: str,
    screenshots: Path | None,
    name: str,
    workspace: Path | None,
    *,
    stopped: bool = False,
) -> dict:
    """Inspect an existing finished ordinary run; never submit another producer job."""
    selected = page.evaluate("() => ({id:selected, job:detail})")
    identity, job = selected["id"], selected["job"]
    assert job["id"] == identity and job["kind"] == "run" and job["state"] == "finished"
    registration = job["evidence_registration"]
    assert registration["state"] == "registered" and registration["attempt_id"] == identity
    receipt = registration["receipt"]
    assert receipt["attempt_id"] == receipt["source_job_id"] == identity
    prefix = origin + "/api/saved-run-evidence/" + identity + "/events"
    destination = screenshots / ("saved-events-" + name) if screenshots else None
    if destination:
        destination.mkdir(parents=True, exist_ok=False)
    inventory = {item["path"]: item for item in receipt["files"]}
    requests: list[dict] = []
    responses = []
    reads: list[dict] = []
    pictures: list[dict] = []
    selected_events: list[dict] = []
    filters: list[dict] = []
    layouts: list[dict] = []

    def archive(response, label: str) -> bytes:
        raw = response.body()
        row = {
            "url": response.url,
            "status": response.status,
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "file": label,
        }
        reads.append(row)
        if destination:
            assert not (destination / label).exists()
            (destination / label).write_bytes(raw)
        assert response.status == 200, row
        return raw

    def files() -> dict:
        if workspace is None:
            return {}
        root = workspace / identity
        return {
            str(path.relative_to(root)).replace("\\", "/"): {
                "bytes": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }

    def header(value: dict) -> None:
        assert value["attempt_id"] == identity
        assert value["registration_sha256"] == receipt["registration_sha256"]
        assert value["producer"] == receipt["producer"]
        assert value["source_manifest"] == receipt["source_manifest"]
        assert value["trace_sha256"] == inventory["trace.jsonl"]["sha256"]
        assert value["summary_sha256"] == inventory["summary.json"]["sha256"]
        assert value["read_only"] is True
        assert all(
            type(number) is int and number == 0 for number in value["operations_performed"].values()
        )

    def change_category(category: str, *, initial: bool = False) -> dict:
        path = prefix + "?offset=0&limit=16&category=" + category
        with page.expect_response(lambda response: response.url == path) as pending:
            if initial:
                page.click('[data-evidence="events"]')
            else:
                page.select_option("#saved-events-category", category)
        value = json.loads(archive(pending.value, "catalog-" + category + ".json"))
        header(value)
        assert value["page"]["category"] == category
        assert value["trace_rows"] == receipt["trace"]["rows"]
        assert value["event_count"] == value["trace_rows"] + 1
        expect(page.locator("#saved-events-list button")).to_have_count(value["page"]["returned"])
        expect(page.locator("#saved-events-source")).to_contain_text(identity)
        expect(page.locator("#saved-events-status")).to_contain_text(
            str(value["trace_rows"]) + " 个动作 + 1 个终态"
        )
        filters.append(
            {
                "category": category,
                "matching_events": value["page"]["matching_events"],
                "returned": value["page"]["returned"],
            }
        )
        return value

    def select(entry: dict, label: str) -> dict:
        event_id = entry["event_id"]
        path = prefix + "/" + event_id + "?registration_sha256=" + receipt["registration_sha256"]
        with page.expect_response(lambda response: response.url == path) as pending:
            page.locator(f'#saved-events-list button[data-event-id="{event_id}"]').click()
        value = json.loads(archive(pending.value, label + "-detail.json"))
        header(value)
        assert value["event"] == entry
        expect(page.locator("#saved-event-status")).to_contain_text("已读取原事件 " + event_id)
        for side in ("before", "after"):
            data, selector = value[side], "#saved-event-" + side
            frame = data["frame"]
            if not frame["available"]:
                expect(page.locator(selector + "-image")).to_be_hidden()
                expected = (
                    "not_saved" if frame["reason"] == "not_saved" else "没有另存停止请求瞬间的画面"
                )
                expect(page.locator(selector + "-empty")).to_contain_text(expected)
                missing_url = prefix + "/" + event_id + "/frames/" + side
                assert not any(row["url"].startswith(missing_url) for row in requests)
                continue
            picture = page.locator(selector + "-image")
            expect(picture).to_be_visible()
            expect(picture).to_have_attribute("data-attempt-id", identity)
            expect(picture).to_have_attribute("data-event-id", event_id)
            expect(picture).to_have_attribute("data-sha256", frame["sha256"])
            page.wait_for_function(
                "selector => { const image=document.querySelector(selector); "
                "return image.complete && image.naturalWidth > 0; }",
                arg=selector + "-image",
            )
            observed = picture.evaluate("""async image => {
              const canvas = document.createElement('canvas');
              canvas.width = image.naturalWidth; canvas.height = image.naturalHeight;
              const context = canvas.getContext('2d'); context.drawImage(image, 0, 0);
              const rgba = context.getImageData(0, 0, canvas.width, canvas.height).data;
              const rgb = new Uint8Array(canvas.width * canvas.height * 3);
              for (let i=0, j=0; i<rgba.length; i+=4) {
                rgb[j++]=rgba[i]; rgb[j++]=rgba[i+1]; rgb[j++]=rgba[i+2];
              }
              const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', rgb));
              return {width:canvas.width, height:canvas.height,
                rgb_sha256:[...digest].map(b => b.toString(16).padStart(2,'0')).join(''),
                attempt_id:image.dataset.attemptId, event_id:image.dataset.eventId,
                encoded_sha256:image.dataset.sha256, src_is_blob:image.src.startsWith('blob:')};
            }""")
            assert observed["width"] > 0 and observed["height"] > 0 and observed["src_is_blob"]
            assert observed["rgb_sha256"] == frame["rgb_sha256"]
            frame_url = (
                prefix
                + "/"
                + event_id
                + "/frames/"
                + side
                + "?registration_sha256="
                + receipt["registration_sha256"]
            )
            original = next(
                response for response in reversed(responses) if response.url == frame_url
            )
            raw = archive(original, label + "-" + side + ".png")
            assert len(raw) == frame["bytes"] and hashlib.sha256(raw).hexdigest() == frame["sha256"]
            assert inventory[frame["path"]]["sha256"] == frame["sha256"]
            pictures.append(
                {"event_id": event_id, "side": side, "source_path": frame["path"], **observed}
            )
        if entry["event_type"] == "action":
            for field, selector in (
                ("decision", "#saved-event-decision"),
                ("execution", "#saved-event-execution"),
            ):
                action = value[field]["action" if field == "decision" else "applied_action"]
                expect(page.locator(selector)).to_contain_text("（" + action["kind"] + "）")
            if entry["visual_effect"] in (None, "unknown"):
                expect(page.locator("#saved-event-effect")).to_contain_text("未知（unknown）")
            expect(page.locator("#saved-event-before-meta")).to_contain_text(
                "动作边界 " + str(entry["sequence"])
            )
            observation = value["before"]["observation"]
            if observation:
                expect(page.locator("#saved-event-before-meta")).to_contain_text(
                    "原观察序号 " + str(observation["sequence"])
                )
        else:
            assert value["execution"] is None and value["raw_trace_row"] is None
            expect(page.locator("#saved-event-execution")).to_contain_text("没有额外派发")
            if stopped:
                assert (
                    value["terminal"]["status"] == "stopped" and value["stop_evidence"] is not None
                )
                expect(page.locator("#saved-event-terminal-facts")).to_contain_text("operator_stop")
                expect(page.locator("#saved-event-terminal-note")).to_contain_text(
                    "请求瞬间没有另行截图"
                )
        selected_events.append(
            {
                "event_id": event_id,
                "category": entry["category"],
                "decision_kind": entry["action_kind"],
                "visual_effect": entry["visual_effect"],
                "before": value["before"]["frame"],
                "after": value["after"]["frame"],
            }
        )
        return value

    def screenshot(label: str) -> None:
        layout = page.evaluate("""() => ({width:innerWidth,
          root_width:document.documentElement.scrollWidth,
          cards:[...document.querySelectorAll('.saved-event-frame-card')].map(element => {
            const box=element.getBoundingClientRect();
            return {left:box.left,right:box.right,width:box.width};})})""")
        if destination:
            (destination / (label + "-layout.json")).write_text(
                json.dumps(layout, indent=2) + "\n", encoding="utf-8"
            )
            page.screenshot(path=str(destination / (label + ".png")), full_page=True)
        assert layout["root_width"] <= layout["width"], layout
        assert len(layout["cards"]) == 2 and all(
            card["width"] > 0 and card["left"] >= 0 and card["right"] <= layout["width"]
            for card in layout["cards"]
        ), layout
        layouts.append({"name": label, **layout})

    def request_seen(request) -> None:
        requests.append({"url": request.url, "method": request.method})

    def response_seen(response) -> None:
        if response.url.startswith(prefix):
            responses.append(response)

    before_files = files()
    jobs_before = json.loads(archive(page.request.get(origin + "/api/jobs"), "jobs-before.json"))
    catalog_before = json.loads(
        archive(page.request.get(origin + "/api/saved-run-evidence"), "saved-runs-before.json")
    )
    archive(page.request.get(origin + "/api/jobs/" + identity), "selected-job.json")
    page.on("request", request_seen)
    page.on("response", response_seen)
    viewport = page.viewport_size
    complete = False
    try:
        first = change_category("all", initial=True)
        if first["events"] and first["events"][0]["event_type"] == "action":
            select(first["events"][0], "first-action")
            screenshot("first-action-desktop")
        if not stopped:
            if first["trace_rows"] > 8:
                seventh = next(entry for entry in first["events"] if entry["sequence"] == 7)
                select(seventh, "exact-missing-before")
                expect(page.locator("#saved-event-before-empty")).to_contain_text("not_saved")
                expect(page.locator("#saved-event-after-image")).to_be_visible()
                screenshot("exact-missing-before-desktop")
            for category in ("attack", "navigation", "other"):
                filtered = change_category(category)
                assert all(entry["category"] == category for entry in filtered["events"])
                if filtered["events"]:
                    select(filtered["events"][0], category)
                    if category == "attack":
                        screenshot("attack-desktop")
                        page.set_viewport_size({"width": 390, "height": 844})
                        screenshot("attack-mobile")
                        if viewport:
                            page.set_viewport_size(viewport)
        terminal = change_category("terminal")
        assert len(terminal["events"]) == 1 and terminal["events"][0]["event_id"] == "terminal"
        select(terminal["events"][0], "terminal")
        screenshot("terminal-desktop")
        page.set_viewport_size({"width": 390, "height": 844})
        screenshot("terminal-mobile")
        assert all(row["method"] == "GET" for row in requests), requests
        jobs_after = json.loads(archive(page.request.get(origin + "/api/jobs"), "jobs-after.json"))
        catalog_after = json.loads(
            archive(page.request.get(origin + "/api/saved-run-evidence"), "saved-runs-after.json")
        )
        assert jobs_after == jobs_before and catalog_after == catalog_before
        assert files() == before_files
        if destination and workspace:
            shutil.copytree(workspace / identity, destination / "source-job")
        complete = True
    finally:
        page.remove_listener("request", request_seen)
        page.remove_listener("response", response_seen)
        if complete and viewport:
            page.set_viewport_size(viewport)
        if complete:
            page.click('[data-evidence="summary"]')
    return {
        "scope": "real_get_only_event_view_of_existing_ordinary_run",
        "attempt_id": identity,
        "registration_sha256": receipt["registration_sha256"],
        "source_manifest": receipt["source_manifest"],
        "complete_trace_rows": receipt["trace"]["rows"],
        "catalog_filters": filters,
        "selected_events": selected_events,
        "actual_http": reads,
        "rendered_originals": pictures,
        "layouts": layouts,
        "browser_requests": requests,
        "posts": 0,
        "jobs_and_saved_run_catalog_unchanged": True,
        "original_files_before_after": before_files,
        "original_files_unchanged": True,
        "source_copy_retained": bool(destination and workspace),
    }


def recording_window(root: Path, name: str, start: int, pts: list[int], truncated: bool) -> Path:
    session = root / name
    frames = session / "frames"
    frames.mkdir(parents=True)
    rows = []
    for sequence, timestamp in enumerate(pts):
        picture = Image.new("RGB", (160, 90), (50 + 20 * (start + sequence), 80, 120))
        drawing = ImageDraw.Draw(picture)
        # Independent visible figures; the browser selects a region, not a model prediction.
        drawing.rectangle((34, 24, 41, 33), fill=(50, 210, 240))
        drawing.rectangle((32, 34, 43, 51), fill=(50, 210, 240))
        drawing.rectangle((111, 20, 118, 31), fill=(240, 90, 180))
        drawing.rectangle((108, 32, 121, 51), fill=(240, 90, 180))
        pixels = picture.tobytes()
        frame = ImageFrame(sequence, timestamp - pts[0], 160, 90, pixels)
        data = frame.png_bytes()
        file = f"frames/{sequence:06d}.png"
        (session / file).write_bytes(data)
        rows.append(
            {
                "sequence": sequence,
                "timestamp_ms": timestamp - pts[0],
                "file": file,
                "sha256": hashlib.sha256(data).hexdigest(),
                "rgb_sha256": hashlib.sha256(pixels).hexdigest(),
                "source_name": f"video-frame-{start + sequence:06d}",
                "source_sha256": None,
                "width": 160,
                "height": 90,
                "pts": timestamp,
            }
        )
    manifest = {
        "schema_version": 2 if start == 0 else 3,
        "kind": "offline_recording",
        "scope": "user_supplied_recording",
        "source_kind": "mp4",
        "source_uri": "urn:self:browser-workbench",
        "permission": "self_authored",
        "license": "CC0-1.0",
        "source_name": "browser-fixture.mp4",
        "source_sha256": "b" * 64,
        "source_hash_basis": "mp4_file",
        "fps": None,
        "timebase": "video_presentation_ticks",
        "frame_count": len(rows),
        "width": 160,
        "height": 90,
        "max_frames": len(rows),
        "total_source_frames": None,
        "truncated": truncated,
        "completion_reason": "frame_limit" if truncated else "decoder_stopped",
        "frames": rows,
        "video_clock": {"stream_index": 0, "numerator": 1, "denominator": 1000},
    }
    if start:
        manifest["source_start_frame"] = start
    manifest["session_id"] = hashlib.sha256(canonical_json(manifest).encode()).hexdigest()
    (session / "manifest.json").write_text(canonical_json(manifest) + "\n", encoding="utf-8")
    return session


def actor_image_geometry(page: Page) -> dict[str, float]:
    """Measure rendered pixels independently of the application's selection code."""
    return page.locator("#recording-frame").evaluate(
        """image => {
          const bounds = image.getBoundingClientRect();
          const scale = Math.min(bounds.width / image.naturalWidth,
                                 bounds.height / image.naturalHeight);
          return {left: bounds.left + (bounds.width - image.naturalWidth * scale) / 2,
                  top: bounds.top + (bounds.height - image.naturalHeight * scale) / 2,
                  scale, width: image.naturalWidth * scale,
                  height: image.naturalHeight * scale};
        }"""
    )


def draw_actor_box(page: Page, box: list[int], *, reverse: bool = False) -> None:
    expect(page.locator("#recording-target-start")).to_be_enabled()
    if page.locator("#recording-target-clear").is_enabled():
        page.click("#recording-target-clear")
    page.click("#recording-target-start")
    viewport = page.locator("#recording-frame-viewport")
    viewport.scroll_into_view_if_needed()
    geometry = actor_image_geometry(page)
    center = {
        "x": geometry["left"] + (box[0] + box[2]) / 2 * geometry["scale"],
        "y": geometry["top"] + (box[1] + box[3]) / 2 * geometry["scale"],
    }
    viewport.evaluate(
        """(element, center) => {
          const bounds = element.getBoundingClientRect();
          element.scrollBy(center.x - bounds.left - bounds.width / 2,
                           center.y - bounds.top - bounds.height / 2);
        }""",
        center,
    )
    geometry = actor_image_geometry(page)
    # Land inside the boundary pixels to avoid ambiguous fractional display edges.
    points = [(box[0] + 0.2, box[1] + 0.2), (box[2] - 0.2, box[3] - 0.2)]
    if reverse:
        points.reverse()
    first, last = [
        (
            geometry["left"] + x * geometry["scale"],
            geometry["top"] + y * geometry["scale"],
        )
        for x, y in points
    ]
    page.mouse.move(*first)
    page.mouse.down()
    page.mouse.move(*last, steps=5)
    page.mouse.up()
    expect(page.locator("#recording-target-preview")).to_be_visible()


def confirm_actor_box(page: Page) -> None:
    page.locator("#recording-target-reviewer").fill("independent browser review")
    page.locator("#recording-target-subject").fill("left cyan figure")
    expect(page.locator("#recording-target-export")).to_be_disabled()
    page.locator("#recording-target-confirm").check()
    expect(page.locator("#recording-target-export")).to_be_enabled()


def download_actor_box(page: Page) -> dict[str, object]:
    with page.expect_download() as downloaded:
        page.click("#recording-target-export")
    download = downloaded.value
    assert download.suggested_filename == "actor-selection.json"
    with tempfile.TemporaryDirectory(prefix="maple-actor-download-") as folder:
        path = Path(folder) / download.suggested_filename
        download.save_as(path)
        return json.loads(path.read_text(encoding="utf-8"))


def verify_actor_initialization_ui(page: Page, legacy: dict[str, object]) -> None:
    """Bind opt-in mode to the current confirmation and the downloaded response."""
    mode = page.locator("#recording-target-fresh")
    initialization = {
        "mode": "fresh_current_observation",
        "algorithm_version": "manual-anchor-fresh-state-v1",
    }
    expect(mode).not_to_be_checked()
    assert legacy["schema_version"] == 1 and "initialization" not in legacy
    mode.check()
    expect(page.locator("#recording-target-confirm")).not_to_be_checked()
    expect(page.locator("#recording-target-export")).to_be_disabled()
    confirm_actor_box(page)
    fresh = download_actor_box(page)
    assert fresh == {**legacy, "schema_version": 2, "initialization": initialization}

    # Changing the mode twice must still invalidate an in-flight response even if
    # the checkbox is back to the value originally submitted.
    pending: list[tuple[Route, APIResponse]] = []
    pattern = "**/api/recordings/*/actor-selection"

    def hold(route: Route) -> None:
        pending.append((route, route.fetch()))

    rejected_downloads: list[Download] = []

    def record_download(download: Download) -> None:
        rejected_downloads.append(download)

    page.on("download", record_download)
    page.route(pattern, hold)
    confirm_actor_box(page)
    page.click("#recording-target-export")
    deadline = time.monotonic() + 5
    while not pending and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert pending, "mode-bound selection request was not intercepted"
    mode.uncheck()
    mode.check()
    expect(page.locator("#recording-target-confirm")).not_to_be_checked()
    route, response = pending.pop()
    assert response.status == 200
    route.fulfill(response=response)
    page.wait_for_timeout(150)
    assert not rejected_downloads, "changing the mode did not invalidate the old response"
    expect(page.locator("#recording-target-export")).to_be_disabled()
    page.unroute(pattern)

    # Source/frame/bbox may all be correct while the server returns a different
    # initialization contract. Refuse both silent downgrade and silent upgrade.
    for requested_fresh in (True, False):
        mode.set_checked(requested_fresh)
        confirm_actor_box(page)

        def wrong_mode(route: Route) -> None:
            response = route.fetch()
            assert response.status == 200
            document = response.json()
            if requested_fresh:
                assert document["initialization"] == initialization
                document["schema_version"] = 1
                del document["initialization"]
            else:
                assert document["schema_version"] == 1
                document["schema_version"] = 2
                document["initialization"] = initialization
            route.fulfill(response=response, json=document)

        page.route(pattern, wrong_mode)
        page.click("#recording-target-export")
        expect(page.locator("#recording-target-status")).to_contain_text("导出失败")
        expect(page.locator("#recording-target-confirm")).not_to_be_checked()
        expect(page.locator("#recording-target-export")).to_be_disabled()
        assert not rejected_downloads, "a different initialization mode was downloaded"
        page.unroute(pattern)
    page.remove_listener("download", record_download)
    expect(mode).not_to_be_checked()


def verify_actor_selection_ui(page: Page, url: str, screenshots: Path | None) -> None:
    """Exercise real pointer events, downloads, source clocks and stale responses."""
    expected_box = [32, 24, 44, 52]
    sessions = page.request.get(url + "/api/recordings").json()
    second = next(session for session in sessions if session.get("source_start_frame", 0) == 2)
    detail = page.request.get(url + "/api/recordings/" + second["session_id"]).json()
    draw_actor_box(page, expected_box)
    confirm_actor_box(page)
    if screenshots is not None:
        screenshots.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(screenshots / "actor-selection-desktop.png"), full_page=True)
    selection = download_actor_box(page)
    assert selection["kind"] == "recording_actor_selection"
    assert selection["source"]["session_id"] == second["session_id"]
    assert selection["anchor"]["source_sequence"] == 3
    assert selection["anchor"]["timestamp_ms"] == 140  # Local clock, not coverage's 260 ms.
    assert selection["anchor"]["bbox"] == expected_box
    assert selection["anchor"]["rgb_sha256"] == detail["frames"][1]["rgb_sha256"]
    verify_actor_initialization_ui(page, selection)

    # Delay a previously requested image, then select a different frame before it arrives.
    pending_images: list[Route] = []
    pattern = "**/api/recording-coverages/*/frames/2"
    page.route(pattern, lambda route: pending_images.append(route))
    seek = page.locator("#recording-source-frame")
    seek.fill("2")
    seek.press("Enter")
    expect(page.locator("#recording-frame-caption")).to_contain_text("源帧 2")
    expect(page.locator("#recording-target-start")).to_be_disabled()
    deadline = time.monotonic() + 5
    while not pending_images and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert pending_images, "frame request was not intercepted"
    seek.fill("3")
    seek.press("Enter")
    expect(page.locator("#recording-target-start")).to_be_enabled()
    draw_actor_box(page, expected_box)
    held_image = pending_images.pop()
    image_response = page.request.get(held_image.request.url)
    held_image.fulfill(response=image_response)
    page.wait_for_timeout(100)
    page.unroute(pattern)
    expect(page.locator("#recording-frame-caption")).to_contain_text("源帧 3")
    assert page.locator("#recording-frame").evaluate(
        """image => {
          const canvas = document.createElement('canvas'); canvas.width=1; canvas.height=1;
          const context = canvas.getContext('2d'); context.drawImage(image, 0, 0);
          return Array.from(context.getImageData(0, 0, 1, 1).data).slice(0, 3);
        }"""
    ) == [110, 80, 120]

    # Finish a real API response only after the user has changed the selected frame.
    pending_exports = []
    export_pattern = "**/api/recordings/*/actor-selection"

    def hold_export(route: Route) -> None:
        pending_exports.append((route, route.fetch()))

    page.route(export_pattern, hold_export)
    stale_downloads = []

    def record_stale_download(download: Download) -> None:
        stale_downloads.append(download)

    page.on("download", record_stale_download)
    confirm_actor_box(page)
    page.click("#recording-target-export")
    deadline = time.monotonic() + 5
    while not pending_exports and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert pending_exports, "selection request was not intercepted"
    seek.fill("2")
    seek.press("Enter")
    expect(page.locator("#recording-target-confirm")).not_to_be_checked()
    held_export, response = pending_exports.pop()
    assert response.status == 200
    held_export.fulfill(response=response)
    page.wait_for_timeout(150)
    assert not stale_downloads, "a stale actor selection was downloaded"
    page.remove_listener("download", record_stale_download)
    page.unroute(export_pattern)
    expect(page.locator("#recording-target-export")).to_be_disabled()

    # Repeat the exact source-pixel choice in a narrow viewport, in reverse drag order.
    page.set_viewport_size({"width": 390, "height": 844})
    draw_actor_box(page, expected_box, reverse=True)
    confirm_actor_box(page)
    if screenshots is not None:
        page.screenshot(path=str(screenshots / "actor-selection-mobile.png"), full_page=True)
    mobile_selection = download_actor_box(page)
    assert mobile_selection["anchor"]["bbox"] == expected_box
    assert mobile_selection["anchor"]["source_sequence"] == 2
    assert mobile_selection["anchor"]["timestamp_ms"] == 0
    assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
    page.click("#recording-target-zoom")
    draw_actor_box(page, expected_box)
    confirm_actor_box(page)
    zoomed_selection = download_actor_box(page)
    assert zoomed_selection["anchor"]["bbox"] == expected_box
    assert zoomed_selection["anchor"]["rgb_sha256"] == detail["frames"][0]["rgb_sha256"]
    page.click("#recording-target-zoom")
    page.set_viewport_size({"width": 1280, "height": 850})


def verify_saved_recording_results(page: Page, url: str, screenshots: Path | None) -> None:
    """Browse independently authored archives through the normal workspace entry."""
    catalog = page.request.get(url + "/api/recording-results").json()
    assert catalog["ready"] and catalog["inference_performed"] is False
    identity = catalog["results"][0]["id"]
    detail = page.request.get(url + "/api/recording-results/" + identity).json()
    assert detail["checks"]["inference_performed"] is False
    assert detail["checks"]["metrics_recomputed"] is False
    canvas = page.locator("#saved-result-canvas")
    expect(canvas).to_be_visible()
    expect(canvas).to_have_attribute("data-source-sequence", "5")
    expect(page.locator("#saved-result-frame-caption")).to_contain_text("原片 250 ms · 窗口 0 ms")
    expect(page.locator("#saved-result-score-metrics")).to_contain_text("33.33%")
    expect(page.locator("#saved-result-score-metrics")).to_contain_text("无可评分分母")
    expect(page.locator("#saved-results-checks")).to_contain_text("未运行模型")
    expect(page.locator("#saved-result-initialization")).to_be_hidden()
    # Compare the real rendered canvas after toggling saved overlays and references.
    overlaid = canvas.evaluate("canvas => canvas.toDataURL()")
    page.select_option("#saved-result-overlay", "none")
    page.locator("#saved-result-references").uncheck()
    plain = canvas.evaluate("canvas => canvas.toDataURL()")
    assert overlaid != plain, "the stored trace/reference overlay was not rendered"
    assert canvas.evaluate(
        "canvas => Array.from(canvas.getContext('2d').getImageData(16, 30, 1, 1).data)"
    ) == [40, 130, 225, 255]
    page.select_option("#saved-result-overlay", "tracks")
    tracks_only = canvas.evaluate("canvas => canvas.toDataURL()")
    assert tracks_only != plain, "the saved track layer was not rendered"
    page.select_option("#saved-result-overlay", "none")
    page.locator("#saved-result-references").check()
    references_only = canvas.evaluate("canvas => canvas.toDataURL()")
    assert references_only != plain, "the independent reference layer was not rendered"
    assert references_only != tracks_only, "reference and prediction layers were conflated"
    page.select_option("#saved-result-overlay", "tracks")
    page.select_option("#saved-result-filter", "miss")
    page.click("#saved-result-issue-next")
    expect(canvas).to_have_attribute("data-source-sequence", "6")
    expect(page.locator("#saved-result-frame-caption")).to_contain_text("原片 300 ms · 窗口 50 ms")
    expect(page.locator("#saved-result-frame-status")).to_contain_text("目标已失效")
    expect(page.locator("#saved-result-issue-status")).to_contain_text("漏掉可见目标")
    page.click("#saved-result-issue-next")
    expect(canvas).to_have_attribute("data-source-sequence", "7")
    page.click("#saved-result-issue-next")
    expect(page.locator("#saved-result-issue-status")).to_have_text("后续没有此类问题标记。")
    seek = page.locator("#saved-result-source-frame")
    seek.fill("5")
    seek.press("Enter")
    expect(canvas).to_have_attribute("data-source-sequence", "5")
    page.click("#saved-result-play")
    expect(canvas).to_have_attribute("data-source-sequence", "7")
    expect(page.locator("#saved-result-play")).to_have_text("▷")

    # A delayed old image must not replace a newer frame or restore old diagnostics.
    pending: list[Route] = []
    pattern = "**/api/recording-results/*/frames/1/image"
    page.route(pattern, lambda route: pending.append(route))
    seek.fill("6")
    seek.press("Enter")
    expect(canvas).not_to_be_visible()
    deadline = time.monotonic() + 5
    while not pending and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert pending, "saved source image was not intercepted"
    seek.fill("7")
    seek.press("Enter")
    expect(canvas).to_be_visible()
    expect(canvas).to_have_attribute("data-source-sequence", "7")
    route = pending.pop()
    route.fulfill(response=page.request.get(route.request.url))
    page.wait_for_timeout(100)
    page.unroute(pattern)
    expect(canvas).to_have_attribute("data-source-sequence", "7")
    expect(page.locator("#saved-result-frame-caption")).to_contain_text("原片 350 ms · 窗口 100 ms")

    page.locator("#saved-result-preview-details summary").click()
    expect(page.locator("#saved-result-preview")).to_be_visible()
    expect(page.locator("#saved-result-preview-status")).to_contain_text("3 个采样帧")
    if screenshots is not None:
        screenshots.mkdir(parents=True, exist_ok=True)
        page.screenshot(
            path=str(screenshots / "saved-recording-result-desktop.png"), full_page=True
        )
    page.locator("#saved-result-preview-details summary").click()
    page.set_viewport_size({"width": 390, "height": 844})
    page.click("#saved-result-zoom")
    expect(page.locator("#saved-result-zoom")).to_have_attribute("aria-pressed", "true")
    assert page.locator("#saved-result-viewport").evaluate(
        "viewport => viewport.scrollWidth > viewport.clientWidth"
    )
    assert page.locator("#saved-result-viewport").evaluate(
        "viewport => { viewport.scrollLeft = viewport.scrollWidth; "
        "return viewport.scrollLeft > 0; }"
    )
    page.click("#saved-result-prev")
    expect(canvas).to_have_attribute("data-source-sequence", "6")
    assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
    if screenshots is not None:
        page.screenshot(path=str(screenshots / "saved-recording-result-mobile.png"), full_page=True)
    page.click("#saved-results-reload")
    expect(canvas).to_be_visible()
    expect(canvas).to_have_attribute("data-source-sequence", "5")
    expect(page.locator("#saved-result-zoom")).to_have_attribute("aria-pressed", "false")
    page.set_viewport_size({"width": 1280, "height": 850})
    fresh = next(
        result for result in catalog["results"] if result["title"] == "新观察段 · 独立绘制示例"
    )
    fresh_detail = page.request.get(url + "/api/recording-results/" + fresh["id"]).json()
    assert fresh_detail["checks"]["inference_performed"] is False
    assert fresh_detail["checks"]["metrics_recomputed"] is False
    page.select_option("#saved-results-select", fresh["id"])
    expect(page.locator("#saved-result-initialization")).to_be_visible()
    expect(page.locator("#saved-result-initialization")).to_contain_text("观察起点为源帧 5")
    expect(page.locator("#saved-result-initialization")).to_contain_text(
        "从本帧开始新观察段；不承接此前人物轨迹"
    )
    expect(page.locator("#saved-result-source-json")).to_contain_text(
        fresh_detail["tracking_report"]["tracking_window_id"]
    )
    expect(canvas).to_be_visible()
    expect(canvas).to_have_attribute("data-source-sequence", "5")
    if screenshots is not None:
        page.screenshot(path=str(screenshots / "saved-fresh-segment-result.png"), full_page=True)
    page.select_option("#saved-results-select", identity)
    expect(page.locator("#saved-result-source-json")).to_contain_text(
        detail["tracking_report"]["tracking_window_id"]
    )
    expect(page.locator("#saved-result-initialization")).to_be_hidden()
    expect(canvas).to_be_visible()


def verify_map_studio(page: Page, screenshots: Path | None = None) -> dict[str, object]:
    page.get_by_role("link", name="编辑合成地图包").click()
    page.locator("#example").click()
    expect(page.locator("#export")).to_be_enabled()
    page.get_by_text("地图校验详情", exact=True).click()
    expect(page.locator("#hash")).to_be_visible()
    original_hash = page.locator("#hash").inner_text()
    page.select_option("#map", "drill_forest_2")
    coordinate = page.get_by_label("横坐标 X", exact=True)
    original_spawn = coordinate.input_value()
    # Keep a valid response in flight, then edit the same draft again.
    held: list[Route] = []
    pattern = "**/api/map-studio/validate"
    page.route(pattern, lambda route: held.append(route))
    coordinate.fill("22")
    with page.expect_request(pattern):
        page.locator("#validate").click()
    coordinate.fill("999")
    assert len(held) == 1
    with page.expect_response(pattern) as response:
        held[0].continue_()
    assert response.value.json()["content"]["maps"][1]["spawn_x"] == 22
    page.unroute(pattern)
    page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    expect(page.locator("#status")).to_contain_text("等待校验")
    expect(page.locator("#export")).to_be_disabled()
    page.locator("#validate").click()
    expect(page.locator("#status")).to_contain_text("spawn_x")
    expect(page.locator("#export")).to_be_disabled()
    page.locator("#restore").click()
    expect(coordinate).to_have_value(original_spawn)
    expect(page.locator("#hash")).to_have_text(original_hash)
    expect(page.locator("#export")).to_be_enabled()
    expect(page.locator("#restore")).to_be_disabled()
    coordinate.fill("21")
    page.locator("#validate").click()
    expect(page.locator("#export")).to_be_enabled()
    assert original_hash != page.locator("#hash").inner_text()
    if screenshots is not None:
        page.screenshot(path=str(screenshots / "map-studio-validated.png"), full_page=True)
    with page.expect_download() as pending:
        page.locator("#export").click()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "map-pack.json"
        pending.value.save_as(path)
        pack = load_map_pack(path)
        assert pack.get("drill_forest_2").spawn_x == 21
        expect(page.locator("#hash")).to_contain_text(pack.content_sha256)
        page.locator("#import").set_input_files(path)
        expect(page.locator("#map")).to_have_value("drill_forest_1")
        expect(page.locator("#hash")).to_contain_text(pack.content_sha256)
    page.locator("#import").set_input_files(
        {"name": "duplicate.json", "mimeType": "application/json", "buffer": b'{"x":1,"x":2}'}
    )
    expect(page.locator("#status")).to_contain_text("duplicate JSON key")
    expect(page.locator("#export")).to_be_disabled()
    page.get_by_role("link", name="返回地图路线").click()
    return {"edited_map": "drill_forest_2", "spawn_x": 21, "content_sha256": pack.content_sha256}


def verify_player_metronome(
    browser: Browser, url: str, screenshots: Path | None
) -> dict[str, object]:
    with browser.new_context(viewport={"width": 1280, "height": 850}) as context:
        page = context.new_page()
        errors: list[str] = []
        writes: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda req: writes.append(req.url) if req.method == "POST" else None)
        # Count successful native tone starts without replacing the audio output or the scheduler.
        page.add_init_script("""
            window.toneProbe = {starts: 0, contexts: []};
            window.AudioContext = class extends AudioContext {
              constructor(...args) { super(...args); toneProbe.contexts.push(this); }
            };
            const startTone = OscillatorNode.prototype.start;
            OscillatorNode.prototype.start = function(...args) {
              const result = startTone.apply(this, args);
              toneProbe.starts++;
              return result;
            };
        """)
        page.clock.install(time="2026-01-01T00:00:00Z")
        page.goto(url)
        page.locator('[data-view="player-tools"]').click()
        expect(page.locator("#view-player-tools")).to_be_visible()
        page.clock.pause_at("2026-01-01T00:10:00Z")
        interval = page.locator("#metronome-interval")
        start = page.locator("#metronome-start")
        restart = page.locator("#metronome-restart")
        stop = page.locator("#metronome-stop")
        sound = page.locator("#metronome-sound")
        beats = page.locator("#metronome-beats")
        remaining = page.locator("#metronome-remaining")
        status = page.locator("#metronome-status")
        expect(interval).to_have_value("6.75")
        expect(remaining).to_have_text("6.75")
        expect(beats).to_have_text("0")
        expect(sound).to_be_checked()
        expect(restart).to_be_disabled()
        expect(stop).to_be_disabled()
        for invalid in ["0.24", "3600.01", "0.751"]:
            interval.fill(invalid)
            assert not interval.evaluate("field => field.checkValidity()")
            start.evaluate("button => button.click()")
            expect(stop).to_be_disabled()
        interval.fill("0.75")
        start.click()
        expect(start).to_be_disabled()
        expect(status).to_contain_text("计时中")
        page.clock.run_for(400)
        assert 0 < float(remaining.inner_text()) < 0.75
        restart.press("Enter")
        restart.press("Space")
        page.clock.run_for(480)
        expect(beats).to_have_text("0")
        assert page.evaluate("toneProbe.starts") == 0
        page.locator('[data-view="player-tools"]').press("Space")
        page.clock.run_for(350)
        expect(beats).to_have_text("1")
        assert page.locator("#metronome-pulse").evaluate("dot => dot.classList.contains('on-beat')")
        assert page.evaluate("toneProbe.starts") == 1
        page.clock.run_for(1500)
        expect(beats).to_have_text("3")
        assert page.evaluate("toneProbe.starts") == 3
        sound.uncheck()
        page.clock.run_for(750)
        expect(beats).to_have_text("4")
        assert page.evaluate("toneProbe.starts") == 3
        sound.check()
        page.clock.run_for(750)
        expect(beats).to_have_text("5")
        assert page.evaluate("toneProbe.starts") == 4
        if screenshots is not None:
            screenshots.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screenshots / "player-metronome.png"))

        page.evaluate("""() => {
            Object.defineProperty(document, "hidden", {configurable: true, value: true});
            Object.defineProperty(document, "visibilityState", {
                configurable: true, value: "hidden"
            });
            window.dispatchEvent(new Event("blur"));
            document.dispatchEvent(new Event("visibilitychange"));
        }""")
        expect(stop).to_be_enabled()
        page.clock.fast_forward(8_250)
        page.evaluate("""() => {
            delete document.hidden;
            delete document.visibilityState;
            document.dispatchEvent(new Event("visibilitychange"));
        }""")
        expect(stop).to_be_enabled()
        jumps = int(beats.inner_text()) - 5
        audible_jumps = page.evaluate("toneProbe.starts") - 4
        assert 0 <= jumps <= 1 and 0 <= audible_jumps <= 1
        page.clock.run_for(750)
        expect(beats).to_have_text(str(6 + jumps))
        assert page.evaluate("toneProbe.starts") == 5 + audible_jumps
        stop.click()
        expect(start).to_be_enabled()
        expect(stop).to_be_disabled()
        expect(status).to_contain_text("已停止")
        assert page.evaluate("toneProbe.contexts.every(ctx => ctx.state === 'closed')")
        after_stop = (beats.inner_text(), page.evaluate("toneProbe.starts"))
        page.clock.run_for(2_250)
        assert after_stop == (beats.inner_text(), page.evaluate("toneProbe.starts"))

        start.click()
        expect(beats).to_have_text("0")
        page.locator('[data-view="content"]').click()
        expect(page.locator("#view-content")).to_be_visible()
        page.clock.run_for(2_250)
        page.locator('[data-view="player-tools"]').click()
        expect(start).to_be_enabled()
        expect(restart).to_be_disabled()
        expect(beats).to_have_text("0")
        assert page.evaluate("toneProbe.starts") == after_stop[1]
        start.click()
        page.evaluate("""() => addEventListener("pagehide", event => {
            sessionStorage.setItem("verify-metronome-pagehide", JSON.stringify({
              trusted: event.isTrusted, stopped: document.querySelector("#metronome-stop").disabled
            }));
        }, {once: true})""")
        page.goto(url + "/?after-metronome")
        assert page.evaluate("JSON.parse(sessionStorage.getItem('verify-metronome-pagehide'))") == {
            "trusted": True,
            "stopped": True,
        }
        assert not writes and not errors, (writes, errors)
        return {
            "default_interval_seconds": 6.75,
            "normal_interval_seconds": 0.75,
            "normal_beats": 5,
            "native_tone_starts_with_one_muted_interval": 4,
            "beats_after_8_25_second_clock_jump": jumps,
            "tones_after_8_25_second_clock_jump": audible_jumps,
            "keyboard_button_restart_and_manual_stop": True,
            "blur_and_synthetic_hidden_visibility_retained_timer": True,
            "route_exit_and_trusted_pagehide_stopped": True,
            "http_posts": len(writes),
        }


def verify_boss_timer(browser: Browser, url: str, screenshots: Path | None) -> dict[str, object]:
    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url + "/#player-tools")
        panel = page.locator("#boss-timer")
        expect(panel.get_by_text("尚无登记记录。")).to_be_visible()
        panel.get_by_label("BOSS 名称").fill("测试山丘")
        panel.get_by_label("间隔单位").select_option("1")
        rows = panel.locator("tbody tr")
        for index, (channel, interval) in enumerate([("3", "75"), ("6", ""), ("3", "45")], 1):
            panel.get_by_label("频道", exact=True).fill(channel)
            panel.get_by_label("自定间隔（可选）").fill(interval)
            panel.get_by_role("button", name="登记现在").click()
            expect(rows).to_have_count(index)

    # A fresh browser profile shares only the server workspace with the first profile.
    with browser.new_context(viewport={"width": 390, "height": 844}) as reopened:
        fresh = reopened.new_page()
        fresh.on("pageerror", lambda error: errors.append(str(error)))
        fresh.goto(url + "/#player-tools")
        panel = fresh.locator("#boss-timer")
        rows = panel.locator("tbody tr")
        expect(rows).to_have_count(3)
        expect(rows.first.locator("[data-due]")).to_be_visible()
        expect(rows.nth(1).locator("td").nth(4)).to_have_text("—")
        expect(rows.last.locator("[data-due]")).to_have_count(0)
        expect(panel.locator('[data-action="more"]')).to_be_hidden()
        receipts = fresh.request.get(url + "/api/player-tools/boss-timer").json()["records"]
        assert [(row["channel"], row["interval_seconds"]) for row in receipts] == [
            (3, 45),
            (6, None),
            (3, 75),
        ]
        assert len({row["id"] for row in receipts}) == 3
        assert int(rows.first.locator("[data-due]").get_attribute("data-due")) == (
            receipts[0]["recorded_at"] + 45
        )
        rows.last.locator("summary").click()
        expect(rows.last.locator("code")).to_contain_text(receipts[-1]["id"])
        assert fresh.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors, errors
        if screenshots is not None:
            panel.screenshot(path=str(screenshots / "boss-timer-mobile.png"))
        return {"channels": [3, 6], "retained_records": len(receipts), "latest_countdowns": 1}


def verify(
    url: str, executable: str, screenshots: Path | None = None, workspace: Path | None = None
) -> dict[str, object]:
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            executable_path=executable,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        page = browser.new_page(viewport={"width": 1280, "height": 850})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        expect(page.locator("#connection-label")).to_have_text("本机已连接")
        page.click('[data-view="recordings"]')
        expect(page.locator("#recording-frame")).to_be_visible()
        expect(page.locator("#recording-evidence")).to_contain_text("attack_motion_visible")
        expect(page.locator("#recording-frame-caption")).to_contain_text("源帧 0")
        expect(page.locator("#recording-event-status")).to_contain_text("共 2 条")
        page.click("#recording-event-next")
        expect(page.locator("#recording-frame-caption")).to_contain_text("源帧 1")
        expect(page.locator("#recording-event-status")).to_contain_text("接绳可见")
        page.click("#recording-event-next")
        expect(page.locator("#recording-frame-caption")).to_contain_text("源帧 2")
        expect(page.locator("#recording-event-status")).to_contain_text("攻击动作可见")
        page.click("#recording-event-prev")
        expect(page.locator("#recording-frame-caption")).to_contain_text("源帧 1")
        seek = page.locator("#recording-source-frame")
        seek.fill("3")
        seek.press("Enter")
        expect(page.locator("#recording-frame-caption")).to_contain_text("源帧 3 · 窗口帧 1")
        try:
            verify_actor_selection_ui(page, url, screenshots)
            verify_saved_recording_results(page, url, screenshots)
        except Exception:
            if screenshots is not None:
                screenshots.mkdir(parents=True, exist_ok=True)
                page.screenshot(
                    path=str(screenshots / "actor-selection-failure.png"), full_page=True
                )
            raise
        tail = (
            page.locator("#recording-select option")
            .filter(has_text="单窗口")
            .filter(has_text="2–3")
        )
        page.select_option("#recording-select", value=tail.get_attribute("value"))
        expect(seek).to_have_attribute("min", "2")
        seek.fill("3")
        seek.press("Enter")
        expect(page.locator("#recording-frame-caption")).to_contain_text("源帧 3 · 窗口帧 1")
        seek.fill("1")
        seek.press("Enter")
        assert not seek.evaluate("(field) => field.checkValidity()")
        expect(page.locator("#recording-frame-caption")).to_contain_text("源帧 3 · 窗口帧 1")
        page.click('[data-view="trial"]')
        expect(page.locator("#trial-status")).to_have_text("四栏已复验")
        expect(page.locator("#trial-lanes .content-group")).to_have_count(4)
        expect(page.locator("#trial-json")).to_contain_text('"raw_pixels_reverified": false')
        expect(page.locator("#trial-json")).to_contain_text('"wrong_profile_denials": 12')
        page.click('[data-view="runs"]')
        page.select_option("#class-select", "archer")
        page.select_option("#map-select", "three-map-fixture")
        page.select_option("#fault-select", "persistent_dropout")
        page.click("#submit-run")
        expect(page.locator("#task-start-confirm")).to_be_enabled()
        page.click("#task-start-confirm")
        expect(page.locator("#detail-status")).to_have_text("已停止", timeout=30000)
        expect(page.locator("#replay-frame")).to_be_visible()
        page.click("#frame-next")
        page.click('[data-evidence="trace"]')
        expect(page.locator("#trace-page")).to_have_text("1–4")
        page.click("#trace-next")
        expect(page.locator("#trace-page")).to_have_text("5–8")
        for action in ["replay", "reinfer", "export_bundle", "verify_bundle"]:
            page.select_option("#run-kind", action)
            expect(page.locator("#submit-run")).to_be_enabled()
            page.click("#submit-run")
            expect(page.locator("#detail-heading")).to_contain_text(
                {
                    "replay": "动作重放",
                    "reinfer": "感知重推理",
                    "export_bundle": "导出分层包",
                    "verify_bundle": "验证分层包",
                }[action]
            )
            expect(page.locator("#detail-status")).to_have_text("校验完成", timeout=30000)
        page.select_option("#run-kind", "run")
        page.select_option("#map-select", "builtin")
        page.select_option("#class-select", "assassin")
        page.select_option("#fault-select", "none")
        page.select_option("#mission-select", "talk-then-clear")
        page.click("#submit-run")
        expect(page.locator("#task-start-confirm")).to_be_enabled()
        page.click("#task-start-confirm")
        expect(page.locator("#detail-status")).to_have_text("目标完成", timeout=30000)
        page.click('[data-evidence="summary"]')
        expect(page.locator("#evidence-json")).to_contain_text("mission_evidence")
        page.reload()
        expect(page.locator("#connection-label")).to_have_text("本机已连接")
        page.click('[data-view="simulator"]')
        page.select_option("#sim-class", "bandit")
        page.click("#sim-create")
        expect(page.locator("#sim-clock")).to_contain_text("第 0 帧")
        page.select_option("#sim-action", "move")
        page.click("#sim-step")
        expect(page.locator("#sim-clock")).to_contain_text("第 1 帧")
        page.click("#sim-save")
        expect(page.locator("#sim-outcome")).to_have_text("已保存当前状态")
        page.click("#sim-reset")
        expect(page.locator("#sim-clock")).to_contain_text("第 0 帧")
        page.click("#sim-restore")
        expect(page.locator("#sim-clock")).to_contain_text("第 1 帧")
        page.reload()
        expect(page.locator("#sim-clock")).to_contain_text("第 1 帧")
        page.click('[data-view="routes"]')
        page.select_option("#route-graph", "cms_east_hill")
        page.select_option("#route-source", "henesys")
        page.select_option("#route-target", "mushroom_forest")
        page.locator("#route-form button").click()
        expect(page.locator("#route-steps li")).to_have_count(4)
        expect(page.locator("#route-steps li").last).to_contain_text("青蘑菇树林")
        map_studio_result = verify_map_studio(page, screenshots)
        page.click('[data-view="keys"]')
        page.fill("#keys-character", "示例区 / 一号")
        row_image = Image.new("RGB", (200, 32), "white")
        row_image.paste("navy", (82, 6, 98, 26))
        row_file = io.BytesIO()
        row_image.save(row_file, format="PNG")
        page.locator("#keys-image-file").set_input_files(
            {"name": "row.png", "mimeType": "image/png", "buffer": row_file.getvalue()}
        )
        page.click("#keys-row-start")
        image = page.locator("#keys-image")
        image.click(position={"x": 10, "y": 16})
        image.click(position={"x": 170, "y": 16})
        expect(page.locator(".key-review-cell")).to_have_count(9)
        expect(page.locator("#keys-row-status")).to_contain_text("深色内容候选 G。")
        page.locator(".key-review-cell").filter(has_text="G").click()
        page.locator(".key-review-cell").filter(has_text="F").click()
        page.click("#keys-row-confirm")
        expect(page.locator("#keys-row-status")).to_contain_text("九格复核已确认")
        page.fill("#keys-list", "示例技能 = F")
        page.locator("#keys-form button[type=submit]").click()
        expect(page.locator("#keys-status")).to_contain_text("保存 1 项")
        with page.expect_download() as reviewed_download_info:
            page.click("#keys-export-confirmation")
        with tempfile.TemporaryDirectory() as reviewed_dir:
            reviewed_path = Path(reviewed_dir) / "reviewed-confirmation.json"
            reviewed_download_info.value.save_as(reviewed_path)
            reviewed = json.loads(reviewed_path.read_text(encoding="utf-8"))
            assert reviewed["schema_version"] == 2
            assert reviewed["key_grid_review"]["heuristic"]["candidate_keys"] == ["G"]
            assert reviewed["key_grid_review"]["player_review"]["content_keys"] == ["F"]
            assert reviewed["key_grid_review"]["player_review"]["added_keys"] == ["F"]
            assert reviewed["key_grid_review"]["player_review"]["removed_keys"] == ["G"]
            assert reviewed["recognition"]["automatic_skill_recognition"] is False
            assert reviewed["recognition"]["skill_candidates_generated"] is False
        screenshot = io.BytesIO()
        Image.new("RGB", (1360, 16), "navy").save(screenshot, format="PNG")
        page.locator("#keys-image-file").set_input_files(
            {"name": "fixture.png", "mimeType": "image/png", "buffer": screenshot.getvalue()}
        )
        expect(page.locator("#keys-image")).to_have_js_property("naturalWidth", 1360)
        expect(page.locator(".key-review-cell")).to_have_count(0)
        expect(page.locator("#keys-status")).to_contain_text("截图已在浏览器内计算哈希")
        page.set_viewport_size({"width": 390, "height": 844})
        page.check("#keys-detail")
        expect(page.locator("#keys-image")).to_have_css("max-width", "none")
        viewport = page.locator("#keys-image-viewport")
        right_edge = viewport.evaluate("""node => {
            node.scrollLeft = node.scrollWidth;
            return node.scrollLeft + node.clientWidth;
        }""")
        assert right_edge == 1360 and viewport.evaluate("node => node.scrollLeft") > 0
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.uncheck("#keys-detail")
        expect(page.locator("#keys-image")).to_have_css("max-width", "100%")
        assert viewport.evaluate("node => node.scrollWidth === node.clientWidth")
        page.set_viewport_size({"width": 1280, "height": 850})
        page.fill("#keys-list", "示例技能 = Ctrl")
        page.locator("#keys-form button[type=submit]").click()
        expect(page.locator("#keys-status")).to_contain_text("保存 1 项")
        expect(page.locator("#keys-status")).to_contain_text("未自动识别技能")
        with page.expect_download() as confirmation_download_info:
            page.click("#keys-export-confirmation")
        confirmation_download = confirmation_download_info.value
        assert confirmation_download.suggested_filename == "input-binding-confirmation.json"
        with tempfile.TemporaryDirectory() as confirmation_dir:
            confirmation_path = Path(confirmation_dir) / confirmation_download.suggested_filename
            confirmation_download.save_as(confirmation_path)
            confirmation = json.loads(confirmation_path.read_text(encoding="utf-8"))
            assert confirmation["profile"]["profile_id"] == "示例区 / 一号"
            assert confirmation["source_image"]["bytes"] == len(screenshot.getvalue())
            assert confirmation["source_image"]["width"] == 1360
            assert confirmation["source_image"]["height"] == 16
            assert confirmation["source_image"]["image_bytes_uploaded"] is False
            assert confirmation["recognition"]["automatic_skill_recognition"] is False
        page.fill("#keys-list", "未确认技能 = X")
        with page.expect_download() as download_info:
            page.click("#keys-export")
        download = download_info.value
        assert download.suggested_filename == "input-bindings.json"
        with tempfile.TemporaryDirectory() as download_dir:
            exported = Path(download_dir) / download.suggested_filename
            download.save_as(exported)
            profile = load_input_profile(exported)
            assert profile.profile_id == "示例区 / 一号"
            assert [(item.skill, item.key) for item in profile.bindings] == [("示例技能", "Ctrl")]
            page.locator("#keys-import").set_input_files(exported)
            expect(page.locator("#keys-status")).to_contain_text("1 项草稿")
            expect(page.locator("#keys-list")).to_have_value("示例技能 = Ctrl")
            bad = {"name": "bad.json", "mimeType": "application/json", "buffer": b"invalid"}
            page.locator("#keys-import").set_input_files(bad)
            expect(page.locator("#keys-status")).to_contain_text("导入失败")
            expect(page.locator("#keys-list")).to_have_value("示例技能 = Ctrl")
        page.fill("#keys-list", "示例技能 = Ctrl\n跳跃 = Control")
        page.locator("#keys-form button[type=submit]").click()
        expect(page.locator("#keys-status")).to_contain_text("出现了两次")
        page.fill("#keys-character", "示例区 / 二号")
        expect(page.locator("#keys-image")).to_be_hidden()
        assert page.locator("#keys-image").get_attribute("src") is None
        expect(page.locator("#keys-list")).to_have_value("")
        page.fill("#keys-character", "示例区 / 一号")
        expect(page.locator("#keys-list")).to_have_value("示例技能 = Ctrl")
        draft = {
            "schema_version": 1,
            "profile_id": "示例区 / 一号",
            "bindings": [{"skill": "模拟范围攻击", "key": "A"}],
        }
        page.locator("#keys-import").set_input_files(
            {
                "name": "bindings.json",
                "mimeType": "application/json",
                "buffer": json.dumps(draft, ensure_ascii=False).encode(),
            }
        )
        expect(page.locator("#keys-status")).to_contain_text("1 项草稿")
        expect(page.locator("#keys-list")).to_have_value("模拟范围攻击 = A")
        assert (
            page.evaluate("localStorage.getItem('maple.keybindings.v1.示例区 / 一号')")
            == "示例技能 = Ctrl"
        )
        page.locator("#keys-form button[type=submit]").click()
        expect(page.locator("#keys-status")).to_contain_text("保存 1 项")
        page.click('[data-view="runs"]')
        page.select_option("#run-kind", "run")
        page.select_option("#class-select", "dragon_knight")
        page.select_option("#map-select", "dead-forest-drill")
        page.select_option("#mission-select", "dead-forest-hunt")
        page.fill("#run-profile", "示例区 / 一号")
        page.click("#submit-run")
        expect(page.locator("#task-start-confirm")).to_be_enabled()
        page.click("#task-start-confirm")
        expect(page.locator("#detail-status")).to_have_text("目标完成", timeout=30000)
        expect(page.locator("#evidence-json")).to_contain_text("input_dispatch_summary")
        expect(page.locator("#evidence-json")).to_contain_text("input_confirmation")
        saved_run_events = verify_saved_run_events(
            page, url, screenshots, "ordinary", workspace
        )
        page.click('[data-view="simulator"]')
        page.select_option("#sim-class", "dragon_knight")
        page.click("#sim-create")
        expect(page.locator("#sim-clock")).to_contain_text("第 0 帧")
        page.fill("#sim-profile", "示例区 / 一号")
        page.click("#sim-key")
        page.locator("#sim-key").press("a")
        expect(page.locator("#sim-key-status")).to_contain_text("已执行")
        expect(page.locator("#sim-key-status")).to_contain_text("本步直接命中")
        page.click('[data-view="keys"]')
        page.fill("#keys-list", "模拟范围攻击 = S")
        page.locator("#keys-form button[type=submit]").click()
        expect(page.locator("#keys-status")).to_contain_text("保存 1 项")
        page.click('[data-view="simulator"]')
        page.click("#sim-key")
        page.locator("#sim-key").press("a")
        expect(page.locator("#sim-key-status")).to_contain_text("unbound_key")
        page.click("#sim-reset")
        expect(page.locator("#sim-clock")).to_contain_text("第 0 帧")
        page.click("#sim-key")
        page.locator("#sim-key").press("s")
        expect(page.locator("#sim-key-status")).to_contain_text("已执行")
        page.click("#sim-key-history")
        expect(page.locator("#sim-key-log")).to_contain_text("s → 模拟范围攻击")
        expect(page.locator("#sim-key-log")).to_contain_text("示例区 / 一号")
        page.click('[data-view="content"]')
        expect(page.locator("#content-cards")).to_contain_text("arrow_shot")
        page.set_viewport_size({"width": 390, "height": 844})
        page.click('[data-view="runs"]')
        expect(page.locator("#view-runs")).to_be_visible()
        expect(page.locator("#task-start-table")).to_be_visible()
        mobile_history_original = task_history_layout(page, screenshots, "runs-mobile-original")
        overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
        assert not overflow and not errors, (overflow, errors)
        mobile_history = verify_task_history_mobile(page, screenshots, mobile_history_original)
        assert not errors, errors
        result = {
            "chromium": browser.version,
            "player_metronome": verify_player_metronome(browser, url, screenshots),
            "boss_channel_timer": verify_boss_timer(browser, url, screenshots),
            "run_outcome": "stopped",
            "custom_mission_outcome": "completed",
            "evidence_operations": ["replay", "reinfer", "export_bundle", "verify_bundle"],
            "map_studio_download_reimport": map_studio_result,
            "single_step_restore_after_reload": True,
            "keyed_two_map_task": "completed_and_evidenced",
            "confirmed_profile_export_loaded": True,
            "binding_confirmation_receipt_exported": True,
            "task_bound_to_confirmation_receipt": True,
            "reviewed_key_grid_receipt_exported": True,
            "local_key_image_preview_and_clear": True,
            "mobile_key_image_original_width_scrolled_to_right_edge": right_edge,
            "read_only_recording_replay": True,
            "source_bound_actor_selection_download": True,
            "actor_selection_stale_image_and_response_rejected": True,
            "actor_selection_mobile_and_zoom_coordinates": True,
            "actor_initialization_opt_in_and_default_v1": True,
            "actor_initialization_stale_mode_response_rejected": True,
            "actor_initialization_response_upgrade_and_downgrade_rejected": True,
            "saved_recording_result_source_overlay_and_benchmark": True,
            "saved_recording_result_misses_unknowns_and_stale_image": True,
            "saved_recording_result_display_performs_inference": False,
            "saved_fresh_segment_mode_visible_without_inference": True,
            "separated_trial_evidence_lanes": 4,
            "mobile_width": 390,
            "horizontal_overflow": overflow,
            "task_start_history_mobile": mobile_history,
            "saved_run_events": saved_run_events,
            "page_errors": errors,
        }
        browser.close()
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--browser", default=shutil.which("google-chrome") or shutil.which("chromium")
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if not args.browser:
        parser.error("a local Chromium or Chrome executable is required")
    with tempfile.TemporaryDirectory(prefix="maple-browser-") as folder:
        root = Path(folder)
        fixture_module = runpy.run_path(
            str(Path(__file__).resolve().parents[1] / "tests/test_recording_result_viewer.py")
        )
        archive = fixture_module["_archive"](root / "authored-result-fixture", benchmark=True)
        shutil.copytree(archive["root"], root / "recording-results")
        tests = Path(__file__).resolve().parents[1] / "tests"
        sys.path.insert(0, str(tests))
        try:
            fresh_module = runpy.run_path(str(tests / "test_recording_result_fresh_anchor.py"))
        finally:
            sys.path.pop(0)
        fresh_archive = fresh_module["_fresh_archive"](root / "authored-fresh-result-fixture")
        shutil.copytree(fresh_archive["root"], root / "recording-results" / "fresh")
        catalog = archive["catalog"]
        catalog["entries"].append(
            {
                "title": "新观察段 · 独立绘制示例",
                "recording": "fresh/source",
                "replay": "fresh/replay",
                "benchmarks": [],
            }
        )
        (root / "recording-results" / "index.json").write_text(
            canonical_json(catalog) + "\n", encoding="utf-8"
        )
        recordings = root / "recordings"
        recordings.mkdir()
        first = recording_window(recordings, "window-zero", 0, [100, 140], True)
        final = recording_window(recordings, "window-two", 2, [220, 360], False)
        event_reports = root / "recording-events"
        event_reports.mkdir()
        review_events(
            first,
            event_reports / "first.json",
            reviewer="browser-fixture",
            events=[("rope_contact_visible", 1, 1)],
        )
        review_events(
            final,
            event_reports / "final.json",
            reviewer="browser-fixture",
            events=[("attack_motion_visible", 0, 1)],
        )
        coverage = root / "coverage.json"
        summarize_recording_windows([first, final], coverage)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        repository = Path(__file__).resolve().parents[1]
        with subprocess.Popen(
            [
                sys.executable,
                "-m",
                "maple_vision",
                "workbench",
                "--workspace",
                folder,
                "--examples",
                str(Path(__file__).resolve().parents[1] / "examples"),
                "--recordings",
                str(recordings),
                "--recording-events",
                str(event_reports),
                "--recording-coverage",
                str(coverage),
                "--trial-evidence-root",
                str(repository),
                "--trial-evidence-ledger",
                str(repository / "reports/release-0.10.0/throwing-star-trial-evidence-ledger.json"),
                "--port",
                str(port),
            ]
        ) as service:
            try:
                for _ in range(150):
                    if service.poll() is not None:
                        raise RuntimeError("workbench exited before accepting requests")
                    try:
                        with urlopen(url + "/api/content", timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError("workbench did not start")
                report = verify(url, args.browser, args.screenshots, root)
            finally:
                service.terminate()
                service.wait(timeout=30)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
