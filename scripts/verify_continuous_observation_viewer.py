"""Open frozen native observation series directly from disk in a real browser."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright


def wait_for_frame_images(page: Page, frame: int) -> None:
    for image_id, filename in (("source", "capture.png"), ("tracks", "tracks.png")):
        page.wait_for_function(
            "arg => { const image = document.getElementById(arg.id); "
            "return image.complete && image.naturalWidth === 320 "
            "&& image.naturalHeight === 192 && image.currentSrc.endsWith(arg.suffix); }",
            arg={"id": image_id, "suffix": f"/frames/{frame:06d}/{filename}"},
        )


def inventory(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def browser_path() -> str | None:
    for name in ("msedge", "google-chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    for variable in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
        directory = os.environ.get(variable)
        if directory:
            edge = Path(directory) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if edge.is_file():
                return str(edge)
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--screenshots", type=Path, required=True)
    parser.add_argument("--browser", default=browser_path())
    args = parser.parse_args()
    if not args.browser:
        parser.error("an actual installed browser executable is required")
    root = args.evidence_root.resolve()
    before = inventory(root)
    cases: list[dict[str, object]] = []
    report: dict[str, object] = {
        "scope": "saved_native_observation_viewer_browser_check",
        "passed": False,
        "cases": cases,
        "capture_calls": 0,
        "model_calls": 0,
        "input_dispatch_calls": 0,
    }
    args.screenshots.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=args.browser, headless=True)
            report["browser_version"] = browser.version
            try:
                for mode in ("fixture", "onnx"):
                    for reason in ("frame_limit", "focus_lost"):
                        name = f"{mode}-{reason}"
                        series = root / name
                        saved = json.loads((series / "series.json").read_text(encoding="utf-8"))
                        count = saved["terminal"]["completed_frames"]
                        assert count == (6 if reason == "frame_limit" else 3)
                        assert saved["terminal"]["reason"] == reason
                        issues: list[str] = []
                        outside_requests: list[str] = []
                        case: dict[str, object] = {
                            "name": name,
                            "completed_frames": count,
                            "passed": False,
                            "page_errors": issues,
                            "non_file_requests": outside_requests,
                        }
                        cases.append(case)
                        with browser.new_context(
                            viewport={"width": 1280, "height": 850}
                        ) as context:
                            page = context.new_page()
                            page.on("pageerror", lambda error: issues.append(str(error)))
                            page.on(
                                "request",
                                lambda request: (
                                    outside_requests.append(request.url)
                                    if not request.url.startswith("file:")
                                    else None
                                ),
                            )
                            page.goto((series / "index.html").as_uri(), wait_until="load")
                            expect(page.locator("#position")).to_contain_text(f"1 / {count}")
                            wait_for_frame_images(page, 0)
                            page.locator("#prev").click()
                            expect(page.locator("#position")).to_contain_text(f"1 / {count}")
                            page.locator("#next").click()
                            expect(page.locator("#position")).to_contain_text(f"2 / {count}")
                            page.locator("#frame").press("End")
                            expect(page.locator("#position")).to_contain_text(f"{count} / {count}")
                            expect(page.locator("#source")).to_have_attribute(
                                "src", f"frames/{count - 1:06d}/capture.png"
                            )
                            expect(page.locator("#record")).to_have_attribute(
                                "href", f"frames/{count - 1:06d}/observation.json"
                            )
                            page.locator("#next").click()
                            expect(page.locator("#position")).to_contain_text(f"{count} / {count}")
                            wait_for_frame_images(page, count - 1)
                            page.screenshot(path=args.screenshots / f"{name}-desktop.png")
                            page.set_viewport_size({"width": 390, "height": 844})
                            page.locator("#frame").press("Home")
                            expect(page.locator("#position")).to_contain_text(f"1 / {count}")
                            wait_for_frame_images(page, 0)
                            assert page.evaluate(
                                "document.documentElement.scrollWidth <= window.innerWidth"
                            ), "saved viewer overflows the narrow viewport"
                            page.screenshot(path=args.screenshots / f"{name}-mobile.png")
                            assert not issues, issues
                            assert not outside_requests, outside_requests
                            case["passed"] = True
            finally:
                browser.close()
        after = inventory(root)
        report["saved_bytes_unchanged"] = after == before
        assert after == before, "opening the saved viewer changed the evidence"
        report["passed"] = True
    except Exception as exc:
        report["error_type"] = type(exc).__name__
        report["error"] = str(exc)
        raise
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
