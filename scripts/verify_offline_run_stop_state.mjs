// Authored DOM/HTTP causality checks for the complete shipped offline-stop module.
// No simulator, native input, real browser or actual user acceptance runs here.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createHash} from "node:crypto";
import vm from "node:vm";

const root = process.argv[2] || ".";
const paths = {
  module:"src/maple_vision/resources/workbench/offline-run-stop.js",
  app:"src/maple_vision/resources/workbench/app.js",
  html:"src/maple_vision/resources/workbench/index.html",
  verifier:"scripts/verify_offline_run_stop_state.mjs",
};
const sources = Object.fromEntries(Object.entries(paths).map(([key,path]) =>
  [key,readFileSync(root + "/" + path,"utf8")]));
const {module:source,app,html:markup} = sources;
const sourceSha256 = Object.fromEntries(Object.entries(paths).map(([key,path]) =>
  [path,createHash("sha256").update(sources[key]).digest("hex")]));
function between(value,start,end) {
  const from=value.indexOf(start),to=value.indexOf(end,from + start.length);
  assert.ok(from>=0 && to>from,"Required production integration not found: " + start);
  return value.slice(from,to);
}
const helpers = app.slice(0,app.indexOf("let catalog =")) +
  between(app,"async function api(","function options(");
const selection = between(app,"async function chooseJob(","function stopPlay(");
const navigation = between(app,"function chooseView(","const savedIssueNames =");
assert.match(markup,/<script src="\/static\/offline-run-stop\.js" defer><\/script>/);
assert.match(selection,/MapleOfflineRunStop\?\.reset\(/);
assert.match(selection,/await window\.MapleOfflineRunStop\?\.inspect\(data\)/);
assert.match(navigation,/MapleOfflineRunStop\?\.leave\(/);
assert.match(navigation,/MapleOfflineRunStop\?\.enter\(/);

const J="1".repeat(32), OTHER="2".repeat(32), HASH="3".repeat(64);
const plain = value => JSON.parse(JSON.stringify(value));
const command = (id=J,changes={}) => ({schema_version:1,kind:"offline-run-stop-request",
  job_id:id,attempt_id:id,reason:"operator_stop",boundary_sequence:1,timestamp_ms:50,
  requested_at:"2026-12-10T03:00:00+00:00",...changes});
const job = (id=J,changes={}) => ({id,kind:"run",state:"running",outcome:null,error:null,
  result:null,frames:[],...changes});
const absent = (id=J,changes={}) => ({schema_version:1,job_id:id,can_request_stop:true,
  request_state:"absent",request:null,request_sha256:null,job:job(id),
  stop_state:"not_requested",detail:"尚未请求停止。",...changes});
const requested = (id=J,changes={}) => absent(id,{can_request_stop:false,request_state:"recorded",
  request:command(id),request_sha256:HASH,stop_state:"requested",...changes});
const stopped = (id=J,changes={}) => requested(id,{job:job(id,{state:"finished",outcome:"stopped"}),
  stop_state:"stopped",...changes});

function harness(view="runs") {
  const nodes=new Map(),requests=[];
  class Element {
    constructor(tag="div") {
      this.tagName=tag;this.handlers=new Map();this.children=[];this.dataset={};
      this.disabled=false;this.value="";this._text="";this._classes=new Set();
      this.classList={toggle:(name,force)=>{const yes=force ?? !this._classes.has(name);
        if(yes)this._classes.add(name);else this._classes.delete(name);return yes;},
        contains:name=>this._classes.has(name)};
    }
    set textContent(value){this._text=String(value);this.children=[];}
    get textContent(){return this._text+this.children.map(value=>typeof value==="string"?value:value.textContent).join("");}
    set innerHTML(value){throw new Error("Unsafe HTML insertion: " + value);}
    insertAdjacentHTML(_position,value){throw new Error("Unsafe HTML insertion: " + value);}
    set className(value){this._classes=new Set(String(value).split(/\s+/).filter(Boolean));}
    get className(){return [...this._classes].join(" ");}
    append(...values){this.children.push(...values);}
    replaceChildren(...values){this._text="";this.children=[...values];}
    addEventListener(type,handler){this.handlers.set(type,[...(this.handlers.get(type)||[]),handler]);}
  }
  for(const match of markup.matchAll(/<([a-z][a-z0-9-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) {
    assert.equal(nodes.has(match[3]),false,"Duplicate production DOM id: " + match[3]);
    const node=new Element(match[1]);node.id=match[3];
    node.disabled=/\bdisabled\b/.test(match[2]);
    node.className=/\bclass="([^"]*)"/.exec(match[2])?.[1]||"";
    nodes.set(node.id,node);
  }
  const el=id=>{assert.ok(nodes.has(id),"Missing production DOM id: " + id);return nodes.get(id);};
  const window={};
  const context=vm.createContext({
    document:{getElementById:id=>nodes.get(id)||null,createElement:tag=>new Element(tag),
      querySelectorAll:()=>[]},window,activeView:view,selected:"",selectionRevision:0,detail:null,
    catalog:{workspace_maps:{entries:[]}},traceOffset:0,evidence:"summary",acceptanceLedgerId:"",
    feedbackPracticeRoute:()=>null,feedbackCaseRoute:()=>null,feedbackOwnedRoute:()=>null,
    feedbackScopeKey:()=>"",leaveAcceptanceView(){},leaveFeedbackView(){},
    stopPlay(){},stopRecordingPlay(){},stopSavedResultPlay(){},clearRecordingTarget(){},
    recordingsLoaded:true,savedResultsLoaded:true,trialEvidenceLoaded:true,acceptanceLoaded:true,
    feedbackLoaded:true,drawFrame(){},async drawEvidence(){},
    fetch(path,options={}){return new Promise((resolve,reject)=>requests.push({path,options,resolve,reject}));},
  });
  vm.runInContext(helpers,context,{filename:"shipped-app-transport-and-dom-helpers.js"});
  vm.runInContext(selection+navigation,context,{filename:"shipped-app-job-and-page-selection.js"});
  vm.runInContext(source,context,{filename:"shipped-offline-run-stop.js"});
  async function settle(){for(let i=0;i<32;i++)await Promise.resolve();}
  const last=(path,method="GET")=>[...requests].reverse().find(r=>
    r.path==="/api/"+path && (r.options.method||"GET")===method && !r.answered);
  async function reply(request,value,status=200,{raw=false}={}) {
    assert.ok(request,"Expected actual UI HTTP request");assert.equal(request.answered,undefined);
    request.answered=true;
    request.resolve(new Response(raw?value:JSON.stringify(value),{status,headers:{"Content-Type":"application/json"}}));
    await settle();
  }
  async function reject(request,error=new Error("authored response loss")) {
    assert.ok(request,"Expected pending actual UI request");assert.equal(request.answered,undefined);
    request.answered=true;request.reject(error);await settle();
  }
  async function fire(id) {
    for(const handler of el(id).handlers.get("click")||[]) handler({preventDefault(){}});
    await settle();
  }
  function choose(id){return context.chooseJob(id);}
  async function completeSelection(id,value=absent(id),detail=job(id)) {
    await reply(last("jobs/"+id),detail);
    if(last("jobs/"+id+"/stop"))await reply(last("jobs/"+id+"/stop"),value);
  }
  async function ready(value=absent(),detail=job(value.job_id)) {
    const selecting=choose(value.job_id);await completeSelection(value.job_id,value,detail);await selecting;
  }
  async function refresh(value=absent(),detail=job(value.job_id)) {
    await completeSelection(value.job_id,value,detail);await settle();
  }
  async function read(value) {
    await fire("offline-run-stop-read");await reply(last("jobs/"+context.selected+"/stop"),value);
  }
  async function navigate(view){context.chooseView(view);await settle();}
  const visible=id=>!el(id).classList.contains("hidden");
  const state=()=>({view:context.activeView,selected:context.selected,
    panel:visible("offline-run-stop"),request:visible("offline-run-stop-request"),
    disabled:el("offline-run-stop-request").disabled,label:el("offline-run-stop-request").textContent,
    read:visible("offline-run-stop-read"),status:el("offline-run-stop-status").textContent});
  return {context,window,ui:window.MapleOfflineRunStop,el,requests,last,reply,reject,fire,
    settle,choose,completeSelection,ready,refresh,read,navigate,visible,state,
    posts:()=>requests.filter(r=>r.options.method==="POST"),
    stopPosts:id=>requests.filter(r=>r.options.method==="POST"&&r.path==="/api/jobs/"+id+"/stop")};
}

const checks=[];
async function check(name,body) {
  try{await body();checks.push({name,status:"passed"});}
  catch(error){checks.push({name,status:"failed",error:String(error),stack:error.stack});}
}
function noStopped(h){assert.doesNotMatch(h.state().status,/^离线任务已停止，/);}
function disabled(h){assert.equal(h.el("offline-run-stop-request").disabled,true);}
function fixedPosts(h,id,count=1) {
  assert.equal(h.posts().length,count);
  assert.ok(h.posts().every(r=>r.path==="/api/jobs/"+id+"/stop"));
  assert.ok(h.posts().every(r=>r.options.body==="{}"));
}

await check("complete module starts hidden with no implicit read or write",async()=>{
  const h=harness();assert.equal(h.visible("offline-run-stop"),false);disabled(h);
  assert.deepEqual(Object.keys(h.ui).sort(),["enter","inspect","leave","reset"]);
  await h.fire("offline-run-stop-request");assert.equal(h.requests.length,0);
});
await check("real chooseJob and loadJob bind the exact ordinary run before enabling stop",async()=>{
  const h=harness();await h.ready();assert.equal(h.state().panel,true);assert.equal(h.state().disabled,false);
  assert.equal(h.posts().length,0);assert.deepEqual(h.requests.map(r=>r.path),["/api/jobs/"+J,"/api/jobs/"+J+"/stop"]);
  const h2=harness();const selecting=h2.choose(J);await h2.reply(h2.last("jobs/"+J),job(J,{kind:"replay"}));await selecting;
  assert.equal(h2.requests.length,1);assert.equal(h2.state().panel,false);disabled(h2);
});
await check("stale job details, invalid IDs and hidden-page inspection grant no authority",async()=>{
  for(const value of [job(OTHER),job("bad"),job(J,{kind:"export_bundle"})]) {
    const h=harness();h.context.selected=J;await h.ui.inspect(value);
    assert.equal(h.requests.length,0);assert.equal(h.state().panel,false);disabled(h);
  }
  const h=harness("content");h.context.selected=J;await h.ui.inspect(job());
  await h.ui.enter();assert.equal(h.requests.length,0);disabled(h);
});

for(const [name,mutate] of [
  ["outer job ID",v=>{v.job_id=OTHER;}],
  ["nested job ID",v=>{v.job.id=OTHER;}],
  ["nested job kind",v=>{v.job.kind="replay";}],
  ["unknown job state",v=>{v.job.state="stopped";}],
  ["schema boolean",v=>{v.schema_version=true;}],
  ["string permission",v=>{v.can_request_stop="true";}],
  ["numeric permission",v=>{v.can_request_stop=1;}],
  ["missing permission",v=>{delete v.can_request_stop;}],
  ["queued permission",v=>{v.job.state="queued";}],
  ["finished permission",v=>{v.job.state="finished";v.job.outcome="completed";}],
  ["unknown request state",v=>{v.request_state="accepted";}],
  ["unknown stop state",v=>{v.stop_state="complete";}],
  ["absent request with document",v=>{v.request=command();}],
  ["absent request with hash",v=>{v.request_sha256=HASH;}],
]) {
  await check("malformed " + name + " cannot enable a stop POST",async()=>{
    const h=harness(),value=absent();mutate(value);await h.ready(value);
    disabled(h);noStopped(h);await h.fire("offline-run-stop-request");assert.equal(h.posts().length,0);
    assert.equal(h.state().read,true);
  });
}
for(const [name,mutate] of [
  ["record request job",v=>{v.request.job_id=OTHER;}],
  ["record request attempt",v=>{v.request.attempt_id=OTHER;}],
  ["record request kind",v=>{v.request.kind="other-command";}],
  ["record request missing boundary",v=>{delete v.request.boundary_sequence;}],
  ["record request noninteger boundary",v=>{v.request.boundary_sequence=true;}],
  ["record request inconsistent clock",v=>{v.request.timestamp_ms=51;}],
  ["record request missing document",v=>{v.request=null;}],
  ["record request missing raw hash",v=>{v.request_sha256=null;}],
  ["record request malformed raw hash",v=>{v.request_sha256="z".repeat(64);}],
  ["record request array-coerced raw hash",v=>{v.request_sha256=[HASH];}],
  ["finished status without final outcome",v=>{v.job.outcome=null;}],
  ["finished status with natural outcome",v=>{v.job.outcome="completed";}],
  ["finished status while still running",v=>{v.job.state="running";}],
  ["stopped with request absent",v=>{v.request_state="absent";v.request=null;v.request_sha256=null;}],
]) {
  await check("malformed " + name + " cannot claim sealed stopped success",async()=>{
    const h=harness(),value=stopped();mutate(value);await h.ready(value,value.job);
    disabled(h);noStopped(h);assert.equal(h.posts().length,0);
  });
}

await check("explicit click posts only the bound ID and duplicate concurrent clicks send once",async()=>{
  const h=harness();await h.ready();await h.fire("offline-run-stop-request");
  assert.match(h.state().status,/正在请求停止/);disabled(h);
  await h.fire("offline-run-stop-request");await h.fire("offline-run-stop-request");fixedPosts(h,J);
  await h.reply(h.last("jobs/"+J+"/stop","POST"),requested(),202);
  noStopped(h);assert.match(h.state().status,/尚未确认任务已经停止/);disabled(h);
  await h.refresh(requested());fixedPosts(h,J);noStopped(h);
  await h.read(stopped());assert.match(h.state().status,/^离线任务已停止，/);disabled(h);fixedPosts(h,J);
});
await check("recorded request is pending and never conflated with a sealed result",async()=>{
  const h=harness();await h.ready(requested());noStopped(h);disabled(h);
  assert.match(h.state().status,/停止请求已保存/);assert.match(h.state().status,/尚未确认/);
  await h.fire("offline-run-stop-request");assert.equal(h.posts().length,0);
});
await check("permission false remains false even on an otherwise eligible running job",async()=>{
  const h=harness();await h.ready(absent(J,{can_request_stop:false}));disabled(h);
  await h.fire("offline-run-stop-request");assert.equal(h.posts().length,0);noStopped(h);
});
await check("natural terminal with no request remains natural and offers no new stop",async()=>{
  for(const outcome of ["completed","failed","stopped"]) {
    const h=harness(),value=absent(J,{can_request_stop:false,job:job(J,{state:"finished",outcome})});
    await h.ready(value,value.job);assert.equal(h.state().panel,false);disabled(h);noStopped(h);
    await h.fire("offline-run-stop-request");assert.equal(h.posts().length,0);
  }
});
await check("partial, unavailable, error and interrupted records never fabricate stopped success",async()=>{
  for(const value of [
    absent(J,{can_request_stop:false,request_state:"unavailable"}),
    requested(J,{request_state:"incomplete",stop_state:"unconfirmed"}),
    requested(J,{request_state:"incomplete",request:null,request_sha256:null,stop_state:"error",job:job(J,{state:"error",error:"fsync failed"})}),
    requested(J,{request_state:"incomplete",stop_state:"interrupted",job:job(J,{state:"interrupted"})}),
    requested(J,{stop_state:"error",job:job(J,{state:"error",error:"following frame failed"})}),
    requested(J,{stop_state:"unconfirmed",job:job(J,{state:"finished",outcome:"completed"})}),
  ]) {
    const h=harness();await h.ready(value,value.job);disabled(h);noStopped(h);
    assert.equal(h.state().read,true);await h.fire("offline-run-stop-request");assert.equal(h.posts().length,0);
  }
});

for(const failure of ["lost response","malformed JSON","wrong exact ID","HTTP 503"]) {
  await check(failure + " recovers through GET only; another POST requires a fresh explicit click",async()=>{
    const h=harness();await h.ready();await h.fire("offline-run-stop-request");const post=h.last("jobs/"+J+"/stop","POST");
    if(failure==="lost response")await h.reject(post);
    if(failure==="malformed JSON")await h.reply(post,"{",200,{raw:true});
    if(failure==="wrong exact ID")await h.reply(post,requested(OTHER),202);
    if(failure==="HTTP 503")await h.reply(post,{detail:"original persistence failed"},503);
    fixedPosts(h,J);noStopped(h);assert.match(h.state().status,/结果尚未确认/);disabled(h);
    await h.refresh(absent());fixedPosts(h,J);
    assert.equal(h.state().disabled,false);assert.match(h.state().label,/再次请求停止同一任务/);
    await h.read(absent());fixedPosts(h,J);
    const reenter=h.ui.enter();await h.reply(h.last("jobs/"+J+"/stop"),absent());await reenter;
    fixedPosts(h,J);
  });
}

await check("explicit retry after a lost response reuses the same path and never starts another job",async()=>{
  const h=harness();await h.ready();await h.fire("offline-run-stop-request");await h.reject(h.last("jobs/"+J+"/stop","POST"));
  await h.refresh(absent());fixedPosts(h,J);
  await h.fire("offline-run-stop-request");fixedPosts(h,J,2);disabled(h);
  await h.reply(h.last("jobs/"+J+"/stop","POST"),requested(),200);await h.refresh(requested());fixedPosts(h,J,2);
});
await check("lost POST found by a later GET cannot be retried or mislabelled as still uncertain",async()=>{
  const h=harness();await h.ready();await h.fire("offline-run-stop-request");await h.reject(h.last("jobs/"+J+"/stop","POST"));
  await h.refresh(requested());fixedPosts(h,J);noStopped(h);disabled(h);
  assert.match(h.state().status,/停止请求已保存/);assert.doesNotMatch(h.state().status,/结果尚未确认/);
  await h.fire("offline-run-stop-request");fixedPosts(h,J);
});
await check("malformed or failed read revokes a previously granted stop permission",async()=>{
  for(const failure of ["JSON","HTTP","binding"]) {
    const h=harness();await h.ready();await h.fire("offline-run-stop-read");const read=h.last("jobs/"+J+"/stop");
    if(failure==="JSON")await h.reply(read,"[",200,{raw:true});
    if(failure==="HTTP")await h.reply(read,{detail:"read failed"},503);
    if(failure==="binding")await h.reply(read,absent(OTHER));
    disabled(h);noStopped(h);await h.fire("offline-run-stop-request");assert.equal(h.posts().length,0);
  }
});
await check("newer GET wins over a late older GET for the same selected job",async()=>{
  const h=harness();await h.ready();await h.fire("offline-run-stop-read");const older=h.last("jobs/"+J+"/stop");
  await h.fire("offline-run-stop-read");const newer=h.last("jobs/"+J+"/stop");assert.notEqual(older,newer);
  await h.reply(newer,stopped());const stable=h.state();await h.reply(older,absent());
  assert.deepEqual(h.state(),stable);disabled(h);assert.equal(h.posts().length,0);
});
await check("a pre-POST GET cannot undo a newer recorded POST",async()=>{
  const h=harness();await h.ready();await h.fire("offline-run-stop-read");const old=h.last("jobs/"+J+"/stop");
  await h.fire("offline-run-stop-request");await h.reply(h.last("jobs/"+J+"/stop","POST"),requested(),202);
  await h.refresh(requested());const stable=h.state();await h.reply(old,absent());assert.deepEqual(h.state(),stable);fixedPosts(h,J);
});
await check("a newer sealed GET during a pending POST remains authoritative when the older POST arrives",async()=>{
  const h=harness();await h.ready();await h.fire("offline-run-stop-request");const older=h.last("jobs/"+J+"/stop","POST");
  await h.fire("offline-run-stop-read");await h.reply(h.last("jobs/"+J+"/stop"),stopped());
  assert.match(h.state().status,/^离线任务已停止，/);
  await h.reply(older,requested(),202);assert.match(h.state().status,/^离线任务已停止，/);fixedPosts(h,J);
});
await check("switching jobs rejects an older detail and its implicit stop inspection",async()=>{
  const h=harness();const oldChoice=h.choose(J),old=h.last("jobs/"+J);
  const newChoice=h.choose(OTHER);await h.completeSelection(OTHER,absent(OTHER));await newChoice;const stable=h.state();
  await h.reply(old,job());await oldChoice;assert.deepEqual(h.state(),stable);
  assert.equal(h.requests.filter(r=>r.path==="/api/jobs/"+J+"/stop").length,0);
});
await check("late GET from another job cannot change the current selection or permission",async()=>{
  const h=harness();await h.ready();await h.fire("offline-run-stop-read");const old=h.last("jobs/"+J+"/stop");
  const choice=h.choose(OTHER);await h.completeSelection(OTHER,absent(OTHER));await choice;const stable=h.state();
  await h.reply(old,stopped());assert.deepEqual(h.state(),stable);assert.equal(h.posts().length,0);
});
for(const outcome of ["success","failure","malformed"]) {
  await check("late POST " + outcome + " from another job cannot pollute or refresh the current job",async()=>{
    const h=harness();await h.ready();await h.fire("offline-run-stop-request");const old=h.last("jobs/"+J+"/stop","POST");
    const choice=h.choose(OTHER);await h.completeSelection(OTHER,absent(OTHER));await choice;const stable=h.state(),count=h.requests.length;
    if(outcome==="success")await h.reply(old,requested(),202);
    if(outcome==="failure")await h.reject(old);
    if(outcome==="malformed")await h.reply(old,requested(OTHER),202);
    assert.deepEqual(h.state(),stable);assert.equal(h.requests.length,count);fixedPosts(h,J);
  });
}
await check("leaving the runs page suppresses delayed GET and POST effects and implicit writes",async()=>{
  const h=harness();await h.ready();await h.fire("offline-run-stop-read");const oldGet=h.last("jobs/"+J+"/stop");
  await h.fire("offline-run-stop-request");const oldPost=h.last("jobs/"+J+"/stop","POST");
  await h.navigate("content");const stable=h.state(),count=h.requests.length;
  await h.reply(oldGet,stopped());await h.reply(oldPost,requested(),202);
  assert.deepEqual(h.state(),stable);assert.equal(h.requests.length,count);assert.equal(h.state().panel,false);fixedPosts(h,J);
});
await check("returning to the same page and ID rejects a pre-leave GET by its generation",async()=>{
  const h=harness();await h.ready();await h.fire("offline-run-stop-read");const old=h.last("jobs/"+J+"/stop");
  await h.navigate("content");await h.navigate("runs");const fresh=h.last("jobs/"+J+"/stop");assert.notEqual(old,fresh);
  await h.reply(fresh,stopped());const stable=h.state();await h.reply(old,absent());
  assert.deepEqual(h.state(),stable);assert.equal(h.posts().length,0);
});
for(const outcome of ["success","failure"]) {
  await check("returning to the same job preserves fresh sealed GET against old POST " + outcome,async()=>{
    const h=harness();await h.ready();await h.fire("offline-run-stop-request");const old=h.last("jobs/"+J+"/stop","POST");
    const other=h.choose(OTHER);await h.completeSelection(OTHER,absent(OTHER));await other;
    const back=h.choose(J);await h.completeSelection(J,stopped(),stopped().job);await back;
    assert.match(h.state().status,/^离线任务已停止，/);
    const stable=h.state(),count=h.requests.length;
    if(outcome==="success")await h.reply(old,requested(),202);else await h.reject(old);
    assert.deepEqual(h.state(),stable);assert.equal(h.requests.length,count);fixedPosts(h,J);
  });
}
await check("pending POST retained across a page return still blocks duplicate explicit clicks",async()=>{
  const h=harness();await h.ready();await h.fire("offline-run-stop-request");const old=h.last("jobs/"+J+"/stop","POST");
  await h.navigate("content");await h.navigate("runs");await h.reply(h.last("jobs/"+J+"/stop"),absent());
  disabled(h);await h.fire("offline-run-stop-request");fixedPosts(h,J);
  await h.reject(old);fixedPosts(h,J);noStopped(h);assert.match(h.state().label,/再次请求停止同一任务/);
  await h.fire("offline-run-stop-read");await h.reply(h.last("jobs/"+J+"/stop"),absent());fixedPosts(h,J);
});

const failed=checks.filter(value=>value.status!=="passed");
console.log(JSON.stringify({scope:"authored_dom_and_http_for_complete_shipped_offline_run_stop_javascript",
  passed:failed.length===0,checks,passed_checks:checks.length-failed.length,failed_checks:failed.length,
  source_sha256:sourceSha256,module_executed_whole:true,production_transport_and_selection_executed:true,
  simulator_execution:false,native_execution:false,real_browser_execution:false,ready_for_user_acceptance:false},null,2));
if(failed.length)process.exitCode=1;
