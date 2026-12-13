"""Verify read-only patch following using generated PNGs in the localhost workbench.

No client, screen sharing, identity claim, or player media is involved.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PIL import Image, ImageDraw
from playwright.sync_api import Page, Route, expect, sync_playwright
from verify_hud_browser import serve

SIZE = (320, 192)
MAP = (8, 6, 120, 28)
PRIVATE_NAME = "local-only-for-follow"


def sprite(index: int) -> tuple[int, int, int, int]:
    return (60 + 4 * (index - 1), 112, 20, 24)


def detail(index: int) -> tuple[int, int, int, int]:
    x, y, _, _ = sprite(index)
    return (x + 2, y - 20, 16, 16)


def fixture(index: int, *, paired: bool = False) -> dict[str, Any]:
    image = Image.new("RGB", SIZE, "#1b1930")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 149, 319, 191), fill="#403232")
    for x in range(14, 88, 16):
        draw.rectangle((x, 11, x + 9, 13), fill="#fffde9")
        draw.rectangle((x + 2, 10, x + 4, 28), fill="#fffde9")
        draw.rectangle((x, 20, x + 6, 22), fill="#fffde9")
    # Only one additional stroke in the final title. The target stays visible.
    for x in [108, 112] if index == 6 else [108]:
        draw.rectangle((x, 14, x, 22), fill="#fffde9")

    x, y, _, _ = sprite(index)
    # In paired mode the two bodies are always identical. The second patch
    # disambiguates them except on frame 3 (twins) and frame 5 (occluded).
    for left in [x, x + 26] if paired or index == 3 else [x]:
        draw.rectangle((left + 2, y + 2, left + 17, y + 21), fill="#43ceef")
        draw.rectangle((left + 10, y + 5, left + 14, y + 8), fill="#ffffff")
        draw.rectangle((left + 5, y + 13, left + 12, y + 16), fill="#944971")
        if paired and not (index == 5 and left == x):
            if left == x or index == 3:
                draw.rectangle((left + 4, y - 18, left + 15, y - 7), fill="#ffc462")
                draw.rectangle((left + 7, y - 15, left + 10, y - 9), fill="#422131")
            else:
                draw.rectangle((left + 8, y - 18, left + 11, y - 7), fill="#61fda8")
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return {
        "name": f"{PRIVATE_NAME}-{index}.png",
        "mimeType": "image/png",
        "buffer": buf.getvalue(),
    }


def select(page: Page, channel: str | None, rect: tuple[int, int, int, int]) -> None:
    if channel is not None:
        page.locator("#hud-" + channel).click()
    canvas = page.locator("#hud-display")
    canvas.scroll_into_view_if_needed()
    box = canvas.bounding_box()
    assert box
    x, y, w, h = rect
    sx, sy = box["width"] / SIZE[0], box["height"] / SIZE[1]
    page.mouse.move(box["x"] + x * sx, box["y"] + y * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + (x + w) * sx, box["y"] + (y + h) * sy, steps=5)
    page.mouse.up()


def export_rows(page: Page, *, paired: bool = False) -> list[list[str]]:
    with page.expect_download() as saved:
        page.locator("#hud-follow-export").click()
    assert PRIVATE_NAME not in saved.value.suggested_filename
    raw = saved.value.path().read_text(encoding="utf-8-sig")
    assert PRIVATE_NAME not in raw and "data:image" not in raw
    header, *rows = csv.reader(io.StringIO(raw))
    expected = [
        "图片序号",
        "目标状态",
        "中心X",
        "中心Y",
        "外观相似度",
        "参照状态",
        "参照相似度",
        "中断说明",
    ]
    if paired:
        expected.extend(["复核中心X", "复核中心Y", "复核相似度"])
    assert header == expected
    assert rows and all(len(row) == len(header) for row in rows)
    for row in rows:
        if row[1] in {"未知", "已停止"}:
            assert row[2:5] == ["", "", ""], row
            if paired:
                assert row[8:] == ["", "", ""], row
    return rows


def exercise(page: Page, output: Path, cases: list[str]) -> None:
    def hud(name: str):
        return page.locator("#hud-" + name)

    def step(index: int, *, back: bool = False) -> None:
        hud("prev" if back else "next").click()
        expect(hud("position")).to_have_text(f"{index} / 6")

    def lost() -> None:
        expect(hud("target-state")).to_have_text("未知 · 已停止")
        expect(hud("target-note")).not_to_contain_text("中心")

    def choose(index: int) -> None:
        select(page, "target", sprite(index))
        expect(hud("target-state")).to_have_text("手动选定")
        expect(hud("target-note")).to_contain_text(f"中心 ({sprite(index)[0] + 10}, 124)")

    expect(hud("follow-export")).to_be_disabled()
    expect(hud("jump-loss")).to_be_disabled()
    hud("follow-demo").click()
    expect(hud("position")).to_have_text("1 / 6")
    expect(hud("target-state")).to_have_text("手动选定")
    expect(hud("target-note")).to_contain_text("双框")
    for i in range(2, 7):
        step(i)
        if i == 2:
            page.locator("#view-hud").screenshot(path=output / "follow-demo.png")
        if i < 4:
            expect(hud("target-state")).to_have_text("外观相符")
        else:
            lost()
            if i == 4:
                expect(hud("target-note")).to_contain_text("两处图案")
        expect(hud("map-state")).to_have_text("参照相符" if i < 6 else "未知 · 已停止")
    cases.append("six-frame demo, interrupted target and changed map")
    # Exercise the rolling history bound after the observed loss at 4 and
    # the later map change at 6. Neither should replace the first timestamp.
    assert page.evaluate(r"""() => {
        const follow=window.MapleVisualFollow;
        const last=document.querySelector("#hud-display");
        const pixel=last.getContext("2d").getImageData(0,0,1,1);
        for(let i=7;i<=3606;i++)follow.update(pixel,{kind:"follow-demo",pos:i});
        return [follow.firstLoss(),follow.csv("follow-demo").trim().split("\n").length];
    }""") == [4, 3601]
    hud("jump-loss").click()
    expect(hud("position")).to_have_text("4 / 6")
    lost()
    expect(hud("map-state")).to_have_text("未知 · 已停止")
    step(3, back=True)
    step(2, back=True)
    step(1, back=True)
    lost()
    cases.append("first loss returns to the occluded sample and rewinding never reselects")
    # Headless environments without CJK fonts may render the two names identically.
    page.evaluate("""() => {
        const proto=CanvasRenderingContext2D.prototype;
        window.originalLabel=proto.fillText;
        proto.fillText=function(){};
    }""")
    try:
        hud("follow-demo").click()
        for i in range(2, 7):
            step(i)
            expect(hud("map-state")).to_have_text("参照相符" if i < 6 else "未知 · 已停止")
    finally:
        page.evaluate("() => { CanvasRenderingContext2D.prototype.fillText=window.originalLabel; }")
    cases.append("map reference change remains visible without text rendering")

    hud("file").set_input_files([fixture(i) for i in range(6, 0, -1)])
    expect(hud("position")).to_have_text("1 / 6")
    expect(hud("size")).to_have_text("320 × 192")
    expect(hud("target-state")).to_have_text("未选目标")
    expect(hud("map-state")).to_have_text("未选参照")
    expect(hud("follow-export")).to_be_disabled()
    select(page, "map", MAP)
    expect(hud("map-state")).to_have_text("已选参照")
    select(page, "target", MAP)
    expect(hud("message")).to_contain_text("不能重叠")
    choose(1)
    step(2)
    expect(hud("target-state")).to_have_text("外观相符")
    expect(hud("target-note")).to_contain_text("中心 (74, 124)")
    expect(hud("map-state")).to_have_text("参照相符")
    page.locator("#view-hud").screenshot(path=output / "follow-match.png")
    cases.append("sorted PNGs, scaled selection, overlap rejection, measured center")

    step(3)
    lost()
    expect(hud("target-note")).to_contain_text("多个")
    step(4)
    lost()
    expect(hud("map-state")).to_have_text("参照相符")
    rows = export_rows(page)
    assert [row[0] for row in rows] == ["1", "2", "3", "4"], rows
    assert [row[1] for row in rows] == ["手动选定", "外观相符", "未知", "已停止"], rows
    assert rows[0][2:5] == ["70", "124", ""]
    assert rows[1][2:5] == ["74", "124", "1"]
    assert rows[2][7] and not rows[3][7]
    cases.append("ambiguous pair, no automatic reacquisition, redacted CSV with empty unknowns")

    choose(4)
    step(5)
    expect(hud("target-state")).to_have_text("外观相符")
    step(4, back=True)
    lost()
    expect(hud("target-note")).to_contain_text("不连续")
    choose(4)
    step(5)
    expect(hud("target-note")).to_contain_text("中心 (86, 124)")
    cases.append("backward jump clears target, explicit reselection starts a fresh segment")

    step(6)
    lost()
    expect(hud("map-state")).to_have_text("未知 · 已停止")
    expect(hud("map-note")).to_contain_text("地图参照")
    rows = export_rows(page)
    assert [row[0] for row in rows] == ["4", "5", "6"], rows
    assert rows[-1][5:7] == ["未知", ""] and rows[-1][7], rows
    page.locator("#view-hud").screenshot(path=output / "follow-change.png")
    select(page, "target", sprite(6))
    expect(hud("message")).to_contain_text("地图参照")
    lost()
    select(page, "map", MAP)
    expect(hud("target-state")).to_have_text("未选目标")
    choose(6)
    cases.append("a single changed map stroke stops tracking until reselected")

    hud("follow-reset").click()
    expect(hud("target-state")).to_have_text("未选目标")
    expect(hud("map-state")).to_have_text("未选参照")
    expect(hud("follow-export")).to_be_disabled()
    expect(hud("follow-events").locator("div")).to_have_count(0)
    expect(hud("display")).to_be_visible()
    expect(hud("position")).to_have_text("6 / 6")
    assert page.evaluate("Object.keys(localStorage)") == []
    cases.append("reset removes history and reference without discarding media")

    hud("file").set_input_files([fixture(i, paired=True) for i in range(1, 7)])
    expect(hud("position")).to_have_text("1 / 6")
    select(page, "target", sprite(1))
    expect(hud("message")).to_contain_text("多个")
    select(page, "pair", sprite(1))
    expect(hud("target-state")).to_have_text("待选第二框")
    expect(hud("follow-export")).to_be_disabled()
    step(2)
    expect(hud("target-state")).to_have_text("未选目标")
    expect(hud("follow-export")).to_be_disabled()
    step(1, back=True)
    cases.append("one ambiguous body cannot start a track, changing frames drops partial pairs")

    select(page, "pair", sprite(1))
    select(page, None, sprite(1))
    expect(hud("message")).to_contain_text("不能重叠")
    expect(hud("target-state")).to_have_text("待选第二框")
    select(page, None, detail(1))
    expect(hud("target-state")).to_have_text("手动选定")
    expect(hud("target-note")).to_contain_text("双框")
    expect(hud("target-note")).to_contain_text("中心 (70, 124)")
    step(2)
    expect(hud("target-state")).to_have_text("外观相符")
    expect(hud("target-note")).to_contain_text("中心 (74, 124)")
    page.locator("#view-hud").screenshot(path=output / "follow-pair.png")
    step(3)
    lost()
    step(4)
    lost()
    rows = export_rows(page, paired=True)
    assert [row[:2] for row in rows] == [
        ["1", "手动选定"],
        ["2", "外观相符"],
        ["3", "未知"],
        ["4", "已停止"],
    ], rows
    assert rows[0][2:5] == ["70", "124", ""] and rows[0][8:] == ["70", "100", ""]
    assert rows[1][2:5] == ["74", "124", "1"] and rows[1][8:] == ["74", "100", "1"]
    assert rows[2][7] and not rows[3][7]
    cases.append("two patches distinguish identical bodies, identical pairs stop both positions")

    hud("jump-loss").click()
    expect(hud("position")).to_have_text("3 / 6")
    lost()
    step(4)
    select(page, "pair", sprite(4))
    select(page, None, detail(4))
    expect(hud("jump-loss")).to_be_disabled()
    expect(hud("target-state")).to_have_text("手动选定")
    step(5)
    lost()
    step(6)
    lost()
    rows = export_rows(page, paired=True)
    assert [row[:2] for row in rows] == [["4", "手动选定"], ["5", "未知"], ["6", "已停止"]]
    assert rows[1][7]
    hud("follow-reset").click()
    expect(hud("target-state")).to_have_text("未选目标")
    expect(hud("follow-export")).to_be_disabled()
    expect(hud("follow-events").locator("div")).to_have_count(0)
    assert page.evaluate("Object.keys(localStorage)") == []
    cases.append("occluded second patch stops both positions without automatic reacquisition")


def verify(executable: str, output: Path, temp: Path, report: dict[str, Any]) -> None:
    with serve(temp / "workspace") as origin, sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=executable, headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1080}, locale="zh-CN")
            page.set_default_timeout(6000)
            report["chromium"] = browser.version
            requests: list[str] = []

            def guard(route: Route) -> None:
                req = route.request
                if (
                    req.method != "GET"
                    or not req.url.startswith(origin + "/")
                    or urlsplit(req.url).query
                ):
                    report["errors"].append(req.method + " " + req.url)
                    route.abort()
                    return
                requests.append(req.url)
                route.continue_()

            page.context.route("**/*", guard)
            page.on("pageerror", lambda error: report["errors"].append(str(error)))
            response = page.goto(origin + "/#hud", wait_until="networkidle")
            assert response and response.status == 200
            before = len(requests)
            try:
                exercise(page, output, report["cases"])
                assert requests[before:] == [] and not report["errors"], (requests[before:], report)
            except Exception:
                page.screenshot(path=output / "follow-failure.png", full_page=True)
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
        "scope": "generated_visual_follow",
        "passed": False,
        "cases": [],
        "errors": [],
    }
    with tempfile.TemporaryDirectory(prefix="maple-follow-") as directory:
        temp = Path(directory)
        output = args.output or temp / "report"
        output.mkdir(parents=True, exist_ok=True)
        try:
            verify(args.chromium, output, temp, report)
            report["passed"] = True
        finally:
            raw = json.dumps(report, ensure_ascii=False, indent=2)
            (output / "follow-report.json").write_text(raw + "\n", encoding="utf-8")
            print(raw)


if __name__ == "__main__":
    main()
