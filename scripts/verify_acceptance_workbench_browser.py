"""Real HTTP/Chromium D07/D08 checks using explicitly authored engineering fixtures."""

from __future__ import annotations

import argparse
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
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.request import urlopen

from PIL import Image, ImageDraw, PngImagePlugin
from playwright.sync_api import Page, expect, sync_playwright

from maple_vision.acceptance_workbench import AcceptanceWorkbench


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


def serve(root: Path, port: int, authored: bool) -> None:
    import uvicorn

    from maple_vision.workbench_api import create_app

    service = AcceptanceWorkbench(
        root / "acceptance", binding_provider=authored_binding if authored else None
    )
    if authored:
        fixture = seed_fixture(service)
        (root / "fixture.json").write_text(json.dumps(fixture), encoding="utf-8")
    uvicorn.run(create_app(root, acceptance_service=service), host="127.0.0.1", port=port)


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
                for _ in range(150):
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


def verify_default(page: Page, url: str, screenshots: Path | None) -> dict[str, Any]:
    page.goto(url + "/#acceptance")
    expect(page.locator("#acceptance-create")).to_be_enabled()
    expect(page.locator("#acceptance-user-plan > details")).to_have_count(15)
    expect(page.locator("#acceptance-developer-plan .acceptance-plan-item")).to_have_count(30)
    expect(page.locator("#acceptance-readiness")).to_have_text("统一验收尚未开放")
    expect(page.locator("#owned-route-evidence-import")).to_be_disabled()
    page.locator("details").filter(has=page.locator("#owned-route-evidence-path")).locator(
        "summary"
    ).click()
    page.fill("#owned-route-evidence-path", "/not/imported/by-this-browser-check")
    expect(page.locator("#owned-route-evidence-import")).to_be_enabled()
    page.fill("#owned-route-evidence-path", "")
    screenshot(page, screenshots, "acceptance-complete-plan")
    page.click("#acceptance-create")
    expect(page.locator("#acceptance-steps > button")).to_have_count(15)
    expect(page.locator("#acceptance-choice")).to_be_disabled()
    expect(page.locator("#acceptance-submit")).to_be_disabled()
    expect(page.locator("#acceptance-history-count")).to_have_text("0")
    detail_json = page.locator("#acceptance-detail-json")
    page.locator("details").filter(has=detail_json).locator("summary").click()
    expect(detail_json).to_be_visible()
    detail = json.loads(detail_json.inner_text())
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
        "actual_user_cases_unexecuted": True,
        "unqualified_submission_disabled": True,
    }


def submit_choice(page: Page, choice: str, note: str, revision: int) -> None:
    page.select_option("#acceptance-choice", label=choice)
    if note:
        page.fill("#acceptance-note", note)
    if choice == "符合":
        page.locator("#acceptance-evidence-list input").first.check()
    expect(page.locator("#acceptance-submit")).to_be_disabled()
    page.check("#acceptance-confirm")
    expect(page.locator("#acceptance-submit")).to_be_enabled()
    page.click("#acceptance-submit")
    expect(page.locator("#acceptance-history-count")).to_have_text(str(revision))
    expect(page.locator("#acceptance-case-state")).to_have_text(choice)
    expect(page.locator("#acceptance-confirm")).not_to_be_checked()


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
                        completed["default"] = verify_default(page, url, args.screenshots)
                    with running_server(root / "authored", True, args.python) as url:
                        completed["authored"] = verify_authored(
                            page, url, root / "authored", args.screenshots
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
