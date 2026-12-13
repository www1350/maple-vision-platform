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

// Deterministic playback interleavings execute the complete shipped panel with
// authored DOM, media promises, and timers. These are not native media tests.
async function runPlaybackCase(code, scenario) {
  const elements = new Map(), intervals = new Map(), callbacks = new Map(), pending = [];
  const devices = [];
  let sounds = 0;
  class AudioContext {
    constructor() {
      if (scenario === "audio constructor rejection") throw Error("unavailable");
      this.state = "suspended";
      this.destination = {};
      this.currentTime = 0;
      devices.push(this);
    }
    resume() {
      return new Promise((resolve, reject) => {
        this.resolve = () => { if (this.state !== "closed") this.state = "running"; resolve(); };
        this.reject = reject;
      });
    }
    close() { this.state = "closed"; return Promise.resolve(); }
    createOscillator() {
      return {frequency:{},connect:volume=>volume,start:()=>sounds++,stop:()=>{}};
    }
    createGain() {
      return {gain:{setValueAtTime:()=>{},exponentialRampToValueAtTime:()=>{}},connect:()=>{}};
    }
  }
  let seq = 0, now = 0, initial = true;
  const noop = () => {};
  const ctx = new Proxy({getImageData: () => ({width: 640, height: 320, data: new Uint8Array(4)})},
    {get: (target, key) => target[key] ?? noop});
  function makeElement() {
    const classes = new Set();
    return {
      textContent: "", value: "", disabled: false, checked: false,
      clientWidth: 640, width: 640, height: 320,
      classList: {
        toggle(key, value = !classes.has(key)) {
          if (value) classes.add(key); else classes.delete(key);
        },
        contains: key => classes.has(key),
        remove: (...keys) => keys.forEach(key => classes.delete(key)),
        add: (...keys) => keys.forEach(key => classes.add(key)),
      },
      setAttribute: noop, addEventListener: noop, getContext: () => ctx,
      validity: {valid: true}, valueAsNumber: 30,
    };
  }
  function get(id) {
    if (!elements.has(id)) elements.set(id, makeElement());
    return elements.get(id);
  }
  const video = {
    readyState: 2, seeking: false, videoWidth: 640, videoHeight: 320, currentTime: 0, ended: false,
    play() {
      if (initial) { initial = false; return Promise.resolve(); }
      return new Promise((resolve, reject) => pending.push({resolve, reject}));
    },
    pause: noop, removeAttribute: noop, load: noop,
    requestVideoFrameCallback(fn) { const id = ++seq; callbacks.set(id, fn); return id; },
    cancelVideoFrameCallback(id) { callbacks.delete(id); },
  };
  const track = {readyState: "live", getSettings: () => ({displaySurface: "window"}),
    stop() { this.readyState = "ended"; }};
  const stream = {getTracks: () => [track], getVideoTracks: () => [track]};
  const memory = {version: 1, w: 640, h: 320,
    hp: {x: 84, y: 48, width: 400, height: 16}, mp: {x: 84, y: 96, width: 400, height: 16}};
  const doc = {getElementById: get, createElement: type => type === "video" ? video : makeElement()};
  const win = {MapleVisualFollow: {reset:noop,controls:noop,draw:noop,update:noop,
    interrupt:noop,pairing:()=>false,firstLoss:()=>null,active:()=>false}, MapleHudMeter: {calibrate: (pixels, rect) => ({ok: true, profile: {rect}}),
    measure: () => ({ok: true, percent: 80})}, addEventListener: noop};
  const nav = {mediaDevices: {getDisplayMedia: async () => stream}};
  new Function("document", "window", "location", "navigator", "localStorage", "performance",
    "setTimeout", "clearTimeout", "setInterval", "clearInterval", "AudioContext", code)(
    doc, win, {hash: "#hud"}, nav, {getItem: () => JSON.stringify(memory)}, {now: () => now},
    () => ++seq, noop, fn => { const id = ++seq; intervals.set(id, fn); return id; },
    id => intervals.delete(id), AudioContext);
  const el = id => get("hud-" + id);
  await el("share").onclick();
  video.onloadeddata();
  el("apply").onclick();
  const click = () => el("play").onclick();
  const state = () => ({
    active: el("play").textContent === "暂停读数",
    callbacks: callbacks.size, watches: intervals.size,
    stats: el("stats").textContent, message: el("message").textContent,
  });
  if (scenario.startsWith("audio ")) {
    const beep = el("beep");
    const toggle = checked => { beep.checked = checked; return beep.onchange(); };
    const snapshot = () => ({checked:beep.checked, sounds, states:devices.map(d=>d.state),
      notice:el("notice").textContent, message:el("message").textContent});
    const first = toggle(true);
    if (scenario === "audio constructor rejection") {
      await first;
      return snapshot();
    }
    if (scenario === "audio retry" || scenario === "audio retry after other message") {
      devices[0].reject(Error("current")); await first;
      const retry = toggle(true);
      if (scenario.endsWith("other message")) el("message").textContent="新操作的提示";
      devices[1].resolve(); await retry;
      return snapshot();
    }
    if (scenario === "audio current rejection") {
      el("limit-hp").onchange();
      const starting = el("notice").textContent;
      devices[0].reject(Error("current")); await first;
      return {...snapshot(),starting};
    }
    if (scenario === "audio close rejection") {
      el("close").onclick();
      const before = snapshot();
      devices[0].reject(Error("old source")); await first;
      return {before,after:snapshot()};
    }
    await toggle(false);
    if (scenario === "audio disabled success") {
      devices[0].resolve(); await first;
      return snapshot();
    }
    const second = toggle(true);
    devices[1].resolve(); await second;
    const before = snapshot();
    if (scenario === "audio old success") devices[0].resolve();
    else devices[0].reject(Error("obsolete"));
    await first;
    return {before,after:snapshot()};
  }
  if (scenario === "old success" || scenario === "old rejection") {
    const first = click();
    await click();
    const second = click();
    pending[1].resolve(); await second;
    if (scenario === "old success") pending[0].resolve();
    else pending[0].reject(Error("obsolete"));
    await first;
    return state();
  }
  if (scenario === "older success before latest") {
    const first = click();
    await click();
    const second = click();
    pending[0].resolve(); await first;
    const before = state();
    pending[1].resolve(); await second;
    return {before, after: state()};
  }
  if (scenario === "queued frame" || scenario === "queued watchdog") {
    const first = click();
    pending[0].resolve(); await first;
    const oldFrame = [...callbacks.values()][0], oldWatch = [...intervals.values()][0];
    await click();
    const second = click();
    pending[1].resolve(); await second;
    const before = state();
    now = 2500;
    if (scenario === "queued frame") oldFrame(); else oldWatch();
    return {before, after: state()};
  }
  if (scenario === "pause pending") {
    const first = click();
    await click();
    pending[0].resolve(); await first;
    return state();
  }
  if (scenario === "current rejection") {
    const first = click();
    pending[0].reject(Error("current")); await first;
    return state();
  }
  throw Error("unknown playback case: " + scenario);
}

function playbackPass(name, result) {
  const actual = result.after ?? result;
  const stopped = name === "pause pending" || name === "current rejection";
  if (actual.active !== !stopped || actual.callbacks !== (stopped ? 0 : 1) ||
      actual.watches !== (stopped ? 0 : 1)) return false;
  if (name === "older success before latest" &&
      (result.before.callbacks !== 0 || result.before.watches !== 0)) return false;
  if (name === "queued watchdog" || name === "queued frame") {
    if (result.before.stats !== actual.stats || result.before.message !== actual.message) return false;
  }
  return name !== "current rejection" || actual.message === "无法播放当前视频。";
}

const playbackSource = readFileSync(join(process.argv[2] || ".", "src/maple_vision/resources/workbench/hud-panel.js"), "utf8");
const playbackCases = ["old success","old rejection","older success before latest","queued frame","queued watchdog","pause pending","current rejection"];
for (const name of playbackCases) {
  const result = await runPlaybackCase(playbackSource, name);
  assert.equal(playbackPass(name, result), true, name + ": " + JSON.stringify(result));
}
console.log(JSON.stringify({scope: "authored_hud_playback_interleavings", cases: playbackCases, passed: playbackCases.length}, null, 2));

function audioPass(name,result) {
  const actual = result.after ?? result;
  if (result.before) return JSON.stringify(result.before) === JSON.stringify(actual);
  if (name.startsWith("audio retry")) {
    return actual.checked && actual.sounds===1 && actual.states.join()==="closed,running" &&
      actual.notice.includes("提示音已开启") &&
      actual.message===(name.endsWith("other message")?"新操作的提示":"");
  }
  if (name === "audio disabled success") {
    return !actual.checked && actual.sounds === 0 && actual.states.join() === "closed";
  }
  return !actual.checked && actual.sounds === 0 &&
    actual.states.every(state=>state === "closed") &&
    (name !== "audio current rejection" || actual.starting.includes("正在启动")) &&
    actual.notice.includes("未开启声音") &&
    actual.message === "当前无法播放提示音，仍可使用页面提示。";
}
const audioCases = ["audio old rejection","audio old success","audio close rejection",
  "audio disabled success","audio current rejection","audio constructor rejection",
  "audio retry","audio retry after other message"];
for (const name of audioCases) {
  const result = await runPlaybackCase(playbackSource,name);
  assert.equal(audioPass(name,result),true,name+": "+JSON.stringify(result));
}
console.log(JSON.stringify({scope:"authored_hud_audio_interleavings",cases:audioCases,
  passed:audioCases.length},null,2));
