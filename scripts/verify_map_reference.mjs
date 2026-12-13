// Generated local patches only. Neither map recognition nor identity evidence.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {join} from "node:path";
import vm from "node:vm";

const path = join(process.argv[2] || ".", "src/maple_vision/resources/workbench/map-reference.js");
const browser = {window:{}};
vm.runInNewContext(readFileSync(path, "utf8"), browser);
const {learn, compare} = browser.window.MapleMapReference;
const cases = [];
function check(label, run) {
  run();
  cases.push(label);
}
function unknown(value) {
  assert.equal(value.ok, false);
  assert.match(value.reason, /[\u4e00-\u9fff]/u);
  for (const field of ["profile", "score"]) assert.equal(field in value, false);
}
function reference(frame, rect) {
  const value = learn(frame, rect);
  assert.equal(value.ok, true, value.reason);
  assert.deepEqual({...value.profile.rect}, rect);
  return value.profile;
}
function same(frame, profile) {
  const value = compare(frame, profile);
  assert.equal(value.ok, true, value.reason);
  assert.ok(value.score >= 0 && value.score <= 1);
  assert.deepEqual(Object.keys(value).sort(), ["ok", "score"]);
  return value.score;
}

const bg = [27, 25, 48], green = [41, 157, 131], white = [243, 240, 216];
const title = {x:8, y:5, width:280, height:28};
const marker = {x:296, y:2, width:20, height:20};
function paint(frame, x, y, w, h, color) {
  for (let j = y; j < y+h; j++) {
    for (let i = x; i < x+w; i++) frame.data.set([...color, 255], 4 * (j*frame.width + i));
  }
  return frame;
}
function blank(width = 320, height = 192) {
  const frame = {width, height, data:new Uint8ClampedArray(width * height * 4)};
  return paint(frame, 0, 0, width, height, bg);
}
function screen(number = 1) {
  const frame = blank();
  // An invariant title with an intentionally small Roman number suffix.
  for (let x = 24; x <= 220; x += 20) {
    paint(frame, x, 12, 12, 2, white);
    paint(frame, x+4, 10, 2, 16, white);
    paint(frame, x+2, 19, 7, 2, white);
  }
  for (let i = 0; i < number; i++) paint(frame, 253 + 4*i, 14, 1, 9, white);
  return paint(frame, 300, 6, 12, 12, green);
}

const original = screen();
const label = reference(original, title);
const icon = reference(original, marker);
check("fixed patch unaffected by moving foreground elsewhere, tolerates small noise", () => {
  const moved = paint(screen(), 0, 33, 320, 159, [145, 190, 222]);
  assert.equal(same(moved, label), 1);
  assert.equal(same(moved, icon), 1);
  for (let i = 0; i < moved.data.length; i++) {
    if (i % 4 !== 3) moved.data[i] += (i * 19) % 15 - 7;
  }
  assert.ok(same(moved, label) < 1);
  assert.ok(same(moved, icon) < 1);
});
check("new Ⅰ → Ⅱ stroke vetoes title agreement in either direction", () => {
  const other = screen(2);
  assert.ok(9 / (title.width * title.height) < 0.002);
  unknown(compare(other, label));
  unknown(compare(original, reference(other, title)));
  // A weaker stroke at the minimum contrast accepted as an edge.
  unknown(compare(paint(screen(), 257, 14, 1, 9, bg.map(v => v + 32)), label));
  // The selected icon alone cannot say whether the title also matched.
  assert.equal(same(other, icon), 1);
  for (const [x,y,w,h] of [[8,5,1,3], [285,32,3,1], [245,9,3,1]]) {
    unknown(compare(paint(screen(), x, y, w, h, white), label));
  }
});
check("blank, occluded, shifted, missing and equal-luminance recoloured marker", () => {
  unknown(compare(blank(), label));
  unknown(compare(paint(screen(), 150, 6, 40, 20, bg), label));
  unknown(compare(paint(screen(), 300, 7, 5, 4, white), icon));
  unknown(compare(paint(blank(), 301, 6, 12, 12, green), icon));
  unknown(compare(paint(screen(), 300, 6, 12, 12, [222, 65, 131]), icon));
  const transparent = screen();
  transparent.data[(320 * 7 + 300) * 4 + 3] = 0;
  unknown(learn(transparent, marker));
  unknown(compare(transparent, icon));
  unknown(compare(paint(screen(), 8, 5, 280, 28, [168, 142, 90]), label));
  const fade = screen();
  for (let i = 0; i < fade.data.length; i++) if (i % 4 !== 3) fade.data[i] -= 16;
  unknown(compare(fade, label));
  assert.equal(same(original, icon), 1);
});
check("require distinctive edges on both axes, enforce crop and storage limits", () => {
  unknown(learn(blank(), title));
  unknown(learn(paint(blank(), 50, 5, 120, 28, white), title));
  unknown(learn(paint(blank(), 8, 21, 280, 1, white), title));
  unknown(learn(paint(blank(), 46, 20, 8, 8, [34, 30, 44]), title));
  const large = blank(720, 425);
  paint(large, 200, 100, 125, 122, green);
  const max = {x:0, y:0, width:512, height:256};
  assert.equal(same(large, reference(large, max)), 1);
  for (const rect of [null, {}, {...max, x:-1}, {...max, y:0.5}, {...max, x:NaN},
    {...max, y:Infinity}, {...max, x:400}, {...max, y:200}, {...max, width:513},
    {...max, width:641, height:180}, {...max, width:200, height:385},
    {...max, width:7}, {...max, height:7}]) unknown(learn(large, rect));
});
check("invalid frames, size changes and copied profiles return unknown", () => {
  for (const frame of [null, {}, {...original, data:original.data.subarray(4)},
    {...original, width:-320}, {...original, data:new Int8Array(original.data)},
    {...original, width:NaN}, {...original, data:Array.from(original.data)}]) {
    unknown(compare(frame, label));
    unknown(learn(frame, title));
  }
  unknown(compare(blank(321, 192), label));
  unknown(compare(blank(320, 193), label));
  for (const item of [null, false, {}, {...label}, JSON.parse(JSON.stringify(label))]) {
    unknown(compare(original, item));
  }
});
check("immutable snapshot and read-only comparison without gradual drift", () => {
  const rect = {...title}, first = screen();
  const profile = reference(first, rect);
  assert.ok(Object.isFrozen(profile) && Object.isFrozen(profile.rect));
  rect.x = 0;
  first.data.fill(0);
  assert.equal(same(original, profile), 1);
  assert.equal(JSON.stringify(profile).includes("data"), false);
  const prior = original.data.slice();
  for (let n = 1; n <= 10; n++) {
    const noisy = screen();
    for (let i = 0; i < noisy.data.length; i++) if (i % 4 !== 3) noisy.data[i] -= n;
    same(noisy, profile);
  }
  unknown(compare(screen(2), profile));
  assert.equal(same(original, profile), 1);
  assert.deepEqual(original.data, prior);
});
console.log(JSON.stringify({scope:"fixed_visual_reference_fixtures", cases, passed:cases.length}, null, 2));
