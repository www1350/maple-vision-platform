// Deterministic pixel fixtures only. No claims about game recordings.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {join} from "node:path";
import vm from "node:vm";

const path = join(process.argv[2] || ".", "src/maple_vision/resources/workbench/hud-meter.js");
const browser = {window: {}};
vm.runInNewContext(readFileSync(path, "utf8"), browser);
const {calibrate, measure} = browser.window.MapleHudMeter;
const red = [239, 68, 68], blue = [80, 140, 255], empty = [35, 42, 60];
const rect = {x: 8, y: 7, width: 100, height: 9};
const cases = [];
function check(name, action) {
  action();
  cases.push(name);
}

function frame(fill, {box = rect, color = red, edit = (x, y, rgb) => rgb} = {}) {
  const width = box.x + box.width + 13, height = box.y + box.height + 11;
  const data = new Uint8ClampedArray(width * height * 4);
  for (let i = 3; i < data.length; i += 4) data[i] = 255;
  for (let y = 0; y < box.height; y++) {
    for (let x = 0; x < box.width; x++) {
      const pixel = edit(x, y, x < fill ? color : empty);
      data.set(pixel, 4 * ((box.y + y) * width + box.x + x));
    }
  }
  return {width, height, data};
}

function known(result, percent) {
  assert.equal(result.ok, true, result.reason);
  assert.equal(result.percent, percent);
  assert.equal("reason" in result, false);
  return result.profile;
}

function unknown(result) {
  assert.equal(result.ok, false, JSON.stringify(result));
  assert.equal(typeof result.reason, "string");
  assert.match(result.reason, /[\u4e00-\u9fff]/u);
  assert.equal("percent" in result, false);
  assert.equal("profile" in result, false);
}

const full = frame(100);
const profile = known(calibrate(full, rect), 100);
check("learn different dominant hues from partial bars and read other lengths", () => {
  for (const color of [red, [248, 109, 171], blue, [147, 89, 218], [69, 203, 91]]) {
    const sample = known(calibrate(frame(63, {color}), rect), 63);
    for (const percent of [100, 96, 58, 17, 11, 4, 55]) {
      known(measure(frame(percent, {color}), sample), percent);
    }
  }
});

check("actual-size authored bar geometry, independent MP and HP", () => {
  const hp = {x: 8, y: 7, width: 100, height: 5};
  const mp = {x: 8, y: 15, width: 100, height: 5};
  function authored(count) {
    const data = new Uint8ClampedArray(320 * 192 * 4);
    for (let i = 3; i < data.length; i += 4) data[i] = 255;
    for (const box of [hp, mp]) {
      for (let y = box.y; y < box.y + box.height; y++) {
        for (let x = 0; x < box.width; x++) {
          data.set(box === hp ? red : (x < count ? blue : empty), 4 * (320 * y + box.x + x));
        }
      }
    }
    return {width: 320, height: 192, data};
  }
  const before = authored(100), after = authored(97);
  known(measure(after, known(calibrate(before, hp), 100)), 100);
  known(measure(after, known(calibrate(before, mp), 100)), 97);
});

check("shading, hue wrap, thin highlights, label ink and channel noise", () => {
  function textured(fill) {
    return frame(fill, {edit: (x, y, rgb) => {
      if (y === 0 || ((x === 26 || x === 27) && y < 8)) return [240, 240, 240];
      if (y === 1 || (x === 35 && y >= 3)) return [48, 48, 48];
      return rgb.map((v, i) => v * (1 - y * 0.033) + ((13 * x + i * 5 + y) % 17) - 8);
    }});
  }
  const sample = known(calibrate(textured(81), rect), 81);
  known(measure(textured(53), sample), 53);
  known(measure(textured(100), sample), 100);
});

check("occlusion, missing HUD, shifted origin, split and conflicting bands", () => {
  for (const edit of [
    x => (x < 60 ? red : blue),
    x => (x < 24 || (x >= 55 && x <= 80) ? red : empty),
    x => (x < 9 ? empty : red),
    x => (x >= 22 && x < 31 ? empty : red),
    x => (x < 57 ? red : [255, 255, 255]),
    (x, y) => (y < 5 ? empty : red),
    (x, y) => (y < 5 ? blue : red),
    (x, y) => (y < 3 ? blue : red),
    (x, y) => (y === 2 ? [...red, 0] : red),
    x => (x % 2 ? red : empty),
    () => [220, 212, 219],
    () => [10, 10, 12],
    () => empty,
  ]) {
    const bad = frame(100, {edit});
    unknown(measure(bad, profile));
    unknown(calibrate(bad, rect));
  }
  unknown(measure(frame(100, {color: blue}), profile));
  unknown(measure(frame(0), profile));
  unknown(measure(frame(1), profile));
  unknown(calibrate(frame(10), rect));
  known(measure(frame(75), profile), 75);
});

check("reject bad dimensions, invalid bytes, malformed profiles, no stale fallback", () => {
  for (const input of [null, false, {}, {...full, width: 0}, {...full, height: Infinity},
    {...full, data: full.data.subarray(1)}, {...full, data: new Int8Array(full.data)},
    {...full, data: new Uint16Array(full.data)}, {get width() { throw Error("unreadable"); }}]) {
    unknown(calibrate(input, rect));
    unknown(measure(input, profile));
  }
  const resized = frame(100, {box: {...rect, width: 120}});
  unknown(measure(resized, profile));
  for (const box of [null, {}, {...rect, width: 0}, {...rect, width: 19}, {...rect, y: -1},
    {...rect, height: 2}, {...rect, x: 9.5}, {...rect, x: full.width}, {...rect, y: NaN},
    {...rect, x: "8"}, {...rect, width: 20, height: 11}]) {
    unknown(calibrate(full, box));
    unknown(measure(full, {...profile, rect: box}));
  }
  for (const malformed of [null, {}, {...profile, version: 2}, {get version() { throw Error("invalid"); }},
    ...[null, [255, 1], [1, 1, 1], [NaN, 0, 0], [256, 1, 0], [215, 5, 3.4],
      [true, 2, 3], Array(3)].map(color => ({...profile, color}))]) {
    unknown(measure(full, malformed));
  }
});

check("serialisable calibration, bounded to the selected region, no input mutations", () => {
  const box = {...rect, width: 79};
  const input = frame(37, {box});
  const bytes = input.data.slice();
  const sample = known(calibrate(input, box), 47);
  const saved = JSON.parse(JSON.stringify(sample));
  assert.deepEqual(saved.rect, box);
  box.x = -1;
  assert.equal(sample.rect.x, rect.x);
  input.data.set(blue, 0);
  known(measure(input, saved), 47);
  assert.deepEqual(input.data.slice(3), bytes.slice(3));
  assert.deepEqual(saved, JSON.parse(JSON.stringify(sample)));
});

console.log(JSON.stringify({scope: "manual_hud_meter_pixel_fixtures", cases, passed: cases.length}, null, 2));
