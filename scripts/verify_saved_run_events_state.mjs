// Authored HTTP/DOM interleavings against the complete shipped saved-event viewer.
// These are frontend contract checks, not browser pixels, producer runs or acceptance.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createHash} from "node:crypto";
import vm from "node:vm";

const root = process.argv[2] || ".";
const paths = {module:"src/maple_vision/resources/workbench/saved-run-events.js",
  app:"src/maple_vision/resources/workbench/app.js", html:"src/maple_vision/resources/workbench/index.html",
  css:"src/maple_vision/resources/workbench/app.css", verifier:"scripts/verify_saved_run_events_state.mjs"};
const sources = Object.fromEntries(Object.entries(paths).map(([key, path]) => [key, readFileSync(root + "/" + path, "utf8")]));
const sha = bytes => createHash("sha256").update(bytes).digest("hex");
const digestBytes = (algorithm, bytes) => {
  assert.equal(algorithm, "SHA-256");
  const digest = createHash("sha256").update(bytes).digest();
  return digest.buffer.slice(digest.byteOffset, digest.byteOffset + digest.byteLength);
};
const sourceSha256 = Object.fromEntries(Object.entries(paths).map(([key, path]) => [path, sha(sources[key])]));
const {module:source, app, html:markup} = sources;
const ID = "1".repeat(32), OTHER = "2".repeat(32), HASH = "3".repeat(64), TRACE = "4".repeat(64), SUMMARY = "5".repeat(64);
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64");
const plain = value => JSON.parse(JSON.stringify(value));
const classify = kind => ["attack", "jump_attack", "cast"].includes(kind) ? "attack" : ["move", "jump", "climb", "portal"].includes(kind) ? "navigation" : "other";
function between(value, start, end) {
  const from = value.indexOf(start), to = value.indexOf(end, from + start.length);
  assert.ok(from >= 0 && to > from, "Required production integration: " + start);
  return value.slice(from, to);
}
const helpers = app.slice(0, app.indexOf("let catalog =")) + between(app, "async function api(", "function options(");
const selection = between(app, "async function chooseJob(", "function stopPlay(");
const navigation = between(app, "function chooseView(", "const savedIssueNames =");
const tabs = between(app, "async function drawEvidence(", "function stopRecordingPlay(");
const tabHook = app.split("\n").find(line => line.startsWith('document.querySelectorAll("[data-evidence]")'));
assert.match(markup, /<script src="\/static\/saved-run-events\.js" defer><\/script>/);
assert.match(selection, /MapleSavedRunEvents\?\.reset\(/);
assert.match(navigation, /MapleSavedRunEvents\?\.leave\(/);
assert.match(navigation, /MapleSavedRunEvents\?\.enter\(/);
assert.match(tabs, /await window\.MapleSavedRunEvents\?\.inspect\(detail\)/);
assert.match(tabs, /MapleSavedRunEvents\?\.leave\(/);
assert.ok(tabHook);

function fixture({id=ID, rows=18, stopped=false, action="move", applied=action}={}) {
  const image = {bytes:PNG.length, sha256:sha(PNG)};
  const stopRequest = {schema_version:1, kind:"offline-run-stop-request", job_id:id, attempt_id:id,
    reason:"operator_stop", boundary_sequence:rows, timestamp_ms:rows * 50, requested_at:"2026-12-10T00:00:00+00:00"};
  const stopRequestBytes = Buffer.from(JSON.stringify(stopRequest) + "\n");
  const stopControl = {schema_version:1, kind:"offline-run-stop-control", job_id:id, attempt_id:id, boundary_sequence:rows,
    timestamp_ms:rows * 50, request_sha256:sha(stopRequestBytes), final_state_sha256:HASH};
  const stopControlBytes = Buffer.from(JSON.stringify(stopControl) + "\n");
  const inventory = [
    {path:"trace.jsonl", bytes:100, sha256:TRACE}, {path:"summary.json", bytes:100, sha256:SUMMARY},
    {path:"final.png", ...image},
    ...Array.from({length:Math.ceil(rows / 8)}, (_, index) => ({path:"frames/" + String(index * 8).padStart(6, "0") + ".png", ...image}))
  ];
  if(stopped)inventory.push({path:"stop-request.json",bytes:stopRequestBytes.length,sha256:sha(stopRequestBytes)},
    {path:"stop-control.json",bytes:stopControlBytes.length,sha256:sha(stopControlBytes)});
  const producer = {kind:"workbench_offline_run", scope:"project_owned_synthetic_fixture", real_client_result:false};
  const manifest = {schema_version:2, sha256:HASH, bytes:500};
  const registration = sha(id + rows + stopped);
  const observation = index => ({sequence:index, timestamp_ms:index * 50, status:"known", map_id:"meadow", hp_ratio:1, mp_ratio:0.75, detections:[]});
  const event = index => index === "terminal" ? {event_id:"terminal", event_type:"terminal", sequence:rows,
    category:"terminal", action_kind:null, reason:stopped ? "operator_stop" : "step_budget_exhausted",
    visual_effect:null, execution_accepted:null, observation_sequence:rows,
    observation_timestamp_ms:rows * 50, trace_row_sha256:null} : {event_id:"action-" + String(index).padStart(6, "0"),
    event_type:"action", sequence:index, category:classify(action), action_kind:action, reason:"authored_original_reason",
    visual_effect:"unknown", execution_accepted:true, observation_sequence:index,
    observation_timestamp_ms:index * 50, trace_row_sha256:sha("authored row " + index)};
  const header = kind => ({schema_version:1, kind, read_only:true, scope:"read_only_saved_bytes_no_replay_or_reinference",
    attempt_id:id, registration_sha256:registration, producer:plain(producer), source_manifest:plain(manifest),
    trace_sha256:TRACE, summary_sha256:SUMMARY, operations_performed:{simulator_runs:0, model_calls:0, replays:0,
      reinference_runs:0, game_inputs:0, attempts_created:0}});
  const catalog = (offset=0, category="all") => {
    const items = [...Array.from({length:rows}, (_, index) => event(index)), event("terminal")].filter(value => category === "all" || value.category === category);
    const selected = items.slice(offset, offset + 16);
    return {...header("saved_offline_run_event_catalog"), trace_rows:rows, event_count:rows + 1,
      page:{offset, limit:16, category, matching_events:items.length, returned:selected.length,
        has_previous:offset > 0, has_next:offset + selected.length < items.length}, events:selected};
  };
  const side = (index, final=false) => {
    if (index === null) return {boundary_sequence:null, observation:null, observation_source:null,
      frame:{available:false, reason:"no_additional_action"}};
    const path = final ? "final.png" : "frames/" + String(index).padStart(6, "0") + ".png";
    return {boundary_sequence:index, observation:observation(index), observation_source:final ? "summary_terminal" : "trace_row",
      frame:inventory.some(item => item.path === path) ? {available:true, reason:null, path, ...image,
        rgb_sha256:HASH, trace_pixels_matched:final ? null : true} : {available:false, reason:"not_saved"}};
  };
  const detail = index => {
    const terminal = index === "terminal", entry = event(index);
    const decision = {action:{kind:action, direction:1, skill:action === "cast" ? "heal" : "basic", target:""},
      reason:"authored_original_reason", state:"running", task:"fight"};
    const execution = {accepted:true, applied_action:{kind:applied, direction:0, skill:"basic", target:""}, reason:"authored_execution_reason", events:[]};
    const stop = stopped && terminal ? {request:plain(stopRequest),control:plain(stopControl),
      request_sha256:sha(stopRequestBytes),control_sha256:sha(stopControlBytes)} : null;
    const guard=terminal ? null : {state:"running",reason:"fresh_visual_observation"};
    const runtime=terminal ? {interruption:stopped ? {reason:"operator_stop",action:{kind:"idle"}} : null} : {schema_version:1};
    return {...header("saved_offline_run_event_detail"), event:entry, before:side(terminal ? null : index),
      after:side(terminal ? rows : index + 1, terminal || index + 1 === rows), decision:terminal ? null : decision,
      guard, execution:terminal ? null : execution, runtime,
      terminal:terminal ? {status:stopped ? "stopped" : "failed", reason:entry.reason, steps:rows,
        simulated_seconds:rows * 0.05, perception:{},runtime:plain(runtime)} : null, stop_evidence:stop,
      previous_action_event_id:terminal && rows ? "action-" + String(rows - 1).padStart(6, "0") : null,
      raw_trace_row:terminal ? null : plain({schema_version:2,sequence:index,frame_sha256:HASH,observation:observation(index),
        guard,decision,execution,visual_effect:"unknown",after_state_sha256:HASH,runtime})};
  };
  const job = {id, kind:"run", state:"finished", outcome:stopped ? "stopped" : "failed", frames:[], result:{steps:rows},
    evidence_registration:{state:"registered", attempt_id:id, referenced_by_job_id:id,
      receipt:{schema_version:1, kind:"saved_workbench_run_evidence_registration", attempt_id:id, source_job_id:id,
        registration_sha256:registration, source_manifest:manifest, producer, trace:{rows}, files:inventory,
        result:{status:stopped?"stopped":"failed",reason:stopped?"operator_stop":"step_budget_exhausted"}}}};
  return {id, rows, registration, job, catalog, detail, event};
}

function harness() {
  const nodes = new Map(), requests = [], images = [], blobs = new Map(), revoked = [], digests = [];
  let holdDecode = false, holdDigest = false, blobIndex = 0;
  class Element {
    constructor(tag="div") { this.tagName=tag; this.children=[]; this.handlers=new Map(); this.dataset={}; this.attributes={};
      this._text=""; this.value=""; this.disabled=false; this._classes=new Set();
      this.classList={toggle:(name, force)=>{const yes=force ?? !this._classes.has(name); if(yes)this._classes.add(name);else this._classes.delete(name);return yes;}, contains:name=>this._classes.has(name)}; }
    set textContent(value) { this._text=String(value); this.children=[]; }
    get textContent() { return this._text+this.children.map(value=>typeof value==="string"?value:value.textContent).join(""); }
    set innerHTML(value) { throw new Error("Unsafe HTML insertion: " + value); }
    set className(value) { this._classes=new Set(String(value).split(/\s+/).filter(Boolean)); }
    get className() { return [...this._classes].join(" "); }
    setAttribute(name, value) { this.attributes[name]=String(value); }
    getAttribute(name) { return this.attributes[name] ?? null; }
    removeAttribute(name) { delete this.attributes[name]; if(name==="src")this.src=""; }
    append(...values) { this.children.push(...values); }
    replaceChildren(...values) { this._text=""; this.children=[...values]; }
    addEventListener(type, handler) { this.handlers.set(type,[...(this.handlers.get(type)||[]),handler]); }
  }
  const tabNodes=[];
  for (const match of markup.matchAll(/<([a-z][a-z0-9-]*)\b([^>]*)>/g)) {
    const id=/\bid="([^"]+)"/.exec(match[2])?.[1], tab=/\bdata-evidence="([^"]+)"/.exec(match[2])?.[1];
    if(!id && !tab)continue;
    const node=new Element(match[1]); node.id=id; node.className=/\bclass="([^"]*)"/.exec(match[2])?.[1]||"";
    node.disabled=/\bdisabled\b/.test(match[2]);
    if(id){assert.equal(nodes.has(id),false,"Duplicate DOM id: "+id);nodes.set(id,node);}
    if(tab){node.dataset.evidence=tab;tabNodes.push(node);}
  }
  const el=id=>{assert.ok(nodes.has(id),"Missing actual DOM id: "+id);return nodes.get(id);};
  class AuthoredImage {
    constructor(){this.naturalWidth=1;this.naturalHeight=1;images.push(this);}
    set src(value){this.url=value;if(!holdDecode)queueMicrotask(()=>this.onload?.());}
  }
  const window={};
  const context=vm.createContext({window,document:{getElementById:id=>nodes.get(id)||null,createElement:tag=>new Element(tag),
    querySelectorAll:selector=>selector==="[data-evidence]"?tabNodes:[]},
    activeView:"runs",selected:"",selectionRevision:0,detail:null,evidence:"summary",traceOffset:0,
    catalog:{workspace_maps:{entries:[]}},acceptanceLedgerId:"",feedbackPracticeRoute:()=>null,feedbackCaseRoute:()=>null,feedbackOwnedRoute:()=>null,
    feedbackScopeKey:()=>"",leaveAcceptanceView(){},leaveFeedbackView(){},stopPlay(){},stopRecordingPlay(){},stopSavedResultPlay(){},clearRecordingTarget(){},
    recordingsLoaded:true,savedResultsLoaded:true,trialEvidenceLoaded:true,acceptanceLoaded:true,feedbackLoaded:true,drawFrame(){},
    URLSearchParams,Uint8Array,Blob,Image:AuthoredImage,
    URL:{createObjectURL:blob=>{const url="blob:authored-"+(++blobIndex);blobs.set(url,blob);return url;},revokeObjectURL:url=>{revoked.push(url);blobs.delete(url);}},
    crypto:{subtle:{digest:(...args)=>holdDigest?new Promise((resolve,reject)=>digests.push({args,resolve,reject})):Promise.resolve(digestBytes(...args))}},
    fetch(path,options={}){return new Promise((resolve,reject)=>requests.push({path,options,resolve,reject}));}
  });
  vm.runInContext(helpers+selection+navigation+tabs+tabHook,context,{filename:"shipped-app-event-integration.js"});
  vm.runInContext(source,context,{filename:"shipped-saved-run-events.js"});
  async function settle(){for(let i=0;i<6;i++){await new Promise(setImmediate);}}
  const last=path=>[...requests].reverse().find(request=>request.path===path && !request.answered);
  async function reply(request,value,{status=200,binary=false,headers={},bodyPromise=null}={}) {
    assert.ok(request,"Expected actual shipped HTTP request");assert.equal(request.answered,undefined);request.answered=true;
    if(bodyPromise)request.resolve({ok:status===200,status,headers:new Headers(headers),arrayBuffer:()=>bodyPromise});
    else request.resolve(new Response(binary?value:JSON.stringify(value),{status,headers:{"content-type":binary?"image/png":"application/json",...headers}}));
    await settle();
  }
  async function reject(request){assert.ok(request);request.answered=true;request.reject(new Error("authored response loss"));await settle();}
  async function fire(id,type="click") { for(const handler of el(id).handlers.get(type)||[])handler({preventDefault(){}});await settle(); }
  async function tab(name){tabNodes.find(node=>node.dataset.evidence===name).onclick();await settle();}
  function catalogPath(f,offset=0,filter="all"){return "/api/saved-run-evidence/"+f.id+"/events?offset="+offset+"&limit=16&category="+filter;}
  function detailPath(f,event){return "/api/saved-run-evidence/"+f.id+"/events/"+event+"?registration_sha256="+f.registration;}
  function framePath(f,event,side){return "/api/saved-run-evidence/"+f.id+"/events/"+event+"/frames/"+side+"?registration_sha256="+f.registration;}
  async function choose(f,value=f.job){const pending=context.chooseJob(f.id);await reply(last("/api/jobs/"+f.id),value);await pending;}
  async function open(f,value=f.catalog()){await choose(f);await tab("events");await reply(last(catalogPath(f)),value);}
  async function pick(id){const row=el("saved-events-list").children.find(node=>node.dataset.eventId===id);assert.ok(row,"Missing actual event choice "+id);for(const handler of row.handlers.get("click")||[])handler();await settle();}
  async function detail(f,index,value=f.detail(index)) {const id=index==="terminal"?"terminal":f.event(index).event_id;await pick(id);await reply(last(detailPath(f,id)),value);}
  async function png(f,id,side,options={}){await reply(last(framePath(f,id,side)),PNG,{binary:true,...options});}
  async function filter(f,name){el("saved-events-category").value=name;await fire("saved-events-category","change");await reply(last(catalogPath(f,0,name)),f.catalog(0,name));}
  async function decode(image=images.at(-1),fail=false){if(fail)image.onerror();else image.onload();await settle();}
  async function digest(){const item=digests.shift();assert.ok(item,"Expected paused SHA-256 check");item.resolve(digestBytes(...item.args));await settle();}
  const visible=id=>!el(id).classList.contains("hidden");
  const frameRequests=()=>requests.filter(request=>request.path.includes("/events/")&&request.path.includes("/frames/"));
  const posts=()=>requests.filter(request=>(request.options.method||"GET")!=="GET");
  return {context,ui:window.MapleSavedRunEvents,el,requests,last,reply,reject,settle,fire,tab,choose,open,pick,detail,png,filter,
    catalogPath,detailPath,framePath,visible,posts,frameRequests,images,blobs,revoked,decode,digest,
    holdDecode:value=>{holdDecode=value;},holdDigest:value=>{holdDigest=value;}};
}

const checks=[];
async function check(name,body){try{await body();checks.push({name,status:"passed"});}catch(error){checks.push({name,status:"failed",error:String(error),stack:error.stack});}}
const noPictures=h=>{for(const side of ["before","after"]){assert.equal(h.visible("saved-event-"+side+"-image"),false);assert.ok(!h.el("saved-event-"+side+"-image").src);}};
const denied=h=>{assert.equal(h.visible("saved-event-detail"),false);assert.equal(h.frameRequests().length,0);assert.equal(h.posts().length,0);};

await check("complete shipped module starts without reads, writes, selection or images",async()=>{
  const h=harness();assert.equal(h.requests.length,0);noPictures(h);assert.deepEqual(Object.keys(h.ui).sort(),["enter","inspect","leave","reset"]);
});
await check("ordinary registered job and explicit events tab issue one exact catalog GET without automatic event selection",async()=>{
  const h=harness(),f=fixture();await h.open(f);assert.equal(h.el("saved-events-list").children.length,16);
  assert.equal(h.requests.length,2);assert.equal(h.frameRequests().length,0);assert.equal(h.posts().length,0);
  assert.match(h.el("saved-events-status").textContent,/18 个动作 \+ 1 个终态/);
  await h.ui.inspect(f.job);await h.ui.inspect(f.job);assert.equal(h.requests.length,2,"completed-run refresh must not poll events");
});
for(const [name,mutate] of [
  ["derived replay",job=>{job.kind="replay";}], ["owned producer",job=>{job.evidence_registration.receipt.producer.kind="project_owned_live_synthetic_route";}],
  ["running",job=>{job.state="running";}], ["error",job=>{job.state="error";}],
  ["registration pending",job=>{job.evidence_registration.state="registering";}],
  ["receipt attempt mismatch",job=>{job.evidence_registration.receipt.attempt_id=OTHER;}],
  ["receipt source job mismatch",job=>{job.evidence_registration.receipt.source_job_id=OTHER;}],
  ["array digest",job=>{job.evidence_registration.receipt.registration_sha256=[job.evidence_registration.receipt.registration_sha256];}]
])await check(name+" cannot resolve a different source or request events",async()=>{
  const h=harness(),f=fixture(),job=plain(f.job);mutate(job);await h.choose(f,job);await h.tab("events");
  assert.equal(h.requests.length,1);denied(h);
});
await check("valid K1 action displays both original PNGs only after encoded size and digest verification",async()=>{
  const h=harness(),f=fixture({rows:1,stopped:true});await h.open(f);await h.detail(f,0);noPictures(h);
  await h.png(f,"action-000000","before");await h.png(f,"action-000000","after");
  for(const side of ["before","after"]){assert.equal(h.visible("saved-event-"+side+"-image"),true);assert.equal(h.el("saved-event-"+side+"-image").dataset.sha256,sha(PNG));}
  assert.equal(h.posts().length,0);
});
await check("not_saved keeps exact missing side empty and requests only the original saved after frame",async()=>{
  const h=harness(),f=fixture();await h.open(f);await h.detail(f,7);await h.png(f,"action-000007","after");
  assert.match(h.el("saved-event-before-empty").textContent,/not_saved/);assert.equal(h.visible("saved-event-before-image"),false);
  assert.equal(h.frameRequests().length,1);assert.equal(h.frameRequests()[0].path,h.framePath(f,"action-000007","after"));
});
await check("decision intent, accepted actual idle, unknown effect and cast healing remain distinct",async()=>{
  for(const action of ["move","jump_attack","cast"]){const h=harness(),f=fixture({action,applied:"idle"});await h.open(f);await h.detail(f,1);
    assert.match(h.el("saved-event-decision").textContent,new RegExp(action));assert.match(h.el("saved-event-execution").textContent,/等待（idle）/);
    assert.match(h.el("saved-event-execution").textContent,/是（针对实际模拟动作）/);assert.match(h.el("saved-event-effect").textContent,/未知（unknown）/);
    if(action==="cast"){assert.match(h.el("saved-event-decision").textContent,/heal/);assert.match(h.el("saved-event-title").textContent,/攻击 \/ 技能/);}
  }
});
await check("duplicate source observation sequence is distinct from original action boundary",async()=>{
  const h=harness(),f=fixture(),catalog=f.catalog(),value=f.detail(8);catalog.events[8].observation_sequence=4;catalog.events[8].observation_timestamp_ms=200;
  value.event=plain(catalog.events[8]);value.before.observation.sequence=4;value.before.observation.timestamp_ms=200;
  value.raw_trace_row.observation=plain(value.before.observation);
  await h.open(f,catalog);await h.detail(f,8,value);assert.match(h.el("saved-event-before-meta").textContent,/动作边界 8 · 原观察序号 4 · 原观察时间 200 ms/);
});
for(const rows of [0,5])await check("operator stop K"+rows+" terminal has no extra action or request-time image",async()=>{
  const h=harness(),f=fixture({rows,stopped:true});await h.open(f);await h.detail(f,"terminal");await h.png(f,"terminal","after");
  assert.match(h.el("saved-event-before-empty").textContent,/没有另存停止请求瞬间的画面/);
  assert.match(h.el("saved-event-terminal-facts").textContent,/operator_stop/);
  assert.match(h.el("saved-event-terminal-facts").textContent,/不是墙钟停止延迟/);
  assert.match(h.el("saved-event-execution").textContent,/没有额外派发/);
  assert.equal(h.visible("saved-event-previous"),rows>0);assert.equal(h.frameRequests().length,1);assert.equal(h.posts().length,0);
});
await check("terminal filter opens actual previous action by fixed ID without source selection or execution",async()=>{
  const h=harness(),f=fixture();await h.open(f);await h.filter(f,"terminal");await h.detail(f,"terminal");
  await h.fire("saved-event-previous");const path=h.detailPath(f,"action-000017");assert.ok(h.last(path));await h.reply(h.last(path),f.detail(17));
  assert.equal(h.context.selected,ID);assert.equal(h.el("saved-events-category").value,"terminal");assert.equal(h.posts().length,0);
});
await check("pagination retains complete action denominator and only the selected filter",async()=>{
  const h=harness(),f=fixture();await h.open(f);await h.fire("saved-events-next");await h.reply(h.last(h.catalogPath(f,16)),f.catalog(16));
  assert.equal(h.el("saved-events-list").children.length,3);assert.match(h.el("saved-events-status").textContent,/18 个动作 \+ 1 个终态/);
  await h.filter(f,"attack");assert.equal(h.el("saved-events-list").children.length,0);assert.match(h.el("saved-events-page").textContent,/此分类没有事件/);
});
for(const [name,mutate] of [
  ["foreign attempt",value=>{value.attempt_id=OTHER;}], ["array attempt",value=>{value.attempt_id=[ID];}],
  ["different registration",value=>{value.registration_sha256=HASH;}], ["array registration",value=>{value.registration_sha256=[value.registration_sha256];}],
  ["manifest identity",value=>{value.source_manifest.sha256=TRACE;}], ["manifest length",value=>{value.source_manifest.bytes++;}],
  ["trace digest",value=>{value.trace_sha256=SUMMARY;}], ["summary digest",value=>{value.summary_sha256=TRACE;}],
  ["non-read-only",value=>{value.read_only=false;}], ["different scope",value=>{value.scope="replay";}],
  ["real client producer",value=>{value.producer.real_client_result=true;}], ["new model call",value=>{value.operations_performed.model_calls=1;}],
  ["boolean schema",value=>{value.schema_version=true;}], ["boolean sequence",value=>{value.events[0].sequence=false;}],
  ["array row digest",value=>{value.events[0].trace_row_sha256=[HASH];}],
  ["duplicate event",value=>{value.events[1]=plain(value.events[0]);}],
  ["mismatched filter",value=>{value.page.category="terminal";}], ["mismatched offset",value=>{value.page.offset=16;}],
  ["wrong complete denominator",value=>{value.trace_rows=17;}], ["wrong category for jump",value=>{value.events[0].action_kind="jump_attack";}]
])await check("catalog rejects "+name+" before any event or frame display",async()=>{
  const h=harness(),f=fixture(),value=f.catalog();mutate(value);await h.open(f,value);assert.equal(h.el("saved-events-list").children.length,0);denied(h);
});
for(const [name,mutate] of [
  ["foreign event",value=>{value.event.event_id="action-000001";}], ["changed original row",value=>{value.event.trace_row_sha256=HASH;}],
  ["registration downgrade",value=>{value.registration_sha256=HASH;}], ["foreign attempt",value=>{value.attempt_id=OTHER;}],
  ["wrong before boundary",value=>{value.before.boundary_sequence=8;}], ["substitute neighboring image",value=>{value.before.frame.path="frames/000008.png";}],
  ["different PNG digest",value=>{value.before.frame.sha256=HASH;}], ["array PNG digest",value=>{value.before.frame.sha256=[value.before.frame.sha256];}],
  ["different PNG length",value=>{value.before.frame.bytes++;}], ["terminal image claimed as trace pixels",value=>{value.after.frame.trace_pixels_matched=true;}]
])await check("detail rejects "+name+" without fetching mismatched images",async()=>{
  const h=harness(),f=fixture({rows:1}),value=f.detail(0);mutate(value);await h.open(f);await h.detail(f,0,value);denied(h);
});
await check("later filter response wins over an older catalog without merging rows",async()=>{
  const h=harness(),f=fixture();await h.choose(f);await h.tab("events");const old=h.last(h.catalogPath(f));
  await h.filter(f,"terminal");await h.reply(old,f.catalog());assert.equal(h.el("saved-events-list").children.length,1);
  assert.equal(h.el("saved-events-list").children[0].dataset.eventId,"terminal");
});
await check("late catalog across job A to B to A cannot reuse an earlier selection epoch",async()=>{
  const h=harness(),a=fixture(),b=fixture({id:OTHER});await h.choose(a);await h.tab("events");const old=h.last(h.catalogPath(a));
  await h.choose(b);await h.tab("events");await h.reply(h.last(h.catalogPath(b)),b.catalog());
  await h.choose(a);await h.tab("events");await h.reply(old,a.catalog());assert.equal(h.el("saved-events-list").children.length,0);
  await h.reply(h.last(h.catalogPath(a)),a.catalog());assert.equal(h.el("saved-events-list").children.length,16);
});
for(const reject of [false,true])await check("late old event "+(reject?"failure":"detail")+" cannot overwrite a newer selection",async()=>{
  const h=harness(),f=fixture();await h.open(f);await h.pick("action-000001");const old=h.last(h.detailPath(f,"action-000001"));
  await h.detail(f,2);if(reject)await h.reject(old);else await h.reply(old,f.detail(1));
  assert.match(h.el("saved-event-status").textContent,/action-000002/);assert.match(h.el("saved-event-title").textContent,/动作 3/);
});
await check("same event A to B to A retains the latest request generation",async()=>{
  const h=harness(),f=fixture();await h.open(f);await h.pick("action-000001");const old=h.last(h.detailPath(f,"action-000001"));
  await h.detail(f,2);await h.pick("action-000001");const latest=h.last(h.detailPath(f,"action-000001"));
  await h.reply(old,f.detail(1));assert.equal(h.visible("saved-event-detail"),false);
  await h.reply(latest,f.detail(1));assert.equal(h.visible("saved-event-detail"),true);
});
await check("leaving and re-entering evidence tab rejects previous detail even for same job and event",async()=>{
  const h=harness(),f=fixture();await h.open(f);await h.pick("action-000001");const old=h.last(h.detailPath(f,"action-000001"));
  await h.tab("summary");await h.tab("events");await h.reply(h.last(h.catalogPath(f)),f.catalog());await h.reply(old,f.detail(1));denied(h);
});
await check("leaving and re-entering runs rejects earlier catalog and does not poll hidden events",async()=>{
  const h=harness(),f=fixture();await h.choose(f);await h.tab("events");const old=h.last(h.catalogPath(f));
  h.context.chooseView("content");await h.settle();await h.reply(old,f.catalog());assert.equal(h.el("saved-events-list").children.length,0);
  h.context.chooseView("runs");await h.settle();await h.reply(h.last(h.catalogPath(f)),f.catalog());assert.equal(h.el("saved-events-list").children.length,16);
});
for(const stage of ["fetch","body","digest","decode"])await check("image finishing after event change at "+stage+" cannot expose old pixels",async()=>{
  const h=harness(),f=fixture();await h.open(f);await h.detail(f,0);const request=h.last(h.framePath(f,"action-000000","before"));
  let resolveBody;
  if(stage==="body")await h.reply(request,null,{bodyPromise:new Promise(resolve=>{resolveBody=resolve;})});
  if(stage==="digest"){h.holdDigest(true);await h.reply(request,PNG,{binary:true});}
  if(stage==="decode"){h.holdDecode(true);await h.reply(request,PNG,{binary:true});}
  await h.detail(f,1);
  if(stage==="fetch")await h.reply(request,PNG,{binary:true});
  if(stage==="body"){resolveBody(PNG.buffer.slice(PNG.byteOffset,PNG.byteOffset+PNG.byteLength));await h.settle();}
  if(stage==="digest")await h.digest();
  if(stage==="decode")await h.decode();
  noPictures(h);assert.match(h.el("saved-event-status").textContent,/action-000001/);assert.equal(h.blobs.size,0);
});
await check("page leave revokes displayed object URLs and stale image decode cannot restore them",async()=>{
  const h=harness(),f=fixture({rows:1});await h.open(f);await h.detail(f,0);await h.png(f,"action-000000","before");
  h.holdDecode(true);await h.png(f,"action-000000","after");h.context.chooseView("content");await h.settle();await h.decode();
  noPictures(h);assert.equal(h.blobs.size,0);assert.ok(h.revoked.length>=2);
});
for(const failure of ["http","length","digest","format","decode"])await check("image "+failure+" failure leaves this side empty without neighboring fallback",async()=>{
  const h=harness(),f=fixture();await h.open(f);await h.detail(f,0);
  if(failure==="http")await h.png(f,"action-000000","before",{status:404});
  if(failure==="length")await h.png(f,"action-000000","before",{headers:{"content-length":String(PNG.length+1)}});
  if(failure==="digest"){const bad=Buffer.from(PNG);bad[30]^=1;await h.reply(h.last(h.framePath(f,"action-000000","before")),bad,{binary:true});}
  if(failure==="format"){const bad=Buffer.from(PNG);bad[0]=0;await h.reply(h.last(h.framePath(f,"action-000000","before")),bad,{binary:true});}
  if(failure==="decode"){h.holdDecode(true);await h.png(f,"action-000000","before");await h.decode(undefined,true);}
  noPictures(h);assert.match(h.el("saved-event-before-verification").textContent,/未显示替代画面/);assert.equal(h.frameRequests().length,1);
});
await check("explicit refresh rereads fixed job and new registration availability without any POST",async()=>{
  const h=harness(),f=fixture(),unregistered=plain(f.job);unregistered.evidence_registration.state="registering";
  await h.choose(f,unregistered);await h.tab("events");await h.fire("saved-events-refresh");await h.reply(h.last("/api/jobs/"+ID),f.job);
  await h.reply(h.last(h.catalogPath(f)),f.catalog());assert.equal(h.el("saved-events-list").children.length,16);assert.equal(h.posts().length,0);
});
await check("same-job conflicting registration cannot merge into current catalog",async()=>{
  const h=harness(),f=fixture();await h.open(f);const changed=plain(f.job);changed.evidence_registration.receipt.registration_sha256=HASH;
  await h.ui.inspect(changed);assert.equal(h.el("saved-events-list").children.length,0);assert.match(h.el("saved-events-status").textContent,/登记已改变/);
  assert.equal(h.requests.length,2);noPictures(h);
});

for(const [name,mutate] of [
  ["decision",value=>{value.decision.action.kind="cast";}],
  ["actual applied action",value=>{value.execution.applied_action={kind:"cast",skill:"heal"};}],
  ["guard",value=>{value.guard.reason="different_guard";}],
  ["runtime",value=>{value.runtime={schema_version:1,state:{status:"completed"}};}],
  ["before observation",value=>{value.before.observation.sequence=6;}],
  ["catalog intention",value=>{value.raw_trace_row.decision.action.kind="cast";value.decision.action.kind="cast";}],
  ["invented missing frame",value=>{value.before.frame={available:false,reason:"not_saved"};}]
])await check("detail "+name+" cannot contradict its bound original row or inventory",async()=>{
  const h=harness(),f=fixture(),value=f.detail(0);mutate(value);await h.open(f);await h.detail(f,0,value);denied(h);
});
for(const [name,mutate] of [
  ["different raw file digests",value=>{value.stop_evidence.request_sha256=HASH;value.stop_evidence.control_sha256=TRACE;value.stop_evidence.control.request_sha256=HASH;}],
  ["request document kind",value=>{value.stop_evidence.request.kind="other-request";}],
  ["control schema boolean",value=>{value.stop_evidence.control.schema_version=true;}]
])await check("operator-stop detail rejects "+name+" rather than claim original stop evidence",async()=>{
  const h=harness(),f=fixture({rows:1,stopped:true}),value=f.detail("terminal");mutate(value);
  await h.open(f);await h.detail(f,"terminal",value);denied(h);
});
await check("older same-job refresh cannot replace newer registered detail and catalog",async()=>{
  const h=harness(),f=fixture();await h.open(f);await h.fire("saved-events-refresh");const older=h.last("/api/jobs/"+ID);
  await h.fire("saved-events-refresh");const newer=h.last("/api/jobs/"+ID);
  await h.reply(newer,f.job);await h.reply(h.last(h.catalogPath(f)),f.catalog());
  const oldValue=plain(f.job);oldValue.evidence_registration.state="registering";
  await h.reply(older,oldValue);assert.equal(h.context.detail.evidence_registration.state,"registered");
  assert.equal(h.el("saved-events-list").children.length,16);assert.equal(h.posts().length,0);
});
await check("refresh begun before leaving and re-entering tab cannot construct a new current context",async()=>{
  const h=harness(),f=fixture();await h.open(f);await h.fire("saved-events-refresh");const old=h.last("/api/jobs/"+ID);
  await h.tab("summary");await h.tab("events");await h.reply(h.last(h.catalogPath(f)),f.catalog());
  const oldValue=plain(f.job);oldValue.evidence_registration.state="registering";await h.reply(old,oldValue);
  assert.equal(h.context.detail.evidence_registration.state,"registered");assert.equal(h.el("saved-events-list").children.length,16);
});
await check("older refresh transport failure cannot show an error over newer registered event content",async()=>{
  const h=harness(),f=fixture();await h.open(f);await h.fire("saved-events-refresh");const old=h.last("/api/jobs/"+ID);
  await h.fire("saved-events-refresh");await h.reply(h.last("/api/jobs/"+ID),f.job);
  await h.reply(h.last(h.catalogPath(f)),f.catalog());await h.reject(old);
  assert.equal(h.visible("global-error"),false);assert.equal(h.el("saved-events-list").children.length,16);
});

const failed=checks.filter(check=>check.status==="failed");
const report={schema_version:1,scope:"authored_interleavings_of_complete_shipped_saved_event_ui_no_producer_or_browser",source_sha256:sourceSha256,
  checks,summary:{total:checks.length,passed:checks.length-failed.length,failed:failed.length},
  limits:["Authored DTO/transport/DOM schedules; actual Chromium and original PNG qualification are separate.",
    "No simulator, inference, replay, new attempt, acceptance write or real-client input is performed by this gate."]};
process.stdout.write(JSON.stringify(report,null,2)+"\n");if(failed.length)process.exitCode=1;
