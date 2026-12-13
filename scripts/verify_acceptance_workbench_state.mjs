// Authored development fixtures exercise the production acceptance/feedback state.
// This proves local UI guards, not actual user acceptance or release qualification.
// Usage: node this-file.mjs [path/to/production/app.js]
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const appPath = process.argv[2] || "src/maple_vision/resources/workbench/app.js";
const source = readFileSync(appPath, "utf8");
function segment(start, end) {
  const begin = source.indexOf(start), finish = source.indexOf(end, begin + start.length);
  assert.ok(begin >= 0 && finish > begin, `Missing production boundary: ${start}`);
  return source.slice(begin, finish);
}
const production = segment("let acceptanceCatalog =", "async function api(") +
  segment("const acceptanceStatusNames =", "function setupForm()");

function harness() {
  const elements = new Map(), handlers = new Map(), requests = [], downloads = [], errors = [];
  let requestSerial = 0;
  class Element {
    constructor(tag = "div") {
      this.tagName = tag.toLowerCase(); this.children = []; this.dataset = {}; this.attributes = new Map();
      this.value = ""; this.checked = false; this.disabled = false; this.type = ""; this._text = "";
      const classes = new Set();
      this.classList = {add: value => classes.add(value), remove: value => classes.delete(value),
        contains: value => classes.has(value), toggle(value, force) {
          const included = force === undefined ? !classes.has(value) : force;
          if (included) classes.add(value); else classes.delete(value); return included;
        }};
    }
    set textContent(value) { this.children = []; this._text = String(value ?? ""); }
    get textContent() { return this._text + this.children.map(child => child.textContent).join(""); }
    set innerHTML(value) { throw new Error(`Unsafe HTML insertion: ${value}`); }
    append(...children) {
      for (const child of children) {
        const node = typeof child === "string" ? Object.assign(new Element("#text"), {_text:child}) : child;
        node.parentElement = this; this.children.push(node);
      }
    }
    replaceChildren(...children) { this.children = []; this._text = ""; this.append(...children); }
    setAttribute(key, value) { this.attributes.set(key, String(value)); }
    removeAttribute(key) { this.attributes.delete(key); }
    addEventListener(type, handler) { this.attributes.set(`handler:${type}`, handler); }
    click() { if (this.tagName === "a") downloads.push(this.href); }
    getBoundingClientRect() { return {left:10, top:20, width:320, height:192}; }
    getContext() { return {drawImage() {}, fillRect() {}, strokeRect() {}}; }
    setPointerCapture() {}
    querySelectorAll(selector) {
      const disabled = node => node.disabled || (node.parentElement && node.parentElement.tagName === "fieldset" && node.parentElement.disabled) ||
        (node.parentElement ? disabledAncestor(node.parentElement) : false);
      function disabledAncestor(node) { return (node.tagName === "fieldset" && node.disabled) || Boolean(node.parentElement && disabledAncestor(node.parentElement)); }
      const selectors = selector.split(",").map(part => part.trim());
      const matches = node => selectors.some(part => {
        const tag = part.match(/^[a-z]+/)?.[0];
        return (!tag || node.tagName === tag) && (!part.includes(":checked") || node.checked) &&
          (!part.includes(":not(:disabled)") || !disabled(node));
      });
      return this.children.flatMap(child => [...(matches(child) ? [child] : []), ...child.querySelectorAll(selector)]);
    }
  }
  function el(id) {
    if (!elements.has(id)) elements.set(id, new Element(id === "acceptance-evidence-fieldset" ? "fieldset" : "div"));
    return elements.get(id);
  }
  el("acceptance-evidence-fieldset").append(el("acceptance-evidence-list"));
  function request(kind, path, body) {
    return new Promise((resolve, reject) => requests.push({kind, path, body, resolve, reject}));
  }
  const context = vm.createContext({
    activeView:"acceptance", el, pretty: value => JSON.stringify(value, null, 2),
    text(id, value) { el(id).textContent = value; },
    show(id, visible) { el(id).classList.toggle("hidden", !visible); },
    bind(id, type, handler) { handlers.set(`${id}:${type}`, handler); },
    fail(error) { errors.push(error); },
    api(path, body) { return request("json", path, body); },
    fetch(path) { return request("bytes", path); },
    document:{createElement: tag => new Element(tag), createTextNode: value => Object.assign(new Element("#text"), {_text:value})},
    Option: class extends Element { constructor(title, value) { super("option"); this.textContent = title; this.value = value; } },
    URL:{createObjectURL: () => "blob:authored-fixture", revokeObjectURL() {}},
    Image:class {}, location:{hash:""},
    crypto:{randomUUID: () => (++requestSerial).toString(16).padStart(32,"0")},
  });
  vm.runInContext(production, context, {filename:appPath});
  function run(code) { return vm.runInContext(code, context); }
  function assign(name, value) { context.injected = value; run(`${name} = injected`); delete context.injected; }
  function snapshot(code) { return JSON.parse(JSON.stringify(run(code))); }
  async function settle() { for (let index = 0; index < 8; index++) await Promise.resolve(); assert.deepEqual(errors, []); }
  return {el, run, assign, snapshot, requests, downloads, handlers, settle};
}

function detail(id = "authored-a", canRecord = true) {
  const cases = [{id:"UA01", title:"Authored UI fixture <img src=x>", user_action:"Read an authored fixture",
    expected_and_pass:"No release claim", blocking_observations:["Stop on mismatch"], automatic_records:["Local fixture only"]}];
  return {ledger:{ledger_id:id, created_at_utc:"2026-11-30T00:00:00Z", revision:7,
    binding:{release_configuration:{release_id:"authored-ui-fixture"},environment:{},support_combination:{}},
    plan_snapshot:{user_cases:cases,deliveries:[],developer_gates:[],full_v8_coverage:[],current_blockers:[]},
    user_cases:[{id:"UA01",title:cases[0].title,choice:null,status:"not_run",effective_status:"not_run"}],
    history:[],developer:{deliveries:[],developer_gates:[],full_v8_coverage:[]},evidence_issues:[],
    readiness:{ready_for_user_acceptance:false,blockers:["release_qualification_validator_not_implemented"]},ready_for_user_acceptance:false},
    submission:{can_record_user:canRecord,reasons:canRecord ? [] : ["当前发布与环境尚未完整绑定。"],
      observation_schema_version:2,storage_schema_version:2,can_record_observation:canRecord,can_start_case_session:canRecord,
      observation_reasons:canRecord?[]:["当前记录与实际环境不匹配，仅可查看。"],supported_case_adapters:{UA02:"environment_snapshot_v1",UA12:"feedback_practice_v1"},
      evidence:[{id:"authored-evidence",label:"Authored evidence <script>",bytes:4,sha256:"a".repeat(64),available:true}]}};
}
function installDetail(h, value = detail()) {
  h.assign("fixture", value); h.run("renderAcceptanceDetail(fixture); acceptanceCatalog = {ledgers:[], pagination:{offset:0,limit:20,total:0}};");
}
function installFeedback(h) {
  h.run('activeView = "feedback"; feedbackLedgerId = "authored-a"; feedbackLedgerRevision = 7;');
  h.assign("feedbackInventory", {sources:[{source_id:"source-a",kind:"text",local_label:"authored.txt",bytes:12,sha256:"b".repeat(64)}]});
  h.run('feedbackDraft("source-a").included = true; feedbackDraft("source-a").line_numbers = [1];');
}
function preview() {
  return {preview_id:"preview-authored",preview_sha256:"c".repeat(64),manifest:{scope:"authored-test-only"},
    files:[{file_id:"file-a",archive_path:"files/001.txt",media_type:"text/plain",bytes:5},
      {file_id:"file-b",archive_path:"files/002.txt",media_type:"text/plain",bytes:6}]};
}

async function readOnlyOrMismatchedContextNeverWritesObservations() {
  const h = harness(); installDetail(h, detail("authored-a", false));
  for (const choice of ["未执行", "符合", "不符合", "无法判断"]) {
    h.el("acceptance-choice").value = choice; h.el("acceptance-confirm").checked = true; h.el("acceptance-note").value = "fixture";
    await h.run("submitAcceptanceResult()");
    assert.equal(h.el("acceptance-submit").disabled, true);
  }
  assert.equal(h.requests.length, 0); assert.match(h.el("acceptance-submission-status").textContent, /仅可查看/);
}
async function fourChoicesRequireNewExplicitConfirmation() {
  const h = harness(); installDetail(h);
  for (const choice of ["未执行", "符合", "不符合", "无法判断"]) {
    h.el("acceptance-choice").value = choice; h.el("acceptance-note").value = "";
    h.el("acceptance-confirm").checked = true; h.run("acceptanceDraftEdited()");
    assert.equal(h.el("acceptance-confirm").checked, false); assert.equal(h.el("acceptance-submit").disabled, true);
    h.el("acceptance-confirm").checked = true;
    const pending = h.run("submitAcceptanceResult()"), request = h.requests.at(-1);
    assert.equal(request.body.choice, choice); assert.equal(request.body.user_confirmed, true); assert.equal(request.body.expected_revision, 7);
    assert.equal(request.path,"acceptance/ledgers/authored-a/user-observations");assert.equal(request.body.schema_version,2);assert.equal(request.body.note,"");
    assert.equal(request.body.case_session_id,null);assert.equal(request.body.expected_case_revision,null);
    assert.deepEqual(Object.keys(request.body).sort(), ["case_id","case_session_id","choice","expected_case_revision","expected_revision","note","schema_version","user_confirmed"]);
    request.resolve(detail()); await pending; assert.equal(h.el("acceptance-confirm").checked, false);
    assert.equal(h.run("acceptanceDetail.ledger.ready_for_user_acceptance"), false);
  }
  assert.equal(h.requests.length, 4);
  assert.equal(h.el("acceptance-case-title").textContent, "Authored UI fixture <img src=x>");
}
async function staleLedgerResponseCannotReplaceCurrentRecord() {
  const h = harness();
  h.el("acceptance-select").value = "authored-a"; const first = h.run("selectAcceptanceLedger()");
  h.el("acceptance-select").value = "authored-b"; const second = h.run("selectAcceptanceLedger()");
  h.requests[1].resolve(detail("authored-b")); await second;
  h.requests[0].resolve(detail("authored-a")); await first;
  assert.equal(h.run("acceptanceLedgerId"), "authored-b"); assert.equal(h.run("acceptanceDetail.ledger.ledger_id"), "authored-b");
  assert.equal(h.el("acceptance-confirm").checked, false);
}
async function historicalPlanCanBeReadAndExportedWithoutNewResults() {
  const h = harness(), historical = detail("historical", false), current = detail("current");
  historical.ledger.plan_snapshot.user_cases[0].title = "Historical frozen step";
  historical.submission.plan_matches_current = false;
  historical.submission.reasons = ["历史计划仅可查看与导出。"];
  const pending = h.run('loadAcceptance("historical")');
  h.requests[0].resolve({plan:current.ledger.plan_snapshot,context:{binding:{}},
    ledgers:[{ledger_id:"historical",created_at_utc:"2026-11-29T00:00:00Z",plan_matches_current:false}],
    pagination:{offset:0,limit:20,total:1}});
  await h.settle();
  assert.equal(h.requests[1].path, "acceptance/ledgers/historical");
  h.requests[1].resolve(historical); await pending;
  assert.equal(h.el("acceptance-select").children[0].disabled, false);
  assert.equal(h.el("acceptance-case-title").textContent, "Historical frozen step");
  assert.match(h.el("acceptance-record-label").textContent, /历史计划，只读/);
  assert.equal(h.el("acceptance-submit").disabled, true); assert.equal(h.el("acceptance-export").disabled, false);
  await h.run("submitAcceptanceResult()"); assert.equal(h.requests.length, 2);
}
async function scopeFollowsOnlyTheSelectedPlanAndHidesOnFailedRead() {
  const h = harness(), current = detail("current"), historical = detail("historical", false);
  function setScope(record, label, supported, matches, uncertain) {
    Object.assign(record.ledger.plan_snapshot, {
      support_matrix:{supported_combinations:supported, planned_combinations:[{title:label, maps:[]}]},
      current_evidence_boundary:{v6_strict_post_anchor_actor_matches:matches, v6_uncertain_reference_frames:uncertain, v6_candidate_promoted:false},
      governing_sources:[label + ".md"]
    });
  }
  setScope(current, "当前计划", [], {numerator:0, denominator:48}, 25);
  setScope(historical, "<历史计划>", [{combination_id:"old-scope"}], {numerator:2, denominator:7}, 0);
  h.assign("acceptanceCatalog", {plan:current.ledger.plan_snapshot, context:{binding:{}, mode:"current-only-marker"}});
  h.run("renderAcceptanceContext()");
  assert.match(h.el("acceptance-support-status").textContent, /0 个/);
  assert.match(h.el("acceptance-model-measurement").textContent, /0\/48.+25 帧/);
  h.assign("acceptanceDetail", historical); h.run("renderAcceptanceContext()");
  assert.match(h.el("acceptance-support-status").textContent, /1 个/);
  assert.match(h.el("acceptance-support-rows").textContent, /old-scope.+<历史计划>.+地图待确定/);
  assert.match(h.el("acceptance-plan-sources").textContent, /<历史计划>\.md/);
  assert.match(h.el("acceptance-model-measurement").textContent, /2\/7.+0 帧/);
  assert.doesNotMatch(h.el("acceptance-context-json").textContent, /current-only-marker/);
  delete historical.ledger.plan_snapshot.support_matrix;
  historical.ledger.plan_snapshot.current_evidence_boundary.v6_strict_post_anchor_actor_matches.denominator = 0;
  h.assign("acceptanceDetail", historical); h.run("renderAcceptanceContext()");
  assert.match(h.el("acceptance-support-status").textContent, /缺少/);
  assert.equal(h.el("acceptance-support-rows").textContent, "");
  assert.match(h.el("acceptance-model-measurement").textContent, /未记录有效计数/);
  assert.equal(h.requests.length, 0);
  h.el("acceptance-select").value = "unavailable";
  const pending = h.run("selectAcceptanceLedger()");
  h.requests[0].reject(new Error("unavailable")); await pending;
  for (const id of ["acceptance-overview", "acceptance-developer-section", "acceptance-plan-only"]) {
    assert.equal(h.el(id).classList.contains("hidden"), true, "Failed selection retained stale data in " + id);
  }
  assert.equal(h.requests.length, 1);
}
async function planAndCodeProvenanceStayWithTheirSelectedRecord() {
  const h = harness(), old = detail("historical"), binding = old.ledger.binding;
  const currentSha = "a".repeat(64), oldSha = "b".repeat(64), commit = "c".repeat(40);
  h.assign("acceptanceCatalog", {plan_sha256:currentSha, plan:{governing_sources:["current.md"]}});
  h.run("renderAcceptanceContext()");
  assert.match(h.el("acceptance-plan-origin").textContent, /当前随包/);
  assert.equal(h.el("acceptance-plan-sha").textContent, currentSha);
  assert.equal(h.el("acceptance-code-commit").textContent, "未记录");
  old.ledger.plan_sha256 = oldSha;
  binding.release_configuration.source_commit = commit;
  binding.environment.installation = {source_identity_origin:"local_manifest_claim_with_package_bytes_bound",
    installed_files_match_wheel:true, source_checkout:{commit}};
  h.assign("acceptanceDetail", old); h.run("renderAcceptanceContext()");
  assert.match(h.el("acceptance-plan-origin").textContent, /所选记录/);
  assert.equal(h.el("acceptance-plan-sha").textContent, oldSha);
  assert.equal(h.el("acceptance-code-commit").textContent, commit);
  assert.match(h.el("acceptance-code-origin").textContent, /本地安装清单声明/);
  assert.doesNotMatch(h.el("acceptance-context-json").textContent, new RegExp(currentSha));
  binding.environment.installation.source_checkout.commit = "d".repeat(40);
  h.run("renderAcceptanceContext()");
  assert.equal(h.el("acceptance-code-origin").textContent, "环境记录中的源码提交");
  delete old.ledger.plan_sha256;
  delete old.ledger.plan_snapshot;
  binding.release_configuration.source_commit = null;
  h.run("renderAcceptanceContext()");
  assert.equal(h.el("acceptance-plan-sha").textContent, "未记录");
  assert.equal(h.el("acceptance-plan-sources").textContent, "");
  assert.equal(h.el("acceptance-code-commit").textContent, "未记录");
  assert.equal(h.requests.length, 0);
}
async function revisionConflictNeedsExplicitReread() {
  const h = harness(); installDetail(h); h.el("acceptance-confirm").checked = true;
  const pending = h.run("submitAcceptanceResult()"); h.requests[0].reject(Object.assign(new Error("authored conflict"), {status:409})); await pending;
  assert.equal(h.run("acceptanceNeedsRefresh"), true); assert.equal(h.el("acceptance-confirm").checked, false);
  assert.equal(h.el("acceptance-submit").disabled, true); assert.match(h.el("acceptance-record-status").textContent, /重新读取/);
  await h.run("submitAcceptanceResult()"); assert.equal(h.requests.length, 1, "Conflicting mutations are never automatically retried");
}
async function navigationCannotCompleteOldRecordDownload() {
  const h = harness(); installDetail(h); h.run("updateAcceptanceControls()");
  const pending = h.run("exportAcceptanceRecord()"); h.run('leaveAcceptanceView(); activeView = "runs";');
  h.requests[0].resolve({download_url:"/api/acceptance/exports/authored-export",filename:"authored.json"}); await pending;
  assert.deepEqual(h.downloads, []);
}
async function previewNeedsEveryFileAndNewConfirmationAfterEdits() {
  const h = harness(); installFeedback(h); h.assign("feedbackPreview", preview());
  h.run('feedbackViewedFiles.add("file-a"); updateFeedbackControls();');
  assert.equal(h.el("feedback-confirm").disabled, true);
  h.run('feedbackViewedFiles.add("file-b"); updateFeedbackControls();'); assert.equal(h.el("feedback-confirm").disabled, false);
  h.el("feedback-confirm").checked = true; h.run("updateFeedbackControls()"); assert.equal(h.el("feedback-export").disabled, false);
  h.run("feedbackDraftEdited()");
  assert.equal(h.run("feedbackPreview"), null); assert.equal(h.el("feedback-confirm").checked, false); assert.equal(h.el("feedback-export").disabled, true);
}
async function stalePreviewFileCannotCountAsReviewed() {
  const h = harness(); installFeedback(h); h.assign("feedbackPreview", preview());
  const first = h.run('viewFeedbackPreviewFile("file-a")'), second = h.run('viewFeedbackPreviewFile("file-b")');
  h.requests[1].resolve({ok:true,text:async () => "second file"}); await second;
  h.requests[0].resolve({ok:true,text:async () => "stale first file"}); await first;
  assert.equal(h.el("feedback-preview-text").textContent, "second file");
  assert.deepEqual(h.snapshot("[...feedbackViewedFiles]"), ["file-b"]); assert.equal(h.el("feedback-confirm").disabled, true);
}
async function editedDraftRejectsPendingPreview() {
  const h = harness(); installFeedback(h);
  const pending = h.run("generateFeedbackPreview()"); assert.equal(h.requests.length, 1);
  h.run('feedbackDraft("source-a").line_numbers = [2]; feedbackDraftEdited();');
  h.requests[0].resolve(preview()); await pending;
  assert.equal(h.run("feedbackPreview"), null); assert.equal(h.el("feedback-export").disabled, true);
  assert.equal(h.requests.length, 1, "An obsolete generated preview is not opened");
}
async function sourceConflictInvalidatesPreviewAndExport() {
  const h = harness(); installFeedback(h); h.assign("feedbackPreview", preview());
  const pending = h.run('viewFeedbackPreviewFile("file-a")');
  h.requests[0].resolve({ok:false,status:409,statusText:"Conflict",json:async () => ({detail:"source changed"})}); await pending;
  assert.equal(h.run("feedbackNeedsRefresh"), true); assert.equal(h.run("feedbackPreview"), null);
  assert.equal(h.el("feedback-confirm").disabled, true); assert.equal(h.el("feedback-generate").disabled, true);
  assert.equal(h.el("feedback-export").disabled, true); assert.equal(h.requests.length, 1);
  assert.match(h.el("feedback-status").textContent, /记录或素材已经变化/);
}
async function navigationCannotCompleteOldFeedbackDownload() {
  const h = harness(); installFeedback(h); h.assign("feedbackPreview", preview());
  h.run('feedbackViewedFiles = new Set(["file-a", "file-b"]);'); h.el("feedback-confirm").checked = true;
  const pending = h.run("exportFeedback()"); h.run('leaveFeedbackView(); activeView = "runs";');
  h.requests[0].resolve({download_url:"/api/acceptance/ledgers/authored-a/feedback/exports/authored-preview",filename:"authored.zip"}); await pending;
  assert.deepEqual(h.downloads, []); assert.equal(h.el("feedback-confirm").checked, false);
}
async function masksUseNaturalPixelCoordinates() {
  const h = harness(); h.el("feedback-image-canvas").width = 640; h.el("feedback-image-canvas").height = 384;
  assert.deepEqual(h.snapshot("feedbackCanvasPoint({clientX:170, clientY:116})"), {x:320,y:192});
  assert.deepEqual(h.snapshot("feedbackCanvasPoint({clientX:-20, clientY:999})"), {x:0,y:384});
  h.run("feedbackMaskPointer = {x:10.8, y:20.4}");
  assert.deepEqual(h.snapshot("feedbackPointerRectangle({x:2.3,y:5.9})"), {x:2,y:5,width:9,height:16});
}
async function downloadsStayWithinTheirLocalRecord() {
  const h = harness();
  assert.equal(h.run('safeAcceptanceDownload("/api/acceptance/exports/authored")'), "/api/acceptance/exports/authored");
  for (const path of ["https://example.test/package", "//example.test/package", "/api/acceptance/exports/../other", "/api/acceptance/exports/a?other=1"]) {
    h.assign("testPath", path); assert.throws(() => h.run("safeAcceptanceDownload(testPath)"));
  }
  assert.throws(() => h.run('safeFeedbackDownload("/api/acceptance/ledgers/other/feedback/exports/a", "authored-a")'));
}

function savedRuns() {
  return [
    {attempt_id:"a".repeat(32),state:"registered",evidence_availability:"available",result:{status:"completed"},
      producer:{kind:"workbench_offline_run",scope:"project_owned_synthetic_fixture",real_client_result:false}},
    {attempt_id:"b".repeat(32),state:"registered",evidence_availability:"available",result:{status:"taken_over"},
      producer:{kind:"owned_live_route_execution",scope:"project_owned_live_synthetic_route",real_client_result:false}}
  ];
}
function savedProjection() {
  return {projection_id:"d".repeat(64),attempt_id:savedRuns()[1].attempt_id,producer:savedRuns()[1].producer,
    trace:{requested:{offset:0,limit:2},returned_range:{start:0,end_exclusive:2}},
    screenshots:[{sequence:1,available:true},{sequence:999999,available:false,reason:"not_saved"}],ready_for_user_acceptance:false};
}
function savedInventory(projections = []) {
  return {sources:[],ledger_revision:7,saved_run_evidence:{runs:savedRuns()},saved_run_projections:projections,
    saved_run_projection_ids:projections.map(row => row.projection_id)};
}
function installProjectionForm(h, frames = "1") {
  installFeedback(h); h.assign("acceptanceLedgerId", "authored-a");
  h.el("feedback-saved-run-select").value = savedRuns()[1].attempt_id;
  h.el("feedback-trace-offset").value = "0"; h.el("feedback-trace-limit").value = "2";
  h.el("feedback-frame-sequences").value = frames;
}
async function frameTokensNeverSelectUnrequestedZero() {
  for (const input of ["1,", ",1", "1, ,2", "1,1", "1e2", "0x10", "-1", "1000000"]) {
    const h = harness(); installProjectionForm(h, input); await h.run("createSavedRunProjection()");
    assert.equal(h.requests.length, 0, `Invalid frame input was sent: ${input}`);
    assert.match(h.el("feedback-run-projection-status").textContent, /截图序号/);
  }
  const h = harness(); installProjectionForm(h, " 0, 1 "); const pending = h.run("createSavedRunProjection()");
  assert.deepEqual([...h.requests[0].body.frame_sequences], [0,1]);
  h.requests[0].reject(Object.assign(new Error("authored bounded response"), {status:400})); await pending;
}
async function longOwnedTraceRemainsBoundedWithoutOfflineOffsetCap() {
  const h = harness(); installProjectionForm(h, ""); h.el("feedback-trace-offset").value = "1000000";
  const pending = h.run("createSavedRunProjection()");
  assert.equal(h.requests[0].body.trace_offset, 1000000); assert.equal(h.requests[0].body.trace_limit, 2);
  assert.deepEqual([...h.requests[0].body.frame_sequences], []);
  h.requests[0].reject(Object.assign(new Error("authored bounded response"), {status:400})); await pending;
  for (const [offset,limit] of [["", "2"], ["9007199254740992", "2"], ["0", "65"]]) {
    h.el("feedback-trace-offset").value = offset; h.el("feedback-trace-limit").value = limit;
    await h.run("createSavedRunProjection()"); assert.equal(h.requests.length, 1);
  }
}
async function twoProducerSelectionShowsActualScope() {
  const h = harness(); h.run('activeView = "feedback"; acceptanceLedgerId = "authored-a";');
  const pending = h.run("loadFeedback()"); h.requests[0].resolve(detail()); h.requests[1].resolve(savedInventory()); await pending;
  const options = h.el("feedback-saved-run-select").children;
  assert.match(options[0].textContent, /离线工作台（合成）/); assert.match(options[1].textContent, /项目自有路线（合成）/);
  assert.match(h.el("feedback-saved-run-scope").textContent, /project_owned_synthetic_fixture/);
  h.el("feedback-saved-run-select").value = savedRuns()[1].attempt_id;
  h.handlers.get("feedback-saved-run-select:change")();
  assert.match(h.el("feedback-saved-run-scope").textContent, /project_owned_live_synthetic_route/);
  assert.match(h.el("feedback-saved-run-scope").textContent, /非真实客户端结果/);
  assert.equal(h.requests.length, 2, "Changing a producer only changes the displayed selection");
}
async function savedMissingScreenshotsRemainVisibleAfterRefresh() {
  const h = harness(); h.run('activeView = "feedback"; acceptanceLedgerId = "authored-a";');
  for (let read = 0; read < 2; read++) {
    const start = h.requests.length, pending = h.run("loadFeedback()");
    h.requests[start].resolve(detail()); h.requests[start + 1].resolve(savedInventory([savedProjection()])); await pending;
    assert.equal(h.el("feedback-projection-history").classList.contains("hidden"), false);
    const content = h.el("feedback-projection-list").textContent;
    assert.match(content, /截图 1：已保存/); assert.match(content, /截图 999999：原任务未保存（not_saved）/);
    assert.match(content, /未使用邻帧替代/); assert.match(content, /实际读取第 0–2 行/);
    assert.match(content, /project_owned_live_synthetic_route/);
    assert.equal(h.el("feedback-confirm").checked, false); assert.equal(h.el("feedback-export").disabled, true);
  }
  h.assign("acceptanceLedgerId", ""); await h.run("loadFeedback()");
  assert.equal(h.el("feedback-projection-history").classList.contains("hidden"), true);
  assert.equal(h.el("feedback-projection-list").textContent, "");
}
async function pendingProjectionFreezesParametersAndClearsConsent() {
  const h = harness(); installProjectionForm(h); h.assign("feedbackPreview", preview());
  h.run('feedbackViewedFiles = new Set(["file-a", "file-b"]);'); h.el("feedback-confirm").checked = true;
  const pending = h.run("createSavedRunProjection()");
  for (const id of ["feedback-saved-run-select","feedback-trace-offset","feedback-trace-limit","feedback-frame-sequences"]) assert.equal(h.el(id).disabled, true);
  assert.equal(h.run("feedbackPreview"), null); assert.equal(h.el("feedback-confirm").checked, false);
  assert.equal(h.el("feedback-export").disabled, true); assert.match(h.el("feedback-run-projection-status").textContent, /请求截图 1/);
  await h.run("createSavedRunProjection()"); assert.equal(h.requests.length, 1);
  h.requests[0].resolve(savedProjection()); await h.settle();
  h.requests[1].resolve(detail()); h.requests[2].resolve(savedInventory([savedProjection()])); await pending;
  assert.match(h.el("feedback-projection-list").textContent, /not_saved/);
  assert.equal(h.el("feedback-confirm").checked, false); assert.equal(h.el("feedback-export").disabled, true);
}
async function projectionConflictClearsConsentWithoutRetry() {
  const h = harness(); installProjectionForm(h); h.assign("feedbackPreview", preview()); h.el("feedback-confirm").checked = true;
  const pending = h.run("createSavedRunProjection()");
  h.requests[0].reject(Object.assign(new Error("saved source changed"), {status:409})); await pending;
  assert.equal(h.run("feedbackNeedsRefresh"), true); assert.equal(h.run("feedbackPreview"), null);
  assert.equal(h.el("feedback-confirm").checked, false); assert.equal(h.el("feedback-export").disabled, true);
  await h.run("createSavedRunProjection()"); assert.equal(h.requests.length, 1);
  assert.match(h.el("feedback-status").textContent, /重新读取/);
}
async function lateProjectionCannotReplaceAnotherLedger() {
  const h = harness(); installProjectionForm(h); const pending = h.run("createSavedRunProjection()");
  h.run('leaveFeedbackView(); activeView = "acceptance"; acceptanceLedgerId = "authored-b";');
  h.run('activeView = "feedback"; feedbackLedgerId = "authored-b";'); h.el("feedback-run-projection-status").textContent = "new ledger";
  h.requests[0].resolve(savedProjection()); await pending;
  assert.equal(h.run("feedbackLedgerId"), "authored-b"); assert.equal(h.el("feedback-run-projection-status").textContent, "new ledger");
  assert.equal(h.requests.length, 1); assert.deepEqual(h.downloads, []);
}
async function ownedImportFreezesPathAndIgnoresLateNavigation() {
  const h = harness(); installDetail(h, detail("authored-a", false)); h.el("owned-route-evidence-path").value = "/authored/owned-route";
  const pending = h.run("importOwnedRouteEvidence()");
  assert.equal(h.el("owned-route-evidence-path").disabled, true); assert.equal(h.requests[0].path, "owned-route-evidence/import");
  assert.equal(h.requests[0].body.route_path, "/authored/owned-route");
  h.run('leaveAcceptanceView(); activeView = "feedback";'); h.assign("acceptanceLedgerId", "authored-b"); h.run('activeView = "acceptance";');
  h.el("owned-route-evidence-status").textContent = "new ledger";
  h.requests[0].resolve({attempt_id:savedRuns()[1].attempt_id}); await pending;
  assert.equal(h.run("acceptanceLedgerId"), "authored-b"); assert.equal(h.el("owned-route-evidence-status").textContent, "new ledger");
  assert.equal(h.requests.length, 1); assert.deepEqual(h.downloads, []);
}
async function invalidProducerCannotBeProjectedButRemainsDocumented() {
  const h = harness(), inventory = savedInventory(); inventory.saved_run_evidence.runs[1].evidence_availability = "invalid";
  h.run('activeView = "feedback"; acceptanceLedgerId = "authored-a";'); const pending = h.run("loadFeedback()");
  h.requests[0].resolve(detail()); h.requests[1].resolve(inventory); await pending;
  assert.deepEqual(h.el("feedback-saved-run-select").children.map(option => option.value), [savedRuns()[0].attempt_id]);
  const value = detail("authored-a", false); value.saved_run_evidence = inventory.saved_run_evidence; installDetail(h, value);
  assert.match(h.el("acceptance-saved-run-list").textContent, /当前副本不可用/);
  assert.equal(h.run("acceptanceDetail.ledger.ready_for_user_acceptance"), false); assert.equal(h.el("acceptance-submit").disabled, true);
}
function recordingSession(nominal = false) {
  return {session_id:(nominal ? "2" : "1").repeat(64),label:nominal ? "录像 · 自制名义时间" : "录像 · 自制 PTS",frame_count:4,source_start_frame:"9007199254740990",
    timing:{accuracy:nominal ? "nominal_fps_only" : "source_pts",timebase:nominal ? "nominal_fps_user" : "video_presentation_ticks",fps:nominal ? 25 : null,video_clock:nominal ? null : {stream_index:0,numerator:1,denominator:90000}},
    is_execution_attempt:false,ready_for_user_acceptance:false};
}
function recordingProjection() {
  const session = recordingSession();
  return {projection_id:"3".repeat(64),session_id:session.session_id,frame_count:4,source_start_frame:session.source_start_frame,timing:session.timing,
    selected_range:{start:1,end_exclusive:4},selected_frame_count:3,omitted_before:1,omitted_after:0,
    frames:[
      {source_id:"recording-frame-a",sequence:1,source_frame_index:"9007199254740991",timestamp_ms:"0",pts:"9007199254740994"},
      {source_id:"recording-frame-b",sequence:2,source_frame_index:"9007199254740992",timestamp_ms:"1",pts:"9007199254741084"},
      {source_id:"recording-frame-c",sequence:3,source_frame_index:"9007199254740993",timestamp_ms:"2",pts:"9007199254741173"}],ready_for_user_acceptance:false};
}
function recordingInventory(withSources = false) {
  const projection = recordingProjection();
  return {...savedInventory(),recording_evidence:{configured:true,sessions:[recordingSession(),recordingSession(true)],is_execution_attempt:false},
    recording_projections:[projection],sources:withSources ? projection.frames.map(frame => ({source_id:frame.source_id,kind:"png",local_label:"自制录像帧 "+frame.sequence,bytes:100,sha256:"a".repeat(64)})) : []};
}
function installRecordingForm(h) {
  installFeedback(h); h.assign("feedbackInventory",recordingInventory()); h.assign("acceptanceLedgerId","authored-a");
  h.el("feedback-recording-select").value = recordingSession().session_id;
  h.el("feedback-recording-start").value = "1"; h.el("feedback-recording-count").value = "3";
}
async function recordingCatalogDistinguishesExactAndNominalTime() {
  const h = harness(); h.run('activeView = "feedback"; acceptanceLedgerId = "authored-a";');
  const pending = h.run("loadFeedback()"); h.requests[0].resolve(detail()); h.requests[1].resolve(recordingInventory()); await pending;
  assert.match(h.el("feedback-recording-scope").textContent,/source_pts/);
  assert.match(h.el("feedback-recording-scope").textContent,/9007199254740990/);
  assert.match(h.el("feedback-recording-scope").textContent,/不是本软件执行任务的结果/);
  h.el("feedback-recording-select").value = recordingSession(true).session_id;
  h.handlers.get("feedback-recording-select:change")();
  assert.match(h.el("feedback-recording-scope").textContent,/nominal_fps_only/);
  assert.match(h.el("feedback-recording-scope").textContent,/没有原始 PTS/);
  assert.equal(h.requests.length,2);
}
async function recordingHistoryRetainsExactDecimalsAfterRefresh() {
  const h = harness(); h.run('activeView = "feedback"; acceptanceLedgerId = "authored-a";');
  for (let read=0; read<2; read++) {
    const start=h.requests.length,pending=h.run("loadFeedback()");
    h.requests[start].resolve(detail()); h.requests[start+1].resolve(recordingInventory()); await pending;
    assert.equal(h.el("feedback-recording-history").classList.contains("hidden"),false);
    const text=h.el("feedback-recording-projection-list").textContent;
    for (const exact of ["9007199254740993","9007199254740994","9007199254741084","9007199254741173"]) assert.ok(text.includes(exact));
    assert.equal(h.el("feedback-confirm").checked,false);
  }
  assert.throws(()=>h.run("feedbackDecimal(9007199254740992)"),/精确十进制/);
  h.assign("acceptanceLedgerId",""); await h.run("loadFeedback()");
  assert.equal(h.el("feedback-recording-projection-list").textContent,"");
}
async function recordingProjectionRejectsInvalidRanges() {
  const h=harness();installRecordingForm(h);
  for (const [start,count] of [["","1"],["-1","1"],["0","17"],["3","2"],["1.5","1"],["0","0"],["0","1e0"]]) {
    h.el("feedback-recording-start").value=start;h.el("feedback-recording-count").value=count;
    await h.run("createRecordingProjection()");assert.equal(h.requests.length,0);
    assert.match(h.el("feedback-recording-status").textContent,/连续 1–16 帧/);
  }
}
async function recordingProjectionFreezesParametersAndClearsPreview() {
  const h=harness();installRecordingForm(h);h.assign("feedbackPreview",preview());h.el("feedback-confirm").checked=true;
  const pending=h.run("createRecordingProjection()");
  assert.equal(h.requests[0].path,"acceptance/ledgers/authored-a/feedback/recording-projections");
  assert.deepEqual(JSON.parse(JSON.stringify(h.requests[0].body)),{session_id:recordingSession().session_id,expected_revision:7,start_sequence:1,frame_count:3});
  for (const id of ["feedback-recording-select","feedback-recording-start","feedback-recording-count","feedback-recording-create"]) assert.equal(h.el(id).disabled,true);
  assert.equal(h.run("feedbackPreview"),null);assert.equal(h.el("feedback-confirm").checked,false);
  await h.run("createRecordingProjection()");assert.equal(h.requests.length,1);
  h.requests[0].resolve(recordingProjection());await h.settle();h.requests[1].resolve(detail());h.requests[2].resolve(recordingInventory());await pending;
  assert.equal(h.run("feedbackDrafts.size"),0,"New recording frames remain opt-in");
  assert.equal(h.el("feedback-export").disabled,true);
}
async function recordingProjectionConflictAndLateResponseCannotResumeConsent() {
  const h=harness();installRecordingForm(h);const pending=h.run("createRecordingProjection()");
  h.requests[0].reject(Object.assign(new Error("recording changed"),{status:409}));await pending;
  assert.equal(h.run("feedbackNeedsRefresh"),true);assert.equal(h.el("feedback-export").disabled,true);
  await h.run("createRecordingProjection()");assert.equal(h.requests.length,1);
  const next=harness();installRecordingForm(next);const late=next.run("createRecordingProjection()");
  next.run('leaveFeedbackView(); activeView="acceptance"; acceptanceLedgerId="authored-b";');
  next.run('activeView="feedback"; feedbackLedgerId="authored-b";');next.el("feedback-recording-status").textContent="new ledger";
  next.requests[0].resolve(recordingProjection());await late;
  assert.equal(next.el("feedback-recording-status").textContent,"new ledger");assert.equal(next.requests.length,1);assert.deepEqual(next.downloads,[]);
}
async function multipleRecordingProjectionsAreBlockedWithoutDroppingSelections() {
  const h=harness();installFeedback(h);const inventory=recordingInventory(true),second=recordingProjection();
  second.projection_id="4".repeat(64);second.frames=[{...second.frames[0],source_id:"other-recording-frame"}];second.selected_frame_count=1;
  inventory.recording_projections.push(second);inventory.sources.push({source_id:"other-recording-frame",kind:"png",local_label:"other authored frame",bytes:100,sha256:"b".repeat(64)});
  inventory.sources.push({source_id:"ordinary-run",kind:"text",local_label:"run.txt",bytes:12,sha256:"c".repeat(64)});
  h.assign("feedbackInventory",inventory);
  h.run('feedbackDraft("recording-frame-a").included=true;feedbackDraft("other-recording-frame").included=true;feedbackDraft("ordinary-run").included=true;feedbackDraft("ordinary-run").line_numbers=[1];updateFeedbackControls();');
  assert.equal(h.el("feedback-generate").disabled,true);assert.match(h.el("feedback-recording-selection-note").textContent,/只能包含一个录像帧段/);
  await h.run("generateFeedbackPreview()");assert.equal(h.requests.length,0);
  assert.equal(h.run('feedbackDraft("other-recording-frame").included'),true);
  h.run('feedbackDraft("other-recording-frame").included=false;feedbackDraftEdited();');
  assert.equal(h.el("feedback-generate").disabled,false,"One recording plus ordinary run evidence is allowed");
}
async function previewTimelineMatchesActualSelectedOutputFiles() {
  const h=harness(),projection=recordingProjection(),files=[
    {source_id:"recording-frame-a",file_id:"selected-a",archive_path:"files/001.png",media_type:"image/png"},
    {source_id:"recording-frame-c",file_id:"selected-c",archive_path:"files/002.png",media_type:"image/png"}];
  projection.frames[2].timestamp_ms="39614081238685424723062562470000";
  const value={files,manifest:{files,context:{recording_projection:{...projection,frames:[projection.frames[0],projection.frames[2]],omitted_ranges:[{start:0,end_exclusive:1},{start:2,end_exclusive:3}]}}}};
  h.assign("timelinePreview",value);h.run("renderFeedbackPreviewRecording(timelinePreview)");
  const table=h.el("feedback-preview-recording-frames").textContent;
  for (const exact of ["9007199254740993","9007199254740994","9007199254741173","39614081238685424723062562470000","files/001.png","files/002.png"]) assert.ok(table.includes(exact));
  assert.ok(!table.includes("9007199254741084"),"Unselected frame has no output-time row");
  assert.match(h.el("feedback-preview-recording-omitted").textContent,/\[0, 1\).*\[2, 3\)/);
  assert.match(h.el("feedback-preview-recording-omitted").textContent,/当前已导入会话/);
  assert.match(h.el("feedback-preview-recording-omitted").textContent,/不代表原视频全长覆盖/);
  value.manifest.files=files.slice(0,1);h.assign("timelinePreview",value);
  assert.throws(()=>h.run("renderFeedbackPreviewRecording(timelinePreview)"),/实际输出 PNG 不一致/);
  assert.equal(h.el("feedback-preview-recording").classList.contains("hidden"),true);
}

function practiceInventory(id = "a".repeat(32)) {
  const definitions = [["diagnostic","json","诊断说明",["scene-start","target-wait"]],
    ["events","json","演示事件记录",["scene-start","target-wait"]],
    ["start-frame","png","演练开始画面",["scene-start"]],["wait-frame","png","演示等待画面",["target-wait"]]];
  const assets = definitions.map(([asset_id,kind,label,event_ids],index)=>({asset_id,kind,label,event_ids,source_id:id+"-"+asset_id,frame_sequence:index<2?null:index-2}));
  const sources = assets.map(asset=>({source_id:asset.source_id,kind:asset.kind,local_label:asset.label,sha256:"b".repeat(64),bytes:100}));
  return {practice_id:id,scope:"self_authored_feedback_practice",sources,ready_for_user_acceptance:false,
    example:{example_id:"target-wait-v1",title:"自制等待演练",description:"公开自制素材，不读取游戏或录像。",scope:"self_authored_feedback_practice",source_manifest_sha256:"c".repeat(64),capture_sha256:"d".repeat(64),assets,
      events:[{event_id:"scene-start",label:"演示开始",frame_asset_id:"start-frame",sequence:0,illustrated_time_ms:"0",code:"example_start"},{event_id:"target-wait",label:"演示目标等待",frame_asset_id:"wait-frame",sequence:1,illustrated_time_ms:"1000",code:"example_target_wait"}]},
    observed_environment:{operating_system:"Linux",architecture:"x86_64",python_version:"3.12.0",package_version:null},
    default_selections:sources.map(source=>({source_id:source.source_id,expected_sha256:source.sha256,rectangles:[],json_fields:source.kind==="json"?[{line:1,pointer:"/message"},{line:1,pointer:"/status"}]:[],redact_literals:[]}))};
}
function practiceCatalog() { return {examples:[practiceInventory().example],ready_for_user_acceptance:false}; }
function practiceSourceDetail() { return {fields:[{line:1,pointer:"/message",label:"message",value:"Authored exercise only",selectable:true},{line:1,pointer:"/status",label:"status",value:"illustrated_wait",selectable:true}]}; }
function installPractice(h, data = practiceInventory()) {
  h.run('activeView="feedback";feedbackMode="practice";feedbackLedgerId="";');
  h.assign("feedbackPracticeId",data.practice_id);h.assign("feedbackPracticeSession",data);h.assign("feedbackInventory",data);
}
function practicePreview(data = practiceInventory(), ids = ["diagnostic","start-frame"]) {
  const selected = data.example.assets.filter(asset=>ids.includes(asset.asset_id));
  const files = selected.map((asset,index)=>({source_id:asset.source_id,file_id:"file-"+index,archive_path:"evidence/file-"+index+(asset.kind==="png"?".png":".json"),media_type:asset.kind==="png"?"image/png":"application/json",bytes:30,transform:{selected_field_count:1}}));
  const context = {context_scope:"feedback_practice_only",practice_id:data.practice_id,observed_environment:data.observed_environment,ready_for_user_acceptance:false,
    practice:{example_id:data.example.example_id,source_manifest_sha256:data.example.source_manifest_sha256,capture_sha256:data.example.capture_sha256,scope:data.scope,
      selected_assets:selected.map(asset=>({...asset,coverage:asset.kind==="png"?"visible_pixels_only":"selected_fields_only"})),omitted_asset_ids:data.example.assets.filter(asset=>!ids.includes(asset.asset_id)).map(asset=>asset.asset_id),events:data.example.events}};
  return {preview_id:"e".repeat(32),preview_sha256:"f".repeat(64),files,context,manifest:{context,files},ready_for_user_acceptance:false};
}
async function practiceCatalogRequiresExplicitStartWithoutLedger() {
  const h=harness();h.run('activeView="feedback";acceptanceLedgerId="";');await h.run("loadFeedback()");
  assert.equal(h.requests.length,0);assert.equal(h.el("feedback-practice-show").disabled,false);
  await h.run("startFeedbackPractice()");assert.equal(h.requests.length,0,"An unread catalog cannot start a session");
  const catalog=h.run("showFeedbackPracticeCatalog()");assert.equal(h.requests[0].path,"feedback-practice");
  await h.run("startFeedbackPractice()");assert.equal(h.requests.length,1,"A pending catalog cannot start a session");
  h.requests[0].resolve(practiceCatalog());await catalog;
  assert.match(h.el("feedback-practice-assets").textContent,/演练开始画面/);assert.match(h.el("feedback-practice-events").textContent,/演示目标等待/);
  assert.equal(h.requests.length,1,"Catalog read is not consent to create a session");assert.equal(h.el("feedback-practice-start").disabled,false);
  const started=h.run("startFeedbackPractice()");assert.equal(h.el("feedback-practice-start").disabled,true);
  assert.deepEqual(JSON.parse(JSON.stringify(h.requests[1].body)),{example_id:"target-wait-v1",confirmed:true});
  assert.equal(h.requests[1].path,"feedback-practice/sessions");
  h.requests[1].resolve(practiceInventory());await h.settle();h.requests[2].resolve(practiceSourceDetail());await started;
  assert.equal(h.run("feedbackMode"),"practice");assert.equal(h.run("feedbackLedgerId"),"");assert.equal(h.run("acceptanceLedgerId"),"");
  assert.equal(h.run("feedbackSelections().length"),4);assert.equal(h.run("location.hash"),"feedback/practice/"+"a".repeat(32));
  assert.ok(h.requests.every(request=>!request.path.startsWith("acceptance/")));
  assert.equal(h.el("feedback-confirm").checked,false);assert.equal(h.el("feedback-export").disabled,true);
}
async function practiceReloadRestoresOnlyItsOwnUnselectedSources() {
  const h=harness();installPractice(h);h.assign("acceptanceLedgerId","existing-real-ledger");
  h.run("applyFeedbackPracticeDefaults()");h.el("feedback-confirm").checked=true;
  const pending=h.run("loadFeedback()");assert.equal(h.requests[0].path,"feedback-practice/sessions/"+"a".repeat(32));
  h.requests[0].resolve(practiceInventory());await h.settle();h.requests[1].resolve(practiceSourceDetail());await pending;
  assert.equal(h.run("feedbackSelections().length"),0);assert.equal(h.run("acceptanceLedgerId"),"existing-real-ledger");
  assert.equal(h.el("feedback-confirm").checked,false);assert.equal(h.el("feedback-export").disabled,true);
  assert.equal(h.el("feedback-choose-ledger").classList.contains("hidden"),true);
  assert.equal(h.el("feedback-saved-runs").classList.contains("hidden"),true);
  assert.ok(h.requests.every(request=>request.path.startsWith("feedback-practice/")));
}
async function latePracticeCatalogOrStartCannotChangeAnotherMode() {
  const h=harness();h.run('activeView="feedback";');const reading=h.run("showFeedbackPracticeCatalog()");
  h.run("closeFeedbackPracticeCatalog()");h.requests[0].resolve(practiceCatalog());await reading;
  assert.equal(h.el("feedback-practice-catalog").classList.contains("hidden"),true);
  h.assign("feedbackPracticeCatalog",practiceCatalog());h.el("feedback-practice-select").value="target-wait-v1";
  await h.run("startFeedbackPractice()");assert.equal(h.requests.length,1,"A closed range does not start a session");h.run('show("feedback-practice-catalog",true);');
  const started=h.run("startFeedbackPractice()");
  h.run('leaveFeedbackView();activeView="acceptance";acceptanceLedgerId="new-real-ledger";');
  h.requests[1].resolve(practiceInventory());await started;
  assert.equal(h.run("feedbackMode"),"ledger");assert.equal(h.run("acceptanceLedgerId"),"new-real-ledger");assert.equal(h.run("location.hash"),"");
  assert.equal(h.requests.length,2);assert.deepEqual(h.downloads,[]);
}
async function practiceAllSelectionPreservesMasksAndInvalidatesConsent() {
  const h=harness(),data=practiceInventory();installPractice(h,data);
  const id=data.example.assets.find(asset=>asset.kind==="png").source_id;
  h.assign("selectedPracticeImage",id);h.run('feedbackDraft(selectedPracticeImage).rectangles=[{x:1,y:2,width:3,height:4}];');
  h.assign("feedbackPreview",practicePreview());h.el("feedback-confirm").checked=true;
  h.run("useAllFeedbackPracticeContent()");assert.equal(h.run("feedbackSelections().length"),4);
  assert.deepEqual(h.snapshot("feedbackDraft(selectedPracticeImage).rectangles"),[{x:1,y:2,width:3,height:4}]);
  assert.equal(h.run("feedbackPreview"),null);assert.equal(h.el("feedback-confirm").checked,false);
  const invalid=practiceInventory();invalid.default_selections[0].source_id="foreign-session-source";h.assign("feedbackPracticeSession",invalid);
  assert.throws(()=>h.run("applyFeedbackPracticeDefaults()"),/当前素材不一致/);
}
async function practicePreviewHasNoLedgerRevisionAnd409CannotRetry() {
  const h=harness(),data=practiceInventory();installPractice(h,data);
  h.assign("selectedPracticeText",data.sources[0].source_id);h.run('feedbackDraft(selectedPracticeText).included=true;feedbackDraft(selectedPracticeText).json_fields=[{line:1,pointer:"/message"}];');
  const pending=h.run("generateFeedbackPreview()");assert.equal(h.requests[0].path,"feedback-practice/sessions/"+data.practice_id+"/previews");
  assert.deepEqual(Object.keys(h.requests[0].body),["selections"]);
  h.requests[0].reject(Object.assign(new Error("fixed source changed"),{status:409}));await pending;
  assert.equal(h.run("feedbackNeedsRefresh"),true);assert.equal(h.run("feedbackPreview"),null);assert.equal(h.el("feedback-confirm").checked,false);
  await h.run("generateFeedbackPreview()");assert.equal(h.requests.length,1);assert.equal(h.el("feedback-export").disabled,true);
}
async function practicePreviewShowsSelectedFieldsAndMissingAssets() {
  const h=harness(),data=practiceInventory(),value=practicePreview(data);installPractice(h,data);
  h.assign("practiceOutput",value);h.run("renderFeedbackPreviewPractice(practiceOutput)");
  const displayed=h.el("feedback-preview-practice-assets").textContent;
  assert.match(displayed,/诊断说明.*evidence\/file-0.json/);assert.match(displayed,/仅所选字段（1 项），不代表全文/);
  assert.match(displayed,/演练开始画面.*evidence\/file-1.png/);assert.match(displayed,/来源关联：演示开始/);
  assert.match(h.el("feedback-preview-practice-omitted").textContent,/演示事件记录、演示等待画面/);
  assert.match(h.el("feedback-preview-practice-scope").textContent,/创建本次演练时实际观察的环境：Linux/);
  value.manifest.context.practice_id="9".repeat(32);h.assign("practiceOutput",value);
  assert.throws(()=>h.run("renderFeedbackPreviewPractice(practiceOutput)"),/当前演练来源不一致/);
  assert.equal(h.el("feedback-preview-practice").classList.contains("hidden"),true);
  const mismatch=practicePreview(data);mismatch.manifest.files=mismatch.files.slice(0,1);h.assign("practiceOutput",mismatch);
  assert.throws(()=>h.run("renderFeedbackPreviewPractice(practiceOutput)"),/实际输出文件不一致/);
}
async function practiceAndLedgerIdenticalIdsStillRejectLateFilesAndExports() {
  const h=harness(),data=practiceInventory(),value=practicePreview(data);installPractice(h,data);
  h.assign("feedbackPreview",value);const reading=h.run('viewFeedbackPreviewFile("file-0")');
  h.run('feedbackMode="ledger";feedbackLedgerId=feedbackPracticeId;');
  h.requests[0].resolve({ok:true,text:async()=>"must not display"});await reading;
  assert.equal(h.run("feedbackViewedFiles.size"),0);assert.notEqual(h.el("feedback-preview-text").textContent,"must not display");
  const next=harness();installPractice(next,data);next.assign("feedbackPreview",value);
  next.run('feedbackViewedFiles=new Set(feedbackPreview.files.map(file=>file.file_id));');next.el("feedback-confirm").checked=true;
  const exporting=next.run("exportFeedback()");assert.equal(next.requests[0].path,"feedback-practice/sessions/"+data.practice_id+"/exports");
  next.run('leaveFeedbackView();feedbackMode="ledger";feedbackLedgerId=feedbackPracticeId;');
  next.requests[0].resolve({download_url:"/api/feedback-practice/sessions/"+data.practice_id+"/exports/abc",filename:"practice.zip"});await exporting;
  assert.deepEqual(next.downloads,[]);assert.equal(next.el("feedback-confirm").checked,false);
}
async function practiceRoutesAndDownloadsCannotCrossSessions() {
  const h=harness(),id="a".repeat(32);
  assert.equal(h.run('feedbackPracticeRoute("feedback/practice/'+id+'")'),id);
  for (const route of ["feedback", "feedback/practice/../ledger", "feedback/practice/https://invalid.test"]) assert.equal(h.run('feedbackPracticeRoute('+JSON.stringify(route)+')'),null);
  const allowed="/api/feedback-practice/sessions/"+id+"/exports/local123";
  h.assign("downloadPath",allowed);h.assign("practiceIdentity",id);assert.equal(h.run("safeFeedbackPracticeDownload(downloadPath,practiceIdentity)"),allowed);
  for (const bad of ["/api/feedback-practice/sessions/"+"b".repeat(32)+"/exports/local123","/api/acceptance/ledgers/"+id+"/feedback/exports/local123","https://invalid.test"+allowed,allowed+"/../another"]) {
    h.assign("downloadPath",bad);assert.throws(()=>h.run("safeFeedbackPracticeDownload(downloadPath,practiceIdentity)"),/当前独立演练会话/);
  }
}


function caseSession(ledger="a".repeat(32),id="b".repeat(32),revision=2,practiceId=null) {
  return {schema_version:1,case_session_id:id,ledger_id:ledger,case_id:"UA12",adapter:"feedback_practice_v1",revision,
    practice_id:practiceId,state:"open",events:[],operations:[],association_status:"observation_only",
    plan_sha256:"c".repeat(64),binding_sha256:"d".repeat(64),head_sha256:"e".repeat(64),
    ready_for_user_acceptance:false,is_execution_attempt:false,attempt_denominator_contribution:0};
}
function caseLedger(id="a".repeat(32)) {
  const value=detail(id);value.ledger.plan_snapshot.user_cases[0].id="UA12";value.ledger.user_cases[0].id="UA12";
  value.submission.can_record_user=false;return value;
}
function installFeedbackCase(h,session=caseSession(),data=practiceInventory()) {
  h.run('activeView="feedback";feedbackMode="case";feedbackLedgerId="";');
  h.assign("feedbackCaseLedgerId",session.ledger_id);h.assign("feedbackCaseSessionId",session.case_session_id);h.assign("feedbackCaseDetail",session);
  h.assign("feedbackPracticeId",session.practice_id||"");
  if(session.practice_id){h.assign("feedbackPracticeSession",data);h.assign("feedbackInventory",data);}
}
async function unqualifiedReportNeverUsesLegacyVerdictWrite() {
  const h=harness(),data=detail();data.submission.can_record_user=false;data.ledger.binding.release_configuration.release_id=null;installDetail(h,data);
  h.el("acceptance-choice").value="符合";h.el("acceptance-confirm").checked=true;
  const pending=h.run("submitAcceptanceResult()");assert.equal(h.requests[0].path,"acceptance/ledgers/authored-a/user-observations");
  assert.equal(h.requests[0].body.note,"");assert.equal(h.requests[0].body.case_session_id,null);
  h.requests[0].resolve(data);await pending;assert.equal(h.run("acceptanceDetail.submission.can_record_user"),false);
  assert.match(h.el("acceptance-record-status").textContent,/未生成验证通过结论/);
}
async function legacyObservationStoreIsReadOnlyAndHistoryRetained() {
  const h=harness(),data=detail();data.submission.storage_schema_version=1;data.submission.can_record_observation=false;data.submission.can_start_case_session=false;
  data.submission.observation_reasons=["旧数据库只读，需明确副本迁移。"];
  data.ledger.history=[{kind:"user",item_id:"UA01",revision:1,status:"failed",choice:"不符合",note:"Old failed result remains unchanged",evidence:[],failure:{message:"Original failure"}}];
  installDetail(h,data);const before=h.snapshot("acceptanceDetail.ledger.history");
  h.el("acceptance-confirm").checked=true;await h.run("submitAcceptanceResult()");
  assert.equal(h.requests.length,0);assert.equal(h.el("acceptance-choice").disabled,true);assert.equal(h.el("acceptance-export").disabled,false);
  assert.deepEqual(h.snapshot("acceptanceDetail.ledger.history"),before);assert.match(h.el("acceptance-history").textContent,/Original failure/);
}
async function reportedMatchAndEvidenceHaveSeparateMeaning() {
  const h=harness(),data=detail();data.ledger.user_cases[0]={...data.ledger.user_cases[0],status:"reported_match",effective_status:"reported_match",choice:"符合",association_status:"observation_only"};
  data.ledger.history=[{kind:"user_observation",schema_version:2,item_id:"UA01",revision:1,status:"reported_match",choice:"符合",note:"",evidence:[],association_status:"observation_only"}];
  installDetail(h,data);assert.equal(h.el("acceptance-case-state").textContent,"用户观察：符合");assert.ok(!h.el("acceptance-case-state").className.includes("success"));
  assert.match(h.el("acceptance-history").textContent,/未作验证结论/);assert.match(h.el("acceptance-history").textContent,/尚无自动证据/);
  assert.match(h.el("acceptance-case-association-status").textContent,/尚未接入/);
  data.ledger.user_cases[0].effective_status="evidence_unverified";data.ledger.evidence_issues=[{revision:1,reason:"case_evidence_unverified"}];installDetail(h,data);
  assert.equal(h.el("acceptance-case-state").textContent,"用户观察：符合");assert.ok(!h.el("acceptance-case-state").className.includes("success"));
  assert.match(h.el("acceptance-case-association-status").textContent,/证据当前不可核验/);assert.match(h.el("acceptance-history").textContent,/当前证据不可核验/);
}
async function caseCatalogNeverSelectsLatestAndLateSelectionIsIgnored() {
  const h=harness(),first=caseSession(),second=caseSession(undefined,"f".repeat(32),4);
  installDetail(h,caseLedger());assert.match(h.requests[0].path,/case-sessions\?case_id=UA12$/);
  h.requests[0].resolve({case_sessions:[second,first]});await h.settle();
  assert.equal(h.run("acceptanceCaseSession"),null);assert.equal(h.el("acceptance-case-session-select").value,"");
  h.el("acceptance-case-session-select").value=first.case_session_id;
  const pending=h.run("selectAcceptanceCaseSession()");assert.ok(h.requests[1].path.endsWith(first.case_session_id));
  h.run('acceptanceCaseRequestRevision++;acceptanceLedgerId="'+"9".repeat(32)+'";');
  h.requests[1].resolve(first);await pending;assert.equal(h.run("acceptanceCaseSession"),null);
  assert.equal(h.el("acceptance-confirm").checked,false);
}
async function explicitCaseStartFreezesLedgerAndNeverStartsAnExample() {
  const h=harness();installDetail(h,caseLedger());h.requests[0].resolve({case_sessions:[]});await h.settle();
  const pending=h.run("startAcceptanceCaseSession()"),request=h.requests[1];
  assert.equal(request.body.case_id,"UA12");assert.equal(request.body.expected_revision,7);assert.match(request.body.request_id,/^[0-9a-f]{32}$/);
  assert.equal(h.el("acceptance-case-start").disabled,true);request.resolve(caseSession());await pending;
  assert.equal(h.run("location.hash"),"feedback/case/"+"a".repeat(32)+"/"+"b".repeat(32));
  assert.equal(h.requests.length,2);assert.equal(h.run("acceptanceCaseSession.practice_id"),null);
}
async function selectedCaseIsRecheckedBeforeObservationAndNewEventsClearConsent() {
  const h=harness(),session=caseSession();installDetail(h,caseLedger());h.requests[0].resolve({case_sessions:[session]});await h.settle();
  h.assign("acceptanceCaseSession",session);h.el("acceptance-choice").value="符合";h.el("acceptance-confirm").checked=true;
  const pending=h.run("submitAcceptanceResult()");assert.equal(h.requests[1].body,undefined);
  h.requests[1].resolve(caseSession(undefined,undefined,3));await pending;
  assert.equal(h.requests.length,2,"Changed case revision must not be submitted under old confirmation");assert.equal(h.el("acceptance-confirm").checked,false);
  assert.match(h.el("acceptance-case-session-status").textContent,/尚未保存/);
  h.el("acceptance-confirm").checked=true;const saved=h.run("submitAcceptanceResult()");h.requests[2].resolve(caseSession(undefined,undefined,3));await h.settle();
  assert.equal(h.requests[3].body.expected_case_revision,3);assert.equal(h.requests[3].body.case_session_id,session.case_session_id);
  h.requests[3].resolve(caseLedger());await saved;
  assert.equal(h.el("acceptance-confirm").checked,false);
  h.requests[4].resolve({case_sessions:[caseSession(undefined,undefined,3)]});await h.settle();
}
async function notRunLeavesExistingCaseHistoryButAttachesNoExecution() {
  const h=harness(),session=caseSession();installDetail(h);h.assign("acceptanceCaseSession",session);
  h.el("acceptance-choice").value="未执行";h.el("acceptance-confirm").checked=true;h.run("updateAcceptanceControls()");
  assert.match(h.el("acceptance-submission-status").textContent,/不附带会话证据/);
  const pending=h.run("submitAcceptanceResult()");assert.equal(h.requests[0].body.case_session_id,null);assert.equal(h.requests[0].body.expected_case_revision,null);
  h.requests[0].resolve(detail());await pending;assert.equal(h.requests.length,1);
}
async function caseReloadRestoresOnlyExplicitIdentityAndNoSelections() {
  const h=harness(),session=caseSession(undefined,undefined,2,"a".repeat(32));installFeedbackCase(h,session);h.run("applyFeedbackPracticeDefaults()");h.el("feedback-confirm").checked=true;
  const pending=h.run("loadFeedback()");assert.equal(h.requests[0].path,"acceptance/ledgers/"+session.ledger_id+"/case-sessions/"+session.case_session_id);
  h.requests[0].resolve(session);await h.settle();assert.ok(h.requests[1].path.endsWith("/feedback-practice"));
  h.requests[1].resolve({case_session:session,result:practiceInventory()});await h.settle();h.requests[2].resolve(practiceSourceDetail());await pending;
  assert.equal(h.run("feedbackSelections().length"),0);assert.equal(h.el("feedback-confirm").checked,false);
  assert.equal(h.el("feedback-case-panel").classList.contains("hidden"),false);assert.match(h.el("feedback-case-status").textContent,/不能证明浏览器已经保存/);
  assert.ok(h.requests.every(r=>r.path.includes("/case-sessions/")));
}
async function casePreviewCarriesCurrentRevisionAndRequestIdentity() {
  const h=harness(),session=caseSession(undefined,undefined,2,"a".repeat(32));installFeedbackCase(h,session);h.run("applyFeedbackPracticeDefaults()");
  const pending=h.run("generateFeedbackPreview()");const request=h.requests[0];
  assert.ok(request.path.endsWith(session.case_session_id+"/previews"));assert.equal(request.body.expected_case_revision,2);assert.match(request.body.request_id,/^[0-9a-f]{32}$/);
  assert.equal(Object.hasOwn(request.body,"expected_revision"),false);
  request.resolve({case_session:caseSession(undefined,undefined,4,"a".repeat(32)),result:practicePreview(practiceInventory(),["diagnostic"])});await h.settle();
  h.requests[1].resolve({ok:true,text:async()=>"selected field"});await pending;
  assert.equal(h.run("feedbackCaseDetail.revision"),4);assert.equal(h.el("feedback-confirm").checked,false);
  h.el("feedback-confirm").checked=true;const exported=h.run("exportFeedback()");assert.equal(h.requests[2].body.expected_case_revision,4);
  assert.notEqual(h.requests[2].body.request_id,request.body.request_id);h.requests[2].reject(Object.assign(new Error("authored conflict"),{status:409}));await exported;
  assert.equal(h.run("feedbackNeedsRefresh"),true);assert.equal(h.run("feedbackPreview"),null);assert.equal(h.requests.length,3);
}
async function caseSwitchRejectsLateFileAndDownloadEvenForSamePractice() {
  for(const action of ["file","export"]){
    const h=harness(),session=caseSession(undefined,undefined,2,"a".repeat(32));installFeedbackCase(h,session);h.assign("feedbackPreview",practicePreview(practiceInventory(),["diagnostic"]));
    h.run('feedbackViewedFiles=new Set(["file-0"]);');h.el("feedback-confirm").checked=true;
    const pending=h.run(action==="file"?'viewFeedbackPreviewFile("file-0")':"exportFeedback()");
    h.assign("feedbackCaseSessionId","f".repeat(32));
    h.requests[0].resolve(action==="file"?{ok:true,text:async()=>"late previous case"}:{case_session:session,result:{download_url:"/api/acceptance/ledgers/"+session.ledger_id+"/case-sessions/"+session.case_session_id+"/exports/one"}});
    await pending;assert.deepEqual(h.downloads,[]);assert.notEqual(h.el("feedback-preview-text").textContent,"late previous case");
  }
}
async function caseRoutesAndDownloadsCannotCrossLedgerSessionOrMode() {
  const h=harness(),session=caseSession(),path="/api/acceptance/ledgers/"+session.ledger_id+"/case-sessions/"+session.case_session_id+"/exports/opaque-file";
  h.assign("caseFixture",session);h.assign("caseDownload",path);
  assert.deepEqual(h.snapshot('feedbackCaseRoute("feedback/case/"+caseFixture.ledger_id+"/"+caseFixture.case_session_id)'),{ledger_id:session.ledger_id,case_session_id:session.case_session_id});
  assert.equal(h.run("safeFeedbackCaseDownload(caseDownload,caseFixture.ledger_id,caseFixture.case_session_id)"),path);
  for(const bad of [path.replace(session.ledger_id,"f".repeat(32)),path.replace(session.case_session_id,"e".repeat(32)),"/api/feedback-practice/sessions/"+session.ledger_id+"/exports/opaque-file",path+"?next=other"]){h.assign("caseDownload",bad);assert.throws(()=>h.run("safeFeedbackCaseDownload(caseDownload,caseFixture.ledger_id,caseFixture.case_session_id)"));}
}

function environmentCase(state=null,id="b".repeat(32),revision=state?2:0,requestId="1".repeat(32)) {
  const session=caseSession("a".repeat(32),id,revision);delete session.practice_id;
  Object.assign(session,{case_id:"UA02",adapter:"environment_snapshot_v1",snapshot_id:state==="completed"?"7".repeat(32):null,
    ledger_identity_sha256:"f".repeat(64),association_status:state?"partial":"observation_only"});
  if(state){
    const operation={operation_id:"7".repeat(32),request_id:requestId,action:"capture_environment",state,
      requested_revision:1,command_sha256:"2".repeat(64),receipt_sha256:state==="completed"?"4".repeat(64):null,error_code:state==="failed"?"operation_failed":null};
    session.operations=[operation];session.events=[{...operation,event_type:state==="completed"?"environment_snapshot_captured":"operation_"+state,
      snapshot_id:session.snapshot_id,evidence:state==="completed"?{scope:"workbench_host_environment_snapshot",snapshot_id:session.snapshot_id,snapshot_sha256:"3".repeat(64),bytes:1234}:null}];
  }
  return session;
}
function environmentLedger(id="a".repeat(32)) {
  const value=caseLedger(id);value.ledger.plan_snapshot.user_cases[0].id="UA02";value.ledger.user_cases[0].id="UA02";return value;
}
function environmentResult(session=environmentCase("completed")) {
  const binding={};for(const key of ["ledger_id","case_session_id","case_id","plan_sha256","binding_sha256","ledger_identity_sha256"])binding[key]=session[key];
  const snapshot={schema_version:1,scope:"workbench_host_environment_snapshot",snapshot_id:session.snapshot_id,command_sha256:session.operations[0].command_sha256,
    case_binding:binding,plan_sha256:session.plan_sha256,observed_at_utc:"2026-12-02T10:00:00.000Z",
    observed:{os:{system:"Authored host",release:"fixture",version:"1",machine:"x64"},python:{implementation:"CPython",version:"3.12.0"},
      package:{name:"maple-vision-platform",version:"0.16.0",fingerprint_sha256:"8".repeat(64)}},
    resources:{observed_at_utc:"2026-12-02T10:00:00.000Z",scope:"workbench_host_snapshot_not_compatibility_or_reservation",
      logical_cpu_count:{value:null,source:"os.cpu_count",unavailable_reason:"counter_unavailable"},
      physical_memory_total_bytes:{value:"9223372036854775845",source:"linux:sysconf.SC_PHYS_PAGES*SC_PAGE_SIZE",unavailable_reason:null},
      workspace_free_bytes:{value:"0",source:"shutil.disk_usage(active_workspace).free",unavailable_reason:null}},
    installed_wheel:null,manifest_source_commit:null,declared_requirements:{minimum_supported_windows_environment:null,minimum_free_storage:null,installation_permissions:null,installation_network_requirement:null},
    supported_combination_count:0,unverified:["client","character","map","display","supported_combination"],live_compatibility_checked:false,
    is_execution_attempt:false,real_client_result:false,ready_for_user_acceptance:false};
  return {case_session:structuredClone(session),result:{snapshot_id:session.snapshot_id,snapshot_sha256:"3".repeat(64),bytes:1234,snapshot}};
}
async function installEnvironmentCase(h,session=environmentCase()) {
  installDetail(h,environmentLedger(session.ledger_id));h.requests[0].resolve({case_sessions:[session]});await h.settle();
  h.assign("acceptanceCaseSession",session);h.run('acceptanceCaseSelections.set(acceptanceCaseKey(),acceptanceCaseSession.case_session_id);renderAcceptanceCaseSession();');
}
async function environmentCatalogAndCaseCreationNeverCaptureOrChooseLatest() {
  const h=harness();installDetail(h,environmentLedger());
  assert.match(h.requests[0].path,/case-sessions\?case_id=UA02$/);h.requests[0].resolve({case_sessions:[environmentCase("completed")]});await h.settle();
  assert.equal(h.run("acceptanceCaseSession"),null);assert.equal(h.el("acceptance-environment-capture").disabled,true);assert.equal(h.requests.length,1);
  const pending=h.run("startAcceptanceCaseSession()"),request=h.requests[1];
  assert.equal(request.body.case_id,"UA02");assert.equal(request.body.expected_revision,7);request.resolve(environmentCase(null,"6".repeat(32)));await pending;
  assert.equal(h.run("location.hash"),"");assert.equal(h.requests.length,2);assert.equal(h.run("acceptanceCaseSession.snapshot_id"),null);
  assert.match(h.el("acceptance-case-session-status").textContent,/尚未读取/);assert.equal(h.el("acceptance-case-open").classList.contains("hidden"),true);
  assert.equal(h.el("acceptance-environment-capture").disabled,false);assert.equal(h.el("acceptance-choice").value,"未执行");
}
async function environmentCaptureIsExplicitSingleAndKeepsUnknownPartialEvidence() {
  const h=harness(),session=environmentCase();await installEnvironmentCase(h,session);h.el("acceptance-confirm").checked=true;
  const pending=h.run("captureAcceptanceEnvironment()"),request=h.requests[1];
  assert.ok(request.path.endsWith("/"+session.case_session_id+"/environment-snapshot"));
  assert.deepEqual(Object.keys(request.body).sort(),["confirmed","expected_case_revision","request_id"]);assert.equal(request.body.confirmed,true);assert.equal(request.body.expected_case_revision,0);
  assert.equal(h.el("acceptance-environment-capture").disabled,true);assert.equal(h.el("acceptance-confirm").checked,false);
  request.resolve(environmentResult(environmentCase("completed",session.case_session_id,2,request.body.request_id)));await pending;
  assert.equal(h.run("acceptanceCaseSession.association_status"),"partial");assert.equal(h.el("acceptance-choice").value,"未执行");
  assert.equal(h.el("acceptance-environment-facts").classList.contains("hidden"),false);assert.match(h.el("acceptance-environment-unverified").textContent,/均未核验/);
  assert.match(h.el("acceptance-environment-runtime").textContent,/9,223,372,036,854,775,845 字节/);assert.match(h.el("acceptance-environment-runtime").textContent,/0\.00 GiB（0 字节）/);
  assert.match(h.el("acceptance-environment-runtime").textContent,/系统逻辑处理器数未取得/);await h.run("captureAcceptanceEnvironment()");
  assert.equal(h.requests.length,2);assert.equal(h.run("acceptanceDetail.ledger.history.length"),0);assert.equal(h.run("acceptanceDetail.ledger.ready_for_user_acceptance"),false);
}
async function environmentHistoryRefreshOnlyReadsFixedSnapshot() {
  const h=harness(),session=environmentCase("completed"),result=environmentResult(session);installDetail(h,environmentLedger());
  h.requests[0].resolve({case_sessions:[session]});await h.settle();h.el("acceptance-case-session-select").value=session.case_session_id;
  const selected=h.run("selectAcceptanceCaseSession()");h.requests[1].resolve(session);await h.settle();
  assert.ok(h.requests[2].path.endsWith("/environment-snapshot"));assert.equal(h.requests[2].body,undefined);h.requests[2].resolve(result);await selected;
  const original=h.el("acceptance-environment-runtime").textContent;
  h.run('activeView="runs";');h.el("player-environment").open=true;const current=h.run("loadPlayerEnvironment()");
  h.requests[3].resolve({...structuredClone(result.result.snapshot),resources:{...result.result.snapshot.resources,workspace_free_bytes:{value:"999999999",source:"shutil.disk_usage(active_workspace).free",unavailable_reason:null}}});await current;
  assert.equal(h.el("acceptance-environment-runtime").textContent,original);
  h.run('activeView="acceptance";');h.el("acceptance-confirm").checked=true;
  const refresh=h.handlers.get("acceptance-case-refresh:click")();h.requests[4].resolve({case_sessions:[session]});await h.settle();
  assert.equal(h.requests[5].body,undefined);h.requests[5].resolve(result);await refresh;
  assert.equal(h.el("acceptance-environment-runtime").textContent,original);assert.equal(h.el("acceptance-confirm").checked,false);
  assert.ok(h.requests.every(request=>request.body===undefined));assert.equal(h.requests.length,6);
}
async function environmentPendingReconciliationReusesRequestAndCurrentRevision() {
  for(const state of ["requested","unknown"]){
    const h=harness(),session=environmentCase(state,undefined,4);await installEnvironmentCase(h,session);
    assert.equal(h.el("acceptance-environment-capture").textContent,"核对已登记结果");const pending=h.run("captureAcceptanceEnvironment()"),request=h.requests[1];
    assert.equal(request.body.request_id,session.operations[0].request_id);assert.equal(request.body.expected_case_revision,4);assert.notEqual(request.body.expected_case_revision,session.operations[0].requested_revision);
    request.resolve(environmentResult(environmentCase("completed",session.case_session_id,6,request.body.request_id)));await pending;assert.equal(h.requests.length,2);
  }
  for(const state of ["failed","completed"]){const h=harness();await installEnvironmentCase(h,environmentCase(state));await h.run("captureAcceptanceEnvironment()");assert.equal(h.requests.length,1);assert.equal(h.el("acceptance-environment-capture").disabled,true);}
}
async function environmentConflictAndLostResponseRequireReadWithoutRetry() {
  for(const status of [409,undefined]){
    const h=harness();await installEnvironmentCase(h);h.el("acceptance-confirm").checked=true;const pending=h.run("captureAcceptanceEnvironment()");
    h.requests[1].reject(Object.assign(new Error("authored interrupted response"),{status}));await pending;
    assert.equal(h.run("acceptanceNeedsRefresh"),true);assert.equal(h.el("acceptance-confirm").checked,false);assert.equal(h.run("acceptanceEnvironmentResult"),null);
    assert.match(h.el("acceptance-environment-status").textContent,/重新读取/);await h.run("captureAcceptanceEnvironment()");assert.equal(h.requests.length,2);
    assert.equal(h.el("acceptance-environment-facts").classList.contains("hidden"),true);
  }
}
async function environmentLateCaptureAndDeselectedReadCannotReplaceCurrentCase() {
  for(const change of ['acceptanceLedgerId="'+"9".repeat(32)+'"','acceptanceCaseId="UA12"','acceptanceCaseSession=null','leaveAcceptanceView();activeView="runs"']){
    const h=harness();await installEnvironmentCase(h);const pending=h.run("captureAcceptanceEnvironment()"),request=h.requests[1];h.run(change);
    request.resolve(environmentResult(environmentCase("completed",undefined,2,request.body.request_id)));await pending;
    assert.equal(h.run("acceptanceEnvironmentResult"),null);assert.equal(h.el("acceptance-environment-facts").classList.contains("hidden"),true);assert.equal(h.requests.length,2);
  }
  const h=harness(),session=environmentCase("completed");installDetail(h,environmentLedger());h.requests[0].resolve({case_sessions:[session]});await h.settle();
  h.el("acceptance-case-session-select").value=session.case_session_id;const pending=h.run("selectAcceptanceCaseSession()");h.requests[1].resolve(session);await h.settle();
  h.el("acceptance-case-session-select").value="";await h.run("selectAcceptanceCaseSession()");h.requests[2].resolve(environmentResult(session));await pending;
  assert.equal(h.run("acceptanceCaseSession"),null);assert.equal(h.run("acceptanceEnvironmentResult"),null);assert.equal(h.el("acceptance-environment-facts").classList.contains("hidden"),true);
}
async function environmentResultRejectsCrossScopeIdentityAndTypedSubstitution() {
  const changes=[value=>value.case_session.case_id="UA12",value=>value.case_session.practice_id=null,value=>value.case_session.association_status="linked",
    value=>value.result.snapshot.case_binding.case_session_id="9".repeat(32),value=>value.result.snapshot.case_binding.binding_sha256="9".repeat(64),
    value=>value.result.snapshot.command_sha256="9".repeat(64),value=>value.result.snapshot_sha256="9".repeat(64),value=>value.result.bytes=true,
    value=>value.result.snapshot.real_client_result=true,value=>value.result.snapshot.unverified.pop(),value=>value.result.snapshot.resources.logical_cpu_count.value=true,
    value=>value.result.snapshot.resources.workspace_free_bytes.value=9007199254740994,value=>value.result.snapshot.resources.observed_at_utc="2026-12-03T10:00:00.000Z",
    value=>value.result.snapshot.manifest_source_commit="9".repeat(40),value=>value.result.snapshot.private_path="must not display"];
  for(const change of changes){const h=harness(),session=environmentCase("completed"),result=environmentResult(session);await installEnvironmentCase(h,session);change(result);h.assign("fixtureEnvironment",result);
    assert.throws(()=>h.run("applyAcceptanceEnvironment(fixtureEnvironment,acceptanceCaseSession)"));assert.equal(h.run("acceptanceEnvironmentResult"),null);assert.equal(h.el("acceptance-environment-facts").classList.contains("hidden"),true);}
  const h=harness(),session=environmentCase();h.assign("fixtureEnvironmentCase",session);
  assert.throws(()=>h.run("validateAcceptanceCase(fixtureEnvironmentCase,fixtureEnvironmentCase.ledger_id)"));
  installFeedbackCase(h,session);assert.throws(()=>h.run("feedbackCaseWriteBody({})"));assert.equal(h.requests.length,0);
}
async function environmentObservationUsesTheSelectedSnapshotAndEmptyNoteOnlyAfterConfirmation() {
  const h=harness(),session=environmentCase("completed");await installEnvironmentCase(h,session);h.assign("fixtureEnvironment",environmentResult(session));h.run("applyAcceptanceEnvironment(fixtureEnvironment,acceptanceCaseSession)");
  h.el("acceptance-choice").value="符合";h.el("acceptance-confirm").checked=true;const pending=h.run("submitAcceptanceResult()");
  assert.equal(h.requests[1].body,undefined);h.requests[1].resolve(session);await h.settle();const request=h.requests[2];
  assert.ok(request.path.endsWith("/user-observations"));assert.equal(request.body.case_id,"UA02");assert.equal(request.body.case_session_id,session.case_session_id);assert.equal(request.body.expected_case_revision,session.revision);assert.equal(request.body.note,"");
  request.resolve(environmentLedger());await pending;h.requests[3].resolve({case_sessions:[session]});await h.settle();h.requests[4].resolve(environmentResult(session));await h.settle();
  assert.equal(h.el("acceptance-confirm").checked,false);assert.equal(h.run("acceptanceCaseSession.association_status"),"partial");assert.equal(h.run("acceptanceDetail.ledger.ready_for_user_acceptance"),false);
}
async function environmentCodecKeepsExactNumericAndInstallationBoundaries() {
  const session=environmentCase("completed"),valid=environmentResult(session);
  valid.result.snapshot.installed_wheel={name:"maple_vision_platform-0.16.0-py3-none-any.whl",sha256:"5".repeat(64),bytes:2**53};
  valid.result.snapshot.manifest_source_commit="6".repeat(40);
  valid.result.snapshot.resources.physical_memory_total_bytes.value=String(2n**64n-1n);
  valid.result.snapshot.resources.logical_cpu_count={value:1000000,source:"os.cpu_count",unavailable_reason:null};
  valid.result.snapshot.supported_combination_count=1000000;valid.result.bytes=32768;valid.case_session.events[0].evidence.bytes=32768;
  const h=harness();await installEnvironmentCase(h,session);h.assign("fixtureEnvironment",valid);h.run("applyAcceptanceEnvironment(fixtureEnvironment,acceptanceCaseSession)");
  assert.equal(h.run("acceptanceEnvironmentResult.snapshot.installed_wheel.bytes"),2**53);
  const invalid=[value=>value.result.snapshot.installed_wheel.bytes=2**53+2,value=>value.result.snapshot.installed_wheel.bytes=1.5,
    value=>value.result.snapshot.manifest_source_commit=null,value=>value.result.snapshot.resources.logical_cpu_count.value=1000001,
    value=>value.result.snapshot.resources.physical_memory_total_bytes.value="0",value=>value.result.snapshot.resources.workspace_free_bytes.value=String(2n**64n),
    value=>value.result.snapshot.supported_combination_count=1000001,value=>{value.result.bytes=32769;value.case_session.events[0].evidence.bytes=32769;}];
  for(const change of invalid){const candidate=structuredClone(valid);change(candidate);h.assign("fixtureEnvironment",candidate);assert.throws(()=>h.run("validateAcceptanceEnvironment(fixtureEnvironment,acceptanceCaseSession)"));}
}

async function currentHostResourcesKeepUnknownZeroAndExactByteCountsDistinct() {
  const h = harness();
  h.run('activeView = "runs";'); h.el("player-environment").open = true;
  const pending = h.run("loadPlayerEnvironment()");
  assert.equal(h.requests[0].path, "acceptance/current-environment");
  assert.equal(h.requests[0].body, undefined);
  h.requests[0].resolve({observed:{os:{system:"Fixture",release:"1",version:"1",machine:"x64"},python:{},package:{}},
    resources:{observed_at_utc:"2026-12-02T10:00:00.000Z",logical_cpu_count:{value:null,unavailable_reason:"counter_unavailable"},
      physical_memory_total_bytes:{value:null,unavailable_reason:"unsupported_platform"},workspace_free_bytes:{value:"0",unavailable_reason:null}},
    declared_requirements:{},supported_combination_count:0});
  await pending;
  const rows = h.el("player-environment-runtime").textContent;
  assert.match(rows, /系统逻辑处理器数未取得/);
  assert.match(rows, /系统物理内存总量当前系统暂不支持读取/);
  assert.match(rows, /工作目录所在磁盘可用空间0\.00 GiB（0 字节）/);
  assert.match(rows, /2026-12-02T10:00:00.000Z/);
  assert.match(h.run('environmentResourceText({value:"9223372036854775845"},true)'), /9,223,372,036,854,775,845 字节/);
  assert.match(h.el("player-environment-status").textContent, /尚未验证/);
  assert.equal(h.requests.length, 1);
}

const ownedId = "a".repeat(32), ownedOther = "b".repeat(32), ownedRun = "c".repeat(32);
function ownedInventory(id = ownedId, frameCount = 2) {
  const frames = Array.from({length:frameCount}, (_, frame_sequence) => ({source_id:(frame_sequence + 10).toString(16).padStart(64,"0"),
    kind:"png",local_label:"原帧 " + frame_sequence,bytes:100,width:320,height:192,sha256:(frame_sequence + 100).toString(16).padStart(64,"0"),frame_sequence,
    capture_started_ns:String(9007199254740993n + BigInt(frame_sequence * 10)),captured_monotonic_ns:String(9007199254740994n + BigInt(frame_sequence * 10))}));
  return {id,scope:"project_owned_native_desktop_visual_loop",is_execution_attempt:false,attempt_denominator_contribution:0,
    owned_desktop:{id,run_id:ownedRun,scope:"project_owned_native_desktop_visual_loop",manifest_sha256:"1".repeat(64),
    review_sha256:"2".repeat(64),projection_sha256:"3".repeat(64),result_status:"prefix_saved",
    counts:{move:0,cast:1,frames:frameCount,unconfirmed:0,capture_attempts:frameCount},cast_effect_statuses:["UNKNOWN"]},
    sources:[...frames,{source_id:"4".repeat(64),kind:"json",local_label:"公开动作记录",bytes:200,sha256:"2".repeat(64)}],
    limits:{selected_sources:16},default_selections:[],real_client_result:false,ready_for_user_acceptance:false};
}
function ownedPreview(inventory = ownedInventory(), sequences = [0], includeReview = false) {
  const sources = inventory.sources.filter(source => source.kind === "png" ? sequences.includes(source.frame_sequence) : includeReview);
  const files = sources.map((source,index) => ({file_id:"file-" + String(index + 1).padStart(4,"0"),archive_path:"evidence/file-" + String(index + 1).padStart(4,"0") + (source.kind === "png" ? ".png" : ".json"),
    source_id:source.source_id,source_sha256:source.sha256,source_bytes:source.bytes,kind:source.kind,
    media_type:source.kind === "png" ? "image/png" : "application/json",bytes:50,sha256:"a".repeat(64)}));
  const context = {context_scope:"owned_desktop_feedback_only",owned_desktop:{...inventory.owned_desktop,
    selected_assets:sources.map(source => ({source_id:source.source_id,kind:source.kind,frame_sequence:source.frame_sequence ?? null,
      capture_started_ns:source.capture_started_ns ?? null,captured_monotonic_ns:source.captured_monotonic_ns ?? null})),
    omitted_frame_sequences:Array.from({length:inventory.owned_desktop.counts.frames},(_,i)=>i).filter(i=>!sequences.includes(i)),review_selected:includeReview},
    is_execution_attempt:false,attempt_denominator_contribution:0,real_client_result:false,ready_for_user_acceptance:false};
  return {preview_id:"d".repeat(32),preview_sha256:"e".repeat(64),files,manifest:{files,context}};
}
function installOwnedFeedback(h, inventory = ownedInventory()) {
  h.assign("fixtureOwned",inventory);
  h.run('activeView="feedback"; feedbackMode="owned_desktop"; feedbackOwnedId=fixtureOwned.id; feedbackInventory=validateOwnedFeedbackInventory(fixtureOwned,fixtureOwned.id);');
}
async function ownedFeedbackReadsOnlySelectedSessionWithoutDefaults() {
  const h=harness(); h.run(`activeView="feedback"; feedbackMode="owned_desktop"; feedbackOwnedId="${ownedId}";`);
  const pending=h.run("loadFeedback()"); assert.equal(h.requests.length,1);
  assert.equal(h.requests[0].path,"owned-desktop-practice/sessions/"+ownedId+"/feedback");
  assert.equal(h.requests[0].body,undefined); h.requests[0].resolve(ownedInventory()); await pending;
  assert.equal(h.snapshot("feedbackInventory.owned_desktop.counts.move"),0);
  assert.equal(h.snapshot("feedbackInventory.sources[0].capture_started_ns"),"9007199254740993");
  assert.match(h.el("feedback-owned-scope").textContent,/尚未确认/);
  assert.equal(h.el("feedback-generate").disabled,true); assert.equal(h.snapshot("[...feedbackDrafts.values()].some(x=>x.included)"),false);
  assert.equal(h.el("feedback-practice-panel").classList.contains("hidden"),true);
  assert.equal(h.requests.length,1);
}
async function ownedFeedbackLateInventoryCannotSelectAnotherSession() {
  const h=harness(); h.run(`activeView="feedback"; feedbackMode="owned_desktop"; feedbackOwnedId="${ownedId}";`);
  const first=h.run("loadFeedback()"), old=h.requests[0];
  h.run(`leaveFeedbackView(); feedbackOwnedId="${ownedOther}";`); const second=h.run("loadFeedback()"), latest=h.requests[1];
  latest.resolve(ownedInventory(ownedOther)); await second; old.resolve(ownedInventory()); await first;
  assert.equal(h.snapshot("feedbackInventory.id"),ownedOther); assert.equal(h.el("feedback-generate").disabled,true);
  assert.equal(h.requests.length,2); assert.ok(h.requests.every(request=>request.body===undefined));
}
async function ownedFeedbackRejectsTypedIdentityAndDecimalSubstitutions() {
  for(const change of [data=>{data.id=ownedOther;},data=>{data.owned_desktop.counts.move=false;},
    data=>{data.sources[0].capture_started_ns=9007199254740993;},data=>{data.sources[1].frame_sequence=0;},
    data=>{data.ready_for_user_acceptance=0;},data=>{data.default_selections=[{}];}]) {
    const h=harness(), data=ownedInventory(); change(data); h.assign("invalidOwned",data);
    assert.throws(()=>h.run(`validateOwnedFeedbackInventory(invalidOwned,"${ownedId}")`));
    assert.equal(h.requests.length,0);
  }
}
async function ownedFeedbackPreviewBindsProjectionAndNeverWritesLedger() {
  const h=harness();installOwnedFeedback(h);const source=ownedInventory().sources[0];
  h.run(`feedbackDraft("${source.source_id}").included=true;`);
  const pending=h.run("generateFeedbackPreview()"); assert.equal(h.requests.length,1);
  assert.deepEqual(JSON.parse(JSON.stringify(h.requests[0].body)),{expected_projection_sha256:"3".repeat(64),selections:[{source_id:source.source_id,expected_sha256:source.sha256,rectangles:[]}]});
  assert.equal(h.requests[0].path,"owned-desktop-practice/sessions/"+ownedId+"/feedback/previews");
  h.requests[0].reject(Object.assign(new Error("source changed"),{status:409}));await pending;
  assert.equal(h.requests.length,1);assert.equal(h.el("feedback-confirm").checked,false);assert.equal(h.el("feedback-export").disabled,true);
  assert.equal(h.snapshot("feedbackNeedsRefresh"),true);
}
async function ownedFeedbackPreviewKeepsUnknownAndExactOmissions() {
  const h=harness();installOwnedFeedback(h);h.assign("ownedResult",ownedPreview());h.run("renderFeedbackPreviewOwned(ownedResult)");
  assert.match(h.el("feedback-preview-owned-scope").textContent,/UNKNOWN/);
  assert.match(h.el("feedback-preview-owned-omitted").textContent,/未纳入.*1/);
  assert.match(h.el("feedback-preview-owned-assets").textContent,/原帧 0/);
  for(const change of [result=>{result.manifest.context.owned_desktop.cast_effect_statuses=["SUCCESS"];},
    result=>{result.manifest.context.owned_desktop.selected_assets[0].frame_sequence=1;},
    result=>{result.manifest.context.owned_desktop.omitted_frame_sequences=[];},
    result=>{result.manifest.context.is_execution_attempt=0;},
    result=>{result.manifest.context.owned_desktop.id=ownedOther;},
    result=>{result.manifest.files[0].source_sha256="f".repeat(64);}]) {
    const result=ownedPreview();change(result);h.assign("invalidResult",result);
    assert.throws(()=>h.run("renderFeedbackPreviewOwned(invalidResult)"));
  }
}
async function ownedFeedbackSixteenLimitPreservesChoicesWithoutDispatch() {
  const h=harness();installOwnedFeedback(h,ownedInventory(ownedId,20));
  h.run('for(const source of feedbackInventory.sources.filter(s=>s.kind==="png")) feedbackDraft(source.source_id).included=true; updateFeedbackControls();');
  assert.equal(h.el("feedback-generate").disabled,true);assert.match(h.el("feedback-selection-summary").textContent,/超过.*16/);
  await h.run("generateFeedbackPreview()"); assert.equal(h.requests.length,0);
  assert.equal(h.snapshot("[...feedbackDrafts.values()].filter(x=>x.included).length"),20);
}
async function ownedFeedbackRoutesAndExportsCannotCrossScope() {
  const h=harness();installOwnedFeedback(h);
  assert.equal(h.run(`feedbackOwnedRoute("feedback/owned-desktop/${ownedId}")`),ownedId);
  assert.equal(h.run('feedbackOwnedRoute("feedback/owned-desktop/../a")'),null);
  const good="/api/owned-desktop-practice/sessions/"+ownedId+"/feedback/exports/"+"d".repeat(32);
  h.assign("goodOwnedDownload",good);assert.equal(h.run(`safeFeedbackOwnedDownload(goodOwnedDownload,"${ownedId}")`),good);
  for(const bad of [good.replace(ownedId,ownedOther),good+"?extra=1",good.replace("owned-desktop-practice","feedback-practice"),"https://remote.example"+good]) {
    h.assign("badOwnedDownload",bad);assert.throws(()=>h.run(`safeFeedbackOwnedDownload(badOwnedDownload,"${ownedId}")`));
  }
  assert.equal(h.requests.length,0);assert.equal(h.downloads.length,0);
}
async function ownedFeedbackRejectsUnboundReviewAndSourceScope() {
  for (const change of [data=>{data.sources.find(row=>row.kind==="json").sha256="f".repeat(64);},
    data=>{data.scope="self_authored_feedback_practice";},data=>{data.is_execution_attempt=0;},
    data=>{data.attempt_denominator_contribution=false;},data=>{data.sources[0].width=0;}]) {
    const h=harness(), data=ownedInventory();change(data);h.assign("invalidOwned",data);
    assert.throws(()=>h.run(`validateOwnedFeedbackInventory(invalidOwned,"${ownedId}")`));
    assert.equal(h.requests.length,0);
  }
}
async function ownedFeedbackRejectsDuplicateOrMissingOutputIdentity() {
  for(const change of [result=>{result.manifest.files=[...result.manifest.files,{...result.manifest.files[0]}];},
    result=>{delete result.files[0].sha256;},result=>{result.files[0].sha256="missing";},
    result=>{result.files[0].archive_path="../private.png";},result=>{result.files[0].bytes=false;}]) {
    const h=harness();installOwnedFeedback(h);const result=ownedPreview();change(result);h.assign("invalidOwnedPreview",result);
    assert.throws(()=>h.run("renderFeedbackPreviewOwned(invalidOwnedPreview)"));
    assert.equal(h.downloads.length,0);
  }
}
async function ownedFeedbackExportUsesOnlyJustConfirmedReceipt() {
  const changes=[null,result=>{result.preview_id="f".repeat(32);},result=>{result.export_id="f".repeat(32);},
    result=>{result.manifest_sha256="9".repeat(64);},result=>{delete result.sha256;},
    result=>{result.download_url=result.download_url.replace("d".repeat(32),"f".repeat(32));},
    result=>{result.ready_for_user_acceptance=0;}];
  for(const change of changes) {
    const h=harness();installOwnedFeedback(h);const preview=ownedPreview();h.assign("currentOwnedPreview",preview);
    h.run("feedbackPreview=currentOwnedPreview;feedbackViewedFiles=new Set(currentOwnedPreview.files.map(file=>file.file_id));");
    h.el("feedback-status").textContent="本地预览已生成；尚未导出或发送。";
    h.el("feedback-confirm").checked=true;
    const pending=h.run("exportFeedback()");assert.equal(h.requests.length,1);
    assert.deepEqual(JSON.parse(JSON.stringify(h.requests[0].body)),{preview_id:preview.preview_id,expected_preview_sha256:preview.preview_sha256,confirmed:true});
    const path="/api/owned-desktop-practice/sessions/"+ownedId+"/feedback/exports/"+preview.preview_id;
    const receipt={export_id:preview.preview_id,preview_id:preview.preview_id,manifest_sha256:preview.preview_sha256,
      sha256:"8".repeat(64),bytes:100,download_url:path,scope:"selected_saved_evidence_projection_not_complete_original",external_upload:false,ready_for_user_acceptance:false};
    if(change)change(receipt);h.requests[0].resolve(receipt);await pending;
    assert.deepEqual(h.downloads,change?[]:[path]);assert.equal(h.requests.length,1);assert.equal(h.el("feedback-confirm").checked,false);
    if(change) {
      assert.match(h.el("feedback-export-status").textContent,/不一致/);
      assert.match(h.el("feedback-status").textContent,/尚未导出/);
    } else {
      assert.match(h.el("feedback-status").textContent,/反馈包已在本机生成/);
      assert.doesNotMatch(h.el("feedback-status").textContent,/尚未导出/);
      assert.match(h.el("feedback-status").textContent,/没有上传或发送/);
    }
  }
}

async function everyFeedbackScopeReportsOnlyItsOwnConfirmedExport() {
  for(const mode of ["ledger","practice","case"]) {
    const h=harness(),data=practiceInventory(),session=caseSession("a".repeat(32),"b".repeat(32),2,data.practice_id);
    if(mode==="ledger")installFeedback(h);
    else if(mode==="practice")installPractice(h,data);
    else installFeedbackCase(h,session,data);
    const value=mode==="ledger"?preview():practicePreview(data);
    h.assign("feedbackPreview",value);h.run("feedbackViewedFiles=new Set(feedbackPreview.files.map(file=>file.file_id));");
    h.el("feedback-status").textContent="本地预览已生成；尚未导出或发送。";
    h.el("feedback-confirm").checked=true;
    const pending=h.run("exportFeedback()");assert.equal(h.requests.length,1);
    assert.match(h.el("feedback-status").textContent,/尚未导出/);
    const path=mode==="ledger"?"/api/acceptance/ledgers/authored-a/feedback/exports/one":
      mode==="practice"?"/api/feedback-practice/sessions/"+data.practice_id+"/exports/one":
      "/api/acceptance/ledgers/"+session.ledger_id+"/case-sessions/"+session.case_session_id+"/exports/one";
    const result={download_url:path,filename:"confirmed.zip"};
    h.requests[0].resolve(mode==="case"?{case_session:{...session,revision:3},result}:result);await pending;
    assert.deepEqual(h.downloads,[path]);assert.equal(h.requests.length,1);
    assert.match(h.el("feedback-status").textContent,/反馈包已在本机生成/);
    assert.doesNotMatch(h.el("feedback-status").textContent,/尚未导出/);
    assert.match(h.el("feedback-status").textContent,/没有上传或发送/);
    h.run("feedbackDraftEdited()");
    assert.doesNotMatch(h.el("feedback-status").textContent,/反馈包已在本机生成/);
    assert.equal(h.el("feedback-confirm").checked,false);assert.equal(h.el("feedback-export").disabled,true);
    assert.deepEqual(h.downloads,[path]);assert.equal(h.requests.length,1);
  }
}

const tests = [currentHostResourcesKeepUnknownZeroAndExactByteCountsDistinct,
  environmentCatalogAndCaseCreationNeverCaptureOrChooseLatest,environmentCaptureIsExplicitSingleAndKeepsUnknownPartialEvidence,
  environmentHistoryRefreshOnlyReadsFixedSnapshot,environmentPendingReconciliationReusesRequestAndCurrentRevision,
  environmentConflictAndLostResponseRequireReadWithoutRetry,environmentLateCaptureAndDeselectedReadCannotReplaceCurrentCase,
  environmentResultRejectsCrossScopeIdentityAndTypedSubstitution,environmentObservationUsesTheSelectedSnapshotAndEmptyNoteOnlyAfterConfirmation,
  environmentCodecKeepsExactNumericAndInstallationBoundaries,
  readOnlyOrMismatchedContextNeverWritesObservations, fourChoicesRequireNewExplicitConfirmation,
  staleLedgerResponseCannotReplaceCurrentRecord, historicalPlanCanBeReadAndExportedWithoutNewResults,
  scopeFollowsOnlyTheSelectedPlanAndHidesOnFailedRead, planAndCodeProvenanceStayWithTheirSelectedRecord,
  revisionConflictNeedsExplicitReread, navigationCannotCompleteOldRecordDownload,
  previewNeedsEveryFileAndNewConfirmationAfterEdits, stalePreviewFileCannotCountAsReviewed, editedDraftRejectsPendingPreview,
  sourceConflictInvalidatesPreviewAndExport, navigationCannotCompleteOldFeedbackDownload, masksUseNaturalPixelCoordinates,
  downloadsStayWithinTheirLocalRecord, frameTokensNeverSelectUnrequestedZero,
  longOwnedTraceRemainsBoundedWithoutOfflineOffsetCap, twoProducerSelectionShowsActualScope,
  savedMissingScreenshotsRemainVisibleAfterRefresh, pendingProjectionFreezesParametersAndClearsConsent,
  projectionConflictClearsConsentWithoutRetry, lateProjectionCannotReplaceAnotherLedger,
  ownedImportFreezesPathAndIgnoresLateNavigation, invalidProducerCannotBeProjectedButRemainsDocumented,
  recordingCatalogDistinguishesExactAndNominalTime, recordingHistoryRetainsExactDecimalsAfterRefresh,
  recordingProjectionRejectsInvalidRanges, recordingProjectionFreezesParametersAndClearsPreview,
  recordingProjectionConflictAndLateResponseCannotResumeConsent,
  multipleRecordingProjectionsAreBlockedWithoutDroppingSelections, previewTimelineMatchesActualSelectedOutputFiles,
  practiceCatalogRequiresExplicitStartWithoutLedger, practiceReloadRestoresOnlyItsOwnUnselectedSources,
  latePracticeCatalogOrStartCannotChangeAnotherMode, practiceAllSelectionPreservesMasksAndInvalidatesConsent,
  practicePreviewHasNoLedgerRevisionAnd409CannotRetry, practicePreviewShowsSelectedFieldsAndMissingAssets,
  practiceAndLedgerIdenticalIdsStillRejectLateFilesAndExports, practiceRoutesAndDownloadsCannotCrossSessions,
  unqualifiedReportNeverUsesLegacyVerdictWrite,legacyObservationStoreIsReadOnlyAndHistoryRetained,
  reportedMatchAndEvidenceHaveSeparateMeaning,caseCatalogNeverSelectsLatestAndLateSelectionIsIgnored,
  explicitCaseStartFreezesLedgerAndNeverStartsAnExample,selectedCaseIsRecheckedBeforeObservationAndNewEventsClearConsent,
  notRunLeavesExistingCaseHistoryButAttachesNoExecution,caseReloadRestoresOnlyExplicitIdentityAndNoSelections,
  casePreviewCarriesCurrentRevisionAndRequestIdentity,caseSwitchRejectsLateFileAndDownloadEvenForSamePractice,
  caseRoutesAndDownloadsCannotCrossLedgerSessionOrMode,
  ownedFeedbackReadsOnlySelectedSessionWithoutDefaults,ownedFeedbackLateInventoryCannotSelectAnotherSession,
  ownedFeedbackRejectsTypedIdentityAndDecimalSubstitutions,ownedFeedbackPreviewBindsProjectionAndNeverWritesLedger,
  ownedFeedbackPreviewKeepsUnknownAndExactOmissions,ownedFeedbackSixteenLimitPreservesChoicesWithoutDispatch,
  ownedFeedbackRoutesAndExportsCannotCrossScope,ownedFeedbackRejectsUnboundReviewAndSourceScope,
  ownedFeedbackRejectsDuplicateOrMissingOutputIdentity,ownedFeedbackExportUsesOnlyJustConfirmedReceipt,
  everyFeedbackScopeReportsOnlyItsOwnConfirmedExport];
const results = [];
for (const test of tests) { await test(); results.push({test:test.name,passed:true}); }
console.log(JSON.stringify({source:appPath,scope:"authored_ui_state_only",ready_for_user_acceptance:false,tests:results}, null, 2));
