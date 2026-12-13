"""Exercise the local HUD reader against the actual workbench HTTP app and CSP.

Only generated PNGs and a canvas stream are used. It never opens an OS chooser or
loads player media, and does not qualify game recognition or real user acceptance.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import shutil
import socket
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import uvicorn
from PIL import Image, ImageDraw
from playwright.sync_api import Page, Route, expect, sync_playwright

from maple_vision import workbench_api

# Use the practice catalog from the same package as the served assets. The
# verifier also runs from a separate directory against a non-editable wheel.
PRACTICE = Path(workbench_api.__file__).resolve().with_name("resources") / "practice"
SIZE = (640, 320)
KEY = "maple.hud.rectangles.v1"


@contextmanager
def serve(workspace: Path) -> Iterator[str]:
    app = workbench_api.create_app(workspace, PRACTICE)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", access_log=False, proxy_headers=False)
        )
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            end = time.monotonic() + 15
            while not server.started:
                if not worker.is_alive() or time.monotonic() >= end:
                    raise RuntimeError("HUD test workbench failed to start")
                time.sleep(0.02)
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            worker.join(timeout=15)
            assert not worker.is_alive(), "workbench failed to stop"


def fixture(number: int, hp: int | None, mp: int, *, width: int = SIZE[0]) -> dict[str, Any]:
    """Two 400-pixel interiors, ornamental borders, a decoy bar and optional occlusion."""
    image = Image.new("RGB", (width, SIZE[1]), "#19383b")
    draw = ImageDraw.Draw(image)
    draw.polygon([(0, 240), (184, 135), (344, 224), (489, 175), (640, 300)], fill="#365961")
    draw.rectangle((0, 252, width - 1, 319), fill="#283532")
    draw.rectangle((84, 207, 483, 223), fill="#df607e")
    for top, fill, color in ((48, hp, "#e64e6a"), (96, mp, "#4889e8")):
        draw.rectangle((80, top - 4, 487, top + 23), fill="#e1e3ef")
        draw.rectangle((84, top, 483, top + 19), fill="#272831")
        if fill is None:
            draw.rectangle((80, top - 4, 487, top + 23), fill="#aaaaaa")
        else:
            draw.rectangle((84, top, 83 + fill * 4, top + 19), fill=color)
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return {
        "name": f"private-test-{number}.png",
        "mimeType": "image/png",
        "buffer": stream.getvalue(),
    }


def drag_bar(page: Page, name: str, top: int) -> None:
    page.locator("#hud-" + name).click()
    stage = page.locator("#hud-display")
    stage.scroll_into_view_if_needed()
    box = stage.bounding_box()
    assert box
    sx, sy = box["width"] / SIZE[0], box["height"] / SIZE[1]
    page.mouse.move(box["x"] + 84 * sx, box["y"] + (top + 2) * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 484 * sx, box["y"] + (top + 18) * sy, steps=6)
    page.mouse.up()


def amounts(page: Page, hp: str, mp: str) -> None:
    expect(page.locator("#hud-hp-value")).to_have_text(hp)
    expect(page.locator("#hud-mp-value")).to_have_text(mp)


def exercise(page: Page, output: Path, report: dict[str, Any]) -> None:
    def hud(name: str):
        return page.locator("#hud-" + name)

    page.locator(".maple-quick a[href='#hud']").click()
    expect(hud("empty")).to_be_visible()
    expect(hud("export")).to_be_disabled()
    before = len(report["gets"])
    expect(hud("beep")).to_be_disabled()
    hud("demo").click()
    expect(hud("beep")).to_be_enabled()
    expect(hud("position")).to_have_text("1 / 4")
    expect(hud("display")).to_be_visible()
    expect(hud("prev")).to_be_disabled()
    expect(hud("save")).to_be_disabled()
    amounts(page, "100%", "100%")
    for i, (hp, mp) in enumerate([(100, 97), (24, 77), (74, 90)], start=2):
        hud("next").click()
        expect(hud("position")).to_have_text(f"{i} / 4")
        amounts(page, f"{hp}%", f"{mp}%")
        if i == 3:
            expect(hud("notice")).to_contain_text("生命偏低")
    expect(hud("next")).to_be_disabled()
    expect(hud("stats")).to_contain_text("4 个样本")
    hud("prev").click()
    expect(hud("position")).to_have_text("3 / 4")
    hud("play").click()
    expect(hud("position")).to_have_text("4 / 4")
    expect(hud("next")).to_be_disabled()
    hud("minimum").click()
    expect(hud("position")).to_have_text("3 / 4")
    amounts(page, "24%", "77%")
    report["cases"].append("four demo readings, previous, play, limits and lowest sampled HP")

    first = fixture(1, 80, 60)
    hud("file").set_input_files([fixture(3, None, 17), first, fixture(2, 25, 40)])
    expect(hud("position")).to_have_text("1 / 3")
    expect(hud("size")).to_have_text("640 × 320")
    amounts(page, "—", "—")
    expect(hud("export")).to_be_disabled()
    drag_bar(page, "hp", 48)
    amounts(page, "80%", "—")
    drag_bar(page, "mp", 48)
    expect(hud("message")).to_contain_text("不能重叠")
    amounts(page, "80%", "—")
    drag_bar(page, "mp", 96)
    amounts(page, "80%", "60%")
    expect(hud("stats")).to_contain_text("1 个样本")
    hud("save").click()
    positions = page.evaluate("k => JSON.parse(localStorage.getItem(k))", KEY)
    assert set(positions) == {"version", "w", "h", "hp", "mp"}
    assert (positions["w"], positions["h"]) == SIZE
    for channel in ("hp", "mp"):
        assert set(positions[channel]) == {"x", "y", "width", "height"}
        assert all(type(value) is int for value in positions[channel].values())
    report["cases"].append("sorted PNG import, scaled pointer selection and explicit save")

    hud("next").click()
    amounts(page, "25%", "40%")
    expect(hud("notice")).to_contain_text("生命偏低")
    hud("limit-hp").fill("24")
    hud("limit-hp").press("Tab")
    expect(hud("notice")).not_to_contain_text("生命偏低")
    hud("limit-hp").fill("25")
    hud("limit-hp").press("Tab")
    expect(hud("notice")).to_contain_text("生命偏低")
    hud("next").click()
    amounts(page, "未知", "17%")
    expect(hud("notice")).not_to_contain_text("生命偏低")
    expect(hud("notice")).to_contain_text("魔法偏低")
    expect(hud("stats")).to_contain_text("3 个样本")
    expect(hud("stats")).to_contain_text("HP 最低 25%")
    page.locator("#view-hud").screenshot(path=output / "occlusion.png")
    report["cases"].append("inclusive alert, unknown does not reuse a value or become zero")

    with page.expect_download() as pending:
        hud("export").click()
    download = pending.value
    assert download.suggested_filename.lower().endswith(".csv")
    download.save_as(output / "readings.csv")
    csv_text = (output / "readings.csv").read_text(encoding="utf-8-sig")
    assert "private-test" not in csv_text
    table = list(csv.reader(io.StringIO(csv_text)))
    assert table == [
        ["图片序号", "HP百分比", "MP百分比"],
        ["1", "80", "60"],
        ["2", "25", "40"],
        ["3", "", "17"],
    ], table
    report["cases"].append("CSV reading sequence and empty cell for unknown")

    hud("close").click()
    expect(hud("display")).to_be_hidden()
    assert len(report["gets"]) == before, report["gets"][before:]
    page.reload(wait_until="networkidle")
    before = len(report["gets"])
    expect(hud("forget")).to_be_enabled()
    expect(hud("display")).to_be_hidden()
    hud("file").set_input_files(fixture(4, 93, 70, width=650))
    expect(hud("size")).to_have_text("650 × 320")
    expect(hud("apply")).to_be_disabled()
    hud("file").set_input_files(first)
    expect(hud("apply")).to_be_enabled()
    amounts(page, "—", "—")
    hud("apply").click()
    amounts(page, "80%", "60%")
    hud("file").set_input_files({**first, "buffer": b"broken PNG"})
    expect(hud("message")).to_contain_text("图片解码失败")
    expect(hud("display")).to_be_hidden()
    amounts(page, "—", "—")
    expect(hud("export")).to_be_disabled()
    report["cases"].append("decode failure clears stale readings and prevents export")
    hud("file").set_input_files(first)
    expect(hud("apply")).to_be_enabled()
    hud("apply").click()
    amounts(page, "80%", "60%")
    hud("forget").click()
    expect(hud("apply")).to_be_disabled()
    assert page.evaluate("k => localStorage.getItem(k)", KEY) is None
    report["cases"].append("matching dimensions, user reapply and forget")

    page.set_viewport_size({"width": 390, "height": 844})
    expect(hud("display")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    hud("reset").click()
    amounts(page, "—", "—")
    drag_bar(page, "hp", 48)
    amounts(page, "80%", "—")
    hud("zoom").click()
    hud("pan").click()
    stage = hud("stage")
    stage.scroll_into_view_if_needed()
    box = stage.bounding_box()
    assert box
    page.mouse.move(box["x"] + 240, box["y"] + 90)
    page.mouse.down()
    page.mouse.move(box["x"] + 30, box["y"] + 90, steps=4)
    page.mouse.up()
    assert stage.evaluate("e=>e.scrollLeft") >= 180
    amounts(page, "80%", "—")
    hud("pan").click()
    hud("zoom").click()
    expect(hud("pan")).to_be_hidden()
    page.locator("#view-hud").screenshot(path=output / "narrow.png")
    assert len(report["gets"]) == before, report["gets"][before:]
    page.locator("button[data-view='runs']").click()
    expect(page.locator("#view-runs")).to_be_visible()
    page.locator(".maple-quick a[href='#hud']").click()
    expect(hud("display")).to_be_hidden()
    expect(hud("empty")).to_be_visible()
    expect(hud("export")).to_be_disabled()
    expect(hud("stats")).to_have_text("暂无读数")
    amounts(page, "—", "—")
    report["cases"].append("390px layout, pointer selection and clear on leave")


def check_playback_races(page: Page, report: dict[str, Any]) -> None:
    """Settle authored play promises out of order on the real loopback page."""
    page.locator("#hud-share").click()
    expect(page.locator("#hud-mode")).to_contain_text("定格预览")
    drag_bar(page, "hp", 48)
    amounts(page, "90%", "—")
    result = page.evaluate("""async () => {
        const button = document.querySelector("#hud-play");
        const proto = HTMLVideoElement.prototype;
        const nativePlay = proto.play;
        const nativeRequest = proto.requestVideoFrameCallback;
        const pending = [];
        let requests = 0;
        proto.play = function() {
            if (!this.srcObject) return nativePlay.call(this);
            return new Promise((resolve, reject) => pending.push({resolve, reject}));
        };
        proto.requestVideoFrameCallback = function(callback) {
            if (this.srcObject) requests++;
            return nativeRequest.call(this, callback);
        };
        async function race(rejectOld) {
            const start = pending.length, before = requests;
            button.click(); button.click(); button.click();
            if (pending.length !== start + 2) throw Error("Expected two pending play calls");
            pending[start + 1].resolve();
            await Promise.resolve();
            if (rejectOld) pending[start].reject(Error("superseded play"));
            else pending[start].resolve();
            await Promise.resolve();
            const result = {
                registered: requests - before, playing: button.textContent === "暂停读数"
            };
            if (result.playing) button.click();
            return result;
        }
        try {
            return [await race(false), await race(true)];
        } finally {
            proto.play = nativePlay;
            proto.requestVideoFrameCallback = nativeRequest;
        }
    }""")
    assert result == [{"registered": 1, "playing": True}] * 2, result
    page.locator("#hud-close").click()
    assert page.evaluate("source.tracks.every(t => t.readyState === 'ended')")
    report["cases"].append("superseded play success and rejection cannot affect current reader")


def check_window(page: Page, report: dict[str, Any]) -> None:
    """Use a browser canvas stream. This never opens the OS chooser or a real window."""

    def hud(name: str):
        return page.locator("#hud-" + name)

    page.set_viewport_size({"width": 1440, "height": 1024})
    page.evaluate("""() => {
        const canvas = document.createElement("canvas");
        canvas.width = 640; canvas.height = 320;
        const ctx = canvas.getContext("2d");
        window.source = {
            mode:"monitor", width:400, frozen:false, tracks:[],
            paint(){
                ctx.fillStyle="#19383b"; ctx.fillRect(0,0,640,320);
                ctx.fillStyle="#e64e6a"; ctx.fillRect(84,48,this.width,20);
                ctx.fillStyle="#4889e8"; ctx.fillRect(84,96,300,20);
                const x=this.x??160;
                ctx.fillStyle="#45daee"; ctx.fillRect(x,190,28,32);
                ctx.fillStyle="#fdfdfd"; ctx.fillRect(x+4,194,6,6);
                ctx.fillStyle="#19383b"; ctx.fillRect(x+8,210,16,6);
            }
        };
        Object.defineProperty(navigator.mediaDevices, "getDisplayMedia", {value: async options => {
            if (options.audio !== false) throw Error("Audio must not be requested");
            source.paint();
            const stream=canvas.captureStream(12), track=stream.getVideoTracks()[0];
            const settings=track.getSettings.bind(track);
            track.getSettings=()=>({...settings(),displaySurface:source.mode});
            source.tracks.push(track);
            const interval=setInterval(()=>{
                if(track.readyState!=="live")clearInterval(interval);
                else if(!source.frozen)source.paint();
            },120);
            if (source.delay) await new Promise(ok=>{ source.finish=ok; });
            return stream;
        }});
    }""")
    stopped = "source.tracks.length && source.tracks.every(t => t.readyState === 'ended')"
    hud("share").click()
    expect(hud("message")).to_contain_text("需要选择单个窗口")
    assert page.evaluate(stopped)
    report["cases"].append("decline monitor and release its track")

    page.evaluate("source.mode='window'")
    hud("share").click()
    expect(hud("mode")).to_contain_text("定格预览")
    drag_bar(page, "hp", 48)
    drag_bar(page, "mp", 96)
    amounts(page, "100%", "75%")
    page.evaluate("source.width=100")
    hud("play").click()
    amounts(page, "25%", "75%")
    expect(hud("notice")).to_contain_text("生命偏低")
    page.evaluate("source.frozen=true")
    amounts(page, "未知", "未知")
    expect(hud("mode")).to_have_text("未收到新帧")
    hud("limit-hp").fill("40")
    hud("limit-hp").press("Tab")
    amounts(page, "未知", "未知")
    expect(hud("notice")).not_to_contain_text("生命偏低")
    page.evaluate("source.width=360; source.frozen=false")
    amounts(page, "90%", "75%")
    hud("play").click()
    expect(hud("mode")).to_contain_text("定格预览")
    assert not page.evaluate(stopped)
    with page.expect_download() as download:
        hud("export").click()
    samples = download.value.path().read_text("utf-8-sig").splitlines()
    assert samples[0] == "共享经过秒数,HP百分比,MP百分比"
    assert any(line.endswith(",,") for line in samples)
    assert samples[-1].endswith(",90,75")
    hud("close").click()
    assert page.evaluate(stopped)
    expect(hud("export")).to_be_disabled()
    report["cases"].append(
        "controlled window, low alert, stall, threshold change, recovery, pause and CSV"
    )

    hud("share").click()
    expect(hud("mode")).to_contain_text("定格预览")
    hud("target").click()
    stage = hud("display")
    stage.scroll_into_view_if_needed()
    box = stage.bounding_box()
    assert box
    sx, sy = box["width"] / 640, box["height"] / 320
    page.mouse.move(box["x"] + 160 * sx, box["y"] + 190 * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 188 * sx, box["y"] + 222 * sy, steps=6)
    page.mouse.up()
    expect(hud("target-state")).to_have_text("手动选定")
    # A person takes longer than a normal sample interval to choose the target.
    page.evaluate("source.x=168")
    page.wait_for_timeout(1150)
    hud("play").click()
    expect(hud("target-state")).to_have_text("外观相符")
    expect(hud("target-note")).to_contain_text("中心 (182, 206)")
    page.evaluate("source.frozen=true")
    expect(hud("mode")).to_have_text("未收到新帧")
    expect(hud("target-note")).not_to_contain_text("中心")
    page.evaluate("source.frozen=false")
    expect(hud("mode")).to_have_text("正在读取")
    expect(hud("target-state")).to_have_text("未知 · 已停止")
    expect(hud("target-note")).not_to_contain_text("中心")
    with page.expect_download() as pending:
        hud("follow-export").click()
    lines = list(csv.reader(io.StringIO(pending.value.path().read_text("utf-8-sig"))))
    assert lines[0][0] == "共享经过秒数"
    assert lines[-1][1] == "未知" and lines[-1][2:5] == ["", "", ""] and "中断" in lines[-1][-1]
    hud("close").click()
    assert page.evaluate(stopped)
    expect(hud("follow-export")).to_be_disabled()
    report["cases"].append("manual window target, delayed start, no silent recovery after stall")

    check_playback_races(page, report)
    hud("share").click()
    expect(hud("mode")).to_contain_text("定格预览")
    page.evaluate("source.tracks.at(-1).dispatchEvent(new Event('mute'))")
    assert page.evaluate(stopped)
    expect(hud("message")).to_contain_text("中断")
    hud("share").click()
    expect(hud("mode")).to_contain_text("定格预览")
    page.locator("button[data-view='runs']").click()
    expect(page.locator("#view-runs")).to_be_visible()
    assert page.evaluate(stopped)
    page.locator(".maple-quick a[href='#hud']").click()
    page.evaluate("source.delay=true")
    hud("share").click()
    assert page.evaluate("!!source.finish")
    hud("demo").click()
    page.evaluate("source.finish()")
    expect(hud("mode")).to_have_text("示例")
    assert page.evaluate(stopped)
    amounts(page, "100%", "100%")
    report["cases"].append("mute, navigation and late permission all release tracks")


def verify(executable: str, output: Path, temp: Path, report: dict[str, Any]) -> None:
    with serve(temp / "workspace") as origin, sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=executable, headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1040}, locale="zh-CN")
            report["chromium"] = browser.version
            page.set_default_timeout(6000)

            def inspect(route: Route) -> None:
                request = route.request
                url = urlsplit(request.url)
                if request.method != "GET" or not request.url.startswith(origin + "/") or url.query:
                    report["blocked"].append(request.method + " " + request.url)
                    route.abort()
                    return
                report["gets"].append(url.path)
                route.continue_()

            page.context.route("**/*", inspect)
            page.on("pageerror", lambda error: report["errors"].append(str(error)))
            response = page.goto(origin + "/", wait_until="networkidle")
            assert response and response.status == 200
            policy = response.headers["content-security-policy"]
            assert "default-src 'self'" in policy and "media-src 'self' blob:" in policy
            report["policy"] = policy
            for asset in (
                "hud-meter.js",
                "hud-panel.js",
                "hud-panel.css",
                "map-reference.js",
                "visual-anchor.js",
                "visual-follow.js",
            ):
                assert "/static/" + asset in report["gets"]
            try:
                exercise(page, output, report)
                check_window(page, report)
                assert not report["errors"] and not report["blocked"], report
                assert all("private-test" not in path for path in report["gets"])
            except Exception:
                page.screenshot(path=output / "failure.png", full_page=True)
                raise
        finally:
            browser.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--chromium", default=shutil.which("google-chrome") or shutil.which("chromium")
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.chromium:
        parser.error("provide --chromium path/to/browser")
    report: dict[str, Any] = {
        "scope": "generated_hud_browser_fixtures",
        "passed": False,
        "cases": [],
        "errors": [],
        "blocked": [],
        "gets": [],
    }
    with tempfile.TemporaryDirectory(prefix="maple-hud-") as directory:
        temp = Path(directory)
        output = args.output or temp / "results"
        output.mkdir(parents=True, exist_ok=True)
        try:
            verify(args.chromium, output, temp, report)
            report["passed"] = True
        finally:
            raw = json.dumps(report, ensure_ascii=False, indent=2)
            (output / "report.json").write_text(raw + "\n", encoding="utf-8")
            print(raw)


if __name__ == "__main__":
    main()
