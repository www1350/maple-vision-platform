"""Check the local workbench with real Chromium decoding of generated WebM and AV1 MP4.

Run python scripts/verify_hud_media.py --chromium /path/to/chrome with the
player dependencies, Playwright, and ffmpeg (libvpx and libaom-av1 encoders).
No screen capture or external media is required.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import verify_visual_follow as follow
from PIL import Image, ImageDraw
from playwright.sync_api import Page, Response, Route, expect, sync_playwright
from verify_hud_browser import amounts, drag_bar, fixture, serve


def render(ffmpeg: str, movie: Path, *, av1: bool = False) -> None:
    # At 10 fps, these four plateaus put each integer second inside a stable
    # region, away from decoder-dependent rounding at a frame boundary.
    frames = b"".join(
        fixture(i, hp, 60)["buffer"] * copies
        for i, (hp, copies) in enumerate([(80, 6), (60, 10), (40, 10), (20, 6)])
    )
    encode(ffmpeg, movie, frames, fps=10, av1=av1)


def encode(ffmpeg: str, movie: Path, frames: bytes, *, fps: int, av1: bool = False) -> None:
    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "image2pipe",
            "-framerate",
            str(fps),
            "-vcodec",
            "png",
            "-i",
            "pipe:0",
            "-an",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libaom-av1" if av1 else "libvpx",
            *(["-cpu-used", "8", "-movflags", "faststart"] if av1 else []),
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


def pair_loss_checks(page: Page, movie: Path) -> None:
    """A fixed corner and a receding edge no longer share a displacement."""

    def hud(name: str):
        return page.locator("#hud-" + name)

    hud("file").set_input_files(movie)
    expect(hud("size")).to_have_text("640 × 320")
    hud("pair").click()
    stage = hud("display")
    stage.scroll_into_view_if_needed()
    box = stage.bounding_box()
    assert box
    sx, sy = box["width"] / 640, box["height"] / 320
    for x, y in [(324, 106), (404, 58)]:
        page.mouse.move(box["x"] + (x - 22) * sx, box["y"] + (y - 20) * sy)
        page.mouse.down()
        page.mouse.move(box["x"] + (x + 22) * sx, box["y"] + (y + 20) * sy, steps=5)
        page.mouse.up()
    expect(hud("target-state")).to_have_text("手动选定")
    expect(hud("jump-loss")).to_be_disabled()
    hud("play").click()
    expect(hud("message")).to_contain_text("录像播放完毕")
    expect(hud("target-state")).to_have_text("未知 · 已停止")
    with page.expect_download() as download:
        hud("follow-export").click()
    with download.value.path().open(encoding="utf-8-sig", newline="") as stream:
        header, *rows = csv.reader(stream)
    assert header[0] == "录像秒数" and header[-1] == "复核相似度"
    first = next(i for i, row in enumerate(rows) if row[1] == "未知")
    assert first > 0 and rows[first][7], rows
    assert all(row[2:5] == row[8:] == ["", "", ""] for row in rows[first:]), rows
    assert all(row[1] == "已停止" for row in rows[first + 1 :])
    pos = float(rows[first][0])
    assert 0.5 <= pos < 1.6, rows
    hud("jump-loss").click()
    expect(hud("mode")).to_have_text("当前帧")
    expect(hud("target-state")).to_have_text("未知 · 已停止")
    expect(hud("target-note")).not_to_contain_text("中心")
    assert abs(float(hud("seek").input_value()) - pos) <= 0.051
    hud("close").click()
    expect(hud("jump-loss")).to_be_disabled()


def exact_pair_loss_checks(page: Page, ffmpeg: str, movie: Path) -> dict[str, float]:
    """Revisit the decoded loss frame even when the playback clock reads slightly early."""

    def hud(name: str):
        return page.locator("#hud-" + name)

    # The body stays visible but the identifying badge vanishes from 0.5 to 1.5 s.
    # A six-bit counter outside the search area distinguishes even adjacent frames.
    frames = io.BytesIO()
    for index in range(60):
        scene = 1 if index < 12 else 5 if index < 36 else 4
        with Image.open(io.BytesIO(follow.fixture(scene, paired=True)["buffer"])) as picture:
            draw = ImageDraw.Draw(picture)
            for bit in range(6):
                x = 192 + 16 * bit
                color = "white" if index & (1 << bit) else "black"
                draw.rectangle((x, 160, x + 15, 175), fill=color)
            picture.save(frames, format="PNG")
    encode(ffmpeg, movie, frames.getvalue(), fps=24)
    hud("file").set_input_files(movie)
    expect(hud("size")).to_have_text("320 × 192")
    follow.select(page, "pair", follow.sprite(1))
    follow.select(page, None, follow.detail(1))
    expect(hud("target-state")).to_have_text("手动选定")

    # Keep real presentation times, pixels, seek events and callbacks. During
    # playback only, reproduce a currentTime read 24 ms behind the decoded frame.
    page.evaluate("""() => {
        const proto = HTMLVideoElement.prototype, request = proto.requestVideoFrameCallback;
        const probe = window.lossProbe = {};
        probe.restore = () => {proto.requestVideoFrameCallback=request;};
        const state = document.querySelector("#hud-target-state");
        const ctx = document.querySelector("#hud-display").getContext("2d");
        probe.counter = () => {
            let id = 0;
            for (let bit = 0; bit < 6; bit++) {
                if (ctx.getImageData(200+16*bit,168,1,1).data[0] > 127) id |= 1 << bit;
            }
            return id;
        };
        proto.requestVideoFrameCallback = function(callback) {
            return request.call(this, (now, meta) => {
                const playing = !this.paused;
                if (playing) Object.defineProperty(this, "currentTime",
                    {configurable:true, value:Math.max(0,meta.mediaTime-0.024)});
                try {callback(now, meta);}
                finally {if (playing) delete this.currentTime;}
                if (!playing) probe.seekTime = meta.mediaTime;
                else if (!probe.loss && state.textContent === "未知 · 已停止") {
                    probe.loss = {time:meta.mediaTime, frame:probe.counter()};
                }
            });
        };
    }""")
    try:
        hud("play").click()
        expect(hud("message")).to_contain_text("录像播放完毕")
        loss = page.evaluate("window.lossProbe.loss")
        assert loss and 0.5 <= loss["time"] < 1.5 and 12 <= loss["frame"] < 36, loss
        with page.expect_download() as saved:
            hud("follow-export").click()
        with saved.value.path().open(encoding="utf-8-sig", newline="") as stream:
            pos = next(float(row[0]) for row in csv.reader(stream) if row[1] == "未知")
        hud("jump-loss").click()
        expect(hud("mode")).to_have_text("当前帧")
        expect(hud("target-state")).to_have_text("未知 · 已停止")
        seek, frame = page.evaluate("[window.lossProbe.seekTime,window.lossProbe.counter()]")
        assert frame == loss["frame"], (loss, pos, seek, frame)
        assert abs(seek - loss["time"]) <= 0.001, (loss, pos, seek)
        assert abs(pos - loss["time"]) <= 0.001, (loss, pos, seek)
    finally:
        page.evaluate("window.lossProbe.restore(); delete window.lossProbe")
    hud("close").click()
    return {"frame": frame, "media_time": loss["time"], "csv_time": pos, "seek_time": seek}


def seek_checks(page: Page, movie: Path) -> None:
    """Reproduce direct jumps to the last AV1 frame and a decoder stall."""

    def hud(name: str):
        return page.locator("#hud-" + name)

    hud("file").set_input_files(movie)
    expect(hud("size")).to_have_text("640 × 320")
    drag_bar(page, "hp", 48)
    drag_bar(page, "mp", 96)
    # Select the corner of the fixed decoration. Seeking must interrupt
    # visual continuity even though the pattern survives at both endpoints.
    hud("target").click()
    hud("display").scroll_into_view_if_needed()
    box = hud("display").bounding_box()
    assert box
    sx, sy = box["width"] / 640, box["height"] / 320
    page.mouse.move(box["x"] + 73 * sx, box["y"] + 199 * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 136 * sx, box["y"] + 233 * sy, steps=5)
    page.mouse.up()
    expect(hud("target-state")).to_have_text("手动选定")
    for _ in range(3):
        amounts(page, "80%", "60%")
        hud("seek").press("End")
        amounts(page, "20%", "60%")
        expect(hud("target-state")).to_have_text("未知 · 已停止")
        expect(hud("target-note")).to_contain_text("已跳转录像时间")
        expect(hud("next")).to_be_disabled()
        hud("seek").press("Home")
    amounts(page, "80%", "60%")
    hud("seek").press("End")
    amounts(page, "20%", "60%")
    hud("play").click()
    expect(hud("play")).to_have_text("暂停")
    amounts(page, "60%", "60%")
    hud("play").click()
    hud("seek").press("Home")
    amounts(page, "80%", "60%")

    # A late rejection for the first play must not tear down the new session.
    page.evaluate("""() => {
        const proto = HTMLVideoElement.prototype, play = proto.play;
        proto.play = function() {
            proto.play = play;
            return new Promise((resolve, reject) => { window.rejectOldPlay = reject; });
        };
        const button = document.querySelector("#hud-play");
        button.click(); button.click(); button.click();
        window.rejectOldPlay(new Error("old play aborted"));
    }""")
    expect(hud("play")).to_have_text("暂停")
    amounts(page, "60%", "60%")
    hud("play").click()
    hud("seek").press("Home")
    amounts(page, "80%", "60%")

    # Keep the real seeked event, but report a stale callback with the first
    # frame's timestamp and then suppress all fresh presentation callbacks.
    # With a seeked-only implementation this would publish a false result.
    page.evaluate("""() => {
        const proto = HTMLVideoElement.prototype;
        const original = proto.requestVideoFrameCallback;
        let first = true;
        proto.requestVideoFrameCallback = function(callback) {
            if (!first) return original.call(this, () => {});
            first = false;
            return original.call(this, (now,meta) => {
                callback(now, {...meta, mediaTime:0});
                document.body.dataset.staleCallback = "delivered";
            });
        };
    }""")
    hud("seek").press("End")
    expect(page.locator("body")).to_have_attribute("data-stale-callback", "delivered")
    amounts(page, "未知", "未知")
    expect(hud("play")).to_be_disabled()
    expect(hud("notice")).not_to_contain_text("生命偏低")
    assert (
        hud("display").evaluate("el => el.getContext('2d').getImageData(100,52,1,1).data[3]") == 0
    )
    hud("limit-hp").fill("90")
    hud("limit-hp").press("Tab")
    amounts(page, "未知", "未知")
    expect(hud("notice")).not_to_contain_text("生命偏低")
    expect(hud("message")).to_contain_text("跳转后未收到对应画面", timeout=8000)
    expect(hud("empty")).to_be_visible()
    expect(hud("export")).to_be_disabled()
    amounts(page, "—", "—")


def verify(executable: str, ffmpeg: str, temp: Path, output: Path) -> None:
    movie = temp / "generated.webm"
    render(ffmpeg, movie)
    av1 = temp / "generated.mp4"
    render(ffmpeg, av1, av1=True)
    output.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    with serve(temp / "workspace") as origin, sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=executable, headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1040})
            page.set_default_timeout(7000)
            page.on("pageerror", lambda error: problems.append(str(error)))

            def check_asset(response: Response) -> None:
                if response.url.startswith(origin + "/static/") and not response.ok:
                    problems.append(f"HTTP {response.status} {response.url}")

            page.on("response", check_asset)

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
                pair_loss_checks(page, movie)
                exact_loss = exact_pair_loss_checks(page, ffmpeg, temp / "loss.webm")
                seek_checks(page, av1)
                assert not problems, problems
            except Exception as exc:
                if problems:
                    exc.add_note(f"Browser errors or unexpected requests: {problems}")
                page.screenshot(path=output / "video-failure.png", full_page=True)
                raise
            print(
                json.dumps(
                    {
                        "webm": "VP8",
                        "mp4": "AV1",
                        "stale_timeout": True,
                        "paired_loss_seek": True,
                        "paired_24fps_loss": exact_loss,
                        "chromium": browser.version,
                        "samples": samples,
                    }
                )
            )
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
