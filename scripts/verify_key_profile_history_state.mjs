// Authored DOM/HTTP fixtures for the shipped key-history section. No native
// capture, real-browser result or user acceptance is inferred from these checks.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createHash,webcrypto} from "node:crypto";
import vm from "node:vm";

const root = process.argv[2] || ".";
const app = readFileSync(root + "/src/maple_vision/resources/workbench/app.js","utf8");
const marker = "// Workspace key-profile history. Reads never restore execution authorization.";
assert.equal(app.split(marker).length,2);
const source = app.slice(app.indexOf(marker));
const markup = readFileSync(root + "/src/maple_vision/resources/workbench/index.html","utf8");
const H = value => createHash("sha256").update(value).digest("hex");
const P = "a".repeat(32), S = "b".repeat(32), V = "c".repeat(32);
const picture = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOQtwwGAAEmAKzdZGv4AAAAAElFTkSuQmCC","base64");
const image = {png_sha256:H(picture),rgb_sha256:H(Buffer.from([31,57,83])),bytes:picture.length,width:1,height:1};
const windowIdentity = {handle:11,process_id:13,thread_id:17,process_started_100ns:"134413202275462011",
  class_name:"TkTopLevel",title:"原始窗口 <img onerror=fail>",client_bounds:[0,0,1,1],dpi:96};
const sourceRow = (changes = {}) => ({schema_version:1,id:S,kind:"desktop_preview_reference",created_at_utc:"2026-12-10T01:00:31+00:00",
  preview_id:P,preview_state_at_save:"expired",captured_at_utc:"2026-12-10T01:00:00+00:00",capture_elapsed_ms:12,
  window:windowIdentity,window_sha256:"d".repeat(64),image,source_sha256:"e".repeat(64),reference_only:true,execution_authorized:false,...changes});
const preview = (changes = {}) => ({schema_version:1,id:P,state:"expired",terminal:true,busy:false,
  window:windowIdentity,window_sha256:"d".repeat(64),image,captured_at_utc:"2026-12-10T01:00:00+00:00",
  input_enabled:false,recognition_enabled:false,model_calls:0,confirmation_token:null,expires_in_ms:0,...changes});
const confirmation = (request = {}) => ({schema_version:1,kind:"user_confirmed_input_binding_profile",scope:"manual_visible_comparison_only",
  profile:request.profile || {schema_version:1,profile_id:"样例区 / 角色",bindings:[{skill:"示例技能",key:"F"}]},
  profile_sha256:"1".repeat(64),comparison_source:request.comparison_source || "live_window_manual_comparison",
  source_image:request.source_image ? {...request.source_image,digest_origin:"client_reported_browser_web_crypto",image_bytes_uploaded:false} : null,
  confirmation:{user_confirmed:true},recognition:{method:"manual_visible_comparison",automatic_skill_recognition:false},receipt_sha256:"2".repeat(64)});
const version = (body = {}, changes = {}) => ({schema_version:1,id:body.request_id || V,profile_id:body.profile_id || body.request_id || V,
  revision:(body.parent_revision || 0) + 1,parent_revision:body.parent_revision || 0,parent_version_id:null,parent_version_sha256:null,
  created_at_utc:"2026-12-10T01:01:00+00:00",source_id:body.source_id || null,source_sha256:body.expected_source_sha256 || null,
  source_bytes_saved:Boolean(body.source_id),context:body.context || {role_label:"样例区 / 角色",client_version:null,layout_version:null},
  context_provenance:"user_declared",confirmation:body.confirmation || confirmation(),confirmation_sha256:"3".repeat(64),confirmation_bytes:1000,
  version_sha256:"4".repeat(64),reference_only:true,execution_authorized:false,...changes});
const catalog = (versions = [], sources = [], changes = {}) => ({schema_version:1,scope:"local_manual_key_profile_history",available:true,
  limits:{max_sources:32,max_profiles:32,max_versions:128,max_source_bytes:8388608,max_total_bytes:134217728,max_confirmation_bytes:131072,max_request_bytes:196608},
  inventory:{source_slots:sources.length,version_slots:versions.length,profile_count:versions.length,total_bytes:1234,unknown_entries:0},sources,
  profiles:versions.map(item => ({id:item.profile_id,role_label:item.context.role_label,latest_revision:item.revision,
    latest_version_id:item.id,latest_version_sha256:item.version_sha256,versions:[{id:item.id,revision:item.revision,
      parent_revision:item.parent_revision,created_at_utc:item.created_at_utc,source_id:item.source_id,source_bytes_saved:item.source_bytes_saved,version_sha256:item.version_sha256}]})),
  reference_only:true,execution_authorized:false,...changes});
const ordered = value => Array.isArray(value) ? value.map(ordered) : value && typeof value === "object" ?
  Object.fromEntries(Object.keys(value).sort().map(key => [key,ordered(value[key])])) : value;

function harness(hash = "#keys") {
  const nodes = new Map(), requests = [], handlers = new Map(), storage = new Map(), storageWrites = [];
  let nextId = 0, nextUrl = 0;
  class Element {
    constructor(tag) { this.tagName=tag; this.children=[]; this.handlers=new Map(); this.attributes=new Map(); this.dataset={};
      this.disabled=false; this.value=""; this.maxLength=100; this.naturalWidth=1; this.naturalHeight=1; this._text=""; this._classes=new Set();
      this.classList={toggle:(key,force) => { const value=force ?? !this._classes.has(key); if(value)this._classes.add(key);else this._classes.delete(key);return value; },contains:key=>this._classes.has(key)}; }
    set textContent(value) { this._text=String(value); this.children=[]; }
    get textContent() { return this._text+this.children.map(item=>item.textContent).join(""); }
    set innerHTML(value) { throw new Error("Unsafe HTML insertion: "+value); }
    set className(value) { this._classes=new Set(value.split(/\s+/)); }
    get className() { return [...this._classes].join(" "); }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this._text="";this.children=[...items]; }
    addEventListener(type,handler) { this.handlers.set(type,[...(this.handlers.get(type)||[]),handler]); }
    setAttribute(name,value) { this.attributes.set(name,String(value)); }
    getAttribute(name) { return this.attributes.get(name)??null; }
    removeAttribute(name) { this.attributes.delete(name); }
    set src(value) { this.setAttribute("src",value); }
    get src() { return this.getAttribute("src")||""; }
    async decode() { if(this.decodeError)throw new Error("image decode failed"); }
  }
  for(const match of markup.matchAll(/<([a-z][a-z0-9-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) {
    assert.equal(nodes.has(match[3]),false,"Duplicate DOM ID"); const item=new Element(match[1]);
    item.disabled=/\bdisabled\b/.test(match[2]); item.className=/\bclass="([^"]*)"/.exec(match[2])?.[1]||"";
    item.maxLength=Number(/\bmaxlength="(\d+)"/.exec(match[2])?.[1]||100);nodes.set(match[3],item);
  }
  const el = name => { const result=nodes.get("keys-"+name); assert.ok(result,"Missing "+name); return result; };
  const location={hash}, context=vm.createContext({
    el:key=>nodes.get(key),text:(key,value)=>{nodes.get(key).textContent=value;},show:(key,value)=>nodes.get(key).classList.toggle("hidden",!value),pretty:value=>JSON.stringify(value,null,2),
    document:{createElement:tag=>new Element(tag)},window:{addEventListener(type,handler){handlers.set(type,[...(handlers.get(type)||[]),handler]);}},
    location,crypto:{subtle:webcrypto.subtle,randomUUID:()=> (++nextId).toString(16).padStart(32,"0")},Blob,Uint8Array,AbortController,
    URL:{createObjectURL:()=>"blob:fixture-"+(++nextUrl),revokeObjectURL(){}},queueMicrotask,
    setTimeout(){return 1;},clearTimeout(){},
    keyEditRevision:0,keyImageRevision:0,keyImageEvidence:null,keyImageBusy:false,keyGridReview:null,
    keyConfirmationId:role=>"maple.keyconfirmation.v1."+role,
    localStorage:{getItem:key=>storage.get(key)??null,setItem(key,value){storage.set(key,value);storageWrites.push({key,value});}},
    fetch(path,options){return new Promise((resolve,reject)=>requests.push({path,options,resolve,reject}));},
  });
  context.clearKeyImage=()=>{context.keyImageRevision++;context.keyImageEvidence=null;context.keyImageBusy=false;context.keyGridReview=null;el("image").removeAttribute("src");};
  vm.runInContext(source,context,{filename:"shipped-key-profile-history.js"});
  async function settle(){for(let i=0;i<25;i++)await Promise.resolve();}
  const last=(path,method)=>[...requests].reverse().find(item=>item.path==="/api/"+path&&(!method||item.options.method===method));
  async function reply(request,value,status=200){assert.ok(request,"Expected HTTP request");request.answered=true;
    request.resolve(new Response(JSON.stringify(value),{status,headers:{"content-type":"application/json"}}));await settle();}
  async function rawReply(request,bytes=picture){assert.ok(request,"Expected PNG request");request.answered=true;
    request.resolve(new Response(bytes,{headers:{"content-type":"image/png","content-length":String(bytes.length)}}));await settle();}
  const fireElement=(item,type="click")=>Promise.all((item.handlers.get(type)||[]).map(fn=>fn({preventDefault(){}})));
  const fire=(name,type="click")=>fireElement(el(name),type);
  const event=type=>{for(const fn of handlers.get(type)||[])fn({});};
  async function edit(name,value){el(name).value=value;context.keyEditRevision++;if(name==="character")context.clearKeyImage();await fire(name,"input");await settle();}
  async function ready(value=catalog()){await reply(last("key-profiles","GET"),value);}
  async function draft(){await edit("character","样例区 / 角色");await edit("list","示例技能 = F");}
  async function completeSave(pending,changes={}) {
    const post=last("key-profiles/versions","POST");assert.ok(post);const body=JSON.parse(post.options.body), result=version(body,changes);
    await reply(post,ordered(result));await reply(last("key-profiles","GET"),catalog([result]));await pending;return {body,result};
  }
  async function confirmDraft(){const pending=fire("library-save"),request=last("input-profile/confirmation","POST");
    await reply(request,confirmation(JSON.parse(request.options.body)));return {pending,request};}
  function versionButton(){return el("library-list").children[0].children.find(item=>item.dataset.versionId);}
  return {el,nodes,requests,storage,storageWrites,context,location,reply,rawReply,settle,last,fire,fireElement,event,edit,ready,draft,completeSave,confirmDraft,versionButton,
    posts:()=>requests.filter(item=>item.options.method==="POST")};
}

const checks=[];
async function check(name,body){await body();checks.push({name,result:"passed"});}

await check("navigation reads only; source and version history do not restore browser confirmations",async()=>{
  const h=harness("#runs");assert.equal(h.requests.length,0);h.storage.set("old","original");
  h.location.hash="#keys";h.event("hashchange");await h.ready();assert.equal(h.posts().length,0);assert.equal(h.storageWrites.length,0);
});
await check("empty draft cannot manufacture a version or confirmation",async()=>{
  const h=harness();await h.ready();await h.fire("library-save");assert.equal(h.posts().length,0);assert.match(h.el("library-draft-status").textContent,/请填写/);
});
await check("explicit two-stage save accepts canonical key ordering and advances only its own profile revision",async()=>{
  const h=harness();await h.ready();await h.draft();const first=await h.confirmDraft();assert.equal(h.storageWrites.length,0);
  const {body,result}=await h.completeSave(first.pending);assert.equal(body.source_id,null);assert.equal(body.expected_source_sha256,null);assert.equal(body.parent_revision,0);
  assert.equal(h.storageWrites.length,2);assert.match(h.el("library-draft-status").textContent,/版本 1/);
  await h.edit("list","示例技能 = G");const second=await h.confirmDraft();const post=JSON.parse(h.last("key-profiles/versions","POST").options.body);
  assert.equal(post.profile_id,result.profile_id);assert.equal(post.parent_revision,1);await h.completeSave(second.pending);
});
await check("an edit while legacy confirmation is pending prevents the archive POST",async()=>{
  const h=harness();await h.ready();await h.draft();const p=h.fire("library-save"),request=h.last("input-profile/confirmation","POST");
  await h.edit("list","示例技能 = X");await h.reply(request,confirmation(JSON.parse(request.options.body)));await p;
  assert.equal(h.posts().length,1);assert.equal(h.storageWrites.length,0);assert.match(h.el("library-draft-status").textContent,/草稿已变化/);
});
await check("changed nine-grid review also invalidates the pending confirmation",async()=>{
  const h=harness();await h.ready();await h.draft();const p=h.fire("library-save"),request=h.last("input-profile/confirmation","POST");
  h.context.keyGridReview={changed:true};await h.reply(request,confirmation(JSON.parse(request.options.body)));await p;
  assert.equal(h.posts().length,1);assert.equal(h.storageWrites.length,0);
});
await check("an already accepted archive save cannot overwrite a newer editor draft",async()=>{
  const h=harness();await h.ready();await h.draft();const {pending}=await h.confirmDraft();await h.edit("list","示例技能 = X");
  await h.completeSave(pending);assert.equal(h.storageWrites.length,0);assert.equal(h.el("list").value,"示例技能 = X");
  assert.match(h.el("library-draft-status").textContent,/未被替换或确认/);
});
await check("lost POST response has no automatic retry; explicit retry keeps the exact original request",async()=>{
  const h=harness();await h.ready();await h.draft();const first=await h.confirmDraft();const original=h.last("key-profiles/versions","POST");
  original.reject(new Error("lost response"));await first.pending;await h.settle();assert.equal(h.posts().length,2);
  await h.edit("list","示例技能 = X");const retry=h.fire("library-save");assert.equal(h.posts().length,3);
  assert.equal(h.last("key-profiles/versions","POST").options.body,original.options.body);await h.completeSave(retry);
  assert.equal(h.storageWrites.length,0);assert.equal(h.el("list").value,"示例技能 = X");
});
await check("GET reconciliation of a lost save remains passive even when the original draft is unchanged",async()=>{
  const h=harness();await h.ready();await h.draft();const first=await h.confirmDraft();const post=h.last("key-profiles/versions","POST"),body=JSON.parse(post.options.body);
  post.reject(new Error("response lost"));await first.pending;const p=h.fire("library-refresh");await h.ready(catalog([version(body)]));
  await h.reply(h.last("key-profiles/versions/"+body.request_id,"GET"),version(body));await p;
  assert.equal(h.storageWrites.length,0);assert.equal(h.posts().length,2);assert.match(h.el("library-draft-status").textContent,/没有覆盖或重新确认/);
});
await check("history loads as a draft and preserves the old local confirmation bytes",async()=>{
  const v=version(),h=harness();await h.ready(catalog([v]));h.storage.set("maple.keyconfirmation.v1.样例区 / 角色","old exact bytes");
  const open=h.fireElement(h.versionButton());await h.reply(h.last("key-profiles/versions/"+v.id,"GET"),v);await open;
  await h.fire("library-load");assert.equal(h.el("list").value,"示例技能 = F");assert.equal(h.storageWrites.length,0);
  assert.equal(h.storage.get("maple.keyconfirmation.v1.样例区 / 角色"),"old exact bytes");assert.match(h.el("library-draft-status").textContent,/草稿/);
  const saved=await h.confirmDraft();const body=JSON.parse(h.last("key-profiles/versions","POST").options.body);assert.equal(body.profile_id,v.profile_id);assert.equal(body.parent_revision,1);
  await h.reply(h.last("key-profiles/versions","POST"),{code:"revision_conflict",detail:"已有新版本"},409);await saved.pending;
  assert.equal(h.storageWrites.length,0);assert.equal(h.el("list").value,"示例技能 = F");assert.match(h.el("library-draft-status").textContent,/已有新版本/);
});
await check("role labels are text, and an execution-authorized history response is rejected",async()=>{
  const v=version(),h=harness();v.context.role_label="<img onerror=fail>";v.confirmation.profile.profile_id=v.context.role_label;
  await h.ready(catalog([v]));assert.match(h.el("library-list").textContent,/<img onerror=fail>/);
  const p=h.fireElement(h.versionButton());await h.reply(h.last("key-profiles/versions/"+v.id,"GET"),{...v,execution_authorized:true});await p;
  assert.equal(h.el("library-load").disabled,true);assert.equal(h.storageWrites.length,0);
});
await check("an expired preview can be explicitly archived as reference without a token or new capture",async()=>{
  const h=harness();await h.ready();await h.draft();const read=h.fire("reference-read");await h.reply(h.last("desktop-observation","GET"),{preview:preview()});
  await h.rawReply(h.last("desktop-observation/previews/"+P+"/image.png"));await read;assert.equal(h.posts().length,0);assert.equal(h.el("reference-save").disabled,false);
  const save=h.fire("reference-save"),post=h.last("key-profiles/sources","POST"),body=JSON.parse(post.options.body);
  assert.deepEqual(Object.keys(body).sort(),["confirmed","expected_png_sha256","expected_window_sha256","preview_id","request_id"]);
  const row=sourceRow({id:body.request_id});await h.reply(post,row);await h.ready(catalog([],[row]));await save;
  assert.equal(h.posts().length,1);assert.equal(h.context.keyImageEvidence.sha256,image.png_sha256);assert.equal(h.storageWrites.length,0);
  const confirmationStep=await h.confirmDraft();const versionPost=JSON.parse(h.last("key-profiles/versions","POST").options.body);
  assert.equal(versionPost.source_id,row.id);assert.equal(versionPost.expected_source_sha256,row.source_sha256);
  assert.equal(versionPost.confirmation.source_image.sha256,image.png_sha256);await h.completeSave(confirmationStep.pending);
});
await check("PNG hash mismatch disables source saving without substituting pixels",async()=>{
  const h=harness();await h.ready();const p=h.fire("reference-read");await h.reply(h.last("desktop-observation","GET"),{preview:preview()});
  const wrong=Buffer.from(picture);wrong[wrong.length-1]^=1;await h.rawReply(h.last("desktop-observation/previews/"+P+"/image.png"),wrong);await p;
  assert.equal(h.el("reference-save").disabled,true);assert.equal(h.posts().length,0);assert.match(h.el("reference-status").textContent,/摘要不一致/);
});
await check("cancelled, failed and pending previews cannot be archived",async()=>{
  for(const state of ["cancelled","failed","preparing","finalizing"]){const h=harness();await h.ready();const p=h.fire("reference-read");
    await h.reply(h.last("desktop-observation","GET"),{preview:preview({state})});await p;assert.equal(h.el("reference-save").disabled,true);
    assert.equal(h.requests.filter(item=>item.path.endsWith("image.png")).length,0);assert.equal(h.posts().length,0);}
});
await check("late source-save completion preserves a changed role and current image",async()=>{
  const h=harness();await h.ready();await h.draft();const p=h.fire("reference-read");await h.reply(h.last("desktop-observation","GET"),{preview:preview()});
  await h.rawReply(h.last("desktop-observation/previews/"+P+"/image.png"));await p;
  const save=h.fire("reference-save"),post=h.last("key-profiles/sources","POST"),body=JSON.parse(post.options.body);
  await h.edit("character","另一个角色");const row=sourceRow({id:body.request_id});await h.reply(post,row);await h.ready(catalog([],[row]));await save;
  assert.equal(h.context.keyImageEvidence,null);assert.equal(h.el("character").value,"另一个角色");assert.equal(h.storageWrites.length,0);
  assert.match(h.el("reference-status").textContent,/未替换/);
});
await check("history source preserves the FILETIME decimal string and loading never confirms bindings",async()=>{
  const row=sourceRow(),h=harness();await h.ready(catalog([],[row]));await h.draft();const button=h.el("library-sources").children[0].children[1];
  const p=h.fireElement(button);await h.reply(h.last("key-profiles/sources/"+S,"GET"),row);await h.rawReply(h.last("key-profiles/sources/"+S+"/image.png"));await p;
  assert.equal(h.context.keyImageEvidence.sha256,image.png_sha256);assert.equal(h.posts().length,0);assert.equal(h.storageWrites.length,0);
  assert.equal(row.window.process_started_100ns,"134413202275462011");
});
await check("leaving the page while saving cannot apply the late confirmation",async()=>{
  const h=harness();await h.ready();await h.draft();const first=await h.confirmDraft(),post=h.last("key-profiles/versions","POST"),body=JSON.parse(post.options.body);
  h.location.hash="#runs";h.event("hashchange");await h.reply(post,version(body));await first.pending;assert.equal(h.storageWrites.length,0);
  h.location.hash="#keys";h.event("hashchange");await h.ready(catalog([version(body)]));await h.reply(h.last("key-profiles/versions/"+body.request_id,"GET"),version(body));
  assert.equal(h.storageWrites.length,0);assert.equal(h.posts().length,2);
});
await check("image completion re-enables save without making any request",async()=>{
  const h=harness();await h.ready();h.context.keyImageBusy=true;await h.edit("list","示例技能 = F");assert.equal(h.el("library-save").disabled,true);
  h.context.keyImageBusy=false;h.event("maple-key-editor-ready");assert.equal(h.el("library-save").disabled,false);assert.equal(h.posts().length,0);
});
await check("an older preview read arriving last cannot replace the newer request",async()=>{
  const h=harness();await h.ready();const first=h.fire("reference-read"),old=h.last("desktop-observation","GET");
  const second=h.fire("reference-read"),next=h.last("desktop-observation","GET");await h.reply(next,{preview:null});await second;
  await h.reply(old,{preview:preview()});await first;assert.equal(h.el("reference-save").disabled,true);
  assert.equal(h.requests.filter(item=>item.path.endsWith("image.png")).length,0);
});

function holdFirstEditorDecode(h) {
  const element=h.el("image"),original=element.decode.bind(element);
  let release,started=false;
  const promise=new Promise(resolve=>{release=resolve;});
  element.decode=()=>{
    if(started)return original();
    started=true;return promise;
  };
  return {started:()=>started,release:()=>release()};
}
async function until(predicate) {
  for(let i=0;i<50;i++){
    if(predicate())return;
    await new Promise(setImmediate);
  }
  assert.fail("The authored asynchronous boundary was not reached");
}
function referenceButton(h,row) {
  const button=h.el("library-sources").children.flatMap(card=>card.children).find(item=>item.dataset.sourceId===row.id);
  assert.ok(button,"Expected the explicit source button");return button;
}
async function answerReference(h,row) {
  await h.reply(h.last("key-profiles/sources/"+row.id,"GET"),row);
  const path="key-profiles/sources/"+row.id+"/image.png";
  await until(()=>Boolean(h.last(path))&&!h.last(path).answered);
  await h.rawReply(h.last(path));
}
function twoReferences() {
  // Equal PNGs can come from different windows. Selection must bind the source
  // identity, not just a coincidentally equal image digest.
  return [sourceRow(),sourceRow({id:"9".repeat(32),source_sha256:"8".repeat(64),window_sha256:"7".repeat(64),
    window:{...windowIdentity,handle:19,process_id:23,title:"明确后选的窗口 B"}})];
}
async function assertReadOnlySelectionThenExplicitSave(h,row) {
  assert.ok(h.el("reference-status").textContent.includes(row.window.title));
  assert.equal(h.context.keyImageEvidence.sha256,row.image.png_sha256);
  assert.equal(h.posts().length,0);assert.equal(h.storageWrites.length,0);
  // Only this subsequent explicit click asks for a confirmation. Its command
  // lets us check the private selected-source binding through the real UI flow.
  const next=await h.confirmDraft();
  const body=JSON.parse(h.last("key-profiles/versions","POST").options.body);
  assert.equal(body.source_id,row.id);assert.equal(body.expected_source_sha256,row.source_sha256);
  await h.completeSave(next.pending);
}
await check("a newer explicit source survives an older image decode before its metadata arrives",async()=>{
  const [a,b]=twoReferences(),h=harness();await h.ready(catalog([],[a,b]));await h.draft();
  const decode=holdFirstEditorDecode(h),first=h.fireElement(referenceButton(h,a));
  await answerReference(h,a);await until(decode.started);
  const second=h.fireElement(referenceButton(h,b));
  assert.ok(h.last("key-profiles/sources/"+b.id,"GET"));
  decode.release();await first;
  await answerReference(h,b);await second;
  await assertReadOnlySelectionThenExplicitSave(h,b);
});
await check("leaving the key page invalidates a pending source image decode",async()=>{
  const row=sourceRow(),h=harness();await h.ready(catalog([],[row]));await h.draft();
  const decode=holdFirstEditorDecode(h),pending=h.fireElement(referenceButton(h,row));
  await answerReference(h,row);await until(decode.started);
  h.location.hash="#runs";h.event("hashchange");decode.release();await pending;
  assert.equal(h.context.keyImageEvidence,null);assert.equal(h.context.keyImageBusy,false);
  assert.equal(h.posts().length,0);assert.equal(h.storageWrites.length,0);
  assert.equal(h.el("reference-status").textContent.includes("已选用工作区参考图"),false);
});
await check("an older history-draft decode cannot discard a newly selected source",async()=>{
  const [a,b]=twoReferences();
  const sourceImage={sha256:image.png_sha256,bytes:image.bytes,media_type:"image/png",width:image.width,height:image.height};
  const v=version({source_id:a.id,expected_source_sha256:a.source_sha256,confirmation:confirmation({source_image:sourceImage})});
  const h=harness();await h.ready(catalog([v],[a,b]));await h.draft();
  const open=h.fireElement(h.versionButton());await h.reply(h.last("key-profiles/versions/"+v.id,"GET"),v);
  await answerReference(h,a);await open;
  const decode=holdFirstEditorDecode(h),load=h.fire("library-load");await until(decode.started);
  const newer=h.fireElement(referenceButton(h,b));assert.ok(h.last("key-profiles/sources/"+b.id,"GET"));
  decode.release();await load;
  await answerReference(h,b);await newer;
  await assertReadOnlySelectionThenExplicitSave(h,b);
});
await check("an older source HTTP error cannot overwrite the newer source status",async()=>{
  const [a,b]=twoReferences(),h=harness();await h.ready(catalog([],[a,b]));await h.draft();
  const first=h.fireElement(referenceButton(h,a)),old=h.last("key-profiles/sources/"+a.id,"GET");
  const next=h.fireElement(referenceButton(h,b));await answerReference(h,b);await next;
  const currentStatus=h.el("reference-status").textContent;assert.ok(currentStatus.includes(b.window.title));
  await h.reply(old,{detail:"earlier source is unavailable",code:"not_found"},404);await first;
  assert.equal(h.el("reference-status").textContent,currentStatus);
  assert.equal(h.posts().length,0);assert.equal(h.storageWrites.length,0);
});

console.log(JSON.stringify({scope:"authored_DOM_HTTP_fixtures_for_shipped_key_profile_history",passed:checks.length,failed:0,
  source_sha256:H(source),app_sha256:H(app),markup_sha256:H(markup),checks,native_execution:false,real_client_result:false,ready_for_user_acceptance:false},null,2));
