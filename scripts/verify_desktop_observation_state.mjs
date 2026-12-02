// Development DOM fixtures exercise the complete shipped UI script.
// These checks are not native-window, real-browser, or user-acceptance evidence.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createHash} from "node:crypto";
import vm from "node:vm";

const root = process.argv[2] || ".";
const source = readFileSync(root + "/src/maple_vision/resources/workbench/desktop-observation.js", "utf8");
const markup = readFileSync(root + "/src/maple_vision/resources/workbench/index.html", "utf8");
const id = "a".repeat(32);
const detail = (changes = {}) => ({id, state:"running", terminal:false, mode:"raw-window",
  input_enabled:false, owner_identity:"unconfirmed", model_calls:0, recognition_enabled:false,
  completed_frames:2, stop_requested:false, ready_in_ms:0, terminal_reason:null, error:null,
  verified:false, viewer_member:null, window_title:"项目自有测试窗口", created_at:"2026-12-02T01:02:03Z", ...changes});
const catalog = (sessions = [], changes = {}) => ({sessions, active_id:sessions.find(x => !x.terminal)?.id || null,
  available:true, closing:false, limits:{max_jobs:8, max_frames:60, max_duration_ms:10000}, scope:"authored-ui-fixture", ...changes});
const windowList = (changes = {}) => ({windows:[{selection_token:"server-token-one", expires_in_ms:30000,
  identity:{title:"窗口 <img src=x onerror=alert(1)>"}, ...changes}]});

function harness(hash = "#desktop-observation") {
  const nodes = new Map(), requests = [], timers = new Map(), windowHandlers = new Map();
  let now = 0, timerId = 0;
  class Element {
    constructor(tag = "div") {
      this.tagName = tag.toLowerCase(); this.children = []; this.handlers = new Map(); this.attributes = new Map();
      this.disabled = false; this._text = ""; this._value = ""; this._classes = new Set();
      this.classList = {toggle:(name, force) => {
        const include = force ?? !this._classes.has(name);
        if (include) this._classes.add(name); else this._classes.delete(name);
        return include;
      }, contains:name => this._classes.has(name)};
    }
    set textContent(value) { this._text = String(value); this.children = []; }
    get textContent() { return this._text + this.children.map(x => x.textContent).join(""); }
    set innerHTML(value) { throw new Error("Unsafe HTML insertion: " + value); }
    set className(value) { this._classes = new Set(value.split(/\s+/).filter(Boolean)); }
    get className() { return [...this._classes].join(" "); }
    set value(value) { this._value = String(value); }
    get value() { return this._value; }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) {
      this._text = ""; this.children = [...items];
      if (this.tagName === "select") this.value = items[0]?.value || "";
    }
    setAttribute(name, value) { this.attributes.set(name, String(value)); }
    addEventListener(type, handler) { this.handlers.set(type, [...(this.handlers.get(type) || []), handler]); }
    focus() { throw new Error("Observation UI must not focus windows or controls"); }
  }
  for (const match of markup.matchAll(/<([a-z][a-z0-9-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) {
    assert.equal(nodes.has(match[3]), false, "Duplicate production DOM id: " + match[3]);
    const element = new Element(match[1]);
    element.disabled = /\bdisabled\b/.test(match[2]);
    element.className = /\bclass="([^"]*)"/.exec(match[2])?.[1] || "";
    nodes.set(match[3], element);
  }
  const location = {hash};
  const context = vm.createContext({
    document:{getElementById:key => nodes.get(key) || null, createElement:tag => new Element(tag)},
    window:{addEventListener(type, handler) {
      windowHandlers.set(type, [...(windowHandlers.get(type) || []), handler]);
    }, focus() { throw new Error("Window focus is forbidden"); }},
    location, performance:{now:() => now}, AbortController,
    Option:class extends Element {
      constructor(title, value) { super("option"); this.textContent = title; this.value = value; }
    },
    setTimeout(callback, delay) { const number = ++timerId; timers.set(number, {at:now + delay, callback}); return number; },
    clearTimeout(number) { timers.delete(number); },
    // Deliberately deliver late responses even after abort. Revision guards must
    // still reject them, including responses already parsing when cancelled.
    fetch(path, options) { return new Promise((resolve, reject) => requests.push({path, options, resolve, reject})); },
  });
  vm.runInContext(source, context, {filename:"desktop-observation.js"});
  const el = name => {
    const result = nodes.get("desktop-observation-" + name);
    assert.ok(result, "Missing production DOM id: " + name); return result;
  };
  async function settle() { for (let i = 0; i < 12; i++) await Promise.resolve(); }
  async function reply(request, data, status = 200) {
    assert.ok(request, "Expected an actual UI request");
    request.answered = true;
    request.resolve({ok:status >= 200 && status < 300, status, async json() { return data; }});
    await settle();
  }
  function fire(name, type = "click") {
    const node = el(name);
    return Promise.all((node.handlers.get(type) || []).map(fn => fn({preventDefault(){}})));
  }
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
  const last = (path, method) => [...requests].reverse().find(r => r.path === path && (!method || r.options.method === method));
  const posts = () => requests.filter(r => r.options.method === "POST");
  async function ready(value = catalog()) { await reply(requests[0], value); }
  async function choose() {
    const pending = fire("windows-refresh");
    await reply(last("/api/desktop-observation/windows", "POST"), windowList()); await pending;
    el("window").value = "server-token-one"; await fire("window", "change");
  }
  return {el, nodes, requests, reply, settle, fire, windowEvent, advance, location, last, posts, ready, choose,
    setNow(value) { now = value; }};
}

const checks = [];
async function check(name, body) {
  await body(); checks.push({name, result:"passed"});
}

await check("opening and navigating only read status; no inventory or capture POST", async () => {
  const h = harness("#runs"); assert.equal(h.requests.length, 0);
  h.location.hash = "#desktop-observation"; h.windowEvent("hashchange");
  assert.equal(h.requests.length, 1); assert.equal(h.requests[0].options.method, "GET");
  await h.ready(); assert.equal(h.posts().length, 0);
  assert.equal(h.el("start").disabled, true); assert.equal(h.el("window").value, "");
  await h.advance(2001); assert.equal(h.posts().length, 0);
  assert.ok(h.requests.every(x => x.path === "/api/desktop-observation"));
});

await check("explicit refresh keeps blank selection and uses text-only labels", async () => {
  const h = harness(); await h.ready();
  const pending = h.fire("windows-refresh");
  assert.equal(h.posts().length, 1); assert.equal(h.posts()[0].options.body, "{}");
  await h.reply(h.posts()[0], windowList()); await pending;
  assert.equal(h.el("window").value, ""); assert.equal(h.el("start").disabled, true);
  assert.equal(h.el("window").children[1].textContent, "1 · 窗口 <img src=x onerror=alert(1)>");
  h.el("window").value = "server-token-one"; await h.fire("window", "change");
  assert.equal(h.el("start").disabled, false);
  const refresh = h.fire("windows-refresh");
  assert.equal(h.el("window").value, ""); assert.equal(h.el("start").disabled, true);
  await h.reply(h.last("/api/desktop-observation/windows", "POST"), windowList({selection_token:"server-token-two"})); await refresh;
  assert.equal(h.el("window").value, ""); assert.equal(h.el("start").disabled, true);
});

await check("token expiry is checked again at submit even without a timer tick", async () => {
  const h = harness(); await h.ready(); await h.choose();
  h.setNow(30001); await h.fire("form", "submit");
  assert.equal(h.posts().length, 1); assert.equal(h.el("start").disabled, true);
  assert.equal(h.el("window").value, ""); assert.match(h.el("window-note").textContent, /过期/);
});

await check("one explicit start freezes only the token; countdown never starts again", async () => {
  const h = harness(); await h.ready(); await h.choose();
  const pending = h.fire("form", "submit"), start = h.last("/api/desktop-observation/start", "POST");
  assert.deepEqual(JSON.parse(start.options.body), {selection_token:"server-token-one"});
  assert.equal(h.el("window").value, ""); await h.fire("form", "submit");
  assert.equal(h.posts().filter(x => x.path.endsWith("/start")).length, 1);
  await h.reply(start, detail({state:"preparing", completed_frames:0, ready_in_ms:3000})); await pending;
  assert.match(h.el("countdown").textContent, /3 秒/);
  await h.advance(3100);
  assert.match(h.el("state").textContent, /准备开始/);
  assert.match(h.el("countdown").textContent, /等待服务确认/);
  assert.equal(h.posts().filter(x => x.path.endsWith("/start")).length, 1);
});

await check("late catalog cannot undo a newly accepted start", async () => {
  const h = harness(); await h.ready(); await h.choose();
  await h.advance(0); const stale = h.last("/api/desktop-observation", "GET");
  const pending = h.fire("form", "submit");
  await h.reply(h.last("/api/desktop-observation/start", "POST"), detail({state:"preparing", completed_frames:0, ready_in_ms:3000})); await pending;
  await h.reply(stale, catalog());
  assert.match(h.el("state").textContent, /准备开始/); assert.equal(h.el("stop").disabled, false);
  assert.equal(h.el("start").disabled, true);
});

await check("stop acknowledgement and finalization remain pending until terminal", async () => {
  const h = harness(); await h.ready(catalog([detail()]));
  await h.advance(600); const stale = h.last("/api/desktop-observation", "GET");
  const pending = h.fire("stop"); assert.match(h.el("state").textContent, /请求停止/);
  assert.doesNotMatch(h.el("state").textContent, /已停止|已结束/);
  const stopping = detail({state:"stop_requested", stop_requested:true});
  await h.reply(h.last("/api/desktop-observation/sessions/" + id + "/stop", "POST"), stopping); await pending;
  await h.reply(stale, catalog([detail({completed_frames:1})]));
  assert.equal(h.el("frames").textContent, "2"); assert.match(h.el("state").textContent, /等待保存/);
  assert.equal(h.el("history").children.length, 0);
  await h.advance(0);
  await h.reply(h.last("/api/desktop-observation", "GET"), catalog([detail({state:"finalizing", stop_requested:true, completed_frames:3})]));
  assert.match(h.el("state").textContent, /等待保存/); assert.equal(h.el("start").disabled, true);
  const finished = detail({state:"finished", terminal:true, stop_requested:true, completed_frames:3,
    verified:true, viewer_member:"index.html", terminal_reason:"manual_stop"});
  await h.advance(600); await h.reply(h.last("/api/desktop-observation", "GET"), catalog([finished]));
  assert.equal(h.el("state").textContent, "已结束"); assert.equal(h.el("frames").textContent, "3");
  const link = h.el("history").children[0].children[1];
  assert.equal(link.href, "/api/desktop-observation/sessions/" + id + "/files/index.html");
  assert.equal(link.target, "_blank"); assert.equal(link.rel, "noopener noreferrer");
  assert.equal(h.posts().filter(x => x.path.endsWith("/stop")).length, 1);
});

await check("uncertain start result is reconciled only with GET and never retried", async () => {
  const h = harness(); await h.ready(); await h.choose(); const pending = h.fire("form", "submit");
  h.last("/api/desktop-observation/start", "POST").reject(new Error("private /path <script>"));
  await pending; await h.settle();
  assert.match(h.el("error").textContent, /暂未确认/);
  assert.doesNotMatch(h.el("error").textContent, /private|script|path/);
  assert.equal(h.el("window").value, ""); await h.advance(0);
  await h.reply(h.last("/api/desktop-observation", "GET"), catalog([detail()]));
  assert.equal(h.el("state").textContent, "正在观察"); assert.equal(h.el("stop").disabled, false);
  assert.equal(h.posts().filter(x => x.path.endsWith("/start")).length, 1);
});

await check("reload restores only existing service state and permits explicit stop", async () => {
  const h = harness(); await h.ready(catalog([detail({state:"finalizing", stop_requested:true})]));
  assert.equal(h.posts().length, 0); assert.equal(h.el("window").value, "");
  assert.match(h.el("state").textContent, /等待保存/); assert.equal(h.el("start").disabled, true);
  h.windowEvent("pagehide"); h.windowEvent("pageshow", {persisted:true});
  assert.equal(h.posts().length, 0); assert.equal(h.requests.at(-1).options.method, "GET");
  await h.reply(h.requests.at(-1), catalog([detail()]));
  assert.equal(h.el("stop").disabled, false);
});

await check("history ignores arbitrary viewer URL and displays hostile title as text", async () => {
  const h = harness();
  const saved = detail({state:"finished", terminal:true, verified:true, viewer_member:"index.html", terminal_reason:"focus_lost",
    window_title:"<script>alert(1)</script>", viewer_url:"javascript:alert(1)"});
  await h.ready(catalog([saved], {available:false}));
  assert.equal(h.el("windows-refresh").disabled, true); assert.equal(h.el("start").disabled, true);
  const row = h.el("history").children[0];
  assert.equal(row.children[0].children[0].textContent, saved.window_title);
  assert.equal(row.children[1].href, "/api/desktop-observation/sessions/" + id + "/files/index.html");
  assert.equal(h.posts().length, 0);
});

await check("malformed or non-read-only service results block starting", async () => {
  for (const changes of [{input_enabled:true}, {model_calls:1}, {owner_identity:"confirmed"},
    {id:"../../escape"}, {created_at:{toString:null}}, {terminal:true}]) {
    const h = harness(); await h.ready(catalog([detail(changes)]));
    assert.match(h.el("state").textContent, /状态未确认/);
    assert.equal(h.el("start").disabled, true); assert.equal(h.el("windows-refresh").disabled, true);
    assert.equal(h.posts().length, 0); assert.equal(h.el("history").children.length, 0);
  }
});

await check("leaving the view cancels reads without capture, stop or restart side effects", async () => {
  const h = harness(); await h.ready(catalog([detail()]));
  h.location.hash = "#runs"; h.windowEvent("hashchange");
  const count = h.requests.length; await h.advance(20000);
  assert.equal(h.requests.length, count); assert.equal(h.posts().length, 0);
  h.location.hash = "#desktop-observation"; h.windowEvent("hashchange");
  assert.equal(h.requests.at(-1).options.method, "GET"); assert.equal(h.posts().length, 0);
});

await check("terminal row with worker id still held blocks new start until next status", async () => {
  const h = harness();
  const done = detail({state:"finished", terminal:true, terminal_reason:"manual_stop"});
  await h.ready(catalog([done], {active_id:id}));
  assert.equal(h.el("state").textContent, "已结束"); assert.equal(h.el("windows-refresh").disabled, true);
  await h.advance(600); await h.reply(h.last("/api/desktop-observation", "GET"), catalog([done]));
  assert.equal(h.el("windows-refresh").disabled, false); assert.equal(h.posts().length, 0);
});

await check("full history keeps playback while explaining why a new observation is blocked", async () => {
  const h = harness();
  const saved = Array.from({length:8}, (_, index) => detail({id:index.toString(16).padStart(32,"0"),
    state:"finished", terminal:true, terminal_reason:"frame_limit", verified:true, viewer_member:"index.html"}));
  await h.ready(catalog(saved));
  assert.match(h.el("availability").textContent, /数量上限/);
  assert.equal(h.el("windows-refresh").disabled, true); assert.equal(h.el("start").disabled, true);
  assert.equal(h.el("history").children.length, 8);
  assert.ok(h.el("history").children.every(row => row.children[1].tagName === "a"));
  assert.equal(h.posts().length, 0);
});

console.log(JSON.stringify({scope:"authored DOM state fixtures; not real browser/native acceptance",
  script_sha256:createHash("sha256").update(source).digest("hex"),
  markup_sha256:createHash("sha256").update(markup).digest("hex"),
  cases:checks, passed:checks.length, failed:0}, null, 2));
