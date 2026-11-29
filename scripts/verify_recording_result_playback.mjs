// Exercises the actual saved-result playback functions with controlled I/O.
// Usage: node this-file.mjs [path/to/production/app.js]
// This is a deterministic state-machine regression, not browser or Windows proof.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const appPath = process.argv[2] || "src/maple_vision/resources/workbench/app.js";
const source = readFileSync(appPath, "utf8");
function segment(start, end) {
  const begin = source.indexOf(start);
  const finish = source.indexOf(end, begin + start.length);
  assert.ok(begin >= 0 && finish > begin, `Missing production boundary: ${start}`);
  return source.slice(begin, finish);
}
const production = [
  segment("let savedResultsLoaded", "async function api("),
  segment("function stopSavedResultPlay()", "function clearSavedResult()"),
  segment("async function loadSavedResultFrame(index)", "function displaySavedFrameStatus()"),
  segment("async function advanceSavedResult(", 'bind("saved-results-reload"'),
  segment('bind("saved-result-range",', 'bind("saved-result-prev",'),
  segment('bind("saved-result-play",', 'el("saved-result-preview-details").addEventListener'),
].join("\n");

function harness() {
  const elements = new Map(), timers = new Map(), handlers = new Map();
  const requests = [], images = [], errors = [];
  let timerId = 0;
  function el(name) {
    if (!elements.has(name)) elements.set(name, {value: 0, dataset: {}, setAttribute() {}});
    return elements.get(name);
  }
  const context = vm.createContext({
    el, show() {}, text() {}, displaySavedFrameStatus() {}, drawSavedResult() {},
    fail(error) { errors.push(error); },
    setTimeout(callback, delay) {
      const id = ++timerId;
      timers.set(id, {callback, delay});
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
    bind(name, event, handler) { handlers.set(`${name}:${event}`, handler); },
    api(path) {
      return new Promise(resolve => requests.push({index: Number(path.split("/").at(-1)), resolve, complete: false}));
    },
    Image: class {
      set src(path) { images.push({index: Number(path.split("/").at(-2)), image: this, complete: false}); }
    },
  });
  vm.runInContext(production, context, {filename: appPath});
  vm.runInContext(`
    savedResultRevision = 1;
    savedResultFrame = {tracking: {sequence: 0}};
    savedResultImage = {};
    savedResultDetail = {id: "fixture", frames: Array.from({length: 5}, (_, sequence) => ({
      sequence, source_sequence: sequence + 5, timestamp_ms: sequence * 50
    }))};
  `, context);
  function state() {
    return vm.runInContext(`({playing: savedResultPlaying, frame: savedResultFrame?.tracking.sequence,
      range: Number(el("saved-result-range").value), timer: savedResultPlayTimer})`, context);
  }
  function play() { return handlers.get("saved-result-play:click")(); }
  function seek(index) {
    el("saved-result-range").value = index;
    return handlers.get("saved-result-range:input")();
  }
  function takeTimer() {
    assert.equal(timers.size, 1, "Only one current playback timer may exist");
    const [id, timer] = timers.entries().next().value;
    timers.delete(id);
    return timer;
  }
  function complete(index) {
    const image = images.find(item => item.index === index && !item.complete);
    const request = requests.find(item => item.index === index && !item.complete);
    assert.ok(image && request, `Expected pending image and JSON for frame ${index}`);
    image.complete = request.complete = true;
    image.image.onload();
    request.resolve({tracking: {sequence: index, source_sequence: index + 5,
      source_timestamp_ms: (index + 5) * 50, timestamp_ms: index * 50}});
  }
  async function settle() {
    // Promise.all -> frame load -> advance -> catch; no wall-clock sleeps.
    for (let index = 0; index < 12; index++) await Promise.resolve();
    assert.equal(errors.length, 0, errors.map(error => error.message).join("; "));
  }
  return {timers, requests, state, play, seek, takeTimer, complete, settle};
}

async function stoppedSeekResumeCannotReviveOldAdvance() {
  const h = harness();
  h.play();
  h.takeTimer().callback(); // Starts reading frame 1, deliberately left pending.
  assert.equal(h.requests[0].index, 1);
  h.play(); // Pause while frame 1 awaits its JSON/image.
  const seek = h.seek(2);
  h.complete(2);
  await seek;
  h.play(); // Resume this same result from frame 2.
  assert.equal(h.timers.size, 1);
  h.complete(1); // Old frame guard discards this response.
  await h.settle();
  assert.equal(h.state().frame, 2, "An obsolete response cannot replace the selected frame");
  assert.equal(h.timers.size, 1, "An obsolete playback continuation cannot schedule a second timer");
  h.play();
  assert.equal(h.timers.size, 0, "Pause must leave no untracked playback timer");
}

async function staleTimerCannotJoinANewPlayback() {
  const h = harness();
  h.play();
  const oldTimer = h.takeTimer(); // Retain an obsolete callback without invoking it.
  h.play(); // Pause (invalidates that playback generation).
  h.play(); // New playback generation, same result and frame.
  assert.equal(h.timers.size, 1);
  oldTimer.callback();
  await h.settle();
  assert.equal(h.requests.length, 0, "The timer callback must retain its scheduling generation");
  assert.equal(h.timers.size, 1);
  h.play();
  assert.equal(h.timers.size, 0);
}

async function finalFrameStopsWithoutRequestingPastTheEnd() {
  const h = harness();
  h.play();
  for (let iteration = 0; h.timers.size && iteration < 6; iteration++) {
    h.takeTimer().callback();
    const pending = h.requests.find(item => !item.complete);
    if (pending) h.complete(pending.index);
    await h.settle();
  }
  assert.equal(h.state().frame, 4);
  assert.equal(h.state().range, 4);
  assert.equal(h.state().playing, false, "Playback must stop after the final frame");
  assert.equal(h.timers.size, 0);
  assert.deepEqual(h.requests.map(item => item.index), [1, 2, 3, 4]);
  h.play(); // Play at the terminal frame must not start another request/timer.
  assert.equal(h.state().playing, false);
  assert.equal(h.timers.size, 0);
  assert.equal(h.requests.length, 4);
}

const results = [];
for (const test of [stoppedSeekResumeCannotReviveOldAdvance, staleTimerCannotJoinANewPlayback,
                   finalFrameStopsWithoutRequestingPastTheEnd]) {
  try {
    await test();
    results.push({test: test.name, passed: true});
  } catch (error) {
    results.push({test: test.name, passed: false, error: error.message});
  }
}
console.log(JSON.stringify({source: appPath, tests: results}, null, 2));
if (results.some(result => !result.passed)) process.exitCode = 1;
