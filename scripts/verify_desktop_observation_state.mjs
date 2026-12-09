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
const selectionToken = "b".repeat(32), previewId = "c".repeat(32), confirmationToken = "d".repeat(32), windowSha = "e".repeat(64);
const identity = (changes = {}) => ({handle:12,process_id:34,thread_id:56,process_started_100ns:"134413202275462011",
  class_name:"TkTopLevel",title:"窗口 <img src=x onerror=alert(1)>",client_bounds:[0,0,320,192],dpi:96,...changes});
const preview = (changes = {}) => ({schema_version:1,scope:"workbench_read_only_window_preview",id:previewId,state:"preparing",terminal:false,
  busy:true,stop_requested:false,window:identity(),window_sha256:windowSha,created_at_utc:"2026-12-10T01:02:03+00:00",captured_at_utc:null,
  capture_elapsed_ms:null,age_ms:null,ready_in_ms:3000,expires_in_ms:0,confirmation_token:null,image:null,started_session_id:null,error_code:null,
  input_enabled:false,owner_identity:"unconfirmed",recognition_enabled:false,model_calls:0,...changes});
const readyPreview = (changes = {}) => preview({state:"ready",terminal:true,busy:false,captured_at_utc:"2026-12-10T01:02:06+00:00",
  capture_elapsed_ms:32,age_ms:0,ready_in_ms:0,expires_in_ms:30000,confirmation_token:confirmationToken,
  image:{png_sha256:"f".repeat(64),rgb_sha256:"1".repeat(64),bytes:1234,width:320,height:192},...changes});
const detail = (changes = {}) => ({id, state:"running", terminal:false, mode:"raw-window",
  input_enabled:false, owner_identity:"unconfirmed", model_calls:0, recognition_enabled:false,
  completed_frames:2, stop_requested:false, ready_in_ms:0, terminal_reason:null, error:null,
  verified:false, viewer_member:null, window_title:"项目自有测试窗口", created_at:"2026-12-02T01:02:03Z", ...changes});
const catalog = (sessions = [], changes = {}) => ({sessions, active_id:sessions.find(x => !x.terminal)?.id || null,
  preview:null,busy:sessions.some(x => !x.terminal),available:true, closing:false,
  limits:{max_jobs:8, max_frames:60, max_duration_ms:10000}, scope:"authored-ui-fixture", ...changes});
const windowList = (changes = {}) => ({windows:[{selection_token:selectionToken, expires_in_ms:30000,
  identity:identity(),window_sha256:windowSha, ...changes}]});

function harness(hash = "#desktop-observation") {
  const nodes = new Map(), requests = [], timers = new Map(), windowHandlers = new Map();
  let now = 0, timerId = 0;
  class Element {
    constructor(tag = "div") {
      this.tagName = tag.toLowerCase(); this.children = []; this.handlers = new Map(); this.attributes = new Map();
      this.disabled = false; this._text = ""; this._value = ""; this._classes = new Set();
      this.complete = false; this.naturalWidth = 0; this.naturalHeight = 0;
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
    getAttribute(name) { return this.attributes.get(name) ?? null; }
    removeAttribute(name) { this.attributes.delete(name); if (name === "src") { this.complete = false; this.naturalWidth = this.naturalHeight = 0; } }
    set src(value) { this.attributes.set("src", String(value)); this.complete = false; this.naturalWidth = this.naturalHeight = 0; }
    get src() { return this.getAttribute("src") || ""; }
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
  async function choose(value = windowList(), token = selectionToken) {
    const pending = fire("windows-refresh");
    await reply(last("/api/desktop-observation/windows", "POST"), value); await pending;
    el("window").value = token; await fire("window", "change");
  }
  async function loadImage(width = 320, height = 192) {
    const image = el("preview-image"); image.complete = true; image.naturalWidth = width; image.naturalHeight = height;
    image.onload?.(); await settle();
  }
  async function preparePreview({load = true, changes = {}} = {}) {
    const pending = fire("preview");
    await reply(last("/api/desktop-observation/previews", "POST"), preview()); await pending;
    await advance(0); await reply(last("/api/desktop-observation", "GET"), catalog([], {preview:readyPreview(changes)}));
    if (load) await loadImage();
  }
  return {el, nodes, requests, reply, settle, fire, windowEvent, advance, location, last, posts, ready, choose, preparePreview, loadImage,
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
  h.el("window").value = selectionToken; await h.fire("window", "change");
  assert.equal(h.el("start").disabled, true); assert.equal(h.el("preview").disabled, false);
  const refresh = h.fire("windows-refresh");
  assert.equal(h.el("window").value, ""); assert.equal(h.el("start").disabled, true);
  await h.reply(h.last("/api/desktop-observation/windows", "POST"), windowList({selection_token:"2".repeat(32)})); await refresh;
  assert.equal(h.el("window").value, ""); assert.equal(h.el("start").disabled, true);
});

await check("token expiry is checked again at submit even without a timer tick", async () => {
  const h = harness(); await h.ready(); await h.choose();
  h.setNow(30001); await h.fire("preview"); await h.fire("form", "submit");
  assert.equal(h.posts().length, 1); assert.equal(h.el("start").disabled, true);
  assert.equal(h.el("window").value, ""); assert.match(h.el("window-note").textContent, /过期/);
});

await check("one explicit start freezes only the reviewed preview tokens; countdown never starts again", async () => {
  const h = harness(); await h.ready(); await h.choose(); await h.preparePreview();
  const pending = h.fire("form", "submit"), start = h.last("/api/desktop-observation/start", "POST");
  assert.deepEqual(JSON.parse(start.options.body), {preview_id:previewId,confirmation_token:confirmationToken,confirmed:true});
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
  const h = harness(); await h.ready(); await h.choose(); await h.preparePreview();
  await h.advance(2000); const stale = h.last("/api/desktop-observation", "GET");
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
  const h = harness(); await h.ready(); await h.choose(); await h.preparePreview(); const pending = h.fire("form", "submit");
  h.last("/api/desktop-observation/start", "POST").reject(new Error("private /path <script>"));
  await pending; await h.settle();
  assert.match(h.el("error").textContent, /暂未确认/);
  assert.doesNotMatch(h.el("error").textContent, /private|script|path/);
  assert.equal(h.el("window").value, ""); await h.advance(0);
  await h.reply(h.last("/api/desktop-observation", "GET"), catalog([detail()]));
  assert.equal(h.el("state").textContent, "正在观察"); assert.equal(h.el("stop").disabled, false);
  assert.equal(h.posts().filter(x => x.path.endsWith("/start")).length, 1);
});

await check("preview is a separate explicit single-frame request, never a start or autofocus", async () => {
  const h = harness(); await h.ready(); await h.choose();
  await h.fire("form", "submit"); assert.equal(h.posts().filter(x => x.path.endsWith("/start")).length, 0);
  const pending = h.fire("preview"), request = h.last("/api/desktop-observation/previews", "POST");
  assert.deepEqual(JSON.parse(request.options.body), {selection_token:selectionToken});
  await h.reply(request, preview()); await pending;
  assert.match(h.el("preview-status").textContent, /3 秒.*自行切回/);
  assert.equal(h.el("start").disabled, true); assert.equal(h.el("preview-cancel").disabled, false);
  await h.advance(3100); assert.equal(h.posts().filter(x => x.path.endsWith("/previews")).length, 1);
  assert.equal(h.posts().filter(x => x.path.endsWith("/start")).length, 0);
});

await check("confirmation waits for the actual requested image load and exact natural dimensions", async () => {
  const h = harness(); await h.ready(); await h.choose(); await h.preparePreview({load:false});
  assert.equal(h.el("start").disabled, true);
  assert.equal(h.el("preview-image").src, "/api/desktop-observation/previews/" + previewId + "/image.png");
  await h.fire("form", "submit"); assert.equal(h.posts().filter(x => x.path.endsWith("/start")).length, 0);
  await h.loadImage(); assert.equal(h.el("start").disabled, false);
  assert.equal(h.el("preview-picture").classList.contains("hidden"), false);
  assert.match(h.el("preview-status").textContent, /不是持续实时画面/);
  assert.equal(h.el("preview-time").textContent, readyPreview().captured_at_utc);
  const wrong = harness(); await wrong.ready(); await wrong.choose(); await wrong.preparePreview({load:false});
  await wrong.loadImage(319,192); assert.equal(wrong.el("start").disabled, true);
  assert.match(wrong.el("preview-status").textContent, /不能确认/);
  await wrong.loadImage(); assert.equal(wrong.el("start").disabled, true);
});

await check("failed image and late load cannot enable blind confirmation", async () => {
  const h = harness(); await h.ready(); await h.choose(); await h.preparePreview({load:false});
  h.el("preview-image").onerror(); await h.settle();
  await h.loadImage(); await h.fire("form", "submit");
  assert.equal(h.el("start").disabled, true); assert.match(h.el("preview-status").textContent, /未能完整显示/);
  assert.equal(h.posts().filter(x => x.path.endsWith("/start")).length, 0);
});

await check("preview expiry is enforced again on confirmation without a timer tick", async () => {
  const h = harness(); await h.ready(); await h.choose(); await h.preparePreview();
  assert.equal(h.el("start").disabled, false); h.setNow(30001);
  await h.fire("form", "submit"); assert.equal(h.el("start").disabled, true);
  assert.equal(h.posts().filter(x => x.path.endsWith("/start")).length, 0);
  assert.match(h.el("preview-state").textContent, /过期/);
});

await check("selection refresh, navigation and manual status reads revoke the local image authorization", async () => {
  for (const action of ["windows-refresh","refresh","navigate"]) {
    const h = harness(); await h.ready(); await h.choose(); await h.preparePreview({load:false});
    const lateLoad = h.el("preview-image").onload;
    if (action === "navigate") { h.location.hash = "#runs"; h.windowEvent("hashchange"); h.location.hash = "#desktop-observation"; h.windowEvent("hashchange"); }
    else h.fire(action);
    h.el("preview-image").complete = true; h.el("preview-image").naturalWidth = 320; h.el("preview-image").naturalHeight = 192;
    lateLoad(); await h.settle();
    assert.equal(h.el("start").disabled, true); assert.equal(h.el("preview-image").getAttribute("src"), null);
    assert.equal(h.posts().filter(x => x.path.endsWith("/start")).length, 0);
  }
});

await check("late preview POST after leaving cannot revive authorization when the page returns", async () => {
  const h = harness(); await h.ready(); await h.choose(); const pending = h.fire("preview");
  const request = h.last("/api/desktop-observation/previews", "POST");
  h.location.hash = "#runs"; h.windowEvent("hashchange"); h.location.hash = "#desktop-observation"; h.windowEvent("hashchange");
  await h.reply(request, readyPreview()); await pending; await h.advance(0);
  await h.reply(h.last("/api/desktop-observation", "GET"), catalog([], {preview:readyPreview()}));
  assert.equal(h.el("preview-image").getAttribute("src"), null); assert.equal(h.el("start").disabled, true);
  assert.match(h.el("preview-status").textContent, /不是本页当前/);
});

await check("reload and BFCache read existing preview state without recovering its confirmation token", async () => {
  const h = harness(); await h.ready(catalog([], {preview:readyPreview()}));
  assert.equal(h.posts().length, 0); assert.equal(h.el("start").disabled, true);
  assert.equal(h.el("preview-image").getAttribute("src"), null);
  h.windowEvent("pagehide"); h.windowEvent("pageshow", {persisted:true});
  await h.reply(h.requests.at(-1), catalog([], {preview:readyPreview()}));
  assert.equal(h.posts().length, 0); assert.equal(h.el("start").disabled, true);
  assert.equal(h.el("preview-image").getAttribute("src"), null);
});

await check("neighboring FILETIME strings remain distinct although JS Numbers alias", async () => {
  const first = "134413202275462011", second = "134413202275462012";
  assert.equal(Number(first), Number(second));
  const h = harness(); await h.ready(); await h.choose(); const pending = h.fire("preview");
  await h.reply(h.last("/api/desktop-observation/previews", "POST"), preview({window:identity({process_started_100ns:second})})); await pending;
  assert.equal(h.el("start").disabled, true); assert.equal(h.el("preview-image").getAttribute("src"), null);
  assert.match(h.el("error").textContent, /暂未确认/);
  const matching = harness(); await matching.ready(); await matching.choose(); await matching.preparePreview();
  assert.equal(matching.el("start").disabled, false);
});

await check("malformed preview identities, scope, pixels and read-only flags cannot authorize", async () => {
  for (const changes of [{window_sha256:"0"}, {window:identity({process_started_100ns:134413202275462011})},
    {window:identity({process_started_100ns:"0134413202275462011"})}, {input_enabled:true}, {recognition_enabled:true}, {model_calls:1},
    {scope:"live_client"}, {confirmation_token:"bad"}, {captured_at_utc:null}, {image:{...readyPreview().image,bytes:8*1024*1024+1}},
    {image:{...readyPreview().image,width:319}}, {busy:true}]) {
    const h = harness(); await h.ready(catalog([], {preview:readyPreview(changes)}));
    assert.equal(h.el("start").disabled, true); assert.equal(h.el("windows-refresh").disabled, true);
    assert.match(h.el("state").textContent, /状态未确认/); assert.equal(h.posts().length, 0);
  }
});

await check("preview cancellation holds the busy guard until the actual worker returns", async () => {
  const h = harness(); await h.ready(catalog([], {preview:preview(),busy:true}));
  await h.advance(600); const stale = h.last("/api/desktop-observation", "GET");
  const pending = h.fire("preview-cancel");
  await h.reply(h.last("/api/desktop-observation/previews/"+previewId+"/cancel", "POST"), preview({state:"stop_requested",stop_requested:true})); await pending;
  await h.reply(stale, catalog([], {preview:readyPreview()}));
  assert.equal(h.el("windows-refresh").disabled, true); assert.equal(h.el("start").disabled, true);
  assert.match(h.el("preview-status").textContent, /等待实际读取返回/);
  await h.advance(0); await h.reply(h.last("/api/desktop-observation", "GET"), catalog([], {preview:preview({state:"cancelled",terminal:true,busy:false,stop_requested:true,ready_in_ms:0})}));
  assert.equal(h.el("windows-refresh").disabled, false); assert.equal(h.posts().length, 1);
});

await check("lost preview or start responses reconcile by GET without repeat capture or authorization", async () => {
  const h = harness(); await h.ready(); await h.choose(); const pending = h.fire("preview");
  h.last("/api/desktop-observation/previews", "POST").reject(new Error("lost reply")); await pending; await h.advance(0);
  await h.reply(h.last("/api/desktop-observation", "GET"), catalog([], {preview:readyPreview()}));
  assert.equal(h.el("start").disabled, true); assert.equal(h.el("preview-image").getAttribute("src"), null);
  assert.equal(h.posts().filter(x => x.path.endsWith("/previews")).length, 1);
  const started = harness(); await started.ready(); await started.choose(); await started.preparePreview();
  const startPending = started.fire("form", "submit"); started.last("/api/desktop-observation/start", "POST").reject(new Error("lost 202"));
  await startPending; await started.advance(0);
  await started.reply(started.last("/api/desktop-observation", "GET"), catalog([detail()], {preview:readyPreview({state:"consumed",confirmation_token:null,expires_in_ms:0,started_session_id:id})}));
  assert.equal(started.el("state").textContent, "正在观察"); assert.equal(started.el("stop").disabled, false);
  assert.equal(started.el("start").disabled, true); assert.equal(started.posts().filter(x => x.path.endsWith("/start")).length, 1);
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
