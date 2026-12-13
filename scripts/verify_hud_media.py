"""Check the local workbench with real Chromium decoding of a generated WebM.

Run python scripts/verify_hud_media.py --chromium /path/to/chrome with the
player dependencies, Playwright, and ffmpeg (with the libvpx VP8 encoder).
No screen capture or external media is required.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from playwright.sync_api import Page, Route, expect, sync_playwright
from verify_hud_browser import amounts, drag_bar, fixture, serve


def render(ffmpeg: str, movie: Path) -> None:
    # At 10 fps, these four plateaus put each integer second inside a stable
    # region, away from decoder-dependent rounding at a frame boundary.
    frames = b"".join(
        fixture(i, hp, 60)["buffer"] * copies
        for i, (hp, copies) in enumerate([(80, 6), (60, 10), (40, 10), (20, 6)])
    )
    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "image2pipe",
            "-framerate",
            "10",
            "-vcodec",
            "png",
            "-i",
            "pipe:0",
            "-an",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libvpx",
            "-g",
            "10",
            "-b:v",
            "200k",
            "-threads",
            "2",
            str(movie),
        ],
        input=frames,
        timeout=30,
        check=True,
    )


def exercise(page: Page, movie: Path, output: Path) -> int:
    def hud(name: str):
        return page.locator("#hud-" + name)

    page.locator(".maple-quick a[href='#hud']").click()
    hud("file").set_input_files(movie)
    expect(hud("size")).to_have_text("640 × 320")
    expect(hud("seek")).to_have_attribute("max", "3.2")
    expect(hud("prev")).to_be_disabled()
    drag_bar(page, "hp", 48)
    drag_bar(page, "mp", 96)
    amounts(page, "80%", "60%")
    hud("next").click()
    amounts(page, "60%", "60%")
    expect(hud("seek")).to_have_value("1")
    hud("prev").click()
    amounts(page, "80%", "60%")
    expect(hud("seek")).to_have_value("0")

    hud("play").click()
    expect(hud("play")).to_have_text("暂停")
    amounts(page, "60%", "60%")
    hud("play").click()
    expect(hud("play")).to_have_text("播放")
    expect(hud("mode")).to_have_text("当前帧")
    expect(hud("notice")).not_to_contain_text("生命偏低")
    hud("play").click()
    expect(hud("message")).to_contain_text("录像播放完毕")
    amounts(page, "20%", "60%")
    expect(hud("notice")).to_contain_text("生命偏低")
    expect(hud("next")).to_be_disabled()
    expect(hud("play")).to_have_text("播放")
    page.locator("#view-hud").screenshot(path=output / "video-end.png")

    with page.expect_download() as pending:
        hud("export").click()
    csv_path = output / "video.csv"
    pending.value.save_as(csv_path)
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        header, *rows = csv.reader(stream)
    assert header == ["录像秒数", "HP百分比", "MP百分比"], header
    assert rows[:3] == [["0", "80", "60"], ["1", "60", "60"], ["0", "80", "60"]], rows
    assert rows[-1] == ["3.2", "20", "60"], rows
    times = [float(t) for t, _, _ in rows[2:]]
    assert all(b > a for a, b in zip(times, times[1:])), times
    readings = [int(hp) for _, hp, _ in rows[2:]]
    assert sorted(set(readings)) == [20, 40, 60, 80], rows
    assert readings == sorted(readings, reverse=True), rows
    assert all(mp == "60" for _, _, mp in rows), rows

    hud("prev").click()
    amounts(page, "40%", "60%")
    expect(hud("notice")).not_to_contain_text("生命偏低")
    hud("seek").press("Home")
    amounts(page, "80%", "60%")
    expect(hud("prev")).to_be_disabled()
    hud("play").click()
    amounts(page, "60%", "60%")
    hud("close").click()
    expect(hud("empty")).to_be_visible()
    expect(hud("export")).to_be_disabled()
    amounts(page, "—", "—")
    return len(rows)


def verify(executable: str, ffmpeg: str, temp: Path, output: Path) -> None:
    movie = temp / "generated.webm"
    render(ffmpeg, movie)
    output.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    with serve(temp / "workspace") as origin, sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=executable, headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1040})
            page.set_default_timeout(7000)
            page.on("pageerror", lambda error: problems.append(str(error)))

            def guard(route: Route) -> None:
                req = route.request
                if req.method == "GET" and req.url.startswith(origin + "/") and "?" not in req.url:
                    route.continue_()
                else:
                    problems.append(req.method + " " + req.url)
                    route.abort()

            page.context.route("**/*", guard)
            response = page.goto(origin + "/", wait_until="networkidle")
            assert response and response.status == 200
            assert "media-src 'self' blob:" in response.headers["content-security-policy"]
            try:
                samples = exercise(page, movie, output)
                assert not problems, problems
            except Exception as exc:
                if problems:
                    exc.add_note(f"Browser errors or unexpected requests: {problems}")
                page.screenshot(path=output / "video-failure.png", full_page=True)
                raise
            print(json.dumps({"webm": "VP8", "chromium": browser.version, "samples": samples}))
        finally:
            browser.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--chromium", default=shutil.which("google-chrome") or shutil.which("chromium")
    )
    parser.add_argument("--ffmpeg", default=shutil.which("ffmpeg"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.chromium or not args.ffmpeg:
        parser.error("provide --chromium path/to/chrome and --ffmpeg path/to/ffmpeg")
    with tempfile.TemporaryDirectory(prefix="maple-hud-media-") as directory:
        temp = Path(directory)
        verify(args.chromium, args.ffmpeg, temp, args.output or temp / "output")


if __name__ == "__main__":
    main()
