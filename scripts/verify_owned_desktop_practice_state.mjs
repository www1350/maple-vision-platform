// Authored DOM/API fixtures exercise the shipped script, not native execution.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createHash} from "node:crypto";
import vm from "node:vm";

const root = process.argv[2] || ".";
const source = readFileSync(root + "/src/maple_vision/resources/workbench/owned-desktop-practice.js", "utf8");
const markup = readFileSync(root + "/src/maple_vision/resources/workbench/index.html", "utf8");
const app = readFileSync(root + "/src/maple_vision/resources/workbench/app.js", "utf8");
const base = "/api/owned-desktop-practice", scope = "project_owned_native_desktop_visual_loop";
const id = "a".repeat(32), otherId = "b".repeat(32);
const counts = {move:1, cast:1, frames:4, unconfirmed:0, capture_attempts:4};
const zero = {move:0, cast:0, frames:0, unconfirmed:0, capture_attempts:0};
const detail = (changes = {}) => ({id, scope, state:"running", terminal:false, created_at:"2026-12-03T02:03:04Z",
  stop_requested:false, reason:null, counts:null, verified:false, review_available:false, result_status:null,
  real_client_result:false, ready_for_user_acceptance:false, ...changes});
const finished = (changes = {}) => detail({state:"finished", terminal:true, reason:"cast_budget_reached", counts,
  verified:true, review_available:true, result_status:"prefix_saved", ...changes});
const catalog = (sessions = [], changes = {}) => ({scope, sessions, active_id:sessions.find(item => !item.terminal)?.id || null,
  available:true, closing:false, limits:{max_jobs:8}, unknown_entries:0, ...changes});
const review = (changes = {}) => ({schema_version:1, id, run_id:"c".repeat(32), scope, result_status:"prefix_saved",
  reason:"cast_budget_reached", counts, execution_prefix_verified:true, cast_effect_statuses:["UNKNOWN"],
  frames:Array.from({length:4}, (_, sequence) => ({sequence, png_sha256:String(sequence).repeat(64), width:320, height:192,
    capture_started_ns:String(9007199254740993n + BigInt(sequence)), captured_monotonic_ns:String(9007199254740993n + BigInt(sequence))})),
  steps:[{sequence:0, action_kind:"move", direction:1, skill:null, disposition:"applied", reason:"observed_directional_movement",
    visual_effect_status:"SUCCESS", before_frame:0, after_frame:1},
  {sequence:1, action_kind:"cast", direction:1, skill:"lucky_seven", disposition:"applied", reason:"effect_not_yet_observed",
    visual_effect_status:"UNKNOWN", before_frame:2, after_frame:3}], ...changes});

function harness(hash = "#owned-desktop-practice") {
  const nodes = new Map(), requests = [], timers = new Map(), windowHandlers = new Map(), images = [];
  let now = 0, timerId = 0;
  class Element {
    constructor(tag = "div") {
      this.tagName = tag.toLowerCase(); this.children = []; this.handlers = new Map(); this.attributes = new Map();
      this.disabled = false; this._text = ""; this._value = ""; this._classes = new Set();
      this.classList = {toggle:(name, force) => {
        const include = force ?? !this._classes.has(name);
        if (include) this._classes.add(name); else this._classes.delete(name); return include;
      }, contains:name => this._classes.has(name)};
    }
    set textContent(value) { this._text = String(value); this.children = []; }
    get textContent() { return this._text + this.children.map(item => item.textContent).join(""); }
    set innerHTML(value) { throw new Error("Unsafe HTML insertion: " + value); }
    set className(value) { this._classes = new Set(value.split(/\s+/).filter(Boolean)); }
    get className() { return [...this._classes].join(" "); }
    set value(value) { this._value = String(value); }
    get value() { return this._value; }
    set src(value) { this._src = value; images.push(this); }
    get src() { return this._src; }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this._text = ""; this.children = [...items]; if (this.tagName === "select") this.value = items[0]?.value || ""; }
    setAttribute(name, value) { this.attributes.set(name, String(value)); }
    addEventListener(type, handler) { this.handlers.set(type, [...(this.handlers.get(type) || []), handler]); }
    focus() { throw new Error("The workbench must not focus a native window"); }
  }
  for (const match of markup.matchAll(/<([a-z][a-z0-9-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) {
    assert.equal(nodes.has(match[3]), false, "Duplicate production DOM id: " + match[3]);
    const element = new Element(match[1]); element.disabled = /\bdisabled\b/.test(match[2]);
    element.className = /\bclass="([^"]*)"/.exec(match[2])?.[1] || ""; nodes.set(match[3], element);
  }
  const location = {hash};
  const doc = new Element("document");
  doc.getElementById = key => nodes.get(key) || null;
  doc.createElement = tag => new Element(tag);
  const context = vm.createContext({document:doc,
    window:{addEventListener(type, handler) { windowHandlers.set(type, [...(windowHandlers.get(type) || []), handler]); },
      focus() { throw new Error("No UI focus operation"); }}, location, AbortController,
    Option:class extends Element { constructor(title, value) { super("option"); this.textContent = title; this.value = value; } },
    setTimeout(callback, delay) { const number = ++timerId; timers.set(number, {at:now + delay, callback}); return number; },
    clearTimeout(number) { timers.delete(number); },
    // Delivering after abort is deliberate: a parsed or late response still needs revision checks.
    fetch(path, options) { return new Promise((resolve, reject) => requests.push({path, options, resolve, reject})); }
  });
  vm.runInContext(source, context, {filename:"owned-desktop-practice.js"});
  const el = name => { const node = nodes.get("owned-desktop-practice-" + name); assert.ok(node, "Missing shipped DOM id " + name); return node; };
  async function settle() { for (let i = 0; i < 20; i++) await Promise.resolve(); }
  async function reply(request, data, status = 200) {
    assert.ok(request, "Expected a request made by the shipped UI"); request.answered = true;
    request.resolve({ok:status >= 200 && status < 300, status, async json() { return data; }}); await settle();
  }
  function event(node, type = "click") {
    return Promise.all((node.handlers.get(type) || []).map(fn => fn({preventDefault(){}})));
  }
  const fire = (name, type = "click") => event(el(name), type);
  function windowEvent(type, event = {}) { for (const fn of windowHandlers.get(type) || []) fn(event); }
  async function advance(ms) {
    const target = now + ms;
    for (let count = 0; count < 10000; count++) {
      const first = [...timers].filter(([, value]) => value.at <= target).sort((a,b) => a[1].at - b[1].at)[0];
      if (!first) { now = target; return; }
      now = first[1].at; timers.delete(first[0]); first[1].callback(); await settle();
    }
    throw new Error("Unbounded UI timer loop");
  }
  const last = (path = "", method) => [...requests].reverse().find(item => item.path === base + path && (!method || item.options.method === method));
  const posts = () => requests.filter(item => item.options.method === "POST");
  const ready = value => reply(requests[0], value || catalog());
  async function select(identity) {
    const button = el("history").children.find(row => row.attributes.get("data-session-id") === identity);
    assert.ok(button, "Expected history button " + identity); await event(button);
  }
  function imageEvent(image, type, width = 320, height = 192) {
    image.naturalWidth = width; image.naturalHeight = height; return event(image, type);
  }
  return {el, doc, nodes, requests, images, reply, settle, fire, event, windowEvent, advance, location, last, posts, ready, select, imageEvent};
}

const checks = [];
async function check(name, body) {
  try { await body(); checks.push({name, result:"passed"}); }
  catch (error) { console.error("FAILED: " + name); throw error; }
}

await check("navigation, loading and periodic reads never start or replay", async () => {
  assert.ok(markup.includes('src="/static/owned-desktop-practice.js"'));
  assert.ok(markup.includes('data-view="owned-desktop-practice"'));
  assert.match(app, /"owned-desktop-practice":"自有窗口练习"/);
  assert.match(markup, /将打开并聚焦软件自己的练习窗口/); assert.match(markup, /按 Esc/);
  const h = harness("#runs"); assert.equal(h.requests.length, 0);
  h.location.hash = "#owned-desktop-practice"; h.windowEvent("hashchange");
  await h.ready(); assert.equal(h.el("start").disabled, false);
  await h.advance(2000); assert.equal(h.posts().length, 0);
  assert.ok(h.requests.every(item => item.path === base && item.options.method === "GET"));
});

await check("one explicit start sends only empty JSON and catalog can find active while POST is pending", async () => {
  const h = harness(); await h.ready(); const pending = h.fire("start"), start = h.last("/start", "POST");
  assert.equal(start.options.body, "{}"); await h.fire("start"); assert.equal(h.posts().length, 1);
  await h.advance(0); await h.reply(h.last(), catalog([detail()]));
  assert.equal(h.el("state").textContent, "正在练习"); assert.equal(h.el("stop").disabled, false);
  assert.equal(h.el("move").textContent, "待确认"); assert.equal(h.el("cast").textContent, "待确认");
  const stopping = h.fire("stop"), stop = h.last("/sessions/" + id + "/stop", "POST");
  assert.equal(stop.options.body, "{}"); assert.equal(h.posts().length, 2);
  await h.reply(stop, detail({state:"stop_requested", stop_requested:true})); await stopping;
  await h.reply(start, detail({state:"queued"})); await pending;
  assert.equal(h.el("state").textContent, "等待实际退出与保存"); assert.equal(h.el("stop").disabled, true);
  assert.equal(h.posts().length, 2);
});

await check("late catalog from before a start cannot erase the accepted job", async () => {
  const h = harness(); await h.ready(); await h.advance(2000); const stale = h.last();
  const pending = h.fire("start"); await h.reply(h.last("/start"), detail({state:"starting"})); await pending;
  await h.reply(stale, catalog());
  assert.equal(h.el("state").textContent, "正在打开练习窗口"); assert.equal(h.el("start").disabled, true);
  assert.equal(h.el("stop").disabled, false);
});

await check("lost start response is reconciled by GET without a second POST", async () => {
  const h = harness(); await h.ready(); const pending = h.fire("start");
  h.last("/start").reject(new Error("PRIVATE token /path <script>")); await pending;
  assert.match(h.el("error").textContent, /开始响应尚未确认/); assert.doesNotMatch(h.el("error").textContent, /PRIVATE|script|token/);
  assert.equal(h.el("start").disabled, true);
  await h.advance(0); await h.reply(h.last(), catalog([detail()]));
  assert.equal(h.el("stop").disabled, false); assert.equal(h.el("state").textContent, "正在练习");
  assert.equal(h.posts().length, 1);
});

await check("unmatched uncertain start stays blocked instead of inferring rejection or resending", async () => {
  const h = harness(); await h.ready(); const pending = h.fire("start");
  h.last("/start").reject(new Error("lost")); await pending;
  await h.advance(0); await h.reply(h.last(), catalog());
  assert.equal(h.el("state").textContent, "开始结果待确认"); assert.equal(h.el("start").disabled, true);
  await h.fire("start"); await h.advance(500); await h.reply(h.last(), catalog());
  assert.equal(h.posts().length, 1); assert.equal(h.el("start").disabled, true);
});

await check("explicit HTTP start rejection can recover by reading status, without retrying", async () => {
  const h = harness(); await h.ready(); const pending = h.fire("start");
  await h.reply(h.last("/start"), {detail:"PRIVATE"}, 409); await pending;
  await h.advance(0); await h.reply(h.last(), catalog());
  assert.equal(h.el("start").disabled, false); assert.equal(h.posts().length, 1);
  assert.doesNotMatch(h.el("error").textContent, /PRIVATE/);
});

await check("delayed start receipt cannot regress already finished catalog results", async () => {
  const h = harness(); await h.ready(); const pending = h.fire("start");
  await h.advance(0); await h.reply(h.last(), catalog([finished()]));
  await h.reply(h.last("/start"), detail({state:"queued"})); await pending;
  assert.equal(h.el("detail-state").textContent, "已结束"); assert.equal(h.el("state").textContent, "当前未在运行");
  assert.equal(h.el("move").textContent, "1"); assert.equal(h.el("stop").disabled, true);
});

await check("stop acknowledgement is not terminal; final counts wait for actual result", async () => {
  const h = harness(); await h.ready(catalog([detail()]));
  const pending = h.fire("stop"); await h.fire("stop");
  await h.reply(h.last("/sessions/" + id + "/stop"), detail({state:"stop_requested", stop_requested:true})); await pending;
  assert.equal(h.el("detail-state").textContent, "已请求停止"); assert.equal(h.el("move").textContent, "待确认");
  await h.advance(0); await h.reply(h.last(), catalog([detail({state:"finalizing", stop_requested:true})]));
  assert.equal(h.el("detail-state").textContent, "等待退出与保存"); assert.equal(h.el("frames").textContent, "待确认");
  await h.advance(500); await h.reply(h.last(), catalog([finished()]));
  assert.equal(h.el("detail-state").textContent, "已结束"); assert.equal(h.el("frames").textContent, "4");
  assert.equal(h.posts().length, 1);
});

await check("late stop response cannot revive a finished job", async () => {
  const h = harness(); await h.ready(catalog([detail()])); const pending = h.fire("stop");
  await h.advance(0); await h.reply(h.last(), catalog([finished()]));
  await h.reply(h.last("/sessions/" + id + "/stop"), detail({state:"stop_requested", stop_requested:true})); await pending;
  assert.equal(h.el("detail-state").textContent, "已结束"); assert.equal(h.el("state").textContent, "当前未在运行");
  assert.equal(h.el("stop").disabled, true); assert.equal(h.posts().length, 1);
});

await check("lost stop response never automatically resends or claims exit", async () => {
  const h = harness(); await h.ready(catalog([detail()])); const pending = h.fire("stop");
  h.last("/sessions/" + id + "/stop").reject(new Error("lost")); await pending;
  assert.match(h.el("error").textContent, /不能据此认定练习已结束/);
  await h.advance(0); await h.reply(h.last(), catalog([detail()]));
  assert.equal(h.el("state").textContent, "正在练习"); assert.equal(h.posts().length, 1);
  assert.equal(h.el("stop").disabled, false);
});

await check("history selection is independent of the active stop target", async () => {
  const h = harness(); await h.ready(catalog([detail(), finished({id:otherId})]));
  await h.select(otherId); assert.equal(h.el("detail-state").textContent, "已结束");
  const pending = h.fire("stop"), stop = h.posts()[0]; assert.equal(stop.path, base + "/sessions/" + id + "/stop");
  await h.reply(stop, detail({state:"stop_requested", stop_requested:true})); await pending;
  assert.equal(h.el("detail-state").textContent, "已结束");
  assert.equal(h.el("history").children.find(row => row.attributes.get("aria-current") === "true").attributes.get("data-session-id"), otherId);
});

await check("new active catalog and start receipt never steal a manual history selection", async () => {
  const h = harness(); await h.ready(catalog([finished({id:otherId})])); const pending = h.fire("start");
  await h.select(otherId);
  await h.advance(0); await h.reply(h.last(), catalog([detail(), finished({id:otherId})]));
  await h.reply(h.last("/start"), detail()); await pending;
  assert.equal(h.el("detail-state").textContent, "已结束"); assert.equal(h.el("stop").disabled, false);
  assert.equal(h.el("history").children.find(row => row.attributes.get("aria-current") === "true").attributes.get("data-session-id"), otherId);
});

await check("saved review separates execution from UNKNOWN and uses exact local frame routes", async () => {
  const h = harness(); await h.ready(catalog([finished()]));
  const data = review({oracle:{cast_hit_segments:999, secret:"PRIVATE"}, image_url:"https://evil.invalid/"});
  data.frames[0].url = "javascript:alert(1)";
  await h.reply(h.last("/sessions/" + id + "/review"), data);
  assert.equal(h.el("execution").textContent, "执行已确认"); assert.equal(h.el("effect").textContent, "画面变化已确认");
  assert.equal(h.images[0].src, base + "/sessions/" + id + "/frames/0");
  await h.fire("step-next");
  assert.equal(h.el("effect").textContent, "画面效果尚未确认"); assert.equal(h.el("execution").textContent, "执行已确认");
  assert.match(h.el("cast-effect").textContent, /画面效果尚未确认/);
  assert.equal(h.images.at(-1).src, base + "/sessions/" + id + "/frames/3");
  assert.ok(h.images.every(image => image.src.startsWith(base + "/sessions/" + id + "/frames/")));
  assert.equal(h.posts().length, 0); assert.doesNotMatch(h.el("review").textContent, /999|PRIVATE|oracle/);
});

await check("slow playback waits for both originals, pauses and stops at the cast", async () => {
  const h = harness(); await h.ready(catalog([finished()]));
  await h.reply(h.last("/sessions/" + id + "/review"), review());
  assert.match(h.el("jump-cast").textContent, /查看施放.*第 2 步.*双飞斩/);
  assert.equal(h.el("first").disabled, true);
  await h.fire("play"); await h.imageEvent(h.images[0], "load"); await h.advance(1800);
  assert.equal(h.el("step").value, "0"); assert.match(h.el("playback").textContent, /读取/);
  await h.imageEvent(h.images[1], "load"); await h.advance(1199);
  assert.equal(h.el("step").value, "0"); await h.fire("play");
  assert.match(h.el("playback").textContent, /已暂停/); await h.advance(1300);
  assert.equal(h.el("step").value, "0");
  await h.fire("play"); await h.advance(1200);
  assert.equal(h.el("position").textContent, "第 2 / 2 步");
  await h.imageEvent(h.images[3], "load"); await h.imageEvent(h.images[2], "load");
  assert.match(h.el("playback").textContent, /播放结束/); assert.equal(h.el("play").textContent, "从头播放");
  assert.equal(h.el("mp").textContent, "", "Canvas-unavailable environments never infer bar readings");
  await h.advance(1400); assert.equal(h.images.length, 4);
  await h.fire("play"); assert.equal(h.el("step").value, "0");
  await h.fire("jump-cast"); assert.equal(h.el("step").value, "1");
  await h.fire("first"); assert.equal(h.el("step").value, "0");
  assert.equal(h.posts().length, 0);
});

await check("no stale autoplay across new steps, history, hidden tab, refresh or navigation", async () => {
  for (const change of ["jump", "history", "hidden", "refresh", "hash", "pagehide", "select"]) {
    const h = harness(); await h.ready(catalog([finished(), finished({id:otherId})]));
    await h.reply(h.last("/sessions/" + id + "/review"), review());
    await h.imageEvent(h.images[0], "load"); await h.imageEvent(h.images[1], "load");
    await h.fire("play"); await h.advance(800);
    if (change === "jump") { await h.fire("jump-cast"); await h.fire("first"); }
    if (change === "history") { await h.select(otherId); await h.reply(h.last("/sessions/" + otherId + "/review"), review({id:otherId})); }
    if (change === "hidden") { h.doc.hidden = true; await h.event(h.doc, "visibilitychange"); }
    if (change === "refresh") await h.fire("refresh");
    if (change === "hash") { h.location.hash = "#runs"; h.windowEvent("hashchange"); }
    if (change === "pagehide") h.windowEvent("pagehide");
    if (change === "select") await h.fire("step", "change");
    const before = h.images.length; await h.advance(1500);
    assert.equal(h.images.length, before, change); assert.equal(h.posts().length, 0);
    assert.notEqual(h.el("play").textContent, "暂停播放");
  }
});

await check("missing or wrong-sized frames pause playback, absent casts have no shortcut", async () => {
  for (const event of ["error", "load", "missing"]) {
    const data = review(); data.steps[1].action_kind = "move";
    if (event === "missing") data.steps[0].after_frame = null;
    const h = harness(); await h.ready(catalog([finished()]));
    await h.reply(h.last("/sessions/" + id + "/review"), data);
    assert.equal(h.el("jump-cast").classList.contains("hidden"), true);
    await h.fire("play"); await h.imageEvent(h.images[0], "load");
    if (event !== "missing") await h.imageEvent(h.images[1], event, 319);
    await h.advance(1500); assert.match(h.el("playback").textContent, /画面不完整/);
    assert.equal(h.el("step").value, "0"); assert.equal(h.posts().length, 0);
  }
});

await check("a first-frame stop explains only the saved observation reason and never replays", async () => {
  const stopped = {reason:"observation_unavailable", result_status:"stopped", counts:{...zero, frames:1, capture_attempts:1}};
  for (const [reason, expected] of [
    ["unknown_observation", /唯一的角色.*右上角地图标记.*左上角生命条和魔法条/],
    ["stale_observation", /超过 250 毫秒/], ["player_dead", /生命值为零/],
    ["ambiguous_player", /只有一个角色/], ["unknown_resources", /生命值和魔法值/],
    ["future_observation", /晚于本次检查/], ["duplicate_or_reordered_observation", /序号重复/],
    ["observation_timestamp_rollback", /早于上次确认/], ["clock_rollback", /时钟读数/],
    [null, null], ["PRIVATE", null], ["constructor", null]
  ]) {
    const h = harness(); await h.ready(catalog([finished(stopped)]));
    assert.match(h.el("result").textContent, /本次画面无法支持继续执行/);
    const step = {sequence:0, action_kind:null, direction:null, skill:null, disposition:"not_dispatched",
      reason, visual_effect_status:null, before_frame:0, after_frame:null};
    await h.reply(h.last("/sessions/" + id + "/review"), review({...stopped, frames:review().frames.slice(0,1),
      cast_effect_statuses:[], steps:[step]}));
    assert.equal(h.el("execution").textContent, "未发送执行请求");
    assert.equal(h.el("play").disabled, true); assert.equal(h.el("jump-cast").disabled, true);
    assert.equal(h.el("move").textContent, "0"); assert.equal(h.el("cast").textContent, "0");
    assert.equal(h.el("frames").textContent, "1");
    assert.deepEqual(h.images.map(image => image.src), [base + "/sessions/" + id + "/frames/0"]);
    if (expected) {
      assert.match(h.el("result").textContent, expected); assert.match(h.el("step-reason").textContent, expected);
      assert.match(h.el("intent").textContent, /未生成动作请求/);
      assert.match(h.el("after-frame").textContent, /只保存了动作前的画面/);
    } else {
      assert.match(h.el("result").textContent, /本次画面无法支持继续执行/);
      assert.equal(h.el("step-reason").textContent, "本步骤未获得完整的执行与画面确认。");
      assert.equal(h.el("intent").textContent, "没有可执行动作请求");
    }
    await h.advance(2000); assert.equal(h.posts().length, 0);
  }
});

await check("late review and late frame events cannot cross history or step selection", async () => {
  const h = harness(); await h.ready(catalog([finished(), finished({id:otherId})])); const stale = h.last("/sessions/" + id + "/review");
  await h.select(otherId); await h.reply(h.last("/sessions/" + otherId + "/review"), review({id:otherId}));
  const oldImages = [...h.images];
  await h.reply(stale, review()); assert.equal(h.images.length, 2);
  await h.fire("step-next"); const latestBefore = h.images.at(-2);
  await h.imageEvent(oldImages[0], "load"); assert.equal(h.el("before-frame").children[0].tagName, "p");
  await h.imageEvent(latestBefore, "load"); assert.equal(h.el("before-frame").children[0], latestBefore);
  await h.imageEvent(oldImages[1], "error"); assert.doesNotMatch(h.el("after-frame").textContent, /缺失/);
  await h.select(id); await h.imageEvent(latestBefore, "load"); assert.equal(h.el("before-frame").children.length, 0);
  assert.equal(h.posts().length, 0);
});

await check("missing, invalid-size, and absent after frames are never substituted", async () => {
  const h = harness(); await h.ready(catalog([finished()])); await h.reply(h.last("/sessions/" + id + "/review"), review());
  await h.imageEvent(h.images[0], "error"); assert.match(h.el("before-frame").textContent, /缺失.*没有替代/);
  await h.imageEvent(h.images[1], "load", 327, 192); assert.match(h.el("after-frame").textContent, /尺寸不匹配/);
  await h.fire("refresh"); await h.reply(h.last(), catalog([finished()]));
  const data = review(); data.steps[1].after_frame = null; data.steps[1].visual_effect_status = null;
  await h.reply(h.last("/sessions/" + id + "/review"), data); await h.fire("step-next");
  assert.match(h.el("after-frame").textContent, /没有对应的保存画面/);
  assert.equal(h.el("effect").textContent, "没有保存的画面结论"); assert.equal(h.posts().length, 0);
});

await check("malformed review, timestamps, and effect enums do not display frames or raw errors", async () => {
  for (const mutate of [data => { data.steps[0].visual_effect_status = "FAILURE"; }, data => { data.frames[0].capture_started_ns = 9007199254740992; },
    data => { data.frames[0].captured_monotonic_ns = "1"; }, data => { data.steps[0].before_frame = "../../private"; },
    data => { data.id = otherId; }, data => { data.counts = {...counts, cast:0}; }, data => { data.scope = "real_client"; }]) {
    const h = harness(); await h.ready(catalog([finished()])); const data = review(); mutate(data);
    await h.reply(h.last("/sessions/" + id + "/review"), data);
    assert.match(h.el("review-status").textContent, /未能读取完整且匹配/); assert.equal(h.images.length, 0); assert.equal(h.posts().length, 0);
  }
});

await check("scope, path, nonterminal counts, and status violations block start", async () => {
  for (const changes of [{scope:"real_client"}, {id:"../outside"}, {counts:zero}, {terminal:true}, {real_client_result:true},
    {ready_for_user_acceptance:true}, {state:"complete"}, {review_available:true}]) {
    const h = harness(); await h.ready(catalog([detail(changes)]));
    assert.equal(h.el("start").disabled, true); assert.equal(h.el("history").children.length, 0);
    assert.equal(h.posts().length, 0); assert.match(h.el("state").textContent, /状态未确认/);
  }
});

await check("interrupted unknown history and zero-action pre-start cancellation remain visible", async () => {
  const h = harness(); await h.ready(catalog([detail({state:"interrupted", terminal:true, created_at:null, reason:"process_interrupted"}),
    detail({id:otherId, state:"finished", terminal:true, counts:zero, reason:"cancelled_before_start"})]));
  assert.match(h.el("created").textContent, /创建时间未记录/); assert.equal(h.el("move").textContent, "待确认");
  await h.select(otherId); assert.equal(h.el("move").textContent, "0"); assert.equal(h.el("frames").textContent, "0");
  assert.match(h.el("result").textContent, /启动前取消/); assert.equal(h.images.length, 0); assert.equal(h.posts().length, 0);
});

await check("unavailable, closing and full storage retain read-only history", async () => {
  for (const changes of [{available:false}, {closing:true}, {}]) {
    const h = harness(); const entries = Array.from({length:8}, (_, index) => detail({id:index.toString(16).padStart(32,"0"),
      terminal:true, state:"finished", counts:zero, reason:"cancelled_before_start"}));
    await h.ready(catalog(changes.available === false || changes.closing ? entries.slice(0,1) : entries, changes));
    assert.equal(h.el("start").disabled, true); assert.equal(h.el("availability").classList.contains("hidden"), false);
    assert.match(h.el("status").textContent, /不能开始/);
    assert.doesNotMatch(h.el("status").textContent, /可以明确开始/);
    assert.match(h.el("status").textContent, /已有记录/);
    assert.ok(h.el("history").children.length > 0); assert.equal(h.posts().length, 0);
  }
});

await check("unknown residuals and saved sessions share the actual eight-job capacity", async () => {
  for (const [saved, unknown] of [[0, 8], [7, 1]]) {
    const h = harness();
    const entries = Array.from({length:saved}, (_, index) => detail({id:index.toString(16).padStart(32,"0"),
      terminal:true, state:"finished", counts:zero, reason:"cancelled_before_start"}));
    await h.ready(catalog(entries, {unknown_entries:unknown}));
    assert.equal(h.el("start").disabled, true);
    assert.equal(h.el("availability").classList.contains("hidden"), false);
    assert.match(h.el("availability").textContent, /练习记录与未完成残留.*8 次保存上限/);
    assert.match(h.el("status").textContent, /不能开始/);
    assert.equal(h.el("history").children.length, saved);
    await h.fire("start"); assert.equal(h.posts().length, 0);
  }
});

await check("a combined total below capacity still permits a new explicit start", async () => {
  for (const [saved, unknown] of [[0, 7], [6, 1], [7, 0]]) {
    const h = harness();
    const entries = Array.from({length:saved}, (_, index) => detail({id:index.toString(16).padStart(32,"0"),
      terminal:true, state:"finished", counts:zero, reason:"cancelled_before_start"}));
    await h.ready(catalog(entries, {unknown_entries:unknown}));
    assert.equal(h.el("start").disabled, false);
    assert.equal(h.el("availability").classList.contains("hidden"), true);
    assert.match(h.el("status").textContent, /可以明确开始/);
    assert.equal(h.el("history").children.length, saved); assert.equal(h.posts().length, 0);
  }
});

await check("missing or invalid residual counts block starting while retaining known history", async () => {
  for (const unknown of [undefined, null, -1, 1.5, true, "8", Number.MAX_SAFE_INTEGER + 1]) {
    const h = harness(), saved = detail({state:"finished", terminal:true, counts:zero, reason:"cancelled_before_start"});
    await h.ready(catalog([saved])); assert.equal(h.el("start").disabled, false);
    await h.advance(2000);
    const data = catalog([saved], {unknown_entries:unknown});
    if (unknown === undefined) delete data.unknown_entries;
    await h.reply(h.last(), data);
    assert.equal(h.el("start").disabled, true); assert.match(h.el("state").textContent, /状态未确认/);
    assert.equal(h.el("history").children.length, 1); assert.equal(h.el("move").textContent, "0");
    await h.fire("start"); assert.equal(h.posts().length, 0);
  }
});

await check("leaving, reloading and back-forward restoration only read existing state", async () => {
  const h = harness(); await h.ready(catalog([detail()]));
  h.location.hash = "#runs"; h.windowEvent("hashchange"); const count = h.requests.length;
  await h.advance(20000); assert.equal(h.requests.length, count); assert.equal(h.posts().length, 0);
  h.location.hash = "#owned-desktop-practice"; h.windowEvent("hashchange");
  await h.reply(h.last(), catalog([detail({state:"finalizing", stop_requested:true})]));
  h.windowEvent("pagehide"); h.windowEvent("pageshow", {persisted:true});
  assert.equal(h.last().options.method, "GET"); assert.equal(h.posts().length, 0);
  const fresh = harness(); await fresh.ready(catalog([detail()])); assert.equal(fresh.posts().length, 0);
  assert.equal(fresh.el("stop").disabled, false);
});

await check("withdrawing an invalidated saved review clears old frames", async () => {
  const h = harness(); await h.ready(catalog([finished()])); await h.reply(h.last("/sessions/" + id + "/review"), review());
  await h.imageEvent(h.images[0], "load"); assert.equal(h.el("before-frame").children[0].tagName, "img");
  await h.advance(2000); await h.reply(h.last(), catalog([detail({state:"interrupted", terminal:true, reason:"process_interrupted"})]));
  assert.equal(h.el("review").classList.contains("hidden"), true); assert.equal(h.el("before-frame").children.length, 0);
  assert.equal(h.el("frames").textContent, "待确认"); assert.equal(h.posts().length, 0);
});

await check("saved feedback is explicit and never blocks another actual active stop", async () => {
  const h=harness();await h.ready(catalog([finished(),detail({id:otherId})]));
  await h.select(id);await h.reply(h.last("/sessions/"+id+"/review"),review());
  assert.equal(h.el("feedback").disabled,false);assert.equal(h.posts().length,0);
  const pending=h.fire("feedback"), preparation=h.last("/sessions/"+id+"/feedback/prepare","POST");
  assert.deepEqual(JSON.parse(preparation.options.body),{expected_run_id:"c".repeat(32),confirmed:true});
  assert.equal(h.el("stop").disabled,false);
  const stopping=h.fire("stop"),stop=h.last("/sessions/"+otherId+"/stop","POST");
  assert.ok(stop);await h.reply(stop,detail({id:otherId,state:"stop_requested",stop_requested:true}));await stopping;
  await h.reply(preparation,{id,owned_desktop:{run_id:"c".repeat(32),scope,projection_sha256:"d".repeat(64)},default_selections:[],real_client_result:false,ready_for_user_acceptance:false});
  await pending;assert.equal(h.location.hash,"feedback/owned-desktop/"+id);assert.equal(h.posts().length,2);
});

await check("late feedback preparation cannot navigate away from another selected history", async () => {
  const h=harness();await h.ready(catalog([finished(),finished({id:otherId})]));
  await h.select(id);await h.reply(h.last("/sessions/"+id+"/review"),review());
  const pending=h.fire("feedback"),preparation=h.last("/sessions/"+id+"/feedback/prepare","POST");
  await h.select(otherId);await h.reply(h.last("/sessions/"+otherId+"/review"),review({id:otherId}));
  await h.reply(preparation,{id,owned_desktop:{run_id:"c".repeat(32),scope,projection_sha256:"d".repeat(64)},default_selections:[],real_client_result:false,ready_for_user_acceptance:false});
  await pending;assert.equal(h.location.hash,"#owned-desktop-practice");assert.equal(h.posts().length,1);
  assert.equal(h.el("feedback").disabled,false);
});

await check("lost feedback response never causes an automatic retry or execution request", async () => {
  const h=harness();await h.ready(catalog([finished()]));await h.reply(h.last("/sessions/"+id+"/review"),review());
  const pending=h.fire("feedback"),preparation=h.last("/sessions/"+id+"/feedback/prepare","POST");
  preparation.reject(new Error("PRIVATE oracle /token"));await pending;await h.advance(2000);
  assert.equal(h.posts().length,1);assert.match(h.el("feedback-status").textContent,/未重发请求/);
  assert.doesNotMatch(h.el("feedback-status").textContent,/PRIVATE|oracle|token/);
  assert.equal(h.location.hash,"#owned-desktop-practice");
});

await check("unfinished or invalid feedback never becomes an available export route", async () => {
  const h=harness();await h.ready(catalog([detail()]));assert.equal(h.el("feedback").disabled,true);
  await h.fire("feedback");assert.equal(h.posts().length,0);
  await h.advance(500);await h.reply(h.last(),catalog([finished()]));await h.reply(h.last("/sessions/"+id+"/review"),review());
  const pending=h.fire("feedback"),preparation=h.last("/sessions/"+id+"/feedback/prepare","POST");
  await h.reply(preparation,{id,owned_desktop:{run_id:"f".repeat(32),scope,projection_sha256:"d".repeat(64)},default_selections:[],real_client_result:false,ready_for_user_acceptance:false});
  await pending;assert.equal(h.location.hash,"#owned-desktop-practice");assert.match(h.el("feedback-status").textContent,/尚未确认/);
});

console.log(JSON.stringify({scope:"authored DOM and API fixtures; not real browser or native qualification",
  real_client_result:false, ready_for_user_acceptance:false, native_execution:false,
  script_sha256:createHash("sha256").update(source).digest("hex"), markup_sha256:createHash("sha256").update(markup).digest("hex"),
  cases:checks, passed:checks.length, failed:0}, null, 2));
