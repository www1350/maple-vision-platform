// Authored DOM/HTTP causality checks for the complete shipped task-start UI.
// These do not claim a real browser, native input, task execution or user acceptance.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createHash} from "node:crypto";
import vm from "node:vm";

const root = process.argv[2] || ".";
const paths = {
  module:"src/maple_vision/resources/workbench/task-start-preview.js",
  app:"src/maple_vision/resources/workbench/app.js",
  html:"src/maple_vision/resources/workbench/index.html",
};
const source = readFileSync(root + "/" + paths.module,"utf8");
const app = readFileSync(root + "/" + paths.app,"utf8");
const markup = readFileSync(root + "/" + paths.html,"utf8");
const digest = value => createHash("sha256").update(value).digest("hex");
const sourceSha256 = Object.fromEntries(Object.entries(paths).map(([name,path]) =>
  [path,digest({module:source,app,html:markup}[name])]));
function between(text,start,end) {
  const from=text.indexOf(start),to=text.indexOf(end,from + start.length);
  assert.ok(from>=0 && to>from,"Required production integration not found: "+start);
  return text.slice(from,to);
}
// Use the real transport, role parser and form routing as well as the new module.
const helpers = app.slice(0,app.indexOf("let catalog =")) +
  between(app,"async function api(","function options(") +
  between(app,"function keyConfirmationId(","function downloadJson(");
const formRouting = between(app,'bind("run-form","submit",','bind("cancel-job","click",');
assert.match(markup,/<script src="\/static\/task-start-preview\.js" defer><\/script>/);
const plain = value => JSON.parse(JSON.stringify(value));
const R = "1".repeat(32), J = "2".repeat(32), OTHER = "3".repeat(32), H = "4".repeat(64);
const ROLE = "开发样例 / 人工角色";
const config = (changes={}) => ({kind:"run",job:"assassin",map_id:"builtin",model:"pixel",
  mission:"standard",seed:0,max_steps:1500,fault:"none",...changes});
const confirmation = (role=ROLE,key="J") => ({
  schema_version:1,kind:"user_confirmed_input_binding_profile",scope:"manual_visible_comparison_only",
  profile:{schema_version:1,profile_id:role,bindings:[{skill:"lucky_seven",key}]},
  profile_sha256:"5".repeat(64),receipt_sha256:"6".repeat(64),
  comparison_source:"live_window_manual_comparison",source_image:null,
  confirmation:{user_confirmed:true},recognition:{method:"manual_visible_comparison",automatic_skill_recognition:false},
});
const previewValue = (body={config:config(),role_label:null},changes={}) => {
  const c=body.config;
  return {schema_version:1,kind:"run",
    selection:{job:c.job,map_id:c.map_id,model:c.model,mission:c.mission},
    class_definition:{kind:"builtin",id:c.job,version:null,
      definition:{id:c.job,skills:{lucky_seven:{label:"双飞斩"}}},content_sha256:"7".repeat(64)},
    map_definition:{kind:"builtin",id:c.map_id,version:null,entry_map:"map_one",
      definition:{maps:[{id:"map_one"},{id:"map_two"}]},content_sha256:"8".repeat(64)},
    mission:{id:c.mission,schema_version:1,conditional:false,entry_map:"map_one",
      stages:[{map_id:"map_one",phases:["fight","collect","talk"],navigation:null,transitions:[]}],content_sha256:"9".repeat(64)},
    parameters:{seed:c.seed,max_steps:c.max_steps,fault:c.fault,model:c.model,
      model_file_qualification:"not_checked",wall_clock_duration:null},
    input:{role_label:body.role_label,profile:c.input_profile || null,confirmation:c.input_confirmation || null,
      receipt_sha256:c.input_confirmation?.receipt_sha256 || null},
    initial_state:{scope:"static_synthetic_fixture",map_id:"map_one",x:18,y:null,hp:100,mp:null,ammo:null,current_game_resources:"not_read"},
    end_conditions:["mission_complete","step_budget_exhausted","supervisor_terminated","execution_error"],
    cancellation:{queued:true,running:false},ready_for_user_acceptance:false,...changes};
};
const previewDTO = (body,changes={}) => ({schema_version:1,scope:"project_owned_synthetic_task_preview",
  ready:true,preview:previewValue(body),preview_sha256:H,problems:[],read_only:true,...changes});
const command = (changes={}) => ({request_id:R,expected_preview_sha256:H,config:config(),role_label:null,confirmed:true,...changes});
function record(cmd=command(),changes={}) {
  return {schema_version:1,scope:"project_owned_synthetic_start_history",request_id:cmd.request_id,
    created_at:"2026-12-10T02:00:00+00:00",command_sha256:"a".repeat(64),
    expected_preview_sha256:cmd.expected_preview_sha256,config:plain(cmd.config),role_label:cmd.role_label,
    record_state:"complete",
    result:{precheck:"accepted",dispatch:"accepted",code:"submitted",detail:"开始请求已保存并提交调度。",
      job_id:J,preview:previewValue({config:cmd.config,role_label:cmd.role_label}),preview_sha256:cmd.expected_preview_sha256},
    projection:{job_binding:"matched",job:{id:J,state:"queued",outcome:null,error:null}},
    problems:[],read_only:true,ready_for_user_acceptance:false,...changes};
}
function summary(value) {
  const result=plain(value);
  delete result.config;
  result.selection=value.config ? {job:value.config.job,map_id:value.config.map_id,mission:value.config.mission} : null;
  if(result.result)delete result.result.preview;
  return result;
}
function history(records=[],changes={}) {
  const complete=records.filter(row=>row.record_state==="complete").length;
  return {schema_version:1,scope:"project_owned_synthetic_start_history",
    inventory:{request_slots:records.length,known_requests:records.length,complete,
      incomplete:records.length-complete,unknown_entries:0,total_bytes:records.length*1024},
    records:records.map(summary),read_only:true,ready_for_user_acceptance:false,...changes};
}

function harness(view="runs") {
  const nodes=new Map(),requests=[],windowHandlers=new Map(),storage=new Map(),storageWrites=[],chosen=[],errors=[];
  let nextId=0,refreshes=0,chooseFailure=false,refreshFailure=false;
  class Element {
    constructor(tag="div") {
      this.tagName=tag.toLowerCase();this.children=[];this.handlers=new Map();this.attributes=new Map();
      this.dataset={};this.value="";this.disabled=false;this._text="";this._classes=new Set();
      this.classList={toggle:(name,force)=>{const yes=force ?? !this._classes.has(name);
        if(yes)this._classes.add(name);else this._classes.delete(name);return yes;},
        contains:name=>this._classes.has(name)};
    }
    set textContent(value){this._text=String(value);this.children=[];}
    get textContent(){return this._text+this.children.map(value=>typeof value==="string"?value:value.textContent).join("");}
    set innerHTML(value){throw new Error("Unsafe HTML insertion: "+value);}
    insertAdjacentHTML(_position,value){throw new Error("Unsafe HTML insertion: "+value);}
    set className(value){this._classes=new Set(String(value).split(/\s+/).filter(Boolean));}
    get className(){return [...this._classes].join(" ");}
    append(...values){this.children.push(...values);}
    replaceChildren(...values){this._text="";this.children=[...values];}
    addEventListener(type,handler){this.handlers.set(type,[...(this.handlers.get(type)||[]),handler]);}
    setAttribute(name,value){this.attributes.set(name,String(value));}
    getAttribute(name){return this.attributes.get(name)??null;}
    removeAttribute(name){this.attributes.delete(name);}
  }
  for(const match of markup.matchAll(/<([a-z][a-z0-9-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) {
    assert.equal(nodes.has(match[3]),false,"Duplicate production DOM id: "+match[3]);
    const element=new Element(match[1]);
    element.id=match[3];element.disabled=/\bdisabled\b/.test(match[2]);
    element.className=/\bclass="([^"]*)"/.exec(match[2])?.[1]||"";
    element.value=/\bvalue="([^"]*)"/.exec(match[2])?.[1]||"";
    nodes.set(match[3],element);
  }
  const el=id=>{assert.ok(nodes.has(id),"Missing production DOM id: "+id);return nodes.get(id);};
  Object.entries({"run-kind":"run","class-select":"assassin","map-select":"builtin",
    "mission-select":"standard","model-select":"pixel","seed":"0","max-steps":"1500","fault-select":"none",
    "run-profile":"","source-select":"saved-source"}).forEach(([id,value])=>{el(id).value=value;});
  const window={addEventListener(type,handler){windowHandlers.set(type,[...(windowHandlers.get(type)||[]),handler]);}};
  const context=vm.createContext({
    document:{getElementById:id=>nodes.get(id)||null,createElement:tag=>new Element(tag)},
    window,catalog:{classes:{assassin:{version:"1",skills:[]}},maps:{builtin:["map_one","map_two"]},
      models:["pixel"],missions:{standard:{}},workspace_maps:{entries:[]}},
    activeView:view,crypto:{randomUUID:()=> (++nextId).toString(16).padStart(32,"0")},
    localStorage:{getItem:key=>storage.get(key)??null,setItem(key,value){storage.set(key,String(value));storageWrites.push({key,value});},
      removeItem(key){storage.delete(key);storageWrites.push({key,removed:true});}},
    fetch(path,options={}){return new Promise((resolve,reject)=>requests.push({path,options,resolve,reject}));},
    async chooseJob(identity){chosen.push(identity);if(chooseFailure)throw new Error("authored detail read failed");},
    async refresh(){refreshes++;if(refreshFailure)throw new Error("authored catalog read failed");},
    setupForm(){window.MapleTaskStartPreview?.syncForm();},
  });
  vm.runInContext(helpers,context,{filename:"shipped-app-transport-and-role-helpers.js"});
  vm.runInContext(source,context,{filename:"shipped-task-start-preview.js"});
  vm.runInContext(formRouting,context,{filename:"shipped-run-form-routing.js"});
  async function settle(){for(let i=0;i<24;i++)await Promise.resolve();}
  function event(type,value={}){for(const handler of windowHandlers.get(type)||[])handler(value);}
  function fireElement(element,type="click",value={}) {
    return Promise.all((element.handlers.get(type)||[]).map(handler=>handler({preventDefault(){},...value})));
  }
  function fire(id,type="click",value={}){return fireElement(el(id),type,value);}
  const last=(path,method)=>[...requests].reverse().find(r=>r.path==="/api/"+path&&(!method||(r.options.method||"GET")===method));
  async function reply(request,value,status=200) {
    assert.ok(request,"Expected actual UI request");assert.ok(!request.answered,"Response delivered twice");
    request.answered=true;request.resolve(new Response(JSON.stringify(value),{status,headers:{"Content-Type":"application/json"}}));await settle();
  }
  async function reject(request,error=new Error("authored response loss")) {
    assert.ok(request);request.answered=true;request.reject(error);await settle();
  }
  async function boot(rows=[]) {if(view==="runs")await reply(last("task-starts","GET"),history(rows));}
  async function submit(){await fire("run-form","submit");await settle();return last("task-preview","POST");}
  async function ready(changes={}) {
    const request=await submit();assert.ok(request);
    await reply(request,previewDTO(JSON.parse(request.options.body),changes));
    return request;
  }
  async function edit(id,value,type="input") {
    el(id).value=value;
    await fire(id,type);
    await fire("run-form",type,{target:el(id)});
    await settle();
  }
  function role(role=ROLE,key="J") {
    el("run-profile").value=role;
    storage.set("maple.keybindings.v1."+role,"lucky_seven = "+key);
    storage.set("maple.keyconfirmation.v1."+role,JSON.stringify(confirmation(role,key)));
  }
  function storageEvent(key) {event("storage",{key,storageArea:context.localStorage});}
  function navigate(next) {
    if(context.activeView==="runs"&&next!=="runs")window.MapleTaskStartPreview.leave();
    context.activeView=next;
    if(next==="runs")window.MapleTaskStartPreview.enter();
  }
  async function acceptStart(value) {
    const post=last("task-starts","POST");const cmd=JSON.parse(post.options.body);
    const response=value || record(cmd);await reply(post,response,201);
    const next=last("task-starts","GET");if(next&&!next.answered)await reply(next,history([response]));
    await settle();return response;
  }
  function descendants(element) {
    return [element,...element.children.filter(value=>typeof value!=="string").flatMap(descendants)];
  }
  return {nodes,el,requests,storage,storageWrites,chosen,errors,context,window,ui:window.MapleTaskStartPreview,
    settle,event,fire,fireElement,last,reply,reject,boot,submit,ready,edit,role,storageEvent,navigate,acceptStart,descendants,
    posts:()=>requests.filter(r=>r.options.method==="POST"),
    startPosts:()=>requests.filter(r=>r.path==="/api/task-starts"&&r.options.method==="POST"),
    setChooseFailure(value){chooseFailure=value;},setRefreshFailure(value){refreshFailure=value;},
    refreshCount:()=>refreshes,allocatedIds:()=>nextId};
}

const checks=[];
async function check(name,body) {
  try {await body();checks.push({name,status:"passed"});}
  catch(error){checks.push({name,status:"failed",error:String(error),stack:error.stack});}
}
function confirmDisabled(h){assert.equal(h.el("task-start-confirm").disabled,true);}
function commandFor(h){return JSON.parse(h.last("task-starts","POST").options.body);}
async function fixedRead(h,value,status=200) {
  const read=h.last("task-starts/"+value.request_id,"GET");await h.reply(read,value,status);
  const list=h.last("task-starts","GET");if(list&&!list.answered)await h.reply(list,history([value]));await h.settle();
}
async function lostStart(h) {
  await h.boot();await h.ready();
  const pending=h.fire("task-start-confirm");await h.settle();
  const cmd=commandFor(h);await h.reject(h.last("task-starts","POST"));await pending;
  assert.match(h.el("task-preview-status").textContent,/开始结果不确定/);
  return cmd;
}
function originalStartOnly(h,cmd) {
  assert.equal(h.startPosts().length,1);assert.equal(h.allocatedIds(),1);
  assert.deepEqual(commandFor(h),cmd);assert.deepEqual(h.chosen,[]);
  const queries=h.requests.filter(r=>r.path.startsWith("/api/task-starts/"));
  assert.ok(queries.length>0);
  assert.ok(queries.every(r=>r.path==="/api/task-starts/"+cmd.request_id && (r.options.method||"GET")==="GET"));
}

await check("initial history read and historical details grant no new start authority",async()=>{
  const old=record(),h=harness();await h.boot([old]);confirmDisabled(h);
  assert.equal(h.posts().length,0);assert.equal(h.allocatedIds(),0);
  const button=h.descendants(h.el("task-start-list")).find(n=>n.tagName==="button");
  const opened=h.fireElement(button);await h.reply(h.last("task-starts/"+R,"GET"),old);await opened;
  confirmDisabled(h);assert.equal(h.startPosts().length,0);assert.equal(h.storageWrites.length,0);
  const link=h.descendants(h.el("task-start-detail-content")).find(n=>n.tagName==="button");
  await h.fireElement(link);assert.deepEqual(h.chosen,[J]);assert.equal(h.posts().length,0);
});
await check("real run-form submit previews without /jobs, start POST or allocated execution identity",async()=>{
  const h=harness();await h.boot();await h.ready();
  assert.equal(h.posts().length,1);assert.equal(h.posts()[0].path,"/api/task-preview");
  assert.deepEqual(JSON.parse(h.posts()[0].options.body),{config:config(),role_label:null});
  assert.equal(h.allocatedIds(),0);assert.equal(h.el("task-start-confirm").disabled,false);
  assert.match(h.el("task-preview-content").textContent,/当前游戏资源未读取/);
  assert.match(h.el("task-preview-content").textContent,/未估算；步数不等于实际时长/);
  assert.match(h.el("task-preview-content").textContent,/不支持运行中手动取消/);
});
await check("old derived-operation form keeps its /jobs request and never gains a run confirmation",async()=>{
  const h=harness();await h.boot();h.el("run-kind").value="replay";
  await h.fire("run-form","submit");await h.settle();
  const post=h.last("jobs","POST");assert.deepEqual(JSON.parse(post.options.body),{kind:"replay",source:"saved-source"});
  await h.reply(post,{id:J});assert.deepEqual(h.chosen,[J]);assert.equal(h.last("task-preview","POST"),undefined);
});
await check("new running-stop capability is explained while an old false preview keeps its original meaning",async()=>{
  const h=harness();await h.boot();
  const value=previewValue({config:config(),role_label:null},{cancellation:{queued:true,running:true},
    end_conditions:["mission_complete","step_budget_exhausted","supervisor_terminated","operator_stop","execution_error"]});
  await h.ready({preview:value});
  assert.match(h.el("task-preview-content").textContent,/运行中可在执行证据中请求停止/);
  assert.match(h.el("task-preview-content").textContent,/明确请求停止/);
  assert.match(h.el("task-preview-content").textContent,/保存记录后才显示已停止/);
  assert.doesNotMatch(h.el("task-preview-content").textContent,/不支持运行中手动取消/);
  assert.equal(h.startPosts().length,0);assert.equal(h.allocatedIds(),0);
  assert.equal(h.posts().filter(r=>r.path.endsWith("/stop")).length,0);
  const old=harness();await old.boot();await old.ready();
  assert.match(old.el("task-preview-content").textContent,/不支持运行中手动取消/);
  assert.doesNotMatch(old.el("task-preview-content").textContent,/运行中可在执行证据中请求停止/);
});
await check("each actual run field invalidates a displayed preview",async()=>{
  for(const [id,value] of Object.entries({"class-select":"cleric","map-select":"changed-map","mission-select":"branch",
    "model-select":"model-2","seed":"7","max-steps":"300","fault-select":"stuck","run-profile":"another-role","run-kind":"replay"})) {
    const h=harness();await h.boot();await h.ready();await h.edit(id,value,"change");
    confirmDisabled(h);await h.fire("task-start-confirm");assert.equal(h.startPosts().length,0,id);
  }
});
await check("a pending preview cannot survive an edit or an edit-then-restore sequence",async()=>{
  const h=harness();await h.boot();const request=await h.submit();
  await h.edit("seed","9");await h.edit("seed","0");
  await h.reply(request,previewDTO(JSON.parse(request.options.body)));confirmDisabled(h);
  assert.equal(h.startPosts().length,0);
});
await check("a newer preview stays selected when the superseded response arrives last",async()=>{
  const h=harness();await h.boot();const old=await h.submit();await h.edit("seed","9");
  const recent=await h.submit(),recentHash="b".repeat(64);
  await h.reply(recent,previewDTO(JSON.parse(recent.options.body),{preview_sha256:recentHash}));
  await h.reply(old,previewDTO(JSON.parse(old.options.body)));
  const started=h.fire("task-start-confirm");await h.settle();
  assert.equal(commandFor(h).config.seed,9);assert.equal(commandFor(h).expected_preview_sha256,recentHash);
  await h.acceptStart();await started;
});
await check("observed local confirmation A-to-B-to-A invalidates an in-flight preview",async()=>{
  const h=harness();await h.boot();h.role();const request=await h.submit();
  const key="maple.keyconfirmation.v1."+ROLE,original=h.storage.get(key);
  h.storage.set(key,JSON.stringify(confirmation(ROLE,"K")));h.storageEvent(key);
  h.storage.set(key,original);h.storageEvent(key);
  await h.reply(request,previewDTO(JSON.parse(request.options.body)));confirmDisabled(h);
  await h.fire("task-start-confirm");assert.equal(h.startPosts().length,0);
});
await check("silent current-tab key confirmation replacement is caught by sync and by explicit start",async()=>{
  for(const sync of [true,false]) {
    const h=harness();await h.boot();h.role();await h.ready();
    h.storage.set("maple.keyconfirmation.v1."+ROLE,JSON.stringify(confirmation(ROLE,"K")));
    if(sync)h.ui.syncForm();
    await h.fire("task-start-confirm");confirmDisabled(h);assert.equal(h.startPosts().length,0);
  }
});
await check("unrelated role storage does not revoke an otherwise unchanged preview",async()=>{
  const h=harness();await h.boot();h.role();await h.ready();
  h.storage.set("maple.keyconfirmation.v1.other","changed");h.storageEvent("maple.keyconfirmation.v1.other");
  assert.equal(h.el("task-start-confirm").disabled,false);
});
await check("clearing storage invalidates confirmation and a missing role is reported without a request",async()=>{
  const h=harness();await h.boot();h.role();await h.ready();h.storage.clear();h.storageEvent(null);confirmDisabled(h);
  const before=h.posts().length;await h.submit();assert.equal(h.posts().length,before);
  assert.match(h.el("task-preview-problems").textContent,/请先|缺少|确认/);
});
await check("catalog change invalidates both displayed and pending task semantics",async()=>{
  for(const ready of [true,false]) {
    const h=harness();await h.boot();const request=ready ? await h.ready() : await h.submit();
    h.context.catalog.maps.builtin.push("changed-map");h.ui.invalidate("内容目录已更新，请重新预览任务。");
    if(!ready)await h.reply(request,previewDTO(JSON.parse(request.options.body)));
    confirmDisabled(h);await h.fire("task-start-confirm");assert.equal(h.startPosts().length,0);
  }
});
await check("leaving and returning rejects a late preview and never restores start approval",async()=>{
  const h=harness();await h.boot();const request=await h.submit();h.navigate("keys");h.navigate("runs");
  await h.reply(request,previewDTO(JSON.parse(request.options.body)));confirmDisabled(h);
  await h.ready();h.event("pagehide");confirmDisabled(h);assert.equal(h.startPosts().length,0);
});
await check("blocked server preview remains a read without a start record",async()=>{
  const h=harness();await h.boot();const request=await h.submit();
  await h.reply(request,{schema_version:1,scope:"project_owned_synthetic_task_preview",ready:false,preview:null,
    preview_sha256:null,problems:[{code:"invalid_config",detail:"地图已变化 <img src=x onerror=fail>"}],read_only:true});
  confirmDisabled(h);assert.match(h.el("task-preview-problems").textContent,/<img src=x onerror=fail>/);
  assert.equal(h.startPosts().length,0);assert.equal(h.allocatedIds(),0);
});
await check("unknown readiness types cannot make an invalid preview confirmable",async()=>{
  for(const ready of ["false","true",0,1,null,{},[]]) {
    const h=harness();await h.boot();const request=await h.submit();
    await h.reply(request,previewDTO(JSON.parse(request.options.body),{ready}));confirmDisabled(h);
  }
});
await check("double explicit start emits one immutable command and displays its matching job",async()=>{
  const h=harness();await h.boot();await h.ready();
  const first=h.fire("task-start-confirm"),second=h.fire("task-start-confirm");await h.settle();
  assert.equal(h.startPosts().length,1);assert.equal(h.allocatedIds(),1);
  const cmd=commandFor(h);
  assert.deepEqual(Object.keys(cmd).sort(),["request_id","expected_preview_sha256","config","role_label","confirmed"].sort());
  assert.equal(cmd.confirmed,true);assert.equal(cmd.expected_preview_sha256,H);
  await h.acceptStart();await Promise.all([first,second]);assert.deepEqual(h.chosen,[J]);
  confirmDisabled(h);assert.equal(h.storageWrites.length,0);
});
await check("editing while a submitted request is pending cannot change its command or auto-select its job",async()=>{
  const h=harness();await h.boot();await h.ready();const pending=h.fire("task-start-confirm");await h.settle();
  const request=h.last("task-starts","POST"),bytes=request.options.body;
  await h.edit("seed","12");await h.acceptStart();await pending;
  assert.equal(request.options.body,bytes);assert.equal(JSON.parse(bytes).config.seed,0);
  assert.equal(h.el("seed").value,"12");assert.deepEqual(h.chosen,[]);confirmDisabled(h);
});
await check("an accepted response arriving after page exit cannot restore approval or navigate",async()=>{
  const h=harness();await h.boot();await h.ready();const pending=h.fire("task-start-confirm");await h.settle();
  const request=h.last("task-starts","POST"),cmd=commandFor(h);h.navigate("keys");
  await h.reply(request,record(cmd),201);await pending;assert.deepEqual(h.chosen,[]);confirmDisabled(h);
  h.navigate("runs");confirmDisabled(h);assert.equal(h.startPosts().length,1);
});
await check("a lost start response is coordinated only by the original request GET, including 404",async()=>{
  const h=harness();await h.boot();await h.ready();const pending=h.fire("task-start-confirm");await h.settle();
  const post=h.last("task-starts","POST"),cmd=commandFor(h);await h.reject(post);await pending;
  assert.equal(h.startPosts().length,1);assert.equal(h.el("task-start-reconcile").classList.contains("hidden"),false);
  await h.fire("task-start-confirm");assert.equal(h.startPosts().length,1);
  const first=h.fire("task-start-reconcile");await h.settle();
  await h.reply(h.last("task-starts/"+cmd.request_id,"GET"),{detail:"not found"},404);await first;
  assert.equal(h.startPosts().length,1);assert.match(h.el("task-start-status").textContent,/未重新提交/);
  assert.equal(h.el("task-start-reconcile").classList.contains("hidden"),false);
  assert.match(h.el("task-preview-status").textContent,/开始结果不确定/);
  const next=h.fire("task-start-reconcile");await h.settle();await fixedRead(h,record(cmd));await next;
  assert.deepEqual(h.chosen,[]);confirmDisabled(h);assert.equal(h.startPosts().length,1);
  assert.match(h.el("task-preview-status").textContent,/已读取原开始请求.*已提交调度/);
  assert.ok(h.el("task-preview-status").textContent.includes(cmd.request_id.slice(0,8)));
  assert.doesNotMatch(h.el("task-preview-status").textContent,/开始结果不确定/);
  originalStartOnly(h,cmd);
});
await check("recovered refused, incomplete and unknown records keep their original outcome in the notice",async()=>{
  for(const kind of ["refused","incomplete","unknown"]) {
    const h=harness(),cmd=await lostStart(h);let value=record(cmd),expected;
    if(kind==="refused") {
      value=record(cmd,{result:{precheck:"rejected",dispatch:"not_attempted",code:"capacity_reached",
        detail:"队列已满，开始记录已保存。",job_id:null,preview:null,preview_sha256:null},
        projection:{job_binding:"absent",job:null}});expected=/前置检查拒绝.*未发起调度/;
    } else if(kind==="incomplete") {
      value=record(cmd,{record_state:"incomplete",result:null,
        projection:{job_binding:"matched",job:{id:J,state:"interrupted",outcome:null,error:"shutdown"}}});
      expected=/保存未完成.*原结果不确定/;
    } else {
      value.result.dispatch="unknown";value.result.code="dispatch_unknown";
      value.result.detail="任务已留存，调度返回状态不确定。";value.projection.job.state="interrupted";
      expected=/调度结果不确定/;
    }
    const query=h.fire("task-start-reconcile");await h.settle();await fixedRead(h,value);await query;
    const notice=h.el("task-preview-status").textContent;
    assert.match(notice,/已读取原开始请求/);assert.match(notice,expected);
    assert.doesNotMatch(notice,/已提交调度/);assert.ok(notice.includes(cmd.request_id.slice(0,8)));
    assert.equal(h.el("task-start-reconcile").classList.contains("hidden"),true);
    originalStartOnly(h,cmd);confirmDisabled(h);
  }
});
await check("editing during an original-request query preserves the current notice even after edit then restore",async()=>{
  for(const restore of [false,true]) {
    const h=harness(),cmd=await lostStart(h);
    const query=h.fire("task-start-reconcile");await h.settle();
    await h.edit("seed","9");if(restore)await h.edit("seed","0");
    const notice=h.el("task-preview-status").textContent;assert.match(notice,/重新预览/);
    await fixedRead(h,record(cmd));await query;
    assert.equal(h.el("task-preview-status").textContent,notice);
    assert.equal(h.el("seed").value,restore?"0":"9");
    originalStartOnly(h,cmd);confirmDisabled(h);
  }
});
await check("leaving during an original-request query cannot replace the page notice or restore approval",async()=>{
  for(const returnBeforeReply of [false,true]) {
    const h=harness(),cmd=await lostStart(h);
    const query=h.fire("task-start-reconcile");await h.settle();h.navigate("keys");
    const notice=h.el("task-preview-status").textContent;assert.match(notice,/已离开.*重新预览/);
    if(returnBeforeReply)h.navigate("runs");
    await fixedRead(h,record(cmd));await query;
    assert.equal(h.el("task-preview-status").textContent,notice);
    if(!returnBeforeReply)h.navigate("runs");
    assert.equal(h.el("task-preview-status").textContent,notice);
    originalStartOnly(h,cmd);confirmDisabled(h);
  }
});
await check("an already prepared newer preview keeps its own content when the previous request is recovered",async()=>{
  for(const changeConfig of [false,true]) {
    const h=harness(),cmd=await lostStart(h);
    if(changeConfig)await h.edit("seed","9");await h.ready();
    const notice=h.el("task-preview-status").textContent,content=h.el("task-preview-content").textContent;
    const posts=h.posts().length;assert.match(notice,/请核对以下内容/);confirmDisabled(h);
    const query=h.fire("task-start-reconcile");await h.settle();await fixedRead(h,record(cmd));await query;
    assert.equal(h.el("task-preview-status").textContent,notice);
    assert.equal(h.el("task-preview-content").textContent,content);
    assert.equal(h.posts().length,posts);assert.equal(h.el("task-start-confirm").classList.contains("hidden"),false);
    originalStartOnly(h,cmd);
  }
});
await check("a newer preview still in flight is not replaced by the original-request recovery notice",async()=>{
  const h=harness(),cmd=await lostStart(h);await h.edit("seed","9");
  const preview=await h.submit(),notice=h.el("task-preview-status").textContent;
  assert.match(notice,/正在读取任务配置/);
  const query=h.fire("task-start-reconcile");await h.settle();await fixedRead(h,record(cmd));await query;
  assert.equal(h.el("task-preview-status").textContent,notice);confirmDisabled(h);
  await h.reply(preview,previewDTO(JSON.parse(preview.options.body)));
  assert.match(h.el("task-preview-status").textContent,/请核对以下内容/);
  assert.equal(JSON.parse(preview.options.body).config.seed,9);
  originalStartOnly(h,cmd);assert.equal(h.posts().length,3);
});
await check("incomplete history with an exactly matched job remains unknown and never retries dispatch",async()=>{
  const h=harness();await h.boot();await h.ready();const pending=h.fire("task-start-confirm");await h.settle();
  const value=record(commandFor(h),{record_state:"incomplete",result:null,
    projection:{job_binding:"matched",job:{id:J,state:"interrupted",outcome:null,error:"shutdown"}}});
  await h.acceptStart(value);await pending;assert.deepEqual(h.chosen,[]);
  assert.match(h.el("task-start-detail-status").textContent,/不确定/);assert.equal(h.startPosts().length,1);
  confirmDisabled(h);
});
await check("an actual precheck rejection retains the request and cannot claim a job",async()=>{
  const h=harness();await h.boot();await h.ready();const pending=h.fire("task-start-confirm");await h.settle();
  const value=record(commandFor(h),{result:{precheck:"rejected",dispatch:"not_attempted",code:"capacity_reached",
    detail:"队列已满，开始记录已保存。",job_id:null,preview:null,preview_sha256:null},
    projection:{job_binding:"absent",job:null}});
  await h.acceptStart(value);await pending;assert.deepEqual(h.chosen,[]);
  assert.match(h.el("task-start-detail-content").textContent,/未创建任务/);
  assert.match(h.el("task-start-detail-status").textContent,/前置检查拒绝/);
});
await check("wrong record ID, command or result/projection binding cannot redirect to another job",async()=>{
  for(const mutate of [
    value=>{value.request_id=OTHER;},
    value=>{value.expected_preview_sha256="b".repeat(64);},
    value=>{value.config.seed=77;},
    value=>{value.role_label="wrong role";},
    value=>{value.projection.job.id=OTHER;},
    value=>{value.result.preview_sha256="b".repeat(64);},
    value=>{value.projection.job_binding="mismatch";},
  ]) {
    const h=harness();await h.boot();await h.ready();const pending=h.fire("task-start-confirm");await h.settle();
    const value=record(commandFor(h));mutate(value);await h.reply(h.last("task-starts","POST"),value,201);await pending;
    assert.deepEqual(h.chosen,[]);confirmDisabled(h);assert.equal(h.startPosts().length,1);
    assert.equal(h.el("task-start-reconcile").classList.contains("hidden"),false);
  }
});
await check("received start records stay saved when only the follow-up detail or catalog read fails",async()=>{
  for(const stage of ["choose","refresh"]) {
    const h=harness();await h.boot();await h.ready();
    if(stage==="choose")h.setChooseFailure(true);else h.setRefreshFailure(true);
    const pending=h.fire("task-start-confirm");await h.settle();await h.acceptStart();await pending;
    assert.equal(h.startPosts().length,1);assert.equal(h.el("task-start-reconcile").classList.contains("hidden"),true);
    assert.match(h.el("task-start-status").textContent,/已保存/);
    assert.doesNotMatch(h.el("task-start-status").textContent,/尚未取得可核验/);
  }
});
await check("conditional missions, navigation and untrusted labels are displayed as text with explicit branch semantics",async()=>{
  const h=harness();await h.boot();const request=await h.submit(),body=JSON.parse(request.options.body);
  const data=previewDTO(body);data.preview.mission={id:"branch <img onerror=fail>",schema_version:3,conditional:true,
    entry_map:"fork",content_sha256:"c".repeat(64),stages:[
      {map_id:"fork",phases:["navigate"],navigation:{target_platform:"upper <svg onload=fail>",required_edge_kind:"ladder"},
        transitions:[{condition:"loot_visible",target_map:"left"},{condition:"<img onerror=fail>",target_map:"right"}]},
      {map_id:"left",phases:["talk"],navigation:null,transitions:[]},
      {map_id:"right",phases:["collect"],navigation:null,transitions:[]},
    ]};
  await h.reply(request,data);assert.equal(h.el("task-start-confirm").disabled,false);
  const text=h.el("task-preview-content").textContent;
  assert.match(text,/各分支不一定都会经过/);assert.match(text,/条件「观察到可拾取物」成立 → left/);
  assert.match(text,/条件「<img onerror=fail>」成立 → right/);assert.match(text,/upper <svg onload=fail>/);
  assert.match(text,/HP 100 · MP 未提供 · 弹药 未提供/);
  assert.equal(h.descendants(h.el("task-preview-content")).some(n=>["img","script","iframe","svg"].includes(n.tagName)),false);
});
await check("a delayed older history detail cannot replace the newer selected record",async()=>{
  const first=record(command({request_id:R})),second=record(command({request_id:OTHER}),{projection:{job_binding:"matched",job:{id:J,state:"finished",outcome:"completed",error:null}}});
  const h=harness();await h.boot([first,second]);
  const buttons=h.descendants(h.el("task-start-list")).filter(n=>n.tagName==="button");
  const p1=h.fireElement(buttons[0]),p2=h.fireElement(buttons[1]);await h.settle();
  await h.reply(h.last("task-starts/"+OTHER,"GET"),second);await p2;
  await h.reply(h.last("task-starts/"+R,"GET"),first);await p1;
  assert.match(h.el("task-start-detail-content").textContent,new RegExp(OTHER));
  confirmDisabled(h);assert.equal(h.posts().length,0);
});
await check("history count includes incomplete IDs and reports unknown storage separately without creating execution",async()=>{
  const partial=record(command({request_id:OTHER}),{created_at:null,command_sha256:null,expected_preview_sha256:null,
    config:null,role_label:null,record_state:"incomplete",result:null,projection:{job_binding:"unavailable",job:null},
    problems:[{code:"storage_error",detail:"原文件无法核验 <script>fail</script>"}]});
  const h=harness();
  await h.reply(h.last("task-starts","GET"),history([record(),partial],{
    inventory:{request_slots:4,known_requests:2,complete:1,incomplete:1,unknown_entries:2,total_bytes:4096}}));
  assert.equal(h.el("task-start-count").textContent,"2");
  assert.match(h.el("task-start-status").textContent,/未完成 1 条/);
  assert.match(h.el("task-start-status").textContent,/另有 2 项/);
  assert.equal(h.posts().length,0);confirmDisabled(h);
});
await check("a saved unknown dispatch can reveal its exact existing job without claiming dispatch success",async()=>{
  const h=harness();await h.boot();await h.ready();const pending=h.fire("task-start-confirm");await h.settle();
  const value=record(commandFor(h));value.result.dispatch="unknown";value.result.code="dispatch_unknown";
  value.result.detail="任务已留存，调度返回状态不确定。";value.projection.job.state="interrupted";
  await h.acceptStart(value);await pending;assert.equal(h.startPosts().length,1);assert.deepEqual(h.chosen,[]);
  assert.match(h.el("task-start-detail-status").textContent,/调度结果不确定/);
  const button=h.descendants(h.el("task-start-detail-content")).find(n=>n.tagName==="button");
  await h.fireElement(button);assert.deepEqual(h.chosen,[J]);assert.equal(h.startPosts().length,1);
});
await check("catalog summaries reject the same preview and job cross-bindings as full records",async()=>{
  for(const mutate of [
    value=>{value.result.preview_sha256="b".repeat(64);},
    value=>{value.projection.job.id=OTHER;},
  ]) {
    const value=record();mutate(value);const h=harness();await h.boot([value]);
    assert.equal(h.el("task-start-list").children.length,0);
    assert.match(h.el("task-start-status").textContent,/读取失败/);
    confirmDisabled(h);assert.equal(h.posts().length,0);assert.deepEqual(h.chosen,[]);
  }
});
await check("null incomplete metadata cannot be relabelled as a complete accepted catalog record",async()=>{
  const value=record(command(),{created_at:null,command_sha256:null,expected_preview_sha256:null,config:null});
  value.result.preview=null;value.result.preview_sha256=null;
  const h=harness();await h.boot([value]);
  assert.equal(h.el("task-start-list").children.length,0);
  assert.match(h.el("task-start-status").textContent,/读取失败/);
  confirmDisabled(h);assert.equal(h.posts().length,0);
});
await check("complete historical detail requires its original config instead of accepting null command content",async()=>{
  const value=record(),h=harness();await h.boot([value]);
  const button=h.descendants(h.el("task-start-list")).find(n=>n.tagName==="button");
  const pending=h.fireElement(button);await h.settle();value.config=null;
  await h.reply(h.last("task-starts/"+R,"GET"),value);await pending;
  assert.equal(h.el("task-start-detail").classList.contains("hidden"),true);
  confirmDisabled(h);assert.equal(h.posts().length,0);assert.deepEqual(h.chosen,[]);
});

const failed=checks.filter(check=>check.status!=="passed");
console.log(JSON.stringify({scope:"authored_dom_and_http_for_complete_shipped_task_start_javascript",
  passed:failed.length===0,checks,passed_checks:checks.length-failed.length,failed_checks:failed.length,
  source_sha256:sourceSha256,native_execution:false,real_browser_execution:false,ready_for_user_acceptance:false},null,2));
if(failed.length)process.exitCode=1;
